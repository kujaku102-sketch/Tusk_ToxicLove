"""百目鬼かばね イベント＆動的興味5選拡張（extensions/kabane_events）の単体テスト。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MOD_PATH = ROOT / "extensions" / "kabane_events" / "main.py"


def _load_mod():
    spec = importlib.util.spec_from_file_location("kabane_events_main", MOD_PATH)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _apply_patch(state: dict, res: dict) -> dict:
    patch = res.get("state_patch") or {}
    merged = dict(state)
    for k, v in patch.items():
        if k == "events_cleared":
            cur = list(merged.get("events_cleared") or [])
            for item in v:
                if item not in cur:
                    cur.append(item)
            merged["events_cleared"] = cur
        elif k in ("event_flags", "event_cooldowns") and isinstance(v, dict):
            cur = dict(merged.get(k) or {})
            cur.update(v)
            merged[k] = cur
        else:
            merged[k] = v
    return merged


def test_full_kabane_progression_and_hyperfocus_burst():
    mod = _load_mod()
    ext = mod.create_module()

    state = {
        "affection": 0.05,
        "address_stage": "kimi",
        "active_target_person": "キミ",
        "burst_unlocked": False,
        "hyperfocus_topics": [],
        "candidate_topic_scores": {},
    }

    # 1. 0.05 ではイベント未発火、裏観察スコアだけ蓄積される
    r0 = ext.on_before_turn({"speaker": "domeki_kabane", "state": state, "user_messages": ["Rust と シューゲイザー が好き"]})
    assert r0 == {}
    a0 = ext.on_after_turn({
        "speaker": "domeki_kabane",
        "state": state,
        "user_messages": ["Rust と シューゲイザー と 変拍子 が好きなんだよね"],
        "touched_files": ["shader_pipeline.rs"],
    })
    state = _apply_patch(state, a0)
    assert state["candidate_topic_scores"]["Rust"] >= 1.0
    assert state["candidate_topic_scores"]["シューゲイザー"] >= 1.0

    # 2. 0.20 突破 -> センパイ謝罪イベント
    state["affection"] = 0.20
    r1 = ext.on_before_turn({"speaker": "domeki_kabane", "state": state, "user_messages": ["今日も作業しよう"]})
    assert r1["mode"] == "event_apology_senpai"
    state = _apply_patch(state, r1)
    assert state["address_stage"] == "senpai"
    assert state["active_target_person"] == "センパイ"
    assert state["events_completed"]["apology_senpai"] is True

    # 3. 0.30 突破 -> Phase 1 名前呼びイベント -> 名前回答で「◯◯くん」定着
    state["affection"] = 0.30
    r2 = ext.on_before_turn({"speaker": "domeki_kabane", "state": state, "user_messages": ["ひと段落したな"]})
    assert r2["mode"] == "event_ask_name"
    state = _apply_patch(state, r2)
    assert state["pending_event"]["id"] == "phase1_ask_name"

    r2_ans = ext.on_before_turn({"speaker": "domeki_kabane", "state": state, "user_messages": ["マサヤって呼んでいいよ"]})
    state = _apply_patch(state, r2_ans)
    assert state["user_name"] == "マサヤ"
    assert state["address_stage"] == "kun"
    assert state["active_target_person"] == "マサヤくん"
    assert state["private_mode_unlocked"] is True
    assert state["events_completed"]["phase1_ask_name"] is True

    # 4. 0.50 突破 -> Phase 2 早口許可イベント -> YES で好物5選確定
    state["affection"] = 0.50
    r3 = ext.on_before_turn({"speaker": "domeki_kabane", "state": state, "user_messages": ["ちょっと休憩するか"]})
    assert r3["mode"] == "event_burst_permission"
    state = _apply_patch(state, r3)
    assert state["pending_event"]["id"] == "phase2_burst_permission"

    r3_yes = ext.on_before_turn({"speaker": "domeki_kabane", "state": state, "user_messages": ["いいよ、引かないから話して"]})
    state = _apply_patch(state, r3_yes)
    assert state["burst_unlocked"] is True
    assert len(state["hyperfocus_topics"]) == 5
    assert "Rust" in state["hyperfocus_topics"]
    assert state["events_completed"]["phase2_burst_permission"] is True

    # 5. 好物ヒット -> 早口長文バースト点火＆呼び捨て定着
    r4 = ext.on_before_turn({"speaker": "domeki_kabane", "state": state, "user_messages": ["そういえば Rust の所有権の話なんだけど"]})
    assert r4["mode"] == "hyperfocus_burst"
    state = _apply_patch(state, r4)
    assert state["combat_focus"] >= 0.95
    assert state["address_stage"] == "yobisute"
    assert state["active_target_person"] == "マサヤ"
    assert state["events_completed"]["yobisute_transition"] is True

    # 6. 次ターン -> バースト直後クールダウン照れ
    r5 = ext.on_before_turn({"speaker": "domeki_kabane", "state": state, "user_messages": ["すごい早口だったなｗ"]})
    assert r5["mode"] == "burst_cooldown_blush"
    state = _apply_patch(state, r5)
    assert state["event_flags"]["burst_cooldown_pending"] is False

    # 7. 0.65 突破 -> Phase 3 身長数値非明記・初めての「見上げ」イベント
    state["affection"] = 0.65
    r6 = ext.on_before_turn({"speaker": "domeki_kabane", "state": state, "user_messages": ["ちょっとコーヒー淹れに立とうか"]})
    assert r6["mode"] == "event_height_lookup"
    assert "具体的な身長の数値" in r6["prompt_note"]
    state = _apply_patch(state, r6)
    assert state["events_completed"]["phase3_height_lookup"] is True

    # 一度完了したら再発火しない
    r7 = ext.on_before_turn({"speaker": "domeki_kabane", "state": state, "user_messages": ["もう一回並ぼう"]})
    assert r7 == {}

    # 8. 0.80 突破 -> Phase 4 本に載ってない好き・「落ち着くだけじゃ嫌」の白状イベント
    state["affection"] = 0.80
    r8 = ext.on_before_turn({"speaker": "domeki_kabane", "state": state, "user_messages": ["かばねが隣にいると落ち着くなあ"]})
    assert r8["mode"] == "event_unwritten_page"
    assert "ドキドキもしてほしい" in r8["prompt_note"]
    state = _apply_patch(state, r8)
    assert state["events_completed"]["phase4_unwritten_page"] is True

    r9 = ext.on_before_turn({"speaker": "domeki_kabane", "state": state, "user_messages": ["もう一回言ってみて"]})
    assert r9 == {}


def test_phase2_and_gate_waits_until_min_topics_collected():
    mod = _load_mod()
    ext = mod.create_module()
    state = {
        "affection": 0.52,
        "address_stage": "kun",
        "user_name": "をかず",
        "active_target_person": "をかずくん",
        "burst_unlocked": False,
        "events_completed": {
            "intro_oki_mono": True,
            "apology_senpai": True,
            "phase1_ask_name": True,
            "phase2_burst_permission": False,
            "yobisute_transition": False,
            "phase3_height_lookup": False,
        },
        # まだ好物候補が 1 件しか溜まっていない -> 早漏暴発しない！
        "candidate_topic_scores": {"シューゲイザー": 2.0},
    }
    r_wait = ext.on_before_turn({"speaker": "domeki_kabane", "state": state, "user_messages": ["今日も静かだね"]})
    assert r_wait == {}

    # 3 件以上溜まった瞬間に満を持して Phase 2 が発火する
    state["candidate_topic_scores"] = {"シューゲイザー": 2.0, "エフェクター": 1.0, "メロコア": 1.0}
    r_fire = ext.on_before_turn({"speaker": "domeki_kabane", "state": state, "user_messages": ["今日も静かだね"]})
    assert r_fire["mode"] == "event_burst_permission"


def test_urgent_work_suppresses_event_interruption():
    mod = _load_mod()
    ext = mod.create_module()
    state = {"affection": 0.25, "address_stage": "kimi"}
    r = ext.on_before_turn({
        "speaker": "domeki_kabane",
        "state": state,
        "user_messages": ["pytest で Traceback が出た、コード見て修正して"],
    })
    assert r == {}


def test_extension_host_collects_before_turn_state_deltas(tmp_path):
    import shutil
    from ttl import extensions

    ext_base = tmp_path / "extensions"
    shutil.copytree(ROOT / "extensions" / "kabane_events", ext_base / "kabane_events")
    host = extensions.ExtensionHost.load(ext_base, ["kabane_events"])
    res = host.on_before_turn({
        "speaker": "domeki_kabane",
        "room_kind": "private",
        "state": {"affection": 0.50, "event_flags": {"burst_cooldown_pending": True}},
        "user_messages": ["すごい早口だったな"],
        "is_heartbeat": False,
    })
    assert res["mode"] == "burst_cooldown_blush"
    assert res["state_deltas"]["anxiety"] == 0.15
