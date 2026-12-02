"""機能モジュール：MCP クライアント（mcp.json の stdio MCP サーバー群を管理）。"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Optional

from ..adapters import ToolSpec


class McpBridgeModule:
    module_id = "mcp_bridge"

    def __init__(self) -> None:
        self._start_task: Optional[asyncio.Task] = None

    def attach(self, kernel: Any) -> None:
        from ..mcp_client import MCPHost

        if getattr(kernel, "mcp", None) is None:
            kernel.mcp = MCPHost(
                kernel.paths.user_data / "mcp.json",
                enabled_fn=lambda: bool(kernel.settings.get("mcp.enabled", True)),
            )

    def detach(self, kernel: Any) -> None:
        kernel.mcp = None

    async def start(self, kernel: Any) -> None:
        if getattr(kernel, "mcp", None) is not None:
            self._start_task = asyncio.create_task(kernel.mcp.start())
            kernel._mcp_start = self._start_task

    async def stop(self, kernel: Any) -> None:
        if self._start_task is not None and not self._start_task.done():
            self._start_task.cancel()
        self._start_task = None
        kernel._mcp_start = None
        if getattr(kernel, "mcp", None) is not None:
            await kernel.mcp.stop()

    def commands(self) -> dict[str, Callable[..., Any]]:
        return {
            "mcp.status": lambda k, _a: k.mcp.status(),
            "mcp.reload": lambda k, _a: k.mcp.reload(),
        }

    def tool_specs(self, tb: Any) -> list[ToolSpec]:
        if tb.ctx.mcp is not None:
            return list(tb.ctx.mcp.tool_specs())
        return []


def create_module() -> McpBridgeModule:
    return McpBridgeModule()
