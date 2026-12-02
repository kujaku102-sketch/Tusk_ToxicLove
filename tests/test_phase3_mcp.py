"""Phase 3：MCP クライアント（stdio JSON-RPC 2.0）・承認ゲート・コマンドレジストリ。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from ttl import permissions, server
from ttl.adapters import ToolCall
from ttl.kernel import Turn
from ttl.mcp_client import MCPHost

FAKE_MCP_SERVER = r"""
import json, sys

for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    mid = msg.get("id")
    method = msg.get("method")
    if mid is None:
        continue
    if method == "initialize":
        res = {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake", "version": "1.0"}}
    elif method == "tools/list":
        res = {"tools": [{
            "name": "echo_sum",
            "description": "2つの数を足すテストMCPツール",
            "inputSchema": {"type": "object", "properties": {"a": {"type": "integer"}, "b": {"type": "integer"}}},
        }]}
    elif method == "tools/call":
        args = (msg.get("params") or {}).get("arguments") or {}
        total = int(args.get("a", 0)) + int(args.get("b", 0))
        res = {"content": [{"type": "text", "text": f"sum={total}"}]}
    else:
        res = {}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": res}) + "\n")
    sys.stdout.flush()
"""


async def test_mcp_stdio_roundtrip_and_approval_gate(kernel, tmp_path):
    script = tmp_path / "fake_mcp.py"
    script.write_text(FAKE_MCP_SERVER, encoding="utf-8")
    cfg_path = kernel.paths.user_data / "mcp.json"
    cfg_path.write_text(json.dumps({
        "mcpServers": {
            "calc": {"command": sys.executable, "args": [str(script)]}
        }
    }), encoding="utf-8")

    st = await kernel.mcp.reload()
    try:
        assert st["config_exists"] is True
        assert len(st["servers"]) == 1
        assert st["servers"][0]["connected"] is True
        assert st["servers"][0]["tools"] == ["echo_sum"]

        iroha = kernel.registry.get("nanakiba_iroha")
        room = kernel.rooms.get("dm:nanakiba_iroha")
        tb = kernel._toolbox(Turn(room=room, start_index=0), iroha)
        names = {s.name for s in tb.specs_for("chat")}
        assert "mcp__calc__echo_sum" in names

        # 1) 承認拒否なら実行されない
        asked = []

        async def deny(payload):
            asked.append(payload)
            return False

        tb.ctx.request_approval = deny
        r_deny = await tb.run(ToolCall(call_id="m1", name="mcp__calc__echo_sum", args={"a": 2, "b": 3}))
        assert r_deny.is_error is True
        assert asked and asked[0]["always"] == {"kind": "mcp", "value": "calc"}

        # 2) 承認ありなら実行して結果が返る
        async def allow(payload):
            return True

        tb.ctx.request_approval = allow
        r_ok = await tb.run(ToolCall(call_id="m2", name="mcp__calc__echo_sum", args={"a": 19, "b": 23}))
        assert r_ok.is_error is False and "sum=42" in r_ok.content

        # 3) permissions.add("mcp", "calc") 後は確認なしで通る
        assert permissions.add(kernel.settings, "mcp", "calc") is True
        tb2 = kernel._toolbox(Turn(room=room, start_index=0), iroha)
        tb2.ctx.request_approval = deny  # 確認を呼ばれたら落ちる
        r_auto = await tb2.run(ToolCall(call_id="m3", name="mcp__calc__echo_sum", args={"a": 5, "b": 7}))
        assert r_auto.is_error is False and "sum=12" in r_auto.content
    finally:
        await kernel.mcp.stop()


async def test_command_registry_and_mcp_rpc(kernel):
    res = await server.dispatch(kernel, "mcp.status", {})
    assert "servers" in res and "config_path" in res

    server.register_command("test.ping_reg", lambda k, a: {"pong": a.get("v")})
    try:
        out = await server.dispatch(kernel, "test.ping_reg", {"v": 123})
        assert out == {"pong": 123}
    finally:
        server.COMMANDS.pop("test.ping_reg", None)


BIG_MCP_SERVER = FAKE_MCP_SERVER.replace(
    'res = {"content": [{"type": "text", "text": f"sum={total}"}]}',
    'res = {"content": [{"type": "text", "text": "x" * 300000 + f"sum={total}"}]}',
)


async def test_mcp_big_single_line_reply(tmp_path):
    """1行 64KB を超える応答（ファイルの中身・スクショ等）でも落ちない。"""
    from ttl.mcp_client import MCPServerClient

    script = tmp_path / "big_mcp.py"
    script.write_text(BIG_MCP_SERVER, encoding="utf-8")
    c = MCPServerClient("big", {"command": sys.executable, "args": [str(script)]})
    await c.start()
    try:
        assert c.connected, c.error
        out = await c.call_tool("echo_sum", {"a": 1, "b": 2})
        assert out.endswith("sum=3") and len(out) > 300000
    finally:
        await c.close()


def test_mcp_command_resolves_cmd_shims_on_windows(monkeypatch, tmp_path):
    """Windows で "npx" を npx.cmd の実パスに直す（CreateProcess は .exe しか補わない）。"""
    import shutil

    from ttl import mcp_client

    monkeypatch.setattr(mcp_client.os, "name", "nt")
    shim = str(tmp_path / "npx.CMD")
    monkeypatch.setattr(shutil, "which", lambda cmd, path=None: shim if cmd == "npx" else None)
    assert mcp_client.resolve_command("npx") == shim
    assert mcp_client.resolve_command("nothere") == "nothere"
    assert mcp_client.resolve_command(r"C:\tools\node.exe") == r"C:\tools\node.exe"
    monkeypatch.setattr(mcp_client.os, "name", "posix")
    assert mcp_client.resolve_command("npx") == "npx"
