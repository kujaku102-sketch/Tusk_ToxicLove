"""OpenAI 互換アダプタ（OpenAI / OpenRouter / Ollama / LM Studio / 任意の OpenAI 互換 API）。

追加 SDK 依存なしで標準ライブラリ urllib のみで実装する（配布バイナリ肥大化を防ぐ）。
* settings.json の adapters.openai_compat（または character.json の provider.options）で
  base_url / api_key_env / preset を指定できる。
* stream: true の SSE 応答と、非ストリーム JSON 応答の両方を透過的に扱う。
* ContextAssembler（4 層）の履歴・ツール呼び出し（function calling）・画像入力（image_url）に対応。
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import urllib.error
import urllib.request
from typing import Any, AsyncIterator, Callable, Optional

from .. import context, errors, usage_log
from . import Delta, SessionSpec, ToolCall, ToolResult, ToolSpec

PRESETS: dict[str, dict[str, str]] = {
    "openai": {"base_url": "https://api.openai.com/v1", "api_key_env": "OPENAI_API_KEY", "label": "OpenAI"},
    "deepseek": {"base_url": "https://api.deepseek.com/v1", "api_key_env": "DEEPSEEK_API_KEY", "label": "DeepSeek"},
    "openrouter": {"base_url": "https://openrouter.ai/api/v1", "api_key_env": "OPENROUTER_API_KEY", "label": "OpenRouter"},
    "ollama": {"base_url": "http://127.0.0.1:11434/v1", "api_key_env": "", "label": "Ollama (ローカル)"},
    "lmstudio": {"base_url": "http://127.0.0.1:1234/v1", "api_key_env": "", "label": "LM Studio (ローカル)"},
}

DEFAULT_CONTEXT_LIMIT = 128_000
# ローカル（Ollama / LM Studio）の窓は既定で数千トークンしかない。黙って頭（人格）が切られないよう、
# provider.options.context_limit が無ければ小さめに見て、7割判定・前判定（M603/M604）を効かせる。
# 窓を広げた時（Ollama の OLLAMA_CONTEXT_LENGTH / LM Studio のロード設定）は context_limit も合わせる。
LOCAL_CONTEXT_LIMIT = 8_192
DEFAULT_TIMEOUT_SEC = 180.0


def resolve_config(options: Optional[dict[str, Any]] = None) -> tuple[str, str, str]:
    """(base_url, api_key, api_key_env) を解決する。"""
    opts = dict(options or {})
    preset_name = str(opts.get("preset") or "").strip().lower()
    preset = PRESETS.get(preset_name) or {}
    base_url = str(
        opts.get("base_url")
        or os.environ.get("TTL_OPENAI_BASE_URL")
        or preset.get("base_url")
        or PRESETS["openai"]["base_url"]
    ).strip().rstrip("/")
    if "api_key_env" in opts:
        key_env = str(opts.get("api_key_env") or "").strip()
    elif preset_name in PRESETS:
        key_env = preset.get("api_key_env", "")
    else:
        key_env = "OPENAI_API_KEY"
    api_key = os.environ.get(key_env, "").strip() if key_env else ""
    return base_url, api_key, key_env


def _headers(api_key: str) -> dict[str, str]:
    h = {"Content-Type": "application/json", "Accept": "text/event-stream, application/json", "User-Agent": "ttl-core/1.2"}
    if api_key:
        h["Authorization"] = f"Bearer {api_key}"
    return h


def _is_local_url(url: str) -> bool:
    low = url.lower()
    return low.startswith(("http://127.0.0.1", "http://localhost", "http://[::1]"))


def _tool_defs(tools: list[ToolSpec]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": t.name,
                "description": t.description,
                "parameters": t.parameters or {"type": "object", "properties": {}},
            },
        }
        for t in tools
    ]


def _user_content(text: str, images: Optional[list[tuple[str, bytes]]]) -> Any:
    if not images:
        return text
    parts: list[dict[str, Any]] = []
    if text:
        parts.append({"type": "text", "text": text})
    for mime, raw in images:
        if not str(mime).startswith("image/"):
            continue
        b64 = base64.b64encode(raw).decode("ascii")
        parts.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}})
    return parts or text


def _build_messages(
    spec: SessionSpec,
    text: str,
    images: Optional[list[tuple[str, bytes]]],
    assembled: Optional[Any],
) -> list[dict[str, Any]]:
    msgs: list[dict[str, Any]] = []
    if assembled is not None:
        base_url, _, _ = resolve_config(spec.options)
        local_mode = _is_local_url(base_url)
        layer_a = str(getattr(assembled, "layer_a_static", "") or "").strip()
        layer_b = str(getattr(assembled, "layer_b_snapshot", "") or "").strip()
        if local_mode:
            # ローカル LLM（Ollama / LM Studio 等）はキャッシュより system ロールのルール拘束力を優先
            sys_parts = [p for p in (layer_a, layer_b) if p]
            if sys_parts:
                msgs.append({"role": "system", "content": "\n\n".join(sys_parts)})
        else:
            # リモート API（DeepSeek / OpenAI / OpenRouter 等）は system を Layer A 固定にしてプレフィックスキャッシュを効かせる
            if layer_a:
                msgs.append({"role": "system", "content": layer_a})
        for nm in getattr(assembled, "layer_c_history", []) or []:
            if nm.role == "user":
                msgs.append({"role": "user", "content": nm.text or ""})
            elif nm.role == "assistant":
                m: dict[str, Any] = {"role": "assistant", "content": nm.text or ""}
                if nm.tool_calls:
                    m["tool_calls"] = [
                        {
                            "id": str(tc.get("call_id") or f"call_{i}"),
                            "type": "function",
                            "function": {
                                "name": str(tc.get("name") or ""),
                                "arguments": json.dumps(tc.get("args") or {}, ensure_ascii=False),
                            },
                        }
                        for i, tc in enumerate(nm.tool_calls)
                    ]
                msgs.append(m)
            elif nm.role == "tool":
                for tr in nm.tool_results or []:
                    msgs.append({
                        "role": "tool",
                        "tool_call_id": str(tr.get("call_id") or ""),
                        "content": str(tr.get("content") or ""),
                    })
        cur = str(getattr(assembled, "layer_d_current", "") or text)
        if not local_mode and layer_b:
            cur = f"【いまの最新状態・スナップショット】\n{layer_b}\n\n---\n\n{cur}" if cur else layer_b
        msgs.append({"role": "user", "content": _user_content(cur, images)})
        return msgs

    if spec.system_context:
        msgs.append({"role": "system", "content": spec.system_context})
    for h in spec.history or []:
        role = "assistant" if h.get("speaker") and h.get("speaker") != "user" else "user"
        msgs.append({"role": role, "content": str(h.get("text") or "")})
    msgs.append({"role": "user", "content": _user_content(text, images)})
    return msgs


def _parse_args(raw: str) -> dict[str, Any]:
    try:
        v = json.loads(raw) if raw else {}
        return v if isinstance(v, dict) else {"value": v}
    except ValueError:
        return {"raw": raw}


def _extract_usage(u: Any) -> dict[str, int]:
    if not isinstance(u, dict):
        return {}
    cached = int(
        ((u.get("prompt_tokens_details") or {}).get("cached_tokens"))
        or u.get("prompt_cache_hit_tokens")
        or 0
    )
    return {
        "prompt": int(u.get("prompt_tokens") or 0),
        "output": int(u.get("completion_tokens") or 0),
        "total": int(u.get("total_tokens") or 0),
        "cached": cached,
    }


def _stream_chat_sync(
    url: str,
    api_key: str,
    payload: dict[str, Any],
    timeout: float,
    cancel_flag: list[bool],
    on_text: Optional[Callable[[str], None]] = None,
    on_thought: Optional[Callable[[str], None]] = None,
    adapter_id: str = "openai_compat",
) -> tuple[list[str], list[str], list[ToolCall], dict[str, int], str]:
    """同期 HTTP 呼び出し（SSE ストリーム / JSON 非ストリーム両対応）。

    on_text / on_thought は文字が届くたびに（別スレッドから）呼ばれる。
    """
    def emit(chunk: str) -> None:
        texts.append(chunk)
        if on_text is not None:
            on_text(chunk)

    def emit_thought(chunk: str) -> None:
        thoughts.append(chunk)
        if on_thought is not None:
            on_thought(chunk)

    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=raw, headers=_headers(api_key), method="POST")
    texts: list[str] = []
    thoughts: list[str] = []
    tc_acc: dict[int, dict[str, str]] = {}
    usage: dict[str, int] = {}
    finish = "end"
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            ctype = str(resp.headers.get("Content-Type") or "").lower()
            if "text/event-stream" not in ctype:
                body = json.loads(resp.read().decode("utf-8", errors="replace"))
                choice = (body.get("choices") or [{}])[0]
                msg = choice.get("message") or {}
                if msg.get("reasoning_content"):
                    emit_thought(str(msg["reasoning_content"]))
                if msg.get("content"):
                    emit(str(msg["content"]))
                for i, tc in enumerate(msg.get("tool_calls") or []):
                    fn = tc.get("function") or {}
                    tc_acc[i] = {
                        "id": str(tc.get("id") or f"oai_{i}"),
                        "name": str(fn.get("name") or ""),
                        "arguments": str(fn.get("arguments") or "{}"),
                    }
                u = _extract_usage(body.get("usage"))
                if u:
                    usage = u
                finish = str(choice.get("finish_reason") or "end")
            else:
                for raw_line in resp:
                    if cancel_flag[0]:
                        finish = "cancel"
                        break
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        ev = json.loads(data_str)
                    except ValueError:
                        continue
                    u = _extract_usage(ev.get("usage"))
                    if u:
                        usage = u
                    choices = ev.get("choices") or []
                    if not choices:
                        continue
                    ch = choices[0]
                    if ch.get("finish_reason"):
                        finish = str(ch["finish_reason"])
                    delta = ch.get("delta") or {}
                    if delta.get("reasoning_content"):
                        emit_thought(str(delta["reasoning_content"]))
                    if delta.get("content"):
                        emit(str(delta["content"]))
                    for tc in delta.get("tool_calls") or []:
                        idx = int(tc.get("index") or 0)
                        slot = tc_acc.setdefault(idx, {"id": f"oai_{idx}", "name": "", "arguments": ""})
                        if tc.get("id"):
                            slot["id"] = str(tc["id"])
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            slot["name"] += str(fn["name"])
                        if fn.get("arguments"):
                            slot["arguments"] += str(fn["arguments"])
    except urllib.error.HTTPError as exc:
        body_err = ""
        try:
            body_err = exc.read(400).decode("utf-8", errors="replace")
        except Exception:
            pass
        # 認証は F600、モデルが無い（404）だけ F602。混雑（429）・サーバー側（5xx）・その他は F603（anthropic / gemini と同じ）
        code = "F600" if exc.code in (401, 403) else "F602" if exc.code == 404 else "F603"
        raise errors.TTLError(code, f"adapter.{adapter_id}", f"http_{exc.code}", body_err[:180] or str(exc)) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise errors.TTLError("F603", f"adapter.{adapter_id}", "network", str(exc)[:180]) from exc

    calls = [
        ToolCall(call_id=v["id"], name=v["name"], args=_parse_args(v["arguments"]))
        for _, v in sorted(tc_acc.items())
        if v.get("name")
    ]
    return texts, thoughts, calls, usage, finish


def fetch_models(options: Optional[dict[str, Any]] = None, *, timeout: float = 10.0) -> list[str]:
    base_url, api_key, key_env = resolve_config(options)
    if key_env and not api_key and not _is_local_url(base_url):
        raise RuntimeError(f"{key_env}_not_set")
    req = urllib.request.Request(f"{base_url}/models", headers=_headers(api_key), method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    rows = data.get("data") if isinstance(data, dict) else data
    if not isinstance(rows, list):
        return []
    out = [str(m.get("id") or "") for m in rows if isinstance(m, dict) and m.get("id")]
    return sorted(dict.fromkeys(out))


class OpenAICompatSession:
    def __init__(self, spec: SessionSpec, *, adapter_id: str = "openai_compat", default_model: str = "gpt-4o-mini"):
        self.spec = spec
        self._adapter_id = adapter_id
        self._default_model = default_model
        self._messages: list[dict[str, Any]] = []
        self._tokens = 0
        self._cancel = [False]

    async def _run_turn(self, tools: list[ToolSpec]) -> AsyncIterator[Delta]:
        self._cancel[0] = False
        base_url, api_key, key_env = resolve_config(self.spec.options)
        if key_env and not api_key and not _is_local_url(base_url):
            raise errors.TTLError("F600", f"adapter.{self._adapter_id}", "auth", f"{key_env}_not_set")
        model = self.spec.model or self._default_model
        payload: dict[str, Any] = {
            "model": model,
            "messages": self._messages,
            "stream": True,
        }
        if tools:
            payload["tools"] = _tool_defs(tools)
        if not _is_local_url(base_url):
            payload["stream_options"] = {"include_usage": True}

        timeout = float(self.spec.options.get("timeout_sec") or DEFAULT_TIMEOUT_SEC)
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()

        def on_text(chunk: str) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, ("text", chunk))

        def on_thought(chunk: str) -> None:
            loop.call_soon_threadsafe(queue.put_nowait, ("thought", chunk))

        job = asyncio.ensure_future(asyncio.to_thread(
            _stream_chat_sync,
            f"{base_url}/chat/completions",
            api_key,
            payload,
            timeout,
            self._cancel,
            on_text,
            on_thought,
            self._adapter_id,
        ))
        try:
            # 届いた分から流す（全部受け取ってから一気に出すと、ローカル LLM では長く黙ったままになる）
            while True:
                getter = asyncio.ensure_future(queue.get())
                done, _ = await asyncio.wait({getter, job}, return_when=asyncio.FIRST_COMPLETED)
                if getter in done:
                    if not self._cancel[0]:
                        kind, chunk = getter.result()
                        yield Delta(kind, text=chunk)
                    continue
                getter.cancel()
                break
            while not queue.empty():  # 終わる直前に届いた分
                kind, chunk = queue.get_nowait()
                if not self._cancel[0]:
                    yield Delta(kind, text=chunk)
            texts, thoughts, calls, usage, finish = job.result()
        finally:
            if not job.done():  # 途中で読むのをやめられた
                self._cancel[0] = True
        full_text = "".join(texts)
        full_thought = "".join(thoughts)
        for c in calls:
            yield Delta("tool_call", tool_call=c)

        asst_msg: dict[str, Any] = {"role": "assistant", "content": full_text}
        if full_thought and calls:
            # DeepSeek Reasoner 等の同一ターン内ツール往復では reasoning_content の保持が必要
            asst_msg["reasoning_content"] = full_thought
        if calls:
            asst_msg["tool_calls"] = [
                {
                    "id": c.call_id,
                    "type": "function",
                    "function": {"name": c.name, "arguments": json.dumps(c.args, ensure_ascii=False)},
                }
                for c in calls
            ]
        self._messages.append(asst_msg)

        if not usage:
            # usage を返さないサーバー（ローカルは stream_options を送らない）は概算で数える。0 のままだと 7割判定が効かない
            est = sum(context.estimate_tokens(json.dumps(m.get("content"), ensure_ascii=False)) for m in self._messages)
            if est:
                self._tokens = est
                yield Delta("usage", tokens=self._tokens)
        else:
            self._tokens = usage.get("total") or (usage.get("prompt", 0) + usage.get("output", 0))
            usage_log.record(
                "usage",
                who=self.spec.options.get("_character_id") or self.spec.cache_key or self._adapter_id,
                model=model,
                prompt=usage.get("prompt", 0),
                cached=usage.get("cached", 0),
                output=usage.get("output", 0),
                total=self._tokens,
            )
            yield Delta("usage", tokens=self._tokens)
        yield Delta("done", reason="tool_use" if calls else finish)

    async def send(
        self,
        text: str,
        tools: list[ToolSpec],
        force_tool: Optional[str] = None,
        images: Optional[list[tuple[str, bytes]]] = None,
        assembled: Optional[Any] = None,
    ) -> AsyncIterator[Delta]:
        self._messages = _build_messages(self.spec, text, images, assembled)
        async for d in self._run_turn(tools):
            yield d

    async def send_tool_results(self, results: list[ToolResult], tools: list[ToolSpec]) -> AsyncIterator[Delta]:
        for r in results:
            self._messages.append({
                "role": "tool",
                "tool_call_id": r.call_id,
                "content": r.content,
            })
        async for d in self._run_turn(tools):
            yield d

    def count_tokens(self) -> int:
        return self._tokens

    def context_limit(self) -> int:
        if self.spec.options.get("context_limit"):
            return int(self.spec.options["context_limit"])
        base_url, _, _ = resolve_config(self.spec.options)
        return LOCAL_CONTEXT_LIMIT if _is_local_url(base_url) else DEFAULT_CONTEXT_LIMIT

    async def cancel(self) -> None:
        self._cancel[0] = True

    async def close(self) -> None:
        self._cancel[0] = True


class OpenAICompatAdapter:
    adapter_id = "openai_compat"
    hears_audio = False

    def open_session(self, spec: SessionSpec) -> OpenAICompatSession:
        return OpenAICompatSession(spec)


def create_adapter() -> OpenAICompatAdapter:
    return OpenAICompatAdapter()
