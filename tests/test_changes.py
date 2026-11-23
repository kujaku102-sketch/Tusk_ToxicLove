"""AI が書き換えたファイルの控え（発言ごと）：差分・戻す・戻したのを取り消す・あとで変わった時は止める。"""

import sys

from ttl import cli
from ttl.adapters import mock
from ttl.server import dispatch

ROOM = "dm:nanakiba_iroha"


async def _say(kernel, *script, text="やって"):
    mock.SCRIPT.extend(script)
    await kernel.post(ROOM, text)
    await kernel.wait(ROOM)
    return kernel.rooms.history(ROOM)[-1]


async def test_write_and_edit_are_kept_per_turn(kernel, paths):
    (paths.workspace / "a.txt").write_text("one\ntwo\n", encoding="utf-8")
    msg = await _say(kernel,
                     {"tool": "edit_artifact", "args": {"path": "a.txt", "old": "two", "new": "TWO"}},
                     {"tool": "edit_artifact", "args": {"path": "a.txt", "old": "one", "new": "ONE"}},
                     {"tool": "write_artifact", "args": {"path": "new/b.md", "content": "hi\n"}},
                     "直した")
    tid = msg["turn_id"]
    rows = await dispatch(kernel, "changes.list", {"room_id": ROOM})
    assert [r["turn_id"] for r in rows] == [tid]
    files = {f["path"]: f for f in rows[0]["files"]}
    assert files["a.txt"]["plus"] == 2 and files["a.txt"]["minus"] == 2 and files["a.txt"]["state"] == "applied"
    assert files["new/b.md"]["created"]
    d = await dispatch(kernel, "changes.show", {"turn_id": tid, "path": "a.txt"})
    assert d["before"].replace("\r\n", "\n") == "one\ntwo\n" and d["after"].replace("\r\n", "\n") == "ONE\nTWO\n"  # 同じ発言で2回変えても前は最初のまま

    res = await dispatch(kernel, "changes.revert", {"turn_id": tid})
    assert sorted(res["done"]) == ["a.txt", "new/b.md"] and not res["conflicts"]
    assert (paths.workspace / "a.txt").read_text(encoding="utf-8") == "one\ntwo\n"
    assert not (paths.workspace / "new" / "b.md").exists()  # その発言で作ったファイルは消える
    rows = await dispatch(kernel, "changes.list", {"room_id": ROOM})
    assert rows[0]["reverted"] and {f["state"] for f in rows[0]["files"]} == {"reverted"}

    res = await dispatch(kernel, "changes.revert", {"turn_id": tid, "undo": True})
    assert sorted(res["done"]) == ["a.txt", "new/b.md"]
    assert (paths.workspace / "a.txt").read_text(encoding="utf-8") == "ONE\nTWO\n"
    assert (paths.workspace / "new" / "b.md").read_text(encoding="utf-8") == "hi\n"
    assert not (await dispatch(kernel, "changes.list", {"room_id": ROOM}))[0]["reverted"]


async def test_changed_later_is_not_overwritten_without_force(kernel, paths):
    msg = await _say(kernel, {"tool": "write_artifact", "args": {"path": "c.txt", "content": "ai\n"}}, "書いた")
    (paths.workspace / "c.txt").write_text("me\n", encoding="utf-8")  # あとでユーザーが直した
    rows = await dispatch(kernel, "changes.list", {"room_id": ROOM})
    assert rows[0]["files"][0]["state"] == "changed"
    res = await dispatch(kernel, "changes.revert", {"turn_id": msg["turn_id"]})
    assert res == {"turn_id": msg["turn_id"], "done": [], "conflicts": ["c.txt"]}
    assert (paths.workspace / "c.txt").read_text(encoding="utf-8") == "me\n"
    res = await dispatch(kernel, "changes.revert", {"turn_id": msg["turn_id"], "force": True})
    assert res["done"] == ["c.txt"] and not (paths.workspace / "c.txt").exists()


async def test_failed_tool_and_silent_turn(kernel, paths):
    # 失敗したツールは控えない。ファイルだけ書いて黙った発言も履歴に残る（差分を出せるように）
    msg = await _say(kernel,
                     {"tool": "edit_artifact", "args": {"path": "nope.txt", "old": "a", "new": "b"}},
                     {"tool": "write_artifact", "args": {"path": "../out.txt", "content": "x"}},
                     {"tool": "write_artifact", "args": {"path": "s.txt", "content": "x"}},
                     "")
    assert msg["kind"] == "char" and msg["text"] == "" and msg["turn_id"]
    rows = await dispatch(kernel, "changes.list", {"room_id": ROOM})
    assert [f["path"] for f in rows[0]["files"]] == ["s.txt"]


async def test_run_cmd_changes_are_picked_up(kernel, paths):
    kernel.settings.set("tools.run_cmd.policy", "allow_all")  # 聞かずに走らせる（既定が ask でも）
    (paths.workspace / "keep.txt").write_text("k\n", encoding="utf-8")
    (paths.workspace / "gone.txt").write_text("bye\n", encoding="utf-8")
    script = ("import pathlib; p=pathlib.Path('.'); (p/'keep.txt').write_text('K\\n'); "
              "(p/'gone.txt').unlink(); (p/'made.txt').write_text('m\\n')")
    cmd = f'"{sys.executable}" -c "{script}"'
    msg = await _say(kernel, {"tool": "run_cmd", "args": {"command": cmd}}, "やった")
    rows = await dispatch(kernel, "changes.list", {"room_id": ROOM})
    files = {f["path"]: f for f in rows[0]["files"]}
    assert set(files) == {"keep.txt", "gone.txt", "made.txt"}
    assert files["gone.txt"]["deleted"] and files["made.txt"]["created"]
    assert all(f["how"] == ["run_cmd"] for f in files.values())
    await dispatch(kernel, "changes.revert", {"turn_id": msg["turn_id"]})
    assert (paths.workspace / "keep.txt").read_text(encoding="utf-8") == "k\n"
    assert (paths.workspace / "gone.txt").read_text(encoding="utf-8") == "bye\n"
    assert not (paths.workspace / "made.txt").exists()


async def test_revert_one_file_and_too_big(kernel, paths):
    kernel.changes.max_file_bytes = 10
    msg = await _say(kernel,
                     {"tool": "write_artifact", "args": {"path": "small.txt", "content": "s"}},
                     {"tool": "write_artifact", "args": {"path": "big.txt", "content": "x" * 50}},
                     {"tool": "write_artifact", "args": {"path": "other.txt", "content": "o"}},
                     "書いた")
    rows = await dispatch(kernel, "changes.list", {"room_id": ROOM})
    files = {f["path"]: f for f in rows[0]["files"]}
    assert files["big.txt"]["state"] == "skipped"
    res = await dispatch(kernel, "changes.revert", {"turn_id": msg["turn_id"], "paths": ["small.txt"]})
    assert res["done"] == ["small.txt"]
    assert (paths.workspace / "other.txt").exists() and (paths.workspace / "big.txt").exists()
    assert "M340" in paths.issue_log.read_text(encoding="utf-8")


async def test_prune_keeps_last_turns(kernel, paths):
    kernel.changes.keep_turns = 2
    for i in range(4):
        await _say(kernel, {"tool": "write_artifact", "args": {"path": "p.txt", "content": str(i)}}, "ok")
    assert len(await dispatch(kernel, "changes.list", {"room_id": ROOM})) == 2
    blobs = {b.name for b in kernel.changes.blobs_dir.iterdir()}
    assert len(blobs) <= 3  # 残った2発言の前後（1→2→3）だけ


async def test_cli_changes(kernel, paths, capsys, monkeypatch):
    monkeypatch.setenv("TTL_HOME", str(paths.user_data))
    monkeypatch.setenv("TTL_WORKSPACE", str(paths.workspace))
    msg = await _say(kernel, {"tool": "write_artifact", "args": {"path": "z.txt", "content": "z\n"}}, "ok")
    assert cli.main(["changes"]) == 0
    assert msg["turn_id"] in capsys.readouterr().out
    assert cli.main(["changes", "show", msg["turn_id"]]) == 0
    assert "+z" in capsys.readouterr().out
    assert cli.main(["changes", "revert", msg["turn_id"]]) == 0
    assert not (paths.workspace / "z.txt").exists()
    assert cli.main(["changes", "undo", msg["turn_id"]]) == 0
    assert (paths.workspace / "z.txt").exists()
