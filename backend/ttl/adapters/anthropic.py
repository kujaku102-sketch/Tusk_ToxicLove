"""anthropic アダプタ（Claude 本物の API、公式 anthropic SDK）[C2]。

API キーは環境変数 ANTHROPIC_API_KEY だけ [A8]。
既定モデルは claude-opus-5-5。対話モデルは effort=low、作業モデルは effort=high。
拒否（refusal）はサーバー側フォールバック（fallbacks="default"）で受ける。
"""

from __future__ import annotations

import os
from typing import Any, AsyncIterator, Optional

from .. import errors, usage_log
from . import Delta, SessionSpec, ToolCall, ToolResult, ToolSpec

DEFAULT_MODEL = "claude-opus-5-5"
DEFAULT_CONTEXT_LIMIT = 1_000_000
MAX_TOKENS = 64000
FALLBACK_BETA = "server-side-fallback-2026-07-01"
JSON_RETRIES = 2
INVALID_TOOL_RETRIES = 2  # 壊れた tool_use だけが返った時に、エラーを返して出し直させる回数（それ以上は止める）


def _check_key() -> None:
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise errors.TTLError("F600", "adapter.anthropic", "auth", "ANTHROPIC_API_KEY_not_set")


def _tool_defs(tools: list[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {
            "name": t.name,
            "description": t.description,
            "input_schema": t.parameters,
            "eager_input_streaming": True,
        }
        for t in tools
    ]


def _valid_input(spec: ToolSpec | None, args: Any) -> bool:
    """eager_input_streaming では API が入力を検証しないので、必須キーだけ自分で確かめる。"""
    if not isinstance(args, dict):
        return False
    if spec is None:
        return True
    return all(k in args for k in spec.parameters.get("required", []))


class AnthropicSession:
    def __init__(self, client: Any, spec: SessionSpec):
        self.client = client
        self.spec = spec
        self.messages: list[dict[str, Any]] = []
        self._system_blocks: Optional[list[dict[str, Any]]] = None
        self._tokens = 0
        self._limit = int(spec.options.get("context_limit") or DEFAULT_CONTEXT_LIMIT)
        self._effort = spec.options.get("effort") or ("high" if spec.model_kind == "work" else "low")
        self._cancelled = False
        self._pending_invalid: list[ToolResult] = []

    async def _run(self, tools: list[ToolSpec], _invalid_round: int = 0) -> AsyncIterator[Delta]:
        import anthropic

        self._cancelled = False
        by_name = {t.name: t for t in tools}
        system_blocks = self._system_blocks or [
            {"type": "text", "text": self.spec.system_context, "cache_control": {"type": "ephemeral"}}
        ]
        kwargs: dict[str, Any] = dict(
            model=self.spec.model,
            max_tokens=MAX_TOKENS,
            system=system_blocks,
            messages=self.messages,
            output_config={"effort": self._effort},
            betas=[FALLBACK_BETA],
            fallbacks="default",
        )
        if tools:
            kwargs["tools"] = _tool_defs(tools)

        json_retries = 0
        while True:
            produced = False
            try:
                async with self.client.beta.messages.stream(**kwargs) as stream:
                    async for event in stream:
                        if self._cancelled:
                            return
                        if event.type == "text":
                            produced = True
                            yield Delta("text", text=event.text)
                    final = await stream.get_final_message()
                break
            except ValueError:
                # SDK がツール入力の JSON を読めなかった。tool_use_id が無いのでターンを出し直す。
                # ただし、もう文字を流した後なら出し直さない（同じ文が画面・声・履歴に二重に出る）。gemini と同じ
                json_retries += 1
                if produced or json_retries > JSON_RETRIES:
                    raise errors.TTLError("F603", "adapter.anthropic", "stream", "tool_input_json_invalid")
                errors.minor("M021", "adapter.anthropic", "stream", self.spec.model, "tool_input_json_retry")
                continue
            except anthropic.AuthenticationError as exc:
                raise errors.TTLError("F600", "adapter.anthropic", "stream", "authentication_error") from exc
            except anthropic.NotFoundError as exc:
                raise errors.TTLError("F602", "adapter.anthropic", "stream", f"model={self.spec.model}") from exc
            except anthropic.RateLimitError as exc:
                # SDK が既定で2回リトライ済み。それでもだめなら止める。
                errors.minor("M600", "adapter.anthropic", "stream", self.spec.model, "rate_limited")
                raise errors.TTLError("F603", "adapter.anthropic", "stream", "rate_limited") from exc
            except anthropic.APIStatusError as exc:
                raise errors.TTLError("F603", "adapter.anthropic", "stream", f"http_{exc.status_code}") from exc
            except anthropic.APIConnectionError as exc:
                raise errors.TTLError("F603", "adapter.anthropic", "stream", "connection_error") from exc

        # 返ってきた content はそのまま履歴に積む（thinking ブロックも含めて手を付けない）
        self.messages.append({"role": "assistant", "content": final.content})
        usage = final.usage
        self._tokens = int(
            (usage.input_tokens or 0)
            + (getattr(usage, "cache_read_input_tokens", 0) or 0)
            + (getattr(usage, "cache_creation_input_tokens", 0) or 0)
            + (usage.output_tokens or 0)
        )
        read = getattr(usage, "cache_read_input_tokens", 0) or 0
        made = getattr(usage, "cache_creation_input_tokens", 0) or 0
        usage_log.record("usage", who=self.spec.cache_key or "-", model=self.spec.model,
                         cache="prompt_cache" if read else None,
                         prompt=(usage.input_tokens or 0) + read + made, cached=read,
                         cache_write=made or None, output=usage.output_tokens or 0, total=self._tokens)
        yield Delta("usage", tokens=self._tokens)

        if final.stop_reason == "refusal":
            yield Delta("done", reason="refusal")
            return

        calls = []
        self._pending_invalid = []
        for block in final.content:
            if getattr(block, "type", "") != "tool_use":
                continue
            if final.stop_reason == "max_tokens" or not _valid_input(by_name.get(block.name), block.input):
                self._pending_invalid.append(
                    ToolResult(block.id, block.name, "INVALID_JSON: 入力が途中で切れたか形が違う。もう一度呼んで。", True)
                )
                continue
            calls.append(ToolCall(call_id=block.id, name=block.name, args=dict(block.input)))
        if self._pending_invalid and not calls:
            if _invalid_round >= INVALID_TOOL_RETRIES:
                # 何度出し直させても壊れた呼び出ししか返らない。上限なしで API を叩き続けない（課金が止まらない）。
                # 答えの無い tool_use を履歴に残すと次の送信が壊れるので、最後の応答ごと外して止める
                self._pending_invalid = []
                if self.messages and self.messages[-1].get("role") == "assistant":
                    self.messages.pop()
                raise errors.TTLError("F603", "adapter.anthropic", "tool_use", "tool_use_invalid_repeated")
            # 壊れた呼び出しだけなら、エラーを返して続きを書かせる
            self.messages.append({"role": "user", "content": self._result_blocks(self._pending_invalid)})
            self._pending_invalid = []
            async for d in self._run(tools, _invalid_round + 1):
                yield d
            return
        for c in calls:
            yield Delta("tool_call", tool_call=c)
        yield Delta("done", reason="tool_use" if calls else "end")

    @staticmethod
    def _result_blocks(results: list[ToolResult]) -> list[dict[str, Any]]:
        import base64

        blocks = []
        for r in results:
            content: Any = r.content
            if r.images:  # view_image：tool_result の中に画像ブロックを入れる
                content = [{"type": "text", "text": r.content}] + [
                    {"type": "image", "source": {"type": "base64", "media_type": mime,
                                                 "data": base64.standard_b64encode(data).decode("ascii")}}
                    for mime, data in r.images
                ]
            blocks.append({"type": "tool_result", "tool_use_id": r.call_id, "content": content,
                           "is_error": r.is_error})
        return blocks

    @staticmethod
    def _append_msg(messages: list[dict[str, Any]], role: str, content: Any) -> None:
        if messages and messages[-1]["role"] == role:
            prev = messages[-1]["content"]
            if isinstance(prev, str) and isinstance(content, str):
                messages[-1]["content"] = f"{prev}\n\n{content}".strip()
                return
            prev_blocks = [{"type": "text", "text": prev}] if isinstance(prev, str) else list(prev)
            new_blocks = [{"type": "text", "text": content}] if isinstance(content, str) else list(content)
            messages[-1]["content"] = prev_blocks + new_blocks
            return
        messages.append({"role": role, "content": content})

    async def send(self, text: str, tools: list[ToolSpec], force_tool: Optional[str] = None,
                   images: Optional[list[tuple[str, bytes]]] = None,
                   assembled: Optional[Any] = None) -> AsyncIterator[Delta]:
        # force_tool は使わない（Claude は頼まれたツールをちゃんと呼ぶ。tool_choice で縛ると thinking とぶつかる）
        if assembled is not None:
            blocks: list[dict[str, Any]] = []
            if getattr(assembled, "layer_a_static", ""):
                blocks.append({"type": "text", "text": assembled.layer_a_static, "cache_control": {"type": "ephemeral"}})
            if getattr(assembled, "layer_b_snapshot", ""):
                blocks.append({"type": "text", "text": assembled.layer_b_snapshot})
            self._system_blocks = blocks or None
            rebuilt: list[dict[str, Any]] = []
            for msg in getattr(assembled, "layer_c_history", ()) or ():
                role = "assistant" if msg.role == "assistant" else "user"
                if (msg.text or "").strip():
                    self._append_msg(rebuilt, role, msg.text.strip())
            cur_text = str(getattr(assembled, "layer_d_current", "") or text)
            content: Any = cur_text
            if images:
                import base64

                content = [{"type": "image", "source": {"type": "base64", "media_type": mime,
                                                        "data": base64.standard_b64encode(data).decode("ascii")}}
                           for mime, data in images] + [{"type": "text", "text": cur_text}]
            self._append_msg(rebuilt, "user", content)
            self.messages = rebuilt
        else:
            content = text
            if images:
                import base64

                content = [{"type": "image", "source": {"type": "base64", "media_type": mime,
                                                        "data": base64.standard_b64encode(data).decode("ascii")}}
                           for mime, data in images] + [{"type": "text", "text": text}]
            self.messages.append({"role": "user", "content": content})
        async for d in self._run(tools):
            yield d

    async def send_tool_results(self, results: list[ToolResult], tools: list[ToolSpec]) -> AsyncIterator[Delta]:
        # 並列の tool_result は1つの user メッセージにまとめて返す
        all_results = self._pending_invalid + list(results)
        self._pending_invalid = []
        self.messages.append({"role": "user", "content": self._result_blocks(all_results)})
        async for d in self._run(tools):
            yield d

    def count_tokens(self) -> int:
        return self._tokens

    def context_limit(self) -> int:
        return self._limit

    async def cancel(self) -> None:
        self._cancelled = True

    async def close(self) -> None:
        self.messages = []


class AnthropicAdapter:
    adapter_id = "anthropic"

    def __init__(self):
        self._client = None

    def _get_client(self):
        if self._client is None:
            _check_key()
            import anthropic

            self._client = anthropic.AsyncAnthropic()
        return self._client

    def open_session(self, spec: SessionSpec) -> AnthropicSession:
        if not spec.model:
            spec.model = DEFAULT_MODEL
        return AnthropicSession(self._get_client(), spec)


def create_adapter() -> AnthropicAdapter:
    return AnthropicAdapter()
