"""gemini アダプタ（google-genai 公式 SDK、chats のセッション保持を使う）。

API キーは環境変数 GEMINI_API_KEY（無ければ GOOGLE_API_KEY）だけ [A8]。
"""

from __future__ import annotations

import asyncio
import os
from typing import Any, AsyncIterator, Optional

from .. import errors
from . import Delta, SessionSpec, ToolCall, ToolResult, ToolSpec

DEFAULT_CONTEXT_LIMIT = 1_000_000
RETRIES = 3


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
        self._tools_sig: Optional[tuple] = None
        self._tokens = 0
        self._limit = int(spec.options.get("context_limit") or DEFAULT_CONTEXT_LIMIT)
        self._cancelled = False

    def _ensure_chat(self, tools: list[ToolSpec]):
        from google.genai import types

        sig = tuple(t.name for t in tools)
        if self._chat is not None and sig == self._tools_sig:
            return self._chat
        history = self._chat.get_history() if self._chat is not None else None
        config = types.GenerateContentConfig(
            system_instruction=self.spec.system_context,
            tools=_tools_config(tools),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )
        self._chat = self.client.aio.chats.create(model=self.spec.model, config=config, history=history)
        self._config = config
        self._tools_sig = sig
        return self._chat

    async def _stream(self, message: Any, tools: list[ToolSpec], force_tool: Optional[str] = None) -> AsyncIterator[Delta]:
        from google.genai import errors as gerr
        from google.genai import types

        chat = self._ensure_chat(tools)
        call_config = None
        if force_tool and any(t.name == force_tool for t in tools):
            # このメッセージだけ、決めたツールを必ず呼ばせる（Flash-lite が呼ばずに「やってあげる」と答えるのを防ぐ）
            call_config = self._config.model_copy(update={"tool_config": types.ToolConfig(
                function_calling_config=types.FunctionCallingConfig(mode="ANY", allowed_function_names=[force_tool]))})
        self._cancelled = False
        attempt = 0
        while True:
            produced = False
            try:
                calls: list[ToolCall] = []
                stream = chat.send_message_stream(message, config=call_config) if call_config else chat.send_message_stream(message)
                async for chunk in await stream:
                    if self._cancelled:
                        return
                    usage = getattr(chunk, "usage_metadata", None)
                    if usage is not None and usage.total_token_count:
                        self._tokens = int(usage.total_token_count)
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
                yield Delta("usage", tokens=self._tokens)
                yield Delta("done", reason="tool_use" if calls else "end")
                return
            except gerr.APIError as exc:
                code = getattr(exc, "code", 0) or 0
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

    async def send(self, text: str, tools: list[ToolSpec], force_tool: Optional[str] = None) -> AsyncIterator[Delta]:
        async for d in self._stream(text, tools, force_tool):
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
