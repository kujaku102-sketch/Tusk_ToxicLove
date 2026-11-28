"""Phase 3 IDE 割り切り（AI 編集の事前承認 diff ゲート）のテスト。"""

from __future__ import annotations

from pathlib import Path

from ttl.adapters import ToolCall
from ttl.tools import ToolContext, Toolbox


def _box(kernel, ws: Path, *, policy: str, approval_cb):
    char = kernel.registry.get("nanakiba_iroha")
    assert char is not None
    ctx = ToolContext(
        character=char,
        room_id="dm:nanakiba_iroha",
        workspace=ws,
        write_policy=policy,
        request_approval=approval_cb,
    )
    return Toolbox(ctx)


async def test_write_policy_auto_skips_approval(kernel, tmp_path):
    called: list[dict] = []

    async def ask(payload):
        called.append(payload)
        return False

    box = _box(kernel, tmp_path, policy="auto", approval_cb=ask)
    res = await box.run(ToolCall("c1", "write_artifact", {"path": "a.txt", "content": "hello\n"}))
    assert not res.is_error
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "hello\n"
    assert not called


async def test_write_policy_ask_shows_diff_and_blocks_on_deny(kernel, tmp_path):
    seen: list[dict] = []
    decision = {"ok": False}

    async def ask(payload):
        seen.append(payload)
        return decision["ok"]

    box = _box(kernel, tmp_path, policy="ask", approval_cb=ask)
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")

    # 却下時はファイルが書き換わらない
    r_deny = await box.run(ToolCall("c1", "edit_artifact", {"path": "app.py", "old": "x = 1", "new": "x = 2"}))
    assert r_deny.is_error and "却下" in r_deny.content
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "x = 1\n"
    assert seen and seen[-1]["tool"] == "edit_artifact" and "-x = 1" in seen[-1]["diff"] and "+x = 2" in seen[-1]["diff"]

    # 承認時は反映される
    decision["ok"] = True
    r_ok = await box.run(ToolCall("c2", "edit_artifact", {"path": "app.py", "old": "x = 1", "new": "x = 2"}))
    assert not r_ok.is_error
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "x = 2\n"

    # 削除も却下時はファイルが残る
    decision["ok"] = False
    r_del = await box.run(ToolCall("c3", "delete_artifact", {"path": "app.py"}))
    assert r_del.is_error and (tmp_path / "app.py").is_file()
