"""v1.0 の積み残し：呼び方の切替（Stage A→B）と run_cmd の実行前確認。"""

import asyncio

from ttl import memory
from ttl.adapters import mock


def tool_names(kernel, key):
    return kernel.sessions[key].session


async def test_nickname_unlock_flow(kernel):
    iroha = kernel.registry.get("nanakiba_iroha")
    mock.SCRIPT.extend([
        {"tool": "propose_nickname", "args": {"nickname": "文ちゃん"}},
        "文ちゃん、って呼んでいい？",
    ])
    await kernel.post("dm:nanakiba_iroha", "文ちゃんって呼んで")
    await kernel.wait("dm:nanakiba_iroha")
    state = memory.load_state(iroha)
    assert state["pending_nickname"] == "文ちゃん" and state["private_mode_unlocked"] is False
    sess = kernel.sessions[("dm:nanakiba_iroha", "nanakiba_iroha", "chat")].session

    mock.SCRIPT.extend([{"tool": "confirm_nickname", "args": {"accepted": True}}, "やったぁ、文ちゃん♡"])
    await kernel.post("dm:nanakiba_iroha", "いいよ")
    await kernel.wait("dm:nanakiba_iroha")
    state = memory.load_state(iroha)
    # 対話モデルが口だけで済ませないよう、どちらもツールを必ず呼ばせている
    assert sess.forced == ["propose_nickname", "confirm_nickname"]
    assert state["private_mode_unlocked"] is True
    assert state["active_target_person"] == "文ちゃん"
    # 初期 0.12 ＋ 話しかけた2回ぶん（+0.01×2）＋ 解禁の +0.15
    assert abs(state["affection"] - 0.29) < 1e-6
    assert "pending_nickname" not in state
    assert (iroha.root / "long_term_memory" / "people" / "文ちゃん" / "profile.md").exists()
    # 解禁後はセッションを作り直し、呼び方ツールはもう出ない
    assert ("dm:nanakiba_iroha", "nanakiba_iroha", "chat") not in kernel.sessions
    mock.SCRIPT.append("なぁに？")
    await kernel.post("dm:nanakiba_iroha", "ねえ")
    await kernel.wait("dm:nanakiba_iroha")
    assert kernel.rooms.history("dm:nanakiba_iroha")[-2]["name"] == "文ちゃん"
    assert not kernel._nickname_tools(kernel.rooms.get("dm:nanakiba_iroha"), iroha)


async def test_nickname_declined_and_clamped(kernel):
    iroha = kernel.registry.get("nanakiba_iroha")
    memory.propose_nickname(iroha, "../../x")
    assert memory.load_state(iroha)["pending_nickname"] == "x"
    memory.confirm_nickname(iroha, False)
    state = memory.load_state(iroha)
    assert state["private_mode_unlocked"] is False and "pending_nickname" not in state


async def test_nickname_tools_not_in_group(kernel):
    kernel.rooms.create_group("dev", "開発会議", ["nanakiba_iroha"])
    iroha = kernel.registry.get("nanakiba_iroha")
    assert not kernel._nickname_tools(kernel.rooms.get("dev"), iroha)
    assert kernel._nickname_tools(kernel.rooms.get("dm:nanakiba_iroha"), iroha)


async def _run_cmd_with_answer(kernel, paths, answer, command="echo hi > out.txt"):
    kernel.settings.set("tools.run_cmd.policy", "ask")
    kernel.rooms.create_group("work", "作業部屋", ["nanakiba_iroha"], purpose="work")
    asked = []

    def listener(ev, data):
        if ev == "approval.request":
            asked.append(data)
            if answer is not None:
                asyncio.get_running_loop().call_soon(kernel.resolve_approval, data["request_id"], answer)

    kernel.subscribe(listener)
    mock.SCRIPT.extend([{"tool": "run_cmd", "args": {"command": command}}, "やったよ"])
    await kernel.post("work", "out.txt 作って")
    await kernel.wait("work")
    sess = kernel.sessions[("work", "nanakiba_iroha", "work")].session
    return asked, sess.received[-1]


async def test_run_cmd_ask_approved(kernel, paths):
    asked, result = await _run_cmd_with_answer(kernel, paths, True)
    assert asked[0]["command"] == "echo hi > out.txt" and asked[0]["speaker_name"] == "虹牙 いろは"
    assert (paths.workspace / "out.txt").exists() and "exit=0" in result


async def test_run_cmd_ask_denied(kernel, paths):
    asked, result = await _run_cmd_with_answer(kernel, paths, False)
    assert asked and not (paths.workspace / "out.txt").exists()
    assert "断った" in result


async def test_run_cmd_ask_timeout_denies(kernel, paths):
    kernel.settings.set("tools.run_cmd.ask_timeout_sec", 0.1)
    asked, result = await _run_cmd_with_answer(kernel, paths, None)
    assert asked and not (paths.workspace / "out.txt").exists()
    assert "M180" in paths.issue_log.read_text(encoding="utf-8")


async def test_run_cmd_ask_skips_allowlisted(kernel, paths):
    kernel.settings.set("tools.run_cmd.allowlist", ["mkdir"])
    asked, result = await _run_cmd_with_answer(kernel, paths, None, command="mkdir out.txt")
    assert asked == [] and (paths.workspace / "out.txt").exists()


async def test_run_cmd_allowlist_still_asks_for_redirect(kernel, paths):
    # 一覧にある名前でも、つなぎ・リダイレクトが入っていたら聞く
    kernel.settings.set("tools.run_cmd.allowlist", ["echo"])
    asked, result = await _run_cmd_with_answer(kernel, paths, False)
    assert len(asked) == 1 and not (paths.workspace / "out.txt").exists()


def test_nickname_request_and_answer_detection():
    assert memory.looks_like_nickname_request("文豪って呼んで")
    assert memory.looks_like_nickname_request("俺の名前は文豪だよ")
    assert not memory.looks_like_nickname_request("名前で呼んでほしい")  # 名前が無いので縛らない
    assert not memory.looks_like_nickname_request("今日は眠い")
    assert memory.looks_like_nickname_answer("うん、それでいい")
    assert memory.looks_like_nickname_answer("違う、文豪先生で")
    assert not memory.looks_like_nickname_answer("今日の天気は？")
