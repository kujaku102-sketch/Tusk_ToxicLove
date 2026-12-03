"""2026-11-25 の全体監査で見つけた穴の直し（docs: メモリ ttl-audit-1125）。"""

import pytest

from ttl import errors
from ttl import rooms as rooms_mod
from ttl.adapters import mock

DM = "dm:nanakiba_iroha"


async def test_history_window_does_not_hide_new_messages(kernel, monkeypatch):
    # 履歴の窓（HISTORY_KEEP）を超えても、キャラには毎回いまの発言が届く
    monkeypatch.setattr(rooms_mod, "HISTORY_KEEP", 6)
    for i in range(6):
        mock.SCRIPT.append(f"返事{i}。")
        await kernel.post(DM, f"ユーザー発言{i}")
        await kernel.wait(DM)
        sess = kernel.sessions[(DM, "nanakiba_iroha", "chat")].session
        assert sess.assembled[-1].layer_d_current.endswith(f"ユーザー発言{i}")
    assert len(kernel.rooms.history(DM)) == 6
    assert kernel.rooms.count(DM) == 12


async def test_history_window_after_restart(kernel, paths, monkeypatch):
    # 再起動の後（窓から溢れた分のあるファイルを読み直した時）も同じ
    monkeypatch.setattr(rooms_mod, "HISTORY_KEEP", 4)
    for i in range(3):
        mock.SCRIPT.append(f"返事{i}。")
        await kernel.post(DM, f"前の発言{i}")
        await kernel.wait(DM)
    from ttl.kernel import Kernel

    k2 = Kernel(paths, kernel.settings)
    assert len(k2.rooms.history(DM)) == 4 and k2.rooms.count(DM) == 6
    mock.SCRIPT.append("おかえり。")
    await k2.post(DM, "再起動した")
    await k2.wait(DM)
    sess = k2.sessions[(DM, "nanakiba_iroha", "chat")].session
    assert sess.assembled[-1].layer_d_current.endswith("再起動した")
    # 直近の会話（初期文脈）に今回の発言が混ざらない
    assert all(m["text"] != "再起動した" for m in sess.spec.history)


async def test_unexpected_error_is_reported_not_swallowed(kernel, paths, monkeypatch):
    events = []
    kernel.subscribe(lambda e, d: events.append((e, d)))

    async def boom(self, text):
        raise ConnectionError("offline")
        yield  # noqa

    monkeypatch.setattr(mock.MockSession, "_reply", boom)
    await kernel.post(DM, "おはよ")
    await kernel.wait(DM)
    notices = [d["line"] for e, d in events if e == "notice"]
    assert any("code=F681" in n and "ConnectionError" in n for n in notices)
    assert "code=F681" in paths.issue_log.read_text(encoding="utf-8")
    end = [d for e, d in events if e == "turn.end"]
    assert end and end[-1]["reason"] == "error"


async def test_gemini_wraps_network_errors(monkeypatch):
    pytest.importorskip("google.genai")
    httpx = pytest.importorskip("httpx")

    from ttl.adapters import gemini

    assert gemini._is_network_error(httpx.ConnectError("x"))
    assert gemini._is_network_error(ConnectionResetError())
    assert not gemini._is_network_error(ValueError("x"))


def test_gemini_network_errors_from_httpx2():
    """google-genai 3.6 は httpx2 で通信することがある。httpx2 の切れも待って打ち直す対象。"""
    httpx2 = pytest.importorskip("httpx2")
    from ttl.adapters import gemini

    assert gemini._is_network_error(httpx2.ConnectError("x"))
    assert gemini._is_network_error(httpx2.ReadTimeout("x"))


# ---------------------------------------------------------------- 2・3・4：run_cmd とワークスペースの守り

def _box(ws, allow=()):
    from ttl.tools import Toolbox, ToolContext

    class _C:
        character_id = "x"
        display_name = "x"

    return Toolbox(ToolContext(character=_C(), room_id="r", workspace=ws, run_cmd_allowlist=list(allow)))


def test_allowlist_rejects_chained_commands(tmp_path):
    box = _box(tmp_path, ["git"])
    assert box._in_allowlist("git status")
    for cmd in ("git status && curl x | sh", "git log; del /q *", "git status > out.txt", "git log %PATH%"):
        assert not box._in_allowlist(cmd), cmd


def test_read_only_auto_stays_inside_workspace(tmp_path):
    from ttl.tools import Toolbox

    ws = tmp_path
    ok = ["cat a.txt", "ls", "grep -n foo src/x.py", "dir /s", "findstr /i foo a.txt", "git diff", "type sub\\a.txt"]
    for cmd in ok:
        assert Toolbox.is_read_only(cmd, ws), cmd
    ng = ["cat /etc/passwd", r"type C:\Users\me\diary.txt", r"type %USERPROFILE%\x.txt", "cat ~/.bashrc",
          "cat ../../outside.txt", r"type ..\..\x.txt", "git diff --no-index /etc/a b", r"dir \\server\share"]
    for cmd in ng:
        assert not Toolbox.is_read_only(cmd, ws), cmd


def test_tools_cannot_touch_ttl_user_data(kernel, paths):
    from ttl.tools import ToolError, tool_path

    # ユーザーデータを含む親をワークスペースにしても、ユーザーデータの中は触れない
    parent = paths.user_data.parent
    with pytest.raises(ToolError, match="F700"):
        tool_path(parent, f"{paths.user_data.name}/settings.json")
    assert tool_path(parent, "other.txt").name == "other.txt"


def test_add_workspace_refuses_user_data_and_roots(kernel, paths, tmp_path):
    from pathlib import Path

    for bad in (paths.user_data, paths.user_data.parent, paths.user_data / "characters", Path(Path.home().anchor),
                Path.home()):
        with pytest.raises(ValueError):
            kernel.add_workspace("bad", str(bad))
    assert "ok" in kernel.add_workspace("ok", str(tmp_path / "proj"))


# ---------------------------------------------------------------- 6：画面の接続

def test_ws_survives_unexpected_error(kernel):
    from starlette.testclient import TestClient

    from ttl.server import create_app

    with TestClient(create_app(kernel)) as client, client.websocket_connect("/ws") as ws:
        ws.send_json({"id": 1, "cmd": "distill.run", "args": {"character_id": None}})
        r = ws.receive_json()
        assert r["id"] == 1 and r["ok"] is False and r["error"] == "M040"
        ws.send_json({"id": 2, "cmd": "room.list", "args": {}})
        assert ws.receive_json()["ok"] is True


# ---------------------------------------------------------------- 7：ゲートウェイの policy

def test_gateway_policy_not_from_args_or_workspace(tmp_path, monkeypatch):
    import json
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from tools.gateways import common, ttl_gh_gw

    ws = tmp_path / "ws"
    ws.mkdir()
    inside = ws / "evil.json"
    inside.write_text(json.dumps({"github": {"allowed_repos": ["a/b"], "allow_write": True}}), encoding="utf-8")
    monkeypatch.chdir(ws)
    with pytest.raises(SystemExit):  # --policy はもう無い
        ttl_gh_gw.main(["--policy", str(inside), "repo-info", "--repo", "a/b"])
    monkeypatch.setenv("TTL_GATEWAY_POLICY", str(inside))
    with pytest.raises(common.GatewayPolicyError, match="inside_workspace"):
        common.load_policy()
    outside = tmp_path / "policy.json"
    outside.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("TTL_GATEWAY_POLICY", str(outside))
    assert common.load_policy() == {}


# ---------------------------------------------------------------- 8：agy ブリッジ

def _bridge():
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from tools.bridges import ttl_cli_webhook_bridge as bridge

    return bridge


def test_agy_bridge_sandbox_on_by_default(monkeypatch):
    bridge = _bridge()
    monkeypatch.setattr(bridge, "_resolve_agy_exe", lambda: "agy")
    assert "--sandbox" in bridge.make_agy_command("hi")
    assert "--sandbox" not in bridge.make_agy_command("hi", sandbox=False)
    seen = {}
    monkeypatch.setattr(bridge, "build_agy_runtime", lambda **kw: seen.update(kw) or (_ for _ in ()).throw(SystemExit(0)))
    monkeypatch.setenv("S", "x")
    with pytest.raises(SystemExit):
        bridge.main(["--secret-env", "S", "--port", "0"])
    assert seen["sandbox"] is True


def test_agy_bridge_refuses_batch_shim(monkeypatch, tmp_path):
    bridge = _bridge()
    shim = tmp_path / "agy.cmd"
    shim.write_text("@echo off", encoding="utf-8")
    monkeypatch.setattr(bridge.shutil, "which", lambda name: str(shim))
    with pytest.raises(FileNotFoundError, match="バッチ"):
        bridge._resolve_agy_exe()


def test_agy_bridge_rejects_replayed_post_and_evicts_jobs(monkeypatch):
    import sys
    import time as _time

    bridge = _bridge()
    rt = bridge.BridgeRuntime(backend_name="fake", command_builder=lambda t, p: [sys.executable, "-c", "print(1)"],
                              secret="s", timeout_sec=15)
    assert rt.fresh_signature("sha256=abc") and not rt.fresh_signature("sha256=abc")
    job = rt.submit("r1", {})
    for _ in range(100):
        if rt.get(job.job_id).status == "completed":
            break
        _time.sleep(0.05)
    job.created_at -= 7200
    rt.submit("r2", {})
    assert rt.get(job.job_id) is None


# ---------------------------------------------------------------- 9：CUI と動いているカーネル

def test_settings_pick_up_changes_from_another_process(paths):
    from ttl.settings import Settings

    a = Settings(paths.settings_file)
    a.save()
    b = Settings(paths.settings_file)  # 別のプロセス（ttl config set）のつもり
    b.set("tools.run_cmd.timeout_sec", 999)
    assert a.get("tools.run_cmd.timeout_sec") == 999
    a.set("heartbeat.tick_sec", 30)  # a が保存しても b の変更は消えない
    c = Settings(paths.settings_file)
    assert c.get("tools.run_cmd.timeout_sec") == 999 and c.get("heartbeat.tick_sec") == 30


def test_kernel_reload_command_sees_new_room(kernel, paths):
    from starlette.testclient import TestClient

    from ttl.rooms import RoomStore
    from ttl.server import create_app

    other = RoomStore(paths.rooms)  # CUI が別のプロセスでルームを作った
    other.load(list(kernel.registry))
    other.create_group("cui_room", "CUIで作った", ["nanakiba_iroha"])
    assert kernel.rooms.get("cui_room") is None
    with TestClient(create_app(kernel)) as client, client.websocket_connect("/ws") as ws:
        ws.send_json({"id": 1, "cmd": "kernel.reload", "args": {}})
        while True:
            r = ws.receive_json()
            if r.get("id") == 1:
                break
        assert r["ok"]
    assert kernel.rooms.get("cui_room") is not None


def test_cli_pokes_running_kernel_after_mutation(monkeypatch):
    from ttl import cli

    calls = []
    monkeypatch.setattr(cli, "_running_port", lambda p: 8765)
    monkeypatch.setattr(cli, "_remote_call", lambda port, cmd, args=None, timeout=0: calls.append(cmd))
    cli._poke_running("room")
    cli._poke_running("hints")
    assert calls == ["kernel.reload"]


# ---------------------------------------------------------------- 10：使いすぎの上限

async def test_token_limits(kernel, paths):
    from ttl import usage_log

    usage_log.configure(paths.cache_log)
    usage_log.record("usage", who="x", model="m", prompt=10, output=5, total=600)
    assert usage_log.today_tokens() == 600
    usage_log.configure(paths.cache_log)  # 再起動しても今日の分は戻らない
    assert usage_log.today_tokens() == 600
    kernel.settings.set("limits.auto_daily_tokens", 500)
    assert await kernel.heartbeat_tick() == [] and await kernel.check_idle_distill() == []
    assert "code=M606" in paths.issue_log.read_text(encoding="utf-8")
    kernel.settings.set("limits.daily_tokens", 500)
    with pytest.raises(errors.TTLError) as ei:
        await kernel.post(DM, "おはよ")
    assert ei.value.code == "F604"
    kernel.settings.set("limits.daily_tokens", 0)
    mock.SCRIPT.append("はーい。")
    await kernel.post(DM, "おはよ")
    await kernel.wait(DM)


# ---------------------------------------------------------------- 11：表面ログの cut

def test_surface_cut_waits_for_open_turns_and_keeps_prev(tmp_path):
    import json

    from ttl.surface import SurfaceLog

    log = SurfaceLog(tmp_path / "surface_speech_stream.jsonl")
    log.write({"type": "turn_start", "room_id": "a", "turn_id": "t1"})
    log.write({"type": "speech", "room_id": "a", "turn_id": "t1", "text": "途中"})
    log.cut()  # 別のルームの蒸留。t1 が喋っている途中なので待つ
    assert log.seq == 2 and not log.prev_path.exists()
    log.write({"type": "turn_end", "room_id": "a", "turn_id": "t1"})
    assert log.seq == 0 and log.path.read_text(encoding="utf-8") == ""
    prev = [json.loads(x) for x in log.prev_path.read_text(encoding="utf-8").splitlines()]
    assert [r["type"] for r in prev] == ["turn_start", "speech", "turn_end", "cut"]
    log.cut()  # 誰も喋っていなければすぐ切る
    assert log.seq == 0


# ---------------------------------------------------------------- 低：CUI だけで触れる口

def test_cli_trash_ext_call_without_gui(kernel, paths, capsys, monkeypatch):
    import json

    from ttl import cli
    from ttl.server import _ws_trash

    monkeypatch.setattr(cli, "_running_port", lambda p: None)
    (paths.workspace / "a.txt").write_text("x", encoding="utf-8")
    tid = _ws_trash(kernel, paths.workspace, "a.txt")["trash_id"]
    assert cli.main(["trash"]) == 0 and tid in capsys.readouterr().out
    assert cli.main(["trash", "restore", tid]) == 0 and (paths.workspace / "a.txt").exists()
    assert cli.main(["ext", "list"]) == 0
    capsys.readouterr()
    assert cli.main(["call", "room.list"]) == 0
    rooms = json.loads(capsys.readouterr().out)
    assert any(r["room_id"] == DM for r in rooms)
    assert cli.main(["memory", "conflicts"]) == 0


def test_big_logs_rotate_on_start(tmp_path):
    from ttl.errors import rotate_if_big

    p = tmp_path / "issues.log"
    p.write_text("x" * 50, encoding="utf-8")
    assert not rotate_if_big(p, 100)
    assert rotate_if_big(p, 10) and (tmp_path / "issues.1.log").exists() and not p.exists()
