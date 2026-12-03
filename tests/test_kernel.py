import asyncio
import json

import pytest

from ttl import memory
from ttl.adapters import mock
from conftest import surface_records


async def test_dm_turn_writes_surface_history_and_scratchpad(kernel, paths):
    mock.SCRIPT.append("おはきば〜！今日も来てくれたんだ、えらいね♡")
    await kernel.post("dm:nanakiba_iroha", "おはよ")
    await kernel.wait("dm:nanakiba_iroha")
    recs = surface_records(paths)
    types = [r["type"] for r in recs]
    assert types[0] == "turn_start" and types[-1] == "turn_end"
    speech = [r for r in recs if r["type"] == "speech"]
    assert "".join(r["text"] for r in speech) == "おはきば〜！今日も来てくれたんだ、えらいね♡"
    # いろはは好感度 Lv.1 の値踏みモード（cheeky_appraise）から始まる
    assert speech[0]["voice_emotion"] == {"joy": 0.5, "anger": 0.05, "sorrow": 0.0, "fun": 0.65}
    assert [r["seq"] for r in recs] == list(range(1, len(recs) + 1))
    hist = kernel.rooms.history("dm:nanakiba_iroha")
    assert [m["kind"] for m in hist] == ["user", "char"]
    iroha = kernel.registry.get("nanakiba_iroha")
    assert "おはよ" in memory.scratchpad_buffer(iroha, "dm:nanakiba_iroha")
    # セッションに渡った初期文脈にペルソナが入っている
    sess = kernel.sessions[("dm:nanakiba_iroha", "nanakiba_iroha", "chat")].session
    assert "いろは" in sess.spec.system_context and sess.spec.model == "gemini-3.5-flash-lite"


async def test_group_everyone_answers_without_mention(kernel):
    kernel.rooms.create_group("dev", "開発会議", ["nanakiba_iroha", "claude"])
    mock.SCRIPT.extend(["いろはだよ。", "Claudeです。"])
    await kernel.post("dev", "みんなおはよう")
    await kernel.wait("dev")
    speakers = [m["speaker"] for m in kernel.rooms.history("dev")]
    assert speakers == ["user", "nanakiba_iroha", "claude"]
    # Claude にはいろはの発言も入力として渡っている
    claude_sess = kernel.sessions[("dev", "claude", "chat")].session
    assert "いろは: いろはだよ。" in claude_sess.received[-1]


async def test_group_mention_only_named(kernel):
    kernel.rooms.create_group("dev", "開発会議", ["nanakiba_iroha", "claude"])
    mock.SCRIPT.append("呼んだ？")
    await kernel.post("dev", "@Claude これ見て")
    await kernel.wait("dev")
    assert [m["speaker"] for m in kernel.rooms.history("dev")] == ["user", "claude"]


async def test_a2a_hops_are_capped(kernel, paths):
    kernel.rooms.create_group("dev", "開発会議", ["nanakiba_iroha", "claude"])
    kernel.settings.set("router.a2a.max_hops", 2)
    mock.SCRIPT.extend(["@Claude どう思う？", "@いろは いいと思う", "@Claude ほんと？", "@いろは ほんと", "終わり"])
    await kernel.post("dev", "@いろは 相談")
    await kernel.wait("dev")
    speakers = [m["speaker"] for m in kernel.rooms.history("dev")]
    assert speakers == ["user", "nanakiba_iroha", "claude", "nanakiba_iroha"]
    assert "M680" in paths.issue_log.read_text(encoding="utf-8")


async def test_interrupt_cancels_and_keeps_partial(kernel, paths):
    mock.DELAY = 0.08
    mock.SCRIPT.append("ねえねえ聞いて、今日ね、すっごく面白いことがあってね、それでね、それでね、まだ話の途中なんだけど！")
    await kernel.post("dm:nanakiba_iroha", "なに？")
    await asyncio.sleep(0.25)
    mock.DELAY = 0.0
    mock.SCRIPT.append("話の途中だったんだけど！")
    await kernel.post("dm:nanakiba_iroha", "ちょっと待って")
    await kernel.wait("dm:nanakiba_iroha")
    hist = kernel.rooms.history("dm:nanakiba_iroha")
    assert [m["kind"] for m in hist] == ["user", "char", "user", "char"]
    assert hist[1].get("interrupted") is True
    assert any(r["type"] == "cancel" for r in surface_records(paths))


async def test_tools_workspace_only(kernel, paths):
    kernel.rooms.create_group("work", "作業部屋", ["nanakiba_iroha"], purpose="work")
    mock.SCRIPT.extend([
        {"tool": "write_artifact", "args": {"path": "notes/a.md", "content": "hello\n"}},
        {"tool": "read_artifact", "args": {"path": "../escape.txt"}},
        "書いといたよ！",
    ])
    await kernel.post("work", "メモ作って")
    await kernel.wait("work")
    assert (paths.workspace / "notes" / "a.md").read_text() == "hello\n"
    sess = kernel.sessions[("work", "nanakiba_iroha", "work")].session
    assert sess.spec.model == "gemini-4-hydrogen"
    assert "F042" in sess.received[-1]


async def test_custom_auto_switches_to_work_model(kernel):
    kernel.rooms.create_group("mix", "カスタム", ["nanakiba_iroha"], purpose="custom", model="auto")
    mock.SCRIPT.extend(["うん。", "了解。"])
    await kernel.post("mix", "雑談しよ")
    await kernel.wait("mix")
    await kernel.post("mix", "/work これ直して")
    await kernel.wait("mix")
    assert ("mix", "nanakiba_iroha", "chat") in kernel.sessions
    assert ("mix", "nanakiba_iroha", "work") in kernel.sessions
    assert kernel.rooms.history("mix")[2]["text"] == "これ直して"


DISTILL_REPLY = json.dumps({"diary": "今日はおはようって言ってもらえた。[EMO: SWEET_COQUET]",
                            "current_focus": "# 現在のフォーカス\n\n- 明日も配信の話をする約束\n"}, ensure_ascii=False)


async def test_sleep_word_distills(kernel, paths):
    mock.SCRIPT.extend(["おやすみ〜、また明日ね♡", DISTILL_REPLY])
    await kernel.post("dm:nanakiba_iroha", "そろそろおやすみ")
    await kernel.wait("dm:nanakiba_iroha")
    iroha = kernel.registry.get("nanakiba_iroha")
    diary = memory.diary_path(iroha, "ぷるり区民").read_text(encoding="utf-8")
    assert "おはようって言ってもらえた" in diary
    assert "明日も配信" in memory.current_focus_path(iroha).read_text(encoding="utf-8")
    assert memory.scratchpad_buffer(iroha, "dm:nanakiba_iroha") == ""
    assert memory.load_state(iroha)["last_distill_time"] > 0
    # 表面ログは切られて、seq は振り直されている
    assert paths.surface_log.read_text(encoding="utf-8") == ""
    assert kernel.surface.seq == 0
    # 画面の会話は消えない
    assert len(kernel.rooms.history("dm:nanakiba_iroha")) == 2
    # セッションは作り直し
    assert ("dm:nanakiba_iroha", "nanakiba_iroha", "chat") not in kernel.sessions


async def test_distill_failure_keeps_scratchpad(kernel, paths):
    mock.SCRIPT.extend(["うん", "JSONじゃない返事"])
    await kernel.post("dm:nanakiba_iroha", "おやすみ")
    await kernel.wait("dm:nanakiba_iroha")
    iroha = kernel.registry.get("nanakiba_iroha")
    assert "おやすみ" in memory.scratchpad_buffer(iroha, "dm:nanakiba_iroha")
    assert "F621" in paths.issue_log.read_text(encoding="utf-8")


async def test_idle_distill_after_24h(kernel):
    mock.SCRIPT.append("うん")
    await kernel.post("dm:nanakiba_iroha", "ただいま")
    await kernel.wait("dm:nanakiba_iroha")
    import time
    assert await kernel.check_idle_distill(now=time.time() + 3600) == []
    mock.SCRIPT.append(DISTILL_REPLY)
    assert await kernel.check_idle_distill(now=time.time() + 25 * 3600) == ["nanakiba_iroha"]


async def test_remember_tool(kernel):
    mock.SCRIPT.extend([{"tool": "remember", "args": {"text": "金曜は配信"}}, "覚えた！"])
    await kernel.post("dm:nanakiba_iroha", "金曜は配信って覚えといて")
    await kernel.wait("dm:nanakiba_iroha")
    iroha = kernel.registry.get("nanakiba_iroha")
    # remember は ToxicPipes のクリップボードへ（current_focus は蒸留だけが書く）
    assert any("金曜は配信" in e for e in memory.clipboard_entries(iroha))


async def test_ext_touch_requires_enabled_extension(kernel):
    payload = {"extension_id": "avatar-iroha", "type": "touch", "character_id": "nanakiba_iroha",
               "part": "head", "gesture": "pat"}
    assert await kernel.ext_event(payload) is None
    kernel.settings.set("extensions.enabled", ["avatar-iroha"])
    kernel.reload()
    # 有効にしても、宣言が無ければ受け取らない（docs/spec/06 §2.2）
    assert await kernel.ext_event(payload) is None
    d = kernel.paths.extensions / "avatar-iroha"
    d.mkdir(parents=True)
    (d / "extension.json").write_text(json.dumps({
        "schema_version": 1, "extension_id": "avatar-iroha", "version": "0.1.0", "kind": "log_reader",
        "core_compatibility": {"ttl_surface_schema": 1}, "subscribes": ["speech"],
        "sends_events": ["touch"], "capabilities": ["read_surface_log", "post_ext_event"]}), encoding="utf-8")
    kernel.reload()
    mock.SCRIPT.append("えへへ♡")
    task = await kernel.ext_event(payload)
    await task
    hist = kernel.rooms.history("dm:nanakiba_iroha")
    assert hist[0]["kind"] == "action" and hist[0]["text"] == "（頭を撫でられた）"


async def test_unknown_adapter_is_f201(kernel):
    f = kernel.paths.characters / "claude" / "character.json"
    meta = json.loads(f.read_text(encoding="utf-8"))
    meta["provider"]["adapter"] = "codex"
    f.write_text(json.dumps(meta), encoding="utf-8")
    kernel.reload()
    await kernel.post("dm:claude", "hi")
    await kernel.wait("dm:claude")
    assert "F601" in kernel.paths.issue_log.read_text(encoding="utf-8")


def test_scratchpad_migrated_from_template(kernel):
    iroha = kernel.registry.get("nanakiba_iroha")
    assert not (iroha.focus / "session_scratchpad.md").exists()
    assert (iroha.sessions_dir / "dm.md").exists()
