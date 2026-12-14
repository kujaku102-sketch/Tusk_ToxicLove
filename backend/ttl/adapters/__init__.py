"""プロバイダーアダプタ（docs/spec/02 §2）。

カーネルは「キャラに発言を頼み、文字の断片とツール呼び出しを順に返してもらう」口だけを持つ。
各社の SDK はこの口に差すアダプタとして実装する。アダプタは生テキストを返すだけで、
整形・20文字分割・感情付与は表面ログ書き出し（surface.py）が行う。

有効なアダプタは settings.json の adapters.enabled で列挙する。フォルダや
モジュールがあるだけでは読み込まない（Tusk_core EXTENSION_POLICY 準拠）。
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Optional, Protocol

from .. import errors


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema（type: object）


@dataclass
class ToolCall:
    call_id: str
    name: str
    args: dict[str, Any]


@dataclass
class ToolResult:
    call_id: str
    name: str
    content: str
    is_error: bool = False
    images: list[tuple[str, bytes]] = field(default_factory=list)  # view_image：(mime, 中身)


@dataclass
class SessionSpec:
    model: str
    system_context: str
    model_kind: str = "chat"  # chat / work
    history: list[dict[str, str]] = field(default_factory=list)
    cache_key: str = ""
    cache_prefix: str = ""  # system_context の頭の、変化が少ない部分（ペルソナ・地雷・フォーカス）。文脈キャッシュ用
    options: dict[str, Any] = field(default_factory=dict)


@dataclass
class Delta:
    """text / thought / tool_call / usage / done のどれか。"""

    kind: str
    text: str = ""
    tool_call: Optional[ToolCall] = None
    tokens: int = 0
    reason: str = ""


class ProviderSession(Protocol):
    def send(self, text: str, tools: list[ToolSpec], force_tool: Optional[str] = None,
             images: Optional[list[tuple[str, bytes]]] = None,
             assembled: Optional[Any] = None) -> AsyncIterator[Delta]:
        """force_tool：このメッセージでそのツールを必ず呼ばせる（できるアダプタだけ。できなければ無視）。
        images：ユーザーが発言に添えた画像（(mime, 中身)）。hears_audio のアダプタには声（audio/*）も混ざる。
        assembled：ContextAssembler が毎ターン組み立てた 4 層コンテキスト（docs/spec/11）。"""
        ...

    def send_tool_results(self, results: list[ToolResult], tools: list[ToolSpec]) -> AsyncIterator[Delta]: ...

    def count_tokens(self) -> int: ...

    def context_limit(self) -> int: ...

    async def cancel(self) -> None: ...

    async def close(self) -> None: ...


class ProviderAdapter(Protocol):
    adapter_id: str

    def open_session(self, spec: SessionSpec) -> ProviderSession: ...


_MODULES = {
    "gemini": "ttl.adapters.gemini",
    "anthropic": "ttl.adapters.anthropic",
    "deepseek": "ttl.adapters.deepseek",
    "openai_compat": "ttl.adapters.openai_compat",
    "mock": "ttl.adapters.mock",
    "webhook": "ttl.adapters.webhook",
}


class AdapterRegistry:
    """呼ばれた時だけアダプタを読み込む [A4]。"""

    def __init__(self, enabled: list[str]):
        self.enabled = list(enabled)
        self._loaded: dict[str, ProviderAdapter] = {}

    def __contains__(self, adapter_id: object) -> bool:
        return isinstance(adapter_id, str) and (adapter_id in self._loaded or adapter_id in self.enabled)

    def get(self, adapter_id: str) -> ProviderAdapter:
        if adapter_id in self._loaded:
            return self._loaded[adapter_id]
        if adapter_id not in self.enabled or adapter_id not in _MODULES:
            raise errors.TTLError("F601", "adapters", "load", f"adapter_not_enabled:{adapter_id}")
        try:
            mod = importlib.import_module(_MODULES[adapter_id])
        except ImportError as exc:
            raise errors.TTLError("F601", "adapters", "import", f"{adapter_id}:{exc}") from exc
        adapter = mod.create_adapter()
        self._loaded[adapter_id] = adapter
        return adapter


async def one_shot(adapter: ProviderAdapter, spec: SessionSpec, text: str) -> str:
    """ツールなしで1回だけ頼んで全文を返す（蒸留などで使う）。"""
    session = adapter.open_session(spec)
    out: list[str] = []
    try:
        async for d in session.send(text, []):
            if d.kind == "text":
                out.append(d.text)
    finally:
        await session.close()
    return "".join(out)
