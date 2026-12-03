"""Tusk_core 原則の検証：極小コア（modules.enabled = []）での完全隔離・動的着脱・M395 応答テスト。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from ttl import characters as chars_mod
from ttl import errors, server
from ttl.adapters import mock
from ttl.kernel import Kernel, Turn
from ttl.settings import Settings
from ttl.tools import ToolCall


def _make_minimal_kernel(paths, enabled_modules: list[str]) -> Kernel:
    s = Settings(paths.settings_file)
    s.set("adapters.enabled", ["mock", "gemini", "anthropic"])
    s.set("modules.enabled", list(enabled_modules))
    chars_mod.install_templates(paths.templates, paths.characters)
    for cid in ("nanakiba_iroha", "claude"):
        f = paths.characters / cid / "character.json"
        meta = json.loads(f.read_text(encoding="utf-8"))
        meta["provider"]["adapter"] = "mock"
        f.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    mock.SCRIPT.clear()
    mock.DELAY = 0.0
    return Kernel(paths, s)


async def test_minimal_core_boots_chats_and_distills_with_zero_modules(paths):
    """modules.enabled = [] で機能モジュールを一切読み込まずに起動・対話・蒸留・停止できる。"""
    k = _make_minimal_kernel(paths, [])
    assert k.modules.loaded == {}
    assert k.browser is None
    assert k.reminders is None
    assert k.notifier is None
    assert k.changes is None
    assert k.origins is None
    assert k.mcp is None

    mock.SCRIPT.append("極小コアだけで返事できたよ。")
    await k.start()
    try:
        assert k._clock is not None
        assert k._sabbath_clock is None
        assert k._startup_pull is None
        assert k._mcp_start is None

        await k.post("dm:nanakiba_iroha", "こんにちは")
        await k.wait("dm:nanakiba_iroha")

        hist = k.rooms.history("dm:nanakiba_iroha")
        assert any(m.get("speaker") == "nanakiba_iroha" and "極小コア" in m.get("text", "") for m in hist)

        # コアの記憶蒸留も memory_sync なしで安全に完走する
        mock.SCRIPT.append(json.dumps({"diary": "極小コアで会話した。", "current_focus": "# 今\n最小構成テスト"}))
        char = k.registry.get("nanakiba_iroha")
        assert char is not None
        ok = await k.run_distill(char, "dm:nanakiba_iroha")
        assert ok is True
    finally:
        await k.stop()
        mock.SCRIPT.clear()


async def test_minimal_core_exposes_only_core_memory_tools(paths):
    """modules.enabled = [] のとき、Toolbox は極小コアの記憶ツールだけを公開し、モジュールツールは拒否する。"""
    k = _make_minimal_kernel(paths, [])
    room = k.rooms.get("dm:nanakiba_iroha")
    char = k.registry.get("nanakiba_iroha")
    assert room is not None and char is not None

    tb = k._toolbox(Turn(room=room, start_index=0), char)
    names = {s.name for s in tb.specs_for("chat")}
    assert {"distill", "remember", "read_memory"}.issubset(names)
    # 機能モジュール由来のツールは一切混入しない
    for forbidden in (
        "read_artifact", "write_artifact", "run_cmd", "git_commit",
        "web_search", "web_fetch", "generate_image",
        "browser_open", "set_reminder", "sabbath_sticky", "sabbath_research", "sabbath_watch",
    ):
        assert forbidden not in names

    # 無効モジュールツールを直接呼んでもエラーになる
    res = await tb.run(ToolCall("c1", "write_artifact", {"path": "x.txt", "content": "hi"}))
    assert res.is_error is True
    assert not (paths.workspace / "x.txt").exists()


async def test_disabled_module_rpcs_return_m395_while_core_rpcs_work(paths):
    """無効モジュールの RPC は M395 (module_disabled:<id>) を返し、コア RPC はそのまま動く。"""
    k = _make_minimal_kernel(paths, [])

    # コア RPC は動作する
    rooms = await server.dispatch(k, "room.list", {})
    assert isinstance(rooms, list) and rooms
    mods = await server.dispatch(k, "modules.list", {})
    assert len(mods) == 7
    assert all(not m["enabled"] and not m["loaded"] for m in mods)

    # 7 モジュールすべての代表的な RPC が F395 で拒否される
    cases = [
        ("workspace.list", {}, "ide_workspace"),
        ("changes.list", {}, "ide_workspace"),
        ("hub.status", {}, "neutral_hub"),
        ("reminder.list", {}, "autonomy"),
        ("browser.respond", {"request_id": "x", "ok": True}, "browser_agent"),
        ("memory.status", {}, "memory_sync"),
        ("mcp.status", {}, "mcp_bridge"),
        ("voice.transcribe", {"data": ""}, "media_web"),
    ]
    for cmd, args, owner in cases:
        with pytest.raises(errors.TTLError) as ei:
            await server.dispatch(k, cmd, args)
        assert ei.value.code == "F395"
        assert f"module_disabled:{owner}" in ei.value.reason


async def test_dynamic_module_toggle_attaches_starts_and_detaches(paths):
    """modules.set で実行中に neutral_hub / ide_workspace を ON/OFF できる。"""
    k = _make_minimal_kernel(paths, [])
    await k.start()
    try:
        # neutral_hub を実行中に ON
        await server.dispatch(k, "modules.set", {"module_id": "neutral_hub", "enabled": True})
        assert k.modules.is_enabled("neutral_hub")
        assert k._sabbath_clock is not None
        st = await server.dispatch(k, "hub.status", {})
        assert st["enabled"] is True

        # neutral_hub を OFF に戻すとクロックが止まり RPC が F395 に戻る
        await server.dispatch(k, "modules.set", {"module_id": "neutral_hub", "enabled": False})
        assert not k.modules.is_enabled("neutral_hub")
        assert k._sabbath_clock is None
        with pytest.raises(errors.TTLError) as ei:
            await server.dispatch(k, "hub.status", {})
        assert ei.value.code == "F395"

        # ide_workspace を実行中に ON → OFF
        await server.dispatch(k, "modules.set", {"module_id": "ide_workspace", "enabled": True})
        assert k.changes is not None and k.origins is not None
        ws = await server.dispatch(k, "workspace.list", {})
        assert "files" in ws

        await server.dispatch(k, "modules.set", {"module_id": "ide_workspace", "enabled": False})
        assert k.changes is None and k.origins is None
        with pytest.raises(errors.TTLError) as ei2:
            await server.dispatch(k, "workspace.list", {})
        assert ei2.value.code == "F395"
    finally:
        await k.stop()


def test_ws_browser_attach_returns_f395_when_browser_module_disabled(paths):
    """browser_agent が無効のとき WebSocket の browser.attach は F395 を返して落ちない。"""
    k = _make_minimal_kernel(paths, [])
    app = server.create_app(k)
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json({"id": 1, "cmd": "browser.attach", "args": {}})
        msg = ws.receive_json()
        assert msg["id"] == 1
        assert msg["ok"] is False
        assert msg["error"] == "F395"


def test_cli_module_list_on_off(paths, capsys):
    """ttl module list / off / on で組み込みモジュールを CUI から着脱できる。"""
    from ttl import cli

    assert cli.main(["module", "list"]) == 0
    out = capsys.readouterr().out
    assert "ide_workspace" in out and "neutral_hub" in out

    assert cli.main(["module", "off", "neutral_hub"]) == 0
    out2 = capsys.readouterr().out
    assert "neutral_hub" in out2 and "OFF" in out2
    assert "neutral_hub" not in Settings(paths.settings_file).get("modules.enabled")

    assert cli.main(["module", "on", "neutral_hub"]) == 0
    assert "neutral_hub" in Settings(paths.settings_file).get("modules.enabled")
