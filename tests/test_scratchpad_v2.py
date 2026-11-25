"""手元メモ v2.0（ホット索引・本音ログは蒸留しても残る）と、文脈の組み直し・既読位置・覗き見のログ。"""

from __future__ import annotations

import importlib.util
import time
from pathlib import Path

import pytest

from ttl import context, memory

REPO = Path(__file__).resolve().parents[1]


def _iroha(kernel):
    return kernel.registry.get("nanakiba_iroha")


def test_hot_index_is_lru_and_survives_reset(kernel):
    char = _iroha(kernel)
    rid = "dm:nanakiba_iroha"
    memory.ensure_scratchpad(char, rid)
    for i in range(14):
        memory.record_hot_index(char, rid, f"long_term_memory/a{i}.md#L1-L5", f"見出し{i}")
    memory.record_hot_index(char, rid, "long_term_memory/a3.md#L10-L20", "また読んだ")  # 同じファイルは繰り上げ
    text = memory.read_scratchpad(char, rid)
    hot = memory._section_entries(text, memory.HOT_MARK)
    assert len(hot) == memory.HOT_MAX
    assert "a3.md#L10-L20" in hot[0] and sum("a3.md" in e for e in hot) == 1
    assert not any("`long_term_memory/a0.md" in e for e in hot)  # 古いものから押し出し

    memory.record_spillover(char, rid, content="ほんとは寂しかった", trigger="毎朝温度が違う", refs=["x.md"])
    path = memory.scratchpad_path(char, rid)
    with path.open("a", encoding="utf-8") as fh:
        fh.write("- [10:00] ユーザー: こんにちは\n")
    assert "こんにちは" in memory.scratchpad_buffer(char, rid)
    assert "a3.md" not in memory.scratchpad_buffer(char, rid)  # ①②はバッファに混ざらない

    memory.reset_scratchpad(char, rid)  # 蒸留の後
    after = memory.read_scratchpad(char, rid)
    assert memory.scratchpad_buffer(char, rid) == ""
    assert len(memory._section_entries(after, memory.HOT_MARK)) == memory.HOT_MAX
    spill = memory._section_entries(after, memory.SPILL_MARK)
    assert len(spill) == 1 and "きっかけ: 毎朝温度が違う" in spill[0] and "内容: ほんとは寂しかった" in spill[0]
    kept = memory.scratchpad_kept_text(char, rid)
    assert "ホット記憶索引" in kept and "本音ログ" in kept


def test_old_scratchpad_without_sections_gets_them(kernel):
    char = _iroha(kernel)
    rid = "dm:nanakiba_iroha"
    path = memory.scratchpad_path(char, rid)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# 前の形\n\n- room_id: \"{rid}\"\n\n{memory.BUFFER_MARK}\n- [09:00] 前の会話\n", encoding="utf-8")
    memory.record_hot_index(char, rid, "long_term_memory/b.md#L1-L2", "b")
    text = path.read_text(encoding="utf-8")
    assert text.index(memory.HOT_MARK) < text.index(memory.BUFFER_MARK)
    assert memory.scratchpad_buffer(char, rid) == "- [09:00] 前の会話"


def test_spillover_spec_is_opt_in(kernel):
    char = _iroha(kernel)
    assert context.spillover_enabled(char) is False
    char.meta["memory"] = {"spillover_log": True}
    assert context.spillover_enabled(char) is True
    assert context.is_spillover_tag("raw_spillover") and context.is_spillover_tag("T13: 本音")
    assert not context.is_spillover_tag("peek_ok")


def test_assembler_hydrates_empty_store_from_room_history(kernel):
    char = _iroha(kernel)
    room = kernel.rooms.get("dm:nanakiba_iroha")
    recent = [
        {"speaker": "user", "name": "せんせー", "kind": "user", "text": "プリンの約束覚えてる？"},
        {"speaker": "nanakiba_iroha", "name": "いろは", "kind": "char", "text": "固めのやつでしょ"},
        {"speaker": "user", "name": "せんせー", "kind": "user", "text": "そうそう"},
    ]
    store = context.SessionStore()
    asm = context.ContextAssembler.assemble(
        char, room, member_names=[], recent=recent, model_kind="chat", state={}, store=store, heard="次は？")
    texts = [m.text for m in asm.layer_c_history]
    assert texts == ["プリンの約束覚えてる？", "固めのやつでしょ", "そうそう"]
    # 2ターン目（store がもう埋まっている）でも話は残る。直近会話のブロックとバッファ末尾は二重に入れない
    store.record_turn(user_text="次は？", assistant_text="明日ね")
    asm2 = context.ContextAssembler.assemble(
        char, room, member_names=[], recent=recent, model_kind="chat", state={}, store=store, heard="うん")
    assert "プリンの約束覚えてる？" in [m.text for m in asm2.layer_c_history]
    assert "このルームの直近の会話" not in asm2.layer_b_snapshot
    assert "直近の会話は履歴にある" in asm2.layer_b_snapshot


async def test_work_message_is_not_heard_again_by_chat_session(kernel):
    from ttl.adapters import mock

    rid = "dm:nanakiba_iroha"
    mock.SCRIPT.extend(["やっほー", "作ったよ", "どういたしまして"])
    for text in ("こんにちは", "/work メモのファイル作って", "ありがと"):
        await kernel.post(rid, text)
        await kernel.wait(rid)
    chat = kernel.sessions[(rid, "nanakiba_iroha", "chat")].session
    last = chat.assembled[-1]
    assert "ありがと" in last.layer_d_current
    assert "メモのファイル作って" not in last.layer_d_current  # /work で済んだ発言を新しい発言として聞き直さない
    store = kernel.session_stores[(rid, "nanakiba_iroha")]
    assert sum("メモのファイル作って" in t.user_text for t in store.turns) == 1


def test_peek_room_logs_reads_other_rooms_only(kernel):
    char = _iroha(kernel)
    kernel.rooms.append("dm:claude", speaker="user", name="せんせー", text="Claude、これ見て", kind="user")
    kernel.rooms.append("dm:claude", speaker="claude", name="Claude", text="いいね", kind="char")
    kernel.rooms.append("dm:nanakiba_iroha", speaker="user", name="せんせー", text="いろはだけの話", kind="user")
    logs = kernel.peek_room_logs(char, "dm:nanakiba_iroha")
    assert len(logs) == 1 and logs[0]["lines"] == ["せんせー: Claude、これ見て", "Claude: いいね"]
    assert not kernel.peek_room_logs(char, "dm:nanakiba_iroha", hours=0)  # 期間外は入れない


def _iroha_ext():
    spec = importlib.util.spec_from_file_location("iroha_events_v2_test", REPO / "extensions/iroha_events/main.py")
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_peek_uses_room_logs_instead_of_ttl_screen():
    mod = _iroha_ext()
    asked = {}

    def logs_fn(**kw):
        asked.update(kw)
        return [{"room": "Claude", "kind": "private", "members": ["Claude"], "lines": ["せんせー: 好きだよ"]}]

    ext = mod.IrohaEventsExtension(observer=lambda _cfg: {"titles": ["Visual Studio Code"], "images": []},
                                   now_fn=lambda: 300_000.0)
    res = ext.on_before_turn({
        "room_kind": "private", "speaker": "nanakiba_iroha",
        "state": {"affection": 0.4, "private_mode_unlocked": True, "events_cleared": ["milestone_lv2"]},
        "user_messages": [{"kind": "user", "text": "デスクトップ見ていいよ"}],
        "is_heartbeat": False, "read_room_logs": logs_fn,
    })
    note = res["prompt_note"]
    assert "TTL の画面そのものは見えない" in note and "せんせー: 好きだよ" in note and "『Claude』" in note
    assert asked == {"max_rooms": 3, "per_room": 6, "hours": 24.0}


def test_mask_rects_blacks_out_ttl_window():
    pytest.importorskip("PIL")
    from PIL import Image

    mod = _iroha_ext()
    img = Image.new("RGB", (100, 80), (255, 255, 255))
    mod.mask_rects(img, [(10, 10, 50, 40), (90, 70, 300, 300)])
    assert img.getpixel((20, 20)) != (255, 255, 255)
    assert img.getpixel((95, 75)) != (255, 255, 255)  # はみ出した分は切って塗る
    assert img.getpixel((60, 20)) == (255, 255, 255)
