"""ToxicPipes をカーネルにつないだ所（全メモ・remember・しおり・read_memory・蒸留）。"""

import json

from ttl import distill as distill_mod
from ttl import memory
from ttl.adapters import mock

DM = "dm:nanakiba_iroha"
DISTILL_REPLY = json.dumps({"diary": "金曜の配信を約束した。", "current_focus": "# 現在のフォーカス\n\n- 金曜は配信\n"},
                           ensure_ascii=False)


def _iroha(kernel):
    return kernel.registry.get("nanakiba_iroha")


def _received(kernel, room_id, kind="chat"):
    return kernel.sessions[(room_id, "nanakiba_iroha", kind)].session.received


def _add_secret_route(kernel):
    """テスト用に PRIVATE_CORE の記憶を1つ足す（いろは本体の記憶には無い）。"""
    iroha = _iroha(kernel)
    (iroha.root / "long_term_memory" / "secret.md").write_text("# ひみつ\n\nないしょの話\n", encoding="utf-8")
    data = json.loads(iroha.routes_file.read_text(encoding="utf-8"))
    data["routes"].append({"file": "long_term_memory/secret.md", "keywords": ["ないしょ"], "scope": "PRIVATE_CORE"})
    iroha.routes_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


async def test_auto_log_writes_every_utterance_to_dm_md(kernel):
    mock.SCRIPT.append("おはきば〜♡")
    await kernel.post(DM, "おはよ\n今日もよろしく")
    await kernel.wait(DM)
    iroha = _iroha(kernel)
    text = (iroha.sessions_dir / "dm.md").read_text(encoding="utf-8")
    assert memory.BUFFER_MARK in text  # 見出しは手元メモのテンプレート（蒸留が読める）
    assert "### [" in text and "turn=1" in text
    assert "**: おはよ / 今日もよろしく\n" in text  # 改行は「 / 」でつないで1行に
    assert "- **いろは**: おはきば〜♡" in text


async def test_remember_pins_to_clipboard(kernel):
    mock.SCRIPT.extend([{"tool": "remember", "args": {"text": "金曜は配信", "tag": "promise", "priority": "high"}},
                        "覚えた！"])
    await kernel.post(DM, "金曜は配信って覚えといて")
    await kernel.wait(DM)
    entries = memory.clipboard_entries(_iroha(kernel))
    assert len(entries) == 1 and "`[high][promise]` 金曜は配信" in entries[0]
    assert "ピン留めした" in _received(kernel, DM)[-1]


async def test_clipboard_goes_into_next_session_context(kernel):
    iroha = _iroha(kernel)
    kernel.pipes_for(iroha, DM).clip_remember("ジーグの話は日曜にする", tag="promise")
    mock.SCRIPT.append("うん")
    await kernel.post(DM, "やっほ")
    await kernel.wait(DM)
    system = kernel.sessions[(DM, "nanakiba_iroha", "chat")].session.spec.system_context
    assert "ジーグの話は日曜にする" in system and "read_memory" in system


async def test_bookmark_hint_goes_before_the_message(kernel):
    mock.SCRIPT.append("ぷるり区民のみんな、こんきば〜")
    await kernel.post(DM, "ぷるり区民って誰のこと？")
    await kernel.wait(DM)
    prompt = _received(kernel, DM)[0]
    assert prompt.startswith("[記憶のしおり候補")
    assert "long_term_memory/people/ぷるり区民/profile_and_banter.md (L" in prompt
    assert prompt.rstrip().endswith("ぷるり区民って誰のこと？")
    # 資料を丸ごと入れるのはやめた
    assert "参考資料" not in prompt


async def test_read_memory_tool_reads_lines(kernel):
    mock.SCRIPT.extend([{"tool": "read_memory",
                         "args": {"path": "long_term_memory/people/ぷるり区民/profile_and_banter.md",
                                  "start_line": 1, "end_line": 3}}, "読んだ"])
    await kernel.post(DM, "区民のこと思い出して")
    await kernel.wait(DM)
    result = _received(kernel, DM)[-1]
    assert result.startswith("[read_memory] long_term_memory/people/ぷるり区民/profile_and_banter.md（L1-L3 / 全")
    assert "\n1: " in result and "続きは start_line=4" in result


async def test_read_memory_refuses_outside_and_persona(kernel):
    mock.SCRIPT.extend([{"tool": "read_memory", "args": {"path": "../claude/character.json"}},
                        {"tool": "read_memory", "args": {"path": "00_AGENT/00_PERSONA_虹牙いろは_AGENT_v1.md"}},
                        "どっちも読めなかった"])
    await kernel.post(DM, "ちょっと")
    await kernel.wait(DM)
    rec = _received(kernel, DM)
    assert rec[1].startswith("[read_memory] F042")  # キャラフォルダの外
    assert rec[2].startswith("[read_memory] F042")  # ペルソナは許可一覧の外


async def test_private_core_hidden_in_group_but_not_in_unlocked_dm(kernel):
    _add_secret_route(kernel)
    kernel.rooms.create_group("dev", "開発会議", ["nanakiba_iroha"], "chat", "chat")
    mock.SCRIPT.extend([{"tool": "read_memory", "args": {"path": "long_term_memory/secret.md"}}, "言えない"])
    await kernel.post("dev", "ないしょの話して")
    await kernel.wait("dev")
    rec = _received(kernel, "dev")
    assert "secret.md" not in rec[0]
    assert rec[1].startswith("[read_memory] F042")

    iroha = _iroha(kernel)
    state = memory.load_state(iroha)
    state["private_mode_unlocked"] = True
    memory.save_state(iroha, state)
    mock.SCRIPT.extend([{"tool": "read_memory", "args": {"path": "long_term_memory/secret.md"}}, "ここだけね"])
    await kernel.post(DM, "ないしょの話して")
    await kernel.wait(DM)
    rec = _received(kernel, DM)
    assert "long_term_memory/secret.md (L1-L3)" in rec[0]
    assert "ないしょの話" in rec[1] and "F042" not in rec[1]


async def test_distill_promotes_clipboard_then_clears_it(kernel, monkeypatch):
    prompts = []
    original = distill_mod.one_shot

    async def spy(adapter, spec, text):
        prompts.append(text)
        return await original(adapter, spec, text)

    monkeypatch.setattr(distill_mod, "one_shot", spy)
    iroha = _iroha(kernel)
    kernel.pipes_for(iroha, DM).clip_remember("金曜は配信", tag="promise")
    mock.SCRIPT.extend(["おやすみ〜", DISTILL_REPLY])
    await kernel.post(DM, "おやすみ")
    await kernel.wait(DM)
    assert "# クリップボード（必ず残す）\n- [" in prompts[0] and "金曜は配信" in prompts[0]
    assert memory.clipboard_entries(iroha) == []
    assert memory.scratchpad_buffer(iroha, DM) == ""
    assert ("nanakiba_iroha", DM) not in kernel.pipes


async def test_full_log_triggers_distill(kernel):
    iroha = _iroha(kernel)
    kernel.pipes_for(iroha, DM).auto_log.max_lines_before_rotate_hint = 1
    mock.SCRIPT.extend(["うん", DISTILL_REPLY])
    await kernel.post(DM, "長話")
    await kernel.wait(DM)
    assert "金曜の配信を約束した" in memory.diary_path(iroha, "ぷるり区民").read_text(encoding="utf-8")
    assert memory.scratchpad_buffer(iroha, DM) == ""


def test_recall_question_with_hints_forces_read_memory():
    """しおりが出ていて「覚えてる？」「だっけ」の時だけ read_memory を必ず呼ばせる（作り話で答えさせない）。"""
    from types import SimpleNamespace

    from ttl.kernel import _force_tool

    tools = [SimpleNamespace(name="read_memory"), SimpleNamespace(name="remember")]
    ask = [{"kind": "user", "text": "ラーメンって好きだっけ？"}]
    assert _force_tool(tools, ask, {}, has_hints=True) == "read_memory"
    assert _force_tool(tools, ask, {}, has_hints=False) is None
    assert _force_tool(tools, [{"kind": "user", "text": "ラーメン食べたい"}], {}, has_hints=True) is None
