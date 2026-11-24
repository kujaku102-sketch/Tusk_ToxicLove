"""裏のIDE機能・起動最適化（docs/IDE_BACKLOG_AND_PERF.md）のテスト。"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ttl import changes, server
from ttl.adapters import ToolCall
from ttl.tools import ToolContext, Toolbox


def test_ws_list_prunes_skip_dirs(tmp_path: Path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("print(1)\n", encoding="utf-8")
    for skip in ("target", "node_modules", ".venv", "__pycache__", ".git"):
        d = tmp_path / skip
        d.mkdir()
        (d / "noise.txt").write_text("junk", encoding="utf-8")

    res = server._ws_list(tmp_path)
    paths = [f["path"] for f in res["files"]]
    assert paths == ["src/main.py"]
    assert res["truncated"] is False


def test_ws_crud_create_mkdir_rename_delete(tmp_path: Path):
    created = server._ws_create(tmp_path, "notes/a.md", "hello")
    assert created["path"] == "notes/a.md"
    with pytest.raises(ValueError, match="already_exists"):
        server._ws_create(tmp_path, "notes/a.md", "dup")

    mk = server._ws_mkdir(tmp_path, "sub/dir")
    assert mk["path"] == "sub/dir" and (tmp_path / "sub" / "dir").is_dir()

    ren = server._ws_rename(tmp_path, "notes/a.md", "sub/dir/b.md")
    assert ren["new_path"] == "sub/dir/b.md"
    assert not (tmp_path / "notes" / "a.md").exists()
    assert (tmp_path / "sub" / "dir" / "b.md").read_text(encoding="utf-8") == "hello"

    deleted = server._ws_delete(tmp_path, "sub/dir/b.md")
    assert deleted["deleted"] is True
    assert not (tmp_path / "sub" / "dir" / "b.md").exists()

    with pytest.raises(ValueError, match="cannot_delete_root"):
        server._ws_delete(tmp_path, ".")


def test_ws_search_skips_build_and_secret_files(tmp_path: Path):
    (tmp_path / "app.py").write_text("alpha = 1\ntarget_needle = 42\n", encoding="utf-8")
    (tmp_path / ".env").write_text("target_needle=SECRET_KEY\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "pkg.js").write_text("target_needle\n", encoding="utf-8")

    res = server._ws_search(tmp_path, "target_needle")
    assert len(res["hits"]) == 1
    assert res["hits"][0]["path"] == "app.py"
    assert res["hits"][0]["line"] == 2


def test_ws_git_status_handles_non_repo_and_repo(tmp_path: Path):
    r0 = server._ws_git_status(tmp_path)
    assert r0["is_repo"] is False

    subprocess.run(["git", "init"], cwd=str(tmp_path), check=True, capture_output=True)
    (tmp_path / "hello.txt").write_text("hi\n", encoding="utf-8")
    r1 = server._ws_git_status(tmp_path)
    assert r1["is_repo"] is True
    assert any(e["path"] == "hello.txt" for e in r1["entries"])


async def test_ws_exec_emits_console_output(kernel, paths):
    events = []
    kernel.subscribe(lambda ev, d: events.append((ev, d)))
    res = await server._ws_exec(kernel, paths.workspace, "echo ttl_console_ok", room_id="dm:nanakiba_iroha")
    assert res["exit_code"] == 0
    assert "ttl_console_ok" in res["stdout"]
    assert any(ev == "console.output" and d["source"] == "user" for ev, d in events)


async def test_tools_delete_and_move_artifact_with_change_tracking(kernel, paths):
    char = kernel.registry.get("nanakiba_iroha")
    assert char is not None
    ws = paths.workspace
    (ws / "orig.txt").write_text("important", encoding="utf-8")

    store = changes.ChangeStore(paths.runtime / "changes_test")
    tb = Toolbox(ToolContext(character=char, room_id="dm:nanakiba_iroha", workspace=ws))
    tb.changes = store.turn("dm:nanakiba_iroha", "turn-1", char.character_id, ws)

    r_move = await tb.run(ToolCall("c1", "move_artifact", {"path": "orig.txt", "new_path": "moved.txt"}))
    assert not r_move.is_error
    assert not (ws / "orig.txt").exists()
    assert (ws / "moved.txt").read_text(encoding="utf-8") == "important"

    r_del = await tb.run(ToolCall("c2", "delete_artifact", {"path": "moved.txt"}))
    assert not r_del.is_error
    assert not (ws / "moved.txt").exists()

    # Reverting the turn restores orig.txt!
    store.revert("turn-1")
    assert (ws / "orig.txt").read_text(encoding="utf-8") == "important"
    assert not (ws / "moved.txt").exists()
