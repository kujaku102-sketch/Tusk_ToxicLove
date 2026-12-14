"""agent_bridge 拡張と kernel.ext_event(agent_message) の単体・結合テスト。"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest

from ttl import extensions
from ttl.kernel import Kernel

REPO_ROOT = Path(__file__).resolve().parents[1]
BRIDGE_DIR = REPO_ROOT / "extensions" / "agent_bridge"


def _load_bridge():
    spec = importlib.util.spec_from_file_location("ttl_test_agent_bridge", BRIDGE_DIR / "bridge.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_manifest_valid():
    m, problems = extensions.validate(BRIDGE_DIR)
    assert problems == []
    assert m is not None
    assert m.kind == "log_reader"
    assert "agent_message" in m.sends_events
    assert "post_ext_event" in m.capabilities


def test_parse_trigger_variants():
    b = _load_bridge()
    r1 = b.parse_trigger("@agy テストを直して")
    assert r1 is not None and r1.agent == "agy" and r1.prompt == "テストを直して"
    assert r1.reset_session is False and r1.trigger_reply is False

    r2 = b.parse_trigger("  @AGY --new --reply 最初から確認して")
    assert r2 is not None and r2.agent == "agy" and r2.reset_session is True and r2.trigger_reply is True
    assert r2.prompt == "最初から確認して"

    assert b.parse_trigger("普通の雑談 @agy 途中") is None
    assert b.parse_trigger("@agy   ") is None


def test_parse_agy_json_and_fallback():
    b = _load_bridge()
    raw = json.dumps({"conversation_id": "cid-123", "status": "SUCCESS", "response": "OK"})
    assert b.parse_agy_json(raw) == ("cid-123", "SUCCESS", "OK")

    noisy = "some warning\n" + raw
    assert b.parse_agy_json(noisy) == ("cid-123", "SUCCESS", "OK")

    assert b.parse_agy_json("") == (None, "EMPTY", "")


@pytest.mark.asyncio
async def test_bridge_safety_and_session_continuity(tmp_path: Path):
    b = _load_bridge()
    store = b.SessionStore(tmp_path / "sessions.json")
    posted: list[dict] = []
    seen_cmds: list[list[str]] = []

    async def fake_runner(cmd: list[str], cwd, timeout_sec: int):
        seen_cmds.append(list(cmd))
        out = json.dumps({"conversation_id": "conv-abc", "status": "SUCCESS", "response": "完了したよ"})
        return 0, out, ""

    async def fake_post(payload: dict) -> bool:
        posted.append(payload)
        return True

    bridge = b.AgentBridge(sessions=store, post_event=fake_post, runner=fake_runner)

    # キャラ発言や action からは絶対発火しない
    assert bridge.handle_ws_event("user.message", {
        "room_id": "grp:test",
        "message": {"speaker": "domeki_kabane", "kind": "char", "text": "@agy 勝手に動け"},
    }) is None

    # 1回目: 新規実行 → conversation_id を保存して結果投稿
    t1 = bridge.handle_ws_event("user.message", {
        "room_id": "grp:test",
        "message": {"speaker": "user", "kind": "user", "text": "@agy 状況確認して"},
    })
    assert t1 is not None
    await t1
    assert "--sandbox" in seen_cmds[0]
    assert "--conversation" not in seen_cmds[0]
    assert store.get("grp:test", "agy") == "conv-abc"
    assert len(posted) == 1
    assert posted[0]["type"] == "agent_message"
    assert posted[0]["text"] == "完了したよ"

    # 2回目: 同じルームなので --conversation conv-abc を引き継ぐ
    t2 = bridge.handle_ws_event("user.message", {
        "room_id": "grp:test",
        "message": {"speaker": "user", "kind": "user", "text": "@agy 続きやって"},
    })
    assert t2 is not None
    await t2
    assert "--conversation" in seen_cmds[1]
    assert "conv-abc" in seen_cmds[1]

    # 3回目: --new でセッションリセット
    t3 = bridge.handle_ws_event("user.message", {
        "room_id": "grp:test",
        "message": {"speaker": "user", "kind": "user", "text": "@agy --new 別件"},
    })
    assert t3 is not None
    await t3
    assert "--conversation" not in seen_cmds[2]


@pytest.mark.asyncio
async def test_kernel_ext_event_agent_message(kernel, paths):
    # extensions/agent_bridge をテスト用ユーザーデータへ配置
    dst = paths.extensions / "agent_bridge"
    shutil.copytree(BRIDGE_DIR, dst)

    room_id = kernel.rooms.list()[0].room_id

    # 未有効化だと拒否される
    res_denied = await kernel.ext_event({
        "extension_id": "agent_bridge",
        "type": "agent_message",
        "room_id": room_id,
        "agent": "agy",
        "text": "拒否されるべき",
    })
    assert res_denied is None

    # 有効化すると履歴へ kind="agent" で保存され、ext.message が発火する
    kernel.settings.set("extensions.enabled", ["agent_bridge"])
    kernel.ext = extensions.ExtensionHost.load(paths.extensions, ["agent_bridge"])

    events: list[tuple[str, dict]] = []
    kernel.subscribe(lambda ev, data: events.append((ev, data)))

    res_ok = await kernel.ext_event({
        "extension_id": "agent_bridge",
        "type": "agent_message",
        "room_id": room_id,
        "agent": "agy",
        "name": "@agy",
        "text": "テスト結果: 全件PASS",
        "conversation_id": "conv-xyz",
        "status": "SUCCESS",
    })
    assert res_ok is not None
    hist = kernel.rooms.history(room_id)
    assert hist[-1]["kind"] == "agent"
    assert hist[-1]["speaker"] == "ext:agy"
    assert hist[-1]["text"] == "テスト結果: 全件PASS"
    assert any(ev == "ext.message" and d["room_id"] == room_id for ev, d in events)
