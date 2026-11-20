"""gemini アダプタ（google-genai 公式 SDK、chats のセッション保持を使う）。

API キーは環境変数 GEMINI_API_KEY（無ければ GOOGLE_API_KEY）だけ [A8]。

文脈キャッシュ（02 §4.2）：変化が少ないペルソナ・地雷・フォーカス（SessionSpec.cache_prefix）を
ツールの定義ごと Gemini の cachedContents に載せ、同じキャラ・同じモデル・同じツールのセッションで使い回す。
残り（状態値・手元メモ・直近の会話など）はセッション最初の発言の頭に「前提」として付ける。
キャッシュが作れない時（短すぎる・モデルが対応していない等）は M202 を1回だけ記録して、今までどおり
system_instruction で送る。キャッシュを使っている時は tool_config を付けられないので、ツールを
必ず呼ばせる発言（force_tool）だけはキャッシュなしで送る。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import time
from typing import Any, AsyncIterator, Optional

from .. import errors, usage_log
from . import Delta, SessionSpec, ToolCall, ToolResult, ToolSpec

DEFAULT_CONTEXT_LIMIT = 1_000_000
RETRIES = 3
CACHE_TTL_SEC = 3600

# (model, 中身のハッシュ, ツール名) -> (cachedContents の名前, 期限)。セッションをまたいで使い回す
_CACHES: dict[tuple[str, str, tuple], tuple[str, float]] = {}
_CACHE_FAILED: set[tuple[str, str, tuple]] = set()


def _api_key() -> str:
    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not key:
        raise errors.TTLError("F200", "adapter.gemini", "auth", "GEMINI_API_KEY_not_set")
    return key


def _tools_config(tools: list[ToolSpec]):
    from google.genai import types

    if not tools:
        return None
    return [
        types.Tool(
            function_declarations=[
                types.FunctionDeclaration(name=t.name, description=t.description, parameters_json_schema=t.parameters)
                for t in tools
            ]
        )
    ]


class GeminiSession:
    def __init__(self, client: Any, spec: SessionSpec):
        self.client = client
        self.spec = spec
        self._chat = None
        self._config = None
        self._plain_config = None
        self._tools_sig: Optional[tuple] = None
        self._tokens = 0
        self._limit = int(spec.options.get("context_limit") or DEFAULT_CONTEXT_LIMIT)
        self._cancelled = False
        self._cache_key: Optional[tuple] = None
        self._cache_name: Optional[str] = None  # 今のチャットが載っている cachedContents の名前
        self._preamble_sent = False
        self._use_cache = bool(spec.options.get("context_cache", True)) and bool(spec.cache_prefix) \
            and spec.system_context.startswith(spec.cache_prefix)

    # ---------------------------------------------------------------- 文脈キャッシュ

    def _rest(self) -> str:
        """キャッシュに載せない残り（前提として最初の発言の頭に付ける）。"""
        return self.spec.system_context[len(self.spec.cache_prefix):].lstrip("-\n ")

    async def _cached_name(self, tools: list[ToolSpec]) -> Optional[str]:
        from google.genai import types

        if not self._use_cache:
            return None
        sig = tuple(t.name for t in tools)
        digest = hashlib.sha256(self.spec.cache_prefix.encode("utf-8")).hexdigest()[:16]
        key = (self.spec.model, digest, sig)
        who = self.spec.cache_key or "-"
        if key in _CACHE_FAILED:
            usage_log.record("skip", who=who, model=self.spec.model, reason="前に作れなかった")
            return None
        hit = _CACHES.get(key)
        if hit and hit[1] > time.time() + 60:
            self._cache_key = key
            usage_log.record("reuse", who=who, model=self.spec.model, name=hit[0], left_sec=int(hit[1] - time.time()))
            return hit[0]
        ttl = int(self.spec.options.get("cache_ttl_sec") or CACHE_TTL_SEC)
        started = time.monotonic()
        try:
            cache = await self.client.aio.caches.create(
                model=self.spec.model,
                config=types.CreateCachedContentConfig(
                    display_name=f"ttl:{self.spec.cache_key}"[:120],
                    system_instruction=self.spec.cache_prefix,
                    tools=_tools_config(tools),
                    ttl=f"{ttl}s",
                ),
            )
        except Exception as exc:  # 短すぎる・対応していないモデル等。次からは試さない
            _CACHE_FAILED.add(key)
            errors.minor("M202", "adapter.gemini", "cache", self.spec.model, repr(exc)[:300])
            usage_log.record("fail", who=who, model=self.spec.model, reason=repr(exc)[:300])
            return None
        meta = getattr(cache, "usage_metadata", None)
        usage_log.record("create", who=who, model=self.spec.model, name=cache.name, ttl_sec=ttl,
                         tokens=getattr(meta, "total_token_count", None),
                         ms=int((time.monotonic() - started) * 1000))
        _CACHES[key] = (cache.name, time.time() + ttl)
        self._cache_key = key
        return cache.name

    def _drop_cache(self, reason: str = "") -> None:
        if self._cache_key:
            usage_log.record("drop", who=self.spec.cache_key or "-", model=self.spec.model,
                             name=_CACHES.get(self._cache_key, ("",))[0] or None, reason=reason or None)
            _CACHES.pop(self._cache_key, None)
            _CACHE_FAILED.add(self._cache_key)
        self._use_cache = False
        self._cache_key = None
        self._cache_name = None
        self._tools_sig = None  # 次の送信でキャッシュなしのチャットに作り直す

    async def _ensure_chat(self, tools: list[ToolSpec]):
        from google.genai import types

        sig = tuple(t.name for t in tools)
        if self._chat is not None and sig == self._tools_sig:
            return self._chat
        history = self._chat.get_history() if self._chat is not None else None
        afc = types.AutomaticFunctionCallingConfig(disable=True)
        plain = types.GenerateContentConfig(
            system_instruction=self.spec.system_context if not self._use_cache else self.spec.cache_prefix,
            tools=_tools_config(tools),
            automatic_function_calling=afc,
        )
        name = await self._cached_name(tools)
        if name:
            config = types.GenerateContentConfig(cached_content=name, automatic_function_calling=afc)
        else:
            if self._use_cache:
                # キャッシュを作れなかった。前提を付ける前なら system_instruction に全部入れる
                self._use_cache = False
                if not self._preamble_sent:
                    plain = plain.model_copy(update={"system_instruction": self.spec.system_context})
            config = plain
        self._cache_name = name or None
        self._chat = self.client.aio.chats.create(model=self.spec.model, config=config, history=history)
        self._config = config
        self._plain_config = plain
        self._tools_sig = sig
        return self._chat

    def _with_preamble(self, message: Any) -> Any:
        if not self._use_cache or self._preamble_sent or not isinstance(message, str):
            return message
        rest = self._rest()
        self._preamble_sent = True
        return f"【このセッションの前提】\n{rest}\n\n---\n\n{message}" if rest else message

    async def _stream(self, message: Any, tools: list[ToolSpec], force_tool: Optional[str] = None) -> AsyncIterator[Delta]:
        from google.genai import errors as gerr
        from google.genai import types

        chat = await self._ensure_chat(tools)
        message = self._with_preamble(message)
        call_config = None
        if force_tool and any(t.name == force_tool for t in tools):
            # このメッセージだけ、決めたツールを必ず呼ばせる（Flash-lite が呼ばずに「やってあげる」と答えるのを防ぐ）
            # キャッシュと tool_config は一緒に使えないので、この1回はキャッシュなしの設定で送る
            call_config = self._plain_config.model_copy(update={"tool_config": types.ToolConfig(
                function_calling_config=types.FunctionCallingConfig(mode="ANY", allowed_function_names=[force_tool]))})
        self._cancelled = False
        attempt = 0
        while True:
            produced = False
            last_usage = None
            try:
                calls: list[ToolCall] = []
                stream = chat.send_message_stream(message, config=call_config) if call_config else chat.send_message_stream(message)
                async for chunk in await stream:
                    if self._cancelled:
                        return
                    usage = getattr(chunk, "usage_metadata", None)
                    if usage is not None and usage.total_token_count:
                        self._tokens = int(usage.total_token_count)
                        last_usage = usage
                    for cand in chunk.candidates or []:
                        content = cand.content
                        for part in (content.parts if content and content.parts else []):
                            if getattr(part, "thought", False):
                                continue
                            if part.function_call is not None:
                                fc = part.function_call
                                calls.append(
                                    ToolCall(call_id=fc.id or fc.name, name=fc.name, args=dict(fc.args or {}))
                                )
                            elif part.text:
                                produced = True
                                yield Delta("text", text=part.text)
                for c in calls:
                    yield Delta("tool_call", tool_call=c)
                self._log_usage(last_usage, forced=call_config is not None)
                yield Delta("usage", tokens=self._tokens)
                yield Delta("done", reason="tool_use" if calls else "end")
                return
            except gerr.APIError as exc:
                code = getattr(exc, "code", 0) or 0
                if self._cache_key and not produced and code in (400, 403, 404) and "cach" in str(exc).lower():
                    # キャッシュの期限切れ・消えた。キャッシュなしで送り直す（前提はもう履歴に入っている）
                    errors.minor("M202", "adapter.gemini", "cache", self.spec.model, f"http_{code}_drop")
                    history_had_preamble = self._preamble_sent
                    self._drop_cache(f"http_{code}")
                    chat = await self._ensure_chat(tools)
                    if not history_had_preamble:
                        message = self._with_preamble(message)
                    continue
                if code in (401, 403):
                    raise errors.TTLError("F200", "adapter.gemini", "send", f"http_{code}") from exc
                if code == 404:
                    raise errors.TTLError("F202", "adapter.gemini", "send", f"model={self.spec.model}") from exc
                retryable = code == 429 or code >= 500
                if retryable and not produced and attempt < RETRIES:
                    attempt += 1
                    errors.minor("M200" if code == 429 else "M021", "adapter.gemini", "send",
                                 self.spec.model, f"http_{code}_retry_{attempt}")
                    await asyncio.sleep(2 ** attempt)
                    continue
                raise errors.TTLError("F203", "adapter.gemini", "send", f"http_{code}") from exc

    def _log_usage(self, usage: Any, forced: bool) -> None:
        """応答1回分のトークン数。cached は明示（cachedContents）でも暗黙キャッシュでも付く。"""
        if usage is None:
            return
        usage_log.record(
            "usage", who=self.spec.cache_key or "-", model=self.spec.model,
            cache=None if forced else self._cache_name,
            forced=True if forced else None,
            prompt=getattr(usage, "prompt_token_count", None) or 0,
            cached=getattr(usage, "cached_content_token_count", None) or 0,
            output=getattr(usage, "candidates_token_count", None) or 0,
            total=getattr(usage, "total_token_count", None) or 0,
        )

    async def send(self, text: str, tools: list[ToolSpec], force_tool: Optional[str] = None,
                   images: Optional[list[tuple[str, bytes]]] = None) -> AsyncIterator[Delta]:
        message: Any = text
        if images:
            from google.genai import types

            message = [self._with_preamble(text)] + [types.Part.from_bytes(data=d, mime_type=m) for m, d in images]
        async for d in self._stream(message, tools, force_tool):
            yield d

    async def send_tool_results(self, results: list[ToolResult], tools: list[ToolSpec]) -> AsyncIterator[Delta]:
        from google.genai import types

        parts = [
            types.Part.from_function_response(
                name=r.name, response={"error": r.content} if r.is_error else {"result": r.content}
            )
            for r in results
        ]
        # view_image：関数の答えの後ろに画像をそのまま付ける
        parts += [types.Part.from_bytes(data=data, mime_type=mime) for r in results for mime, data in r.images]
        async for d in self._stream(parts, tools):
            yield d

    def count_tokens(self) -> int:
        return self._tokens

    def context_limit(self) -> int:
        return self._limit

    async def cancel(self) -> None:
        self._cancelled = True

    async def close(self) -> None:
        self._chat = None


class GeminiAdapter:
    adapter_id = "gemini"
    hears_audio = True  # 声（🎤）をそのまま聞ける。images に audio/* も混ぜて渡す

    def __init__(self):
        self._client = None

    def _get_client(self):
        if self._client is None:
            from google import genai

            self._client = genai.Client(api_key=_api_key())
        return self._client

    def open_session(self, spec: SessionSpec) -> GeminiSession:
        if not spec.model:
            raise errors.TTLError("F202", "adapter.gemini", "open", "model_id_empty")
        return GeminiSession(self._get_client(), spec)


def create_adapter() -> GeminiAdapter:
    return GeminiAdapter()
