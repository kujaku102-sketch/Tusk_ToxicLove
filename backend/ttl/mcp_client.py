"""MCP (Model Context Protocol) クライアント（stdio JSON-RPC 2.0・標準ライブラリのみ）。

ユーザーデータ直下の mcp.json（Claude Desktop 等と同じ mcpServers 形式）を読み込み、
外部 MCP サーバーが提供するツールを TTL の Toolbox へ動的登録する。
* mcp.json が無ければ 0 コスト（何も起動しない）。
* 個別サーバーの起動失敗やタイムアウトは M390 に記録するだけで、TTL 本体は止めない。
* 実行権限は Toolbox の承認ゲート（既定 ask、mcp.allow_servers でサーバー単位の常時許可）に従う。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Optional

from . import errors, secret_guard
from .adapters import ToolSpec

MCP_PROTOCOL_VERSION = "2024-11-05"
# MCP の応答は1行の JSON。ファイルの中身やスクショ（base64）で 64KB（asyncio の既定）を軽く超えるので広げる
STDIO_LINE_LIMIT = 32 * 1024 * 1024
_SAFE_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _slug(name: str) -> str:
    return _SAFE_RE.sub("_", str(name or "").strip()).strip("_") or "srv"


def resolve_command(cmd: str, env: Optional[dict[str, str]] = None) -> str:
    """Windows で "npx" / "uvx" のような拡張子なしの名前を npx.cmd などの実パスに直す。

    CreateProcess は .exe しか補わないので、Claude Desktop の mcp.json をそのまま写すと npx が見つからない。
    見つからなければそのまま返す（起動失敗は M390 に残る）。
    """
    if os.name != "nt" or not cmd or os.path.dirname(cmd) or os.path.splitext(cmd)[1]:
        return cmd
    import shutil

    path = (env or {}).get("PATH") or (env or {}).get("Path") or os.environ.get("PATH")
    return shutil.which(cmd, path=path) or cmd


def make_tool_name(server: str, tool: str) -> str:
    return f"mcp__{_slug(server)}__{_slug(tool)}"


class MCPServerClient:
    """単一の stdio MCP サーバー接続。"""

    def __init__(self, name: str, cfg: dict[str, Any]):
        self.name = name
        self.cfg = dict(cfg)
        self.proc: Optional[asyncio.subprocess.Process] = None
        self.tools: list[dict[str, Any]] = []
        self.tool_map: dict[str, str] = {}  # exposed_name -> remote tool name
        self.error: Optional[str] = None
        self._next_id = 1
        self._lock = asyncio.Lock()

    @property
    def connected(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    async def start(self, *, timeout: float = 15.0) -> None:
        cmd = str(self.cfg.get("command") or "").strip()
        if not cmd:
            self.error = "command が未指定"
            return
        args = [str(a) for a in (self.cfg.get("args") or [])]
        env = secret_guard.child_env(list(self.cfg.get("pass_env") or []))
        for k, v in (self.cfg.get("env") or {}).items():
            env[str(k)] = str(v)
        cwd = str(self.cfg.get("cwd") or "") or None
        try:
            self.proc = await asyncio.create_subprocess_exec(
                resolve_command(cmd, env),
                *args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env=env,
                cwd=cwd,
                limit=STDIO_LINE_LIMIT,
            )
            await self._rpc(
                "initialize",
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {"name": "Tusk_ToxicLove", "version": "1.2"},
                },
                timeout=timeout,
            )
            await self._notify("notifications/initialized", {})
            listed = await self._rpc("tools/list", {}, timeout=timeout)
            raw_tools = listed.get("tools") if isinstance(listed, dict) else []
            self.tools = [t for t in (raw_tools or []) if isinstance(t, dict) and t.get("name")]
            self.tool_map = {make_tool_name(self.name, str(t["name"])): str(t["name"]) for t in self.tools}
            self.error = None
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"[:180]
            errors.minor("M390", "mcp", "start", self.name, self.error)
            await self.close()

    async def _send_line(self, obj: dict[str, Any]) -> None:
        if not self.connected or self.proc is None or self.proc.stdin is None:
            raise RuntimeError(f"MCP サーバー {self.name} は接続していない")
        raw = (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")
        self.proc.stdin.write(raw)
        await self.proc.stdin.drain()

    async def _notify(self, method: str, params: dict[str, Any]) -> None:
        await self._send_line({"jsonrpc": "2.0", "method": method, "params": params})

    async def _rpc(self, method: str, params: dict[str, Any], *, timeout: float = 30.0) -> Any:
        async with self._lock:
            req_id = self._next_id
            self._next_id += 1
            await self._send_line({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params})
            assert self.proc is not None and self.proc.stdout is not None

            async def _read_until_reply() -> Any:
                while True:
                    line = await self.proc.stdout.readline()
                    if not line:
                        raise RuntimeError(f"MCP サーバー {self.name} の出力が閉じた")
                    try:
                        msg = json.loads(line.decode("utf-8", errors="replace"))
                    except ValueError:
                        continue
                    if isinstance(msg, dict) and msg.get("id") == req_id:
                        if "error" in msg and msg["error"] is not None:
                            err = msg["error"]
                            detail = err.get("message") if isinstance(err, dict) else str(err)
                            raise RuntimeError(f"MCP error: {detail}")
                        return msg.get("result")

            return await asyncio.wait_for(_read_until_reply(), timeout=timeout)

    def tool_specs(self) -> list[ToolSpec]:
        out: list[ToolSpec] = []
        for t in self.tools:
            remote = str(t["name"])
            exposed = make_tool_name(self.name, remote)
            desc = str(t.get("description") or remote).strip()
            schema = t.get("inputSchema")
            if not isinstance(schema, dict):
                schema = {"type": "object", "properties": {}}
            out.append(ToolSpec(exposed, f"[MCP:{self.name}] {desc}", schema))
        return out

    async def call_tool(self, remote_name: str, arguments: dict[str, Any], *, timeout: float = 45.0) -> str:
        res = await self._rpc("tools/call", {"name": remote_name, "arguments": arguments or {}}, timeout=timeout)
        if not isinstance(res, dict):
            return str(res)
        parts: list[str] = []
        for item in res.get("content") or []:
            if isinstance(item, dict):
                if item.get("type") == "text":
                    parts.append(str(item.get("text") or ""))
                else:
                    parts.append(json.dumps(item, ensure_ascii=False))
            else:
                parts.append(str(item))
        out = "\n".join(p for p in parts if p).strip() or json.dumps(res, ensure_ascii=False)
        if res.get("isError"):
            raise RuntimeError(out)
        return out

    async def close(self) -> None:
        proc = self.proc
        self.proc = None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        if proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


class MCPHost:
    """ユーザーデータの mcp.json に書かれた全 MCP サーバーを管理するホスト。"""

    def __init__(self, config_path: Path, *, enabled_fn: Callable[[], bool] = lambda: True):
        self.config_path = Path(config_path)
        self.enabled_fn = enabled_fn
        self.clients: dict[str, MCPServerClient] = {}
        self.config_error: Optional[str] = None

    def load_config(self) -> dict[str, dict[str, Any]]:
        self.config_error = None
        if not self.config_path.is_file():
            return {}
        try:
            raw = json.loads(self.config_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            self.config_error = f"mcp.json を読めない: {exc}"
            errors.minor("M390", "mcp", "config", self.config_path.name, self.config_error)
            return {}
        servers = raw.get("mcpServers") if isinstance(raw, dict) else None
        if not isinstance(servers, dict):
            return {}
        return {str(k): dict(v) for k, v in servers.items() if isinstance(v, dict) and not v.get("disabled")}

    async def start(self) -> None:
        if not self.enabled_fn():
            return
        servers = self.load_config()
        if not servers:
            return
        for name, cfg in servers.items():
            c = MCPServerClient(name, cfg)
            self.clients[name] = c
            await c.start()

    async def stop(self) -> None:
        for c in list(self.clients.values()):
            await c.close()
        self.clients.clear()

    async def reload(self) -> dict[str, Any]:
        await self.stop()
        await self.start()
        return self.status()

    def status(self) -> dict[str, Any]:
        rows = []
        for name, c in sorted(self.clients.items()):
            rows.append({
                "name": name,
                "connected": c.connected,
                "error": c.error,
                "tools": [str(t["name"]) for t in c.tools],
            })
        return {
            "enabled": bool(self.enabled_fn()),
            "config_path": str(self.config_path),
            "config_exists": self.config_path.is_file(),
            "config_error": self.config_error,
            "servers": rows,
        }

    def tool_specs(self) -> list[ToolSpec]:
        if not self.enabled_fn():
            return []
        specs: list[ToolSpec] = []
        for c in self.clients.values():
            if c.connected:
                specs.extend(c.tool_specs())
        return specs

    def resolve_tool(self, full_name: str) -> Optional[tuple[MCPServerClient, str]]:
        for c in self.clients.values():
            remote = c.tool_map.get(full_name)
            if remote is not None:
                return c, remote
        return None

    async def call_tool(self, full_name: str, args: dict[str, Any]) -> str:
        hit = self.resolve_tool(full_name)
        if hit is None:
            raise RuntimeError(f"MCP ツールが見つからない: {full_name}")
        client, remote = hit
        if not client.connected:
            await client.start()
        return await client.call_tool(remote, args)
