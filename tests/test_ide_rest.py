"""IDE の残り：全文検索（ripgrep・打ち直しで前を捨てる）とコンソールの標準入力。"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from ttl import console, server

RG = shutil.which("rg")
ENGINES = [pytest.param(None, id="walk"),
           pytest.param(RG, id="rg", marks=pytest.mark.skipif(not RG, reason="ripgrep が無い"))]


def _py(code: str) -> str:
    return subprocess.list2cmdline([sys.executable, "-c", code])


def _tree(root: Path) -> None:
    (root / "app.py").write_text("alpha = 1\nTarget_Needle = 42\n", encoding="utf-8")
    (root / "b.md").write_text("no\nnope target_needle here\n", encoding="utf-8")
    (root / ".env").write_text("target_needle=SECRET\n", encoding="utf-8")
    (root / ".env.local").write_text("target_needle=SECRET\n", encoding="utf-8")
    (root / "key.pem").write_text("target_needle\n", encoding="utf-8")
    for d in ("node_modules", "secrets", ".git", "sub/build"):
        (root / d).mkdir(parents=True)
        (root / d / "x.txt").write_text("target_needle\n", encoding="utf-8")
    (root / ".hidden.txt").write_text("target_needle\n", encoding="utf-8")
    (root / ".gitignore").write_text("ignored.txt\n", encoding="utf-8")
    (root / "ignored.txt").write_text("target_needle\n", encoding="utf-8")


@pytest.mark.parametrize("rg", ENGINES)
def test_search_same_range_with_or_without_rg(tmp_path: Path, rg):
    _tree(tmp_path)
    res = server._ws_search(tmp_path, "target_needle", rg=rg)
    got = [(h["path"], h["line"]) for h in res["hits"]]
    # .gitignore は見ない・隠しファイルも探す・秘密とビルド物は出さない
    assert got == [(".hidden.txt", 1), ("app.py", 2), ("b.md", 2), ("ignored.txt", 1)]
    assert res["truncated"] is False and "cancelled" not in res


@pytest.mark.parametrize("rg", ENGINES)
def test_search_caps_hits(tmp_path: Path, rg):
    (tmp_path / "a.txt").write_text("hit\n" * 50, encoding="utf-8")
    res = server._ws_search(tmp_path, "hit", 10, rg=rg)
    assert len(res["hits"]) == 10 and res["truncated"] is True


def test_search_falls_back_when_rg_is_broken(tmp_path: Path):
    _tree(tmp_path)
    res = server._ws_search(tmp_path, "target_needle", rg=str(tmp_path / "no-such-rg"))
    assert len(res["hits"]) == 4


@pytest.mark.parametrize("rg", ENGINES)
def test_new_search_cancels_the_old_one(tmp_path: Path, rg, monkeypatch):
    for i in range(30):
        (tmp_path / f"f{i:02}.txt").write_text("needle\n", encoding="utf-8")
    real = server._search_ok
    seen = []

    def slow_ok(rel):
        seen.append(rel)
        if len(seen) == 3:  # 3件目を見ているところで、打ち直した検索が来る
            server._search_begin(tmp_path.resolve())
        return real(rel)

    monkeypatch.setattr(server, "_search_ok", slow_ok)
    if rg is None:  # 自前のほうはファイルごとに番号を見る
        real_text = server._is_text

        def slow_text(p):
            seen.append(p)
            if len(seen) == 3:
                server._search_begin(tmp_path.resolve())
            return real_text(p)

        monkeypatch.setattr(server, "_is_text", slow_text)
    res = server._ws_search(tmp_path, "needle", rg=rg)
    assert res.get("cancelled") is True and res["hits"] == []
    assert len(seen) < 30  # 最後まで読まずにやめている


async def test_search_runs_in_background_on_ws(kernel, paths):
    assert "workspace.search" in server.BACKGROUND_CMDS


async def test_console_stdin_answers_a_prompt(kernel, paths):
    events = []
    kernel.subscribe(lambda ev, d: events.append((ev, d)))
    cmd = _py("name = input('name? '); print('hi ' + name); import sys; print('rest=' + sys.stdin.read().strip())")
    task = asyncio.create_task(server._ws_exec(kernel, paths.workspace, cmd, exec_id="in1"))
    for _ in range(100):
        await asyncio.sleep(0.05)
        if "in1" in console.RUNNING:
            break
    start = next(d for ev, d in events if ev == "console.start")
    assert start["stdin"] is True
    assert (await server.dispatch(kernel, "workspace.exec_input", {"id": "in1", "text": "いろは\n"}))["ok"] is True
    assert (await server.dispatch(kernel, "workspace.exec_input", {"id": "in1", "text": "more\n", "eof": True}))["ok"]
    res = await asyncio.wait_for(task, 10)
    assert res["exit_code"] == 0
    assert "hi いろは" in res["stdout"] and "rest=more" in res["stdout"]
    # 終わったものには渡せない
    assert (await server.dispatch(kernel, "workspace.exec_input", {"id": "in1", "text": "x"}))["ok"] is False


def test_agent_run_cmd_has_no_stdin(tmp_path: Path):
    proc = console.popen(_py("import sys; print(repr(sys.stdin.read()))"), str(tmp_path), dict(__import__("os").environ))
    out, _ = proc.communicate(timeout=10)
    assert proc.stdin is None and b"''" in out
