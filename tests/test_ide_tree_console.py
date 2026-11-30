"""ファイルの木・ゴミ箱・作った会話窓・コンソールの逐次表示と ■・git の差分・チップの添付。"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from pathlib import Path

import pytest

from ttl import changes, console, server
from ttl.adapters import ToolCall
from ttl.kernel import _format_attachment
from ttl.origins import OriginStore
from ttl.tools import ToolContext, Toolbox

ROOM = "dm:nanakiba_iroha"


def test_ws_list_has_empty_dirs(tmp_path: Path):
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "empty").mkdir()
    (tmp_path / "a" / "x.txt").write_text("x", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    res = server._ws_list(tmp_path)
    assert res["dirs"] == ["a", "empty", "a/b"]
    assert [f["path"] for f in res["files"]] == ["a/x.txt"]


def test_origin_store_mark_move_drop(tmp_path: Path):
    st = OriginStore(tmp_path / "origins.json")
    ws = tmp_path / "ws"
    st.mark(ws, "d/a.md", ROOM, "nanakiba_iroha")
    st.mark(ws, "d/a.md", "dm:claude", "claude")  # 2回目は変えない
    assert st.all(ws)["d/a.md"]["room_id"] == ROOM
    st.move(ws, "d", "e")
    assert list(st.all(ws)) == ["e/a.md"]
    # 読み直しても残る
    assert OriginStore(tmp_path / "origins.json").all(ws)["e/a.md"]["speaker"] == "nanakiba_iroha"
    st.drop(ws, "e")
    assert st.all(ws) == {}


async def test_gui_create_marks_origin_and_list_returns_it(kernel, paths):
    await server.dispatch(kernel, "workspace.create", {"room_id": ROOM, "path": "notes/n.md", "text": "hi"})
    (paths.workspace / "plain.txt").write_text("p", encoding="utf-8")
    res = await server.dispatch(kernel, "workspace.list", {})
    assert res["origins"]["notes/n.md"]["room_id"] == ROOM
    assert "plain.txt" not in res["origins"]
    await server.dispatch(kernel, "workspace.rename", {"old_path": "notes", "new_path": "memo"})
    res = await server.dispatch(kernel, "workspace.list", {})
    assert res["origins"]["memo/n.md"]["speaker"] == "user"


async def test_delete_goes_to_trash_and_restores(kernel, paths):
    ws = paths.workspace
    await server.dispatch(kernel, "workspace.create", {"room_id": ROOM, "path": "dir/a.txt", "text": "keep me"})
    res = await server.dispatch(kernel, "workspace.delete", {"path": "dir"})
    assert res["deleted"] and not (ws / "dir").exists()
    assert (paths.runtime / "trash" / res["trash_id"]).is_dir()
    back = await server.dispatch(kernel, "workspace.restore", {"trash_id": res["trash_id"]})
    assert back["path"] == "dir"
    assert (ws / "dir" / "a.txt").read_text(encoding="utf-8") == "keep me"
    assert kernel.origins.all(ws)["dir/a.txt"]["room_id"] == ROOM  # 作った会話窓も戻る
    with pytest.raises(ValueError):
        await server.dispatch(kernel, "workspace.restore", {"trash_id": "../etc"})


async def test_restore_refuses_to_overwrite(kernel, paths):
    (paths.workspace / "f.txt").write_text("old", encoding="utf-8")
    res = await server.dispatch(kernel, "workspace.delete", {"path": "f.txt"})
    (paths.workspace / "f.txt").write_text("new", encoding="utf-8")
    with pytest.raises(ValueError, match="already_exists"):
        await server.dispatch(kernel, "workspace.restore", {"trash_id": res["trash_id"]})


async def test_ai_tools_mark_origin_and_follow_moves(kernel, paths):
    char = kernel.registry.get("nanakiba_iroha")
    ws = paths.workspace
    tb = Toolbox(ToolContext(character=char, room_id=ROOM, workspace=ws, origins=kernel.origins))
    (ws / "old.txt").write_text("already here", encoding="utf-8")
    assert not (await tb.run(ToolCall("c1", "write_artifact", {"path": "new.md", "content": "x"}))).is_error
    assert not (await tb.run(ToolCall("c2", "write_artifact", {"path": "old.txt", "content": "y"}))).is_error
    got = kernel.origins.all(ws)
    assert got["new.md"]["speaker"] == "nanakiba_iroha" and "old.txt" not in got  # 書き換えただけでは付けない
    assert not (await tb.run(ToolCall("c3", "move_artifact", {"path": "new.md", "new_path": "d/moved.md"}))).is_error
    assert list(kernel.origins.all(ws)) == ["d/moved.md"]
    assert not (await tb.run(ToolCall("c4", "delete_artifact", {"path": "d/moved.md"}))).is_error
    assert kernel.origins.all(ws) == {}


def test_turn_changes_collects_created_and_removed(tmp_path: Path):
    store = changes.ChangeStore(tmp_path / "ch")
    ws = tmp_path / "ws"
    ws.mkdir()
    t = store.turn(ROOM, "t1", "nanakiba_iroha", ws)
    t.note("a.txt", None, b"x", "run_cmd")
    t.note("b.txt", b"y", None, "run_cmd")
    assert t.created == {"a.txt"} and t.removed == {"b.txt"}


def test_git_diff_head_vs_now(tmp_path: Path):
    git = ["git", "-c", "user.email=a@b", "-c", "user.name=t"]
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "a.py").write_text("one\n", encoding="utf-8")
    subprocess.run(git + ["add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(git + ["commit", "-qm", "init"], cwd=tmp_path, check=True)
    (tmp_path / "a.py").write_text("one\ntwo\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("new\n", encoding="utf-8")
    d = server._ws_git_diff(tmp_path, "a.py")
    assert d["before"] == "one\n" and d["after"] == "one\ntwo\n"
    d2 = server._ws_git_diff(tmp_path, "b.py")
    assert d2["before"] == "" and d2["created"] is True
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "c.txt").write_text("c", encoding="utf-8")
    st = server._ws_git_status(tmp_path)
    assert any(e["path"] == "sub/c.txt" for e in st["entries"])  # 新しいフォルダの中身も1つずつ


def _py(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


async def test_console_streams_chunks_before_the_end(kernel, paths):
    events = []
    kernel.subscribe(lambda ev, d: events.append((ev, dict(d))))
    cmd = _py("import time,sys; print('one', flush=True); time.sleep(0.6); print('two', flush=True)")
    task = asyncio.create_task(server._ws_exec(kernel, paths.workspace, cmd, room_id=ROOM, exec_id="e1"))
    await asyncio.sleep(0.45)
    chunks = [d["text"] for ev, d in events if ev == "console.chunk" and d["id"] == "e1"]
    assert "one" in "".join(chunks) and not task.done()  # 終わる前に1行目が届いている
    res = await task
    assert res["exit_code"] == 0 and "two" in res["stdout"]
    names = [ev for ev, _ in events if ev.startswith("console.")]
    assert names[0] == "console.start" and names[-1] == "console.output"


async def test_console_stop_kills_running_command(kernel, paths):
    cmd = _py("import time; time.sleep(30)")
    task = asyncio.create_task(server._ws_exec(kernel, paths.workspace, cmd, exec_id="e2"))
    await asyncio.sleep(0.4)
    assert (await server.dispatch(kernel, "workspace.exec_stop", {"id": "e2"}))["stopped"] is True
    res = await asyncio.wait_for(task, 5)
    assert res["stopped"] is True and res["exit_code"] == -1
    assert "e2" not in console.RUNNING


async def test_run_cmd_streams_to_console(kernel, paths):
    char = kernel.registry.get("nanakiba_iroha")
    events = []
    tb = Toolbox(ToolContext(character=char, room_id=ROOM, workspace=paths.workspace, run_cmd_policy="allow_all",
                             on_console=lambda ev, d: events.append((ev, d))))
    r = await tb.run(ToolCall("c1", "run_cmd", {"command": _py("print('hello')")}))
    assert not r.is_error and "hello" in r.content
    kinds = [ev for ev, _ in events]
    assert kinds[0] == "console.start" and kinds[-1] == "console.output" and "console.chunk" in kinds
    assert events[-1][1]["source"] == "agent" and events[-1][1]["speaker"] == "nanakiba_iroha"


def test_format_console_and_grep_attachments():
    c = _format_attachment({"kind": "console", "command": "npm test", "exit_code": 1, "cwd": ".",
                            "text": "fail\n```\nstill inside"})
    assert c.startswith("\n\n[💻 $ npm test · 1]")
    assert "\n````text\n" in c and c.endswith("\n````")  # 中の ``` で閉じない
    g = _format_attachment({"kind": "grep", "query": "needle", "truncated": True,
                            "hits": [{"path": "a.py", "line": 3, "text": "needle = 1"}]})
    assert g.startswith("\n\n[🔍 needle · 1+]") and "a.py:3: needle = 1" in g


async def test_ws_exec_is_not_blocking_other_rpcs(kernel, paths):
    """コンソールのコマンドが走っている間も、同じ接続でほかの操作（■など）が通る。"""
    from starlette.testclient import TestClient

    app = server.create_app(kernel)
    cmd = _py("import time; time.sleep(30)")
    with TestClient(app) as client, client.websocket_connect("/ws") as ws:
        ws.send_json({"id": 1, "cmd": "workspace.exec", "args": {"command": cmd, "id": "e3"}})
        for _ in range(50):
            if "e3" in console.RUNNING:
                break
            await asyncio.sleep(0.05)
        ws.send_json({"id": 2, "cmd": "workspace.exec_stop", "args": {"id": "e3"}})
        got = {}
        while 1 not in got or 2 not in got:
            msg = ws.receive_json()
            if msg.get("id") in (1, 2):
                got[msg["id"]] = msg
        assert got[2]["result"]["stopped"] is True
        assert got[1]["result"]["stopped"] is True


def test_git_diff_ignores_autocrlf_only_line_endings(tmp_path: Path):
    """HEAD は LF・手元は CRLF（Git for Windows の autocrlf）でも、全行が変わったように見せない。"""
    git = ["git", "-c", "user.email=a@b", "-c", "user.name=t", "-c", "core.autocrlf=false"]
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "a.py").write_bytes(b"one\n")
    subprocess.run(git + ["add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(git + ["commit", "-qm", "init"], cwd=tmp_path, check=True)
    (tmp_path / "a.py").write_bytes(b"one\r\ntwo\r\n")
    d = server._ws_git_diff(tmp_path, "a.py")
    assert d["before"] == "one\n" and d["after"] == "one\ntwo\n"
