"""mock アダプタ。API キーなしで CUI やテストを動かすための偽物。

settings.json の adapters.enabled に "mock" を足し、キャラの provider.adapter を
"mock" にすると使える。返事は SCRIPT に積んだものを先に使い、無ければオウム返し。
SCRIPT の要素は文字列（そのまま話す）か {"tool": 名前, "args": {...}}（ツールを呼ぶ）。
環境変数 TTL_MOCK_SCRIPT / TTL_MOCK_DELAY で CUI のデモにも台本を渡せる。
"""

from __future__ import annotations

import asyncio
import json
import os
from typing import Any, AsyncIterator, Optional

from . import Delta, SessionSpec, ToolCall, ToolResult, ToolSpec

SCRIPT: list[Any] = []
DELAY = 0.0


def _load_env_script() -> None:
    """デモ用：TTL_MOCK_SCRIPT（JSON 配列のファイル）と TTL_MOCK_DELAY（秒）で台本を渡せる。"""
    global DELAY
    path = os.environ.get("TTL_MOCK_SCRIPT")
    if path and not SCRIPT:
        with open(path, encoding="utf-8") as fh:
            SCRIPT.extend(json.load(fh))
    if os.environ.get("TTL_MOCK_DELAY"):
        DELAY = float(os.environ["TTL_MOCK_DELAY"])


class MockSession:
    def __init__(self, spec: SessionSpec):
        self.spec = spec
        self.received: list[str] = []
        self.forced: list[Optional[str]] = []
        self.images: list[list[tuple[str, bytes]]] = []
        self.assembled: list[Any] = []
        self._tokens = len(spec.system_context) // 2
        self._cancelled = False
        self._n = 0

    async def _reply(self, text: str) -> AsyncIterator[Delta]:
        self._cancelled = False
        self.received.append(text)
        self._tokens += len(text) // 2
        item: Any = SCRIPT.pop(0) if SCRIPT else None
        if isinstance(item, dict) and "tool" in item:
            self._n += 1
            yield Delta("tool_call", tool_call=ToolCall(f"mock-{self._n}", item["tool"], item.get("args", {})))
            yield Delta("done", reason="tool_use")
            return
        reply = item if isinstance(item, str) else f"受け取ったよ。「{text.strip()[-40:]}」だね。"
        # 生テキストを数文字ずつ流して、表面ログの分割を本物に近い形で通す
        for i in range(0, len(reply), 7):
            if self._cancelled:
                return
            if DELAY:
                await asyncio.sleep(DELAY)
            yield Delta("text", text=reply[i : i + 7])
        self._tokens += len(reply) // 2
        yield Delta("usage", tokens=self._tokens)
        yield Delta("done", reason="end")

    async def send(self, text: str, tools: list[ToolSpec], force_tool: Optional[str] = None,
                   images: Optional[list[tuple[str, bytes]]] = None,
                   assembled: Optional[Any] = None) -> AsyncIterator[Delta]:
        self.forced.append(force_tool)
        self.images.append(list(images or []))
        self.assembled.append(assembled)
        async for d in self._reply(text):
            yield d

    async def send_tool_results(self, results: list[ToolResult], tools: list[ToolSpec]) -> AsyncIterator[Delta]:
        text = "\n".join(f"[{r.name}] {r.content}" + (f"（画像 {len(r.images)} 枚）" if r.images else "")
                         for r in results)
        async for d in self._reply(text):
            yield d

    def count_tokens(self) -> int:
        return self._tokens

    def context_limit(self) -> int:
        return int(self.spec.options.get("context_limit") or 1_000_000)

    async def cancel(self) -> None:
        self._cancelled = True

    async def close(self) -> None:
        pass


class MockAdapter:
    adapter_id = "mock"
    hears_audio = True  # 声（🎤）をそのまま聞ける。images に audio/* も混ぜて渡す

    def __init__(self):
        self.sessions: list[MockSession] = []

    def open_session(self, spec: SessionSpec) -> MockSession:
        s = MockSession(spec)
        self.sessions.append(s)
        return s


def create_adapter() -> MockAdapter:
    _load_env_script()
    return MockAdapter()
