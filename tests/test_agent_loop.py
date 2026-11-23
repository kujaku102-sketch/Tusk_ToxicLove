"""Agent ループの切替（2026-11-19）：/work・ツールの範囲・往復の上限・読むだけコマンド・■ でコマンドも止める。"""

import asyncio
import os
import sys

from ttl import errors
from ttl.adapters import mock
from ttl.tools import Toolbox


async def test_work_command_in_chat_room_is_one_shot(kernel):
    mock.SCRIPT.extend(["作業するね。", "うん、雑談ね。"])
    await kernel.post("dm:nanakiba_iroha", "/work これ直して")
    await kernel.wait("dm:nanakiba_iroha")
    assert ("dm:nanakiba_iroha", "nanakiba_iroha", "work") in kernel.sessions
    assert kernel.rooms.history("dm:nanakiba_iroha")[0]["text"] == "これ直して"
    await kernel.post("dm:nanakiba_iroha", "ねえ")
    await kernel.wait("dm:nanakiba_iroha")
    assert ("dm:nanakiba_iroha", "nanakiba_iroha", "chat") in kernel.sessions  # 次の発言は対話に戻る


def test_chat_and_work_get_same_tools(kernel):
    """雑談と作業の違いはモデルの強さだけ。ツールは同じ（2026-11-19 文豪）。"""
    room = kernel.rooms.get("dm:nanakiba_iroha")
    from ttl.kernel import Turn

    box = kernel._toolbox(Turn(room=room, start_index=0), kernel.registry.get("nanakiba_iroha"))
    chat = {s.name for s in box.specs_for("chat")}
    assert chat == {s.name for s in box.specs_for("work")}
    assert {"write_artifact", "edit_artifact", "run_cmd", "open_in_artifact", "web_search", "read_memory"} <= chat
    assert kernel._max_steps("chat") == kernel._max_steps("work") == 24


async def test_chat_model_can_write_artifact(kernel, paths):
    mock.SCRIPT.extend([{"tool": "write_artifact", "args": {"path": "memo.md", "content": "hi\n"}}, "書いといた♡"])
    await kernel.post("dm:nanakiba_iroha", "メモ作って")
    await kernel.wait("dm:nanakiba_iroha")
    assert (paths.workspace / "memo.md").read_text() == "hi\n"
    sess = kernel.sessions[("dm:nanakiba_iroha", "nanakiba_iroha", "chat")].session
    assert sess.spec.model == "gemini-3.5-flash-lite"  # モデルは対話のまま


async def test_chat_step_limit_still_answers(kernel):
    kernel.settings.set("agent.max_steps.chat", 2)
    call = {"tool": "read_memory", "args": {"file_path": "focus_cache/current_focus.md"}}
    mock.SCRIPT.extend([call, call, call, "思い出したよ。"])
    await kernel.post("dm:nanakiba_iroha", "前の話覚えてる？")
    await kernel.wait("dm:nanakiba_iroha")
    hist = kernel.rooms.history("dm:nanakiba_iroha")
    assert hist[-1]["text"] == "思い出したよ。"  # 上限に着いても返事は消えない
    sess = kernel.sessions[("dm:nanakiba_iroha", "nanakiba_iroha", "chat")].session
    assert "上限" in sess.received[-1]
    assert sum("上限" in r for r in sess.received) == 1


async def test_step_limit_gives_up_if_model_keeps_calling(kernel):
    kernel.settings.set("agent.max_steps.chat", 1)
    call = {"tool": "read_memory", "args": {"file_path": "focus_cache/current_focus.md"}}
    mock.SCRIPT.extend([call] * 5)
    await kernel.post("dm:nanakiba_iroha", "ねえ")
    await kernel.wait("dm:nanakiba_iroha")
    sess = kernel.sessions[("dm:nanakiba_iroha", "nanakiba_iroha", "chat")].session
    assert sum("上限" in r for r in sess.received) == 2
    mock.SCRIPT.clear()


def test_read_only_commands():
    ok = ["ls -la", "cat README.md", "git status", "git diff HEAD~1", "git log --oneline -5", "grep -n foo a.py",
          "type src\\a.txt", "dir"]
    ng = ["rm -rf x", "cat a; rm b", "ls && rm b", "cat a > b", "echo $(rm b)", "git push", "git branch -D x",
          "git diff --output=x", "python -c 'print(1)'", "ls | sh", ""]
    assert all(Toolbox.is_read_only(c) for c in ok), [c for c in ok if not Toolbox.is_read_only(c)]
    assert not any(Toolbox.is_read_only(c) for c in ng), [c for c in ng if Toolbox.is_read_only(c)]


async def test_ask_lets_read_only_through(kernel, paths):
    kernel.settings.set("tools.run_cmd.policy", "ask")
    asked = []
    kernel.subscribe(lambda ev, d: asked.append(d) if ev == "approval.request" else None)
    (paths.workspace / "a.txt").write_text("hi", encoding="utf-8")
    cmd = "dir" if os.name == "nt" else "ls"
    mock.SCRIPT.extend([{"tool": "run_cmd", "args": {"command": cmd}}, "見たよ。"])
    await kernel.post("dm:nanakiba_iroha", "/work 中身見て")
    await kernel.wait("dm:nanakiba_iroha")
    sess = kernel.sessions[("dm:nanakiba_iroha", "nanakiba_iroha", "work")].session
    assert asked == [] and "a.txt" in sess.received[-1]


async def test_cancel_kills_running_command(kernel, paths):
    kernel.settings.set("tools.run_cmd.policy", "allow_all")  # 確認の窓で止まらず、コマンドが走る状態で ■ を押す
    marker = paths.workspace / "done.txt"
    cmd = f'"{sys.executable}" -c "import time,pathlib; time.sleep(3); pathlib.Path(\\"done.txt\\").write_text(\\"x\\")"'
    mock.SCRIPT.extend([{"tool": "run_cmd", "args": {"command": cmd}}])
    await kernel.post("dm:nanakiba_iroha", "/work 長いの回して")
    await asyncio.sleep(0.5)
    assert await kernel.cancel("dm:nanakiba_iroha")
    await asyncio.sleep(3.5)
    assert not marker.exists()  # ■ で待つのをやめただけでなく、コマンドも止まっている



def test_old_saved_default_steps_are_upgraded(tmp_path):
    import json

    from ttl.settings import Settings

    f = tmp_path / "settings.json"
    f.write_text(json.dumps({"agent": {"max_steps": {"chat": 3, "work": 24}}}), encoding="utf-8")
    assert Settings(f).get("agent.max_steps.chat") == 24
    f.write_text(json.dumps({"agent": {"max_steps": {"chat": 5, "work": 24}}}), encoding="utf-8")
    assert Settings(f).get("agent.max_steps.chat") == 5  # 自分で変えた値はそのまま


class _FakeModels:
    def __init__(self, sink):
        self.sink = sink

    async def generate_content(self, model, contents, config):
        from types import SimpleNamespace as NS

        self.sink.append((model, contents, config))
        part = NS(inline_data=NS(data=b"\x89PNG fake", mime_type="image/png"), text=None)
        return NS(candidates=[NS(content=NS(parts=[part]))])


async def test_generate_image_calls_dedicated_model_from_chat(kernel, paths, monkeypatch):
    """画像生成は会話モデルに関係なく専用の画像モデルを呼ぶ。雑談（flash-lite）からでも使える。"""
    from types import SimpleNamespace as NS

    import google.genai as genai

    calls = []
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(genai, "Client", lambda api_key=None: NS(aio=NS(models=_FakeModels(calls))))
    opened = []
    kernel.subscribe(lambda ev, d: opened.append(d) if ev == "artifact.open" else None)
    mock.SCRIPT.extend([{"tool": "generate_image", "args": {"prompt": "猫", "path": "art/cat.png"}}, "描けたよ♡"])
    await kernel.post("dm:nanakiba_iroha", "猫の絵描いて")
    await kernel.wait("dm:nanakiba_iroha")
    sess = kernel.sessions[("dm:nanakiba_iroha", "nanakiba_iroha", "chat")].session
    assert sess.forced[-1] == "generate_image"  # 口だけで断らないよう必ず呼ばせる
    assert calls and calls[0][0] == "gemini-3.1-flash-image"  # 会話モデルとは別の画像モデル
    assert (paths.workspace / "art" / "cat.png").read_bytes() == b"\x89PNG fake"
    assert opened and opened[0]["path"] == "art/cat.png"
    assert "画像 1 枚" in sess.received[-1]  # 描いた画像はキャラにも見える


async def test_generate_image_without_key_is_tool_error(kernel, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    from ttl.adapters import ToolCall
    from ttl.kernel import Turn

    box = kernel._toolbox(Turn(room=kernel.rooms.get("dm:nanakiba_iroha"), start_index=0),
                          kernel.registry.get("nanakiba_iroha"))
    r = await box.run(ToolCall("1", "generate_image", {"prompt": "x"}))
    assert r.is_error and "GEMINI_API_KEY" in r.content
