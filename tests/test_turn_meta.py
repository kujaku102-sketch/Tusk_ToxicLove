"""`<turn_meta>` 先行ストリーム ＋ ハイブリッド状態エンジン ＋ 手元メモ v2.1（turn_meta.py）。

正本は Nanakiba-Tasko の scripts/common/tasko_api_chat.py（04a66ac）。TTL ではキャラ非依存の仕組みとして動かす。
"""

import json
import math
import time

import pytest

from conftest import surface_records
from ttl import memory, turn_meta
from ttl.adapters import mock

DM = "dm:nanakiba_iroha"
SECRET = "ヒミツの本心ぜったい見せない"

META = {
    "inner": SECRET,
    "gate": "PASS_RAW: ノリよく乗る",
    "mode": "casual_banter",
    "delta": {"affection": 0.04, "combat_focus": 0.4, "anxiety": 0.3, "boredom": -0.2},
    "voice": {"joy": 0.7, "anger": 0.1, "sorrow": 0.6, "fun": 0.9},
    "t13": False,
    "tone_note": "設計の話でワクワク中",
}
J = json.dumps(META, ensure_ascii=False)
SPEECH = "へぇー、それ面白いじゃん。さっそく一緒に組んでみよっか！"

# 漏れの7種（＋α）。どれも inner が画面・声に1文字も出ないこと
LEAK_CASES = {
    "normal": f"<turn_meta>{J}</turn_meta>\n{SPEECH}",
    "fenced_json": f"```json\n<turn_meta>{J}</turn_meta>\n```\n{SPEECH}",
    "fenced_multiline": f"```xml\n<turn_meta>\n{json.dumps(META, ensure_ascii=False, indent=1)}\n</turn_meta>\n```\n{SPEECH}",
    "no_close": f"<turn_meta>{J}\n{SPEECH}",
    "no_close_multiline": f"<turn_meta>{json.dumps(META, ensure_ascii=False, indent=2)}\n{SPEECH}",
    "broken_json": f'<turn_meta>{{"inner":"{SECRET}","mode":</turn_meta>\n{SPEECH}',
    "truncated_no_close": f'<turn_meta>{{"inner":"{SECRET}\n{SPEECH}',
    "word_before": f"はい！<turn_meta>{J}</turn_meta>\n{SPEECH}",
    "bad_numbers": ('<turn_meta>{"inner":"' + SECRET + '","delta":{"affection":NaN,"anxiety":"たくさん",'
                    '"boredom":Infinity},"voice":"大きい声"}</turn_meta>\n' + SPEECH),
    "twice": f"<turn_meta>{J}</turn_meta>\nまず読むね。<turn_meta>{J}</turn_meta>\n{SPEECH}",
    "leading_blank": f"\n\n  <turn_meta>{J}</turn_meta>\n\n{SPEECH}",
    # 崩れた開きタグ（グループのたすこで実際に出た形：[turn_meta>…</turn_meta>）
    "square_open": f"[turn_meta>{J}</turn_meta> @いろは {SPEECH}",
    "square_both": f"[turn_meta]{J}[/turn_meta]\n{SPEECH}",
    "zenkaku": f"＜turn_meta＞{J}＜／turn_meta＞\n{SPEECH}",
    "lenticular": f"【turn_meta】{J}【/turn_meta】\n{SPEECH}",
    "spaced_upper": f"< Turn Meta >{J}</ turn_meta >\n{SPEECH}",
    "broken_close": f"<turn_meta>{J}</turn_meta]\n{SPEECH}",
    # タグ無しで JSON だけ／開きタグだけ抜けた
    "bare_json": f"{J}\n{SPEECH}",
    "bare_json_close": f"{J}</turn_meta>\n{SPEECH}",
    "mid_text_square": f"もーっ。[turn_meta>{J}</turn_meta>\n{SPEECH}",
    "mid_text_bare": f"うんうん。{J}\n{SPEECH}",
}


def _run_filter(raw, size):
    f = turn_meta.TurnMetaFilter()
    out = []
    for i in range(0, len(raw), size):
        out += f.feed(raw[i:i + size])
    out += f.finish()
    return f, "".join(v for k, v in out if k == "text"), out


def _leaks(text):
    return any(s in text for s in (SECRET, "ヒミツ", "inner", "turn_meta", '"gate"', "tone_note"))


@pytest.mark.parametrize("name", sorted(LEAK_CASES))
@pytest.mark.parametrize("size", [1, 2, 3, 5, 7, 11, 13, 4096])
def test_filter_never_leaks_inner(name, size):
    f, text, _ = _run_filter(LEAK_CASES[name], size)
    assert not _leaks(text), (name, size, text)
    assert SPEECH in text  # 言葉そのものは落とさない


def test_filter_reads_meta_and_marks_repairs():
    for name in ("normal", "fenced_json", "fenced_multiline", "word_before", "leading_blank", "twice"):
        f, _, _ = _run_filter(LEAK_CASES[name], 7)
        assert f.meta and f.meta["inner"] == SECRET and not f.broken, name
    for name in ("no_close", "no_close_multiline"):
        f, _, _ = _run_filter(LEAK_CASES[name], 7)
        assert f.meta and f.meta["mode"] == "casual_banter" and f.broken == ["no_close"], name
    for name in ("broken_json", "truncated_no_close"):
        f, _, _ = _run_filter(LEAK_CASES[name], 7)
        assert f.meta is None and f.broken, name


def test_filter_meta_comes_before_first_word():
    _, _, out = _run_filter(LEAK_CASES["normal"], 7)
    kinds = [k for k, _ in out]
    assert kinds[0] == "meta" and "text" in kinds


def test_filter_streams_without_waiting():
    """言葉は溜めずに流す。`<` や ``` で終わる時だけ、タグの書きかけかもしれない分を待つ。"""
    f = turn_meta.TurnMetaFilter()
    f.feed(f"<turn_meta>{J}</turn_meta>\n")
    assert "".join(v for k, v in f.feed("やっほー、") if k == "text") == "やっほー、"
    assert f.feed("a<tu") == [("text", "a")]
    assert "".join(v for k, v in f.feed("be> だよ") if k == "text") == "<tube> だよ"


def test_filter_leaves_plain_text_and_code_alone():
    for raw in ("a<b は真、<3 だよ", "こう書くよ\n```python\nprint(1)\n```\nおわり", "タグ無しの返事"):
        f, text, _ = _run_filter(raw, 3)
        assert text == raw and f.meta is None and not f.broken


def test_filter_reads_meta_from_broken_tags():
    for name in ("square_open", "square_both", "zenkaku", "lenticular", "spaced_upper", "broken_close",
                 "mid_text_square"):
        f, _, _ = _run_filter(LEAK_CASES[name], 5)
        assert f.meta and f.meta["inner"] == SECRET, name
    for name in ("bare_json", "bare_json_close", "mid_text_bare"):
        f, _, _ = _run_filter(LEAK_CASES[name], 5)
        assert f.meta and f.meta["inner"] == SECRET and "no_tag" in f.broken, name


def test_filter_leaves_brackets_and_json_talk_alone():
    for raw in ("[メモ] これ見て（turn は3回目）", '設定は {"mode": "x"} みたいに書く', "【告知】あした配信",
                "[turn_meta] っていうタグの話だよ"):
        f, text, _ = _run_filter(raw, 2)
        assert text == raw and f.meta is None, raw


def test_scrub_cleans_saved_leaks():
    for name in sorted(LEAK_CASES):
        if name in ("broken_json", "truncated_no_close", "no_close_multiline"):
            continue
        got = turn_meta.scrub(LEAK_CASES[name])
        assert not _leaks(got) and SPEECH in got, (name, got)
    for raw in ("<turn_meta> タグの話だけ", "ふつうの返事", '設定は {"mode": "x"} で'):
        assert turn_meta.scrub(raw) == raw


def test_split_for_non_stream():
    meta, speech = turn_meta.split(LEAK_CASES["fenced_json"])
    assert meta["mode"] == "casual_banter" and speech == SPEECH


# ------------------------------------------------------------------ 数の守り・状態エンジン


def test_numbers_never_crash():
    assert turn_meta.num("x", 0.3) == 0.3
    assert turn_meta.num(float("nan"), 0.1) == 0.1
    assert turn_meta.num(float("inf"), 0.2) == 0.2
    assert turn_meta.num(True, 0.4) == 0.4
    assert turn_meta.clamp("0.9", 0.0, 0.5) == 0.5
    state = {"affection": 0.2, "combat_focus": "壊れた", "anxiety": None, "boredom": float("nan"),
             "voice_emotion": "変", "current_mode": "cheeky_appraise", "tone_anchor": "文字列"}
    bad = {"mode": ["list"], "delta": {"affection": "大", "anxiety": float("nan"), "boredom": None},
           "voice": {"joy": "高い", "anger": float("inf")}, "tone_note": 123}
    modes = {"cheeky_appraise": {"joy": 0.5}, "casual_banter": {}}
    out = turn_meta.apply_hybrid(state, bad, modes=modes, private=False)
    for k in ("affection", "combat_focus", "anxiety", "boredom"):
        assert math.isfinite(out[k]) and 0.0 <= out[k] <= 1.0
    assert all(math.isfinite(v) for v in out["voice_emotion"].values())
    assert out["current_mode"] == "cheeky_appraise"
    assert out["tone_anchor"]["tone"] == "123"
    json.dumps(out)  # state.json に書ける


def test_hybrid_formula_matches_reference():
    state = {"affection": 0.5, "combat_focus": 0.5, "anxiety": 0.5, "boredom": 0.4, "current_mode": "a"}
    meta = {"mode": "b", "delta": {"affection": 0.9, "combat_focus": 0.2, "anxiety": -0.1, "boredom": 0.9},
            "voice": {"joy": 0.2, "anger": 0.0, "sorrow": 0.0, "fun": 0.3}}
    out = turn_meta.apply_hybrid(state, meta, modes={"a": {}, "b": {}}, private=True)
    assert out["affection"] == 0.55               # ±0.05 にクランプ
    assert out["combat_focus"] == round(0.5 * 0.85 + 0.075 + 0.2, 3)
    assert out["anxiety"] == round(0.5 * 0.8 - 0.1, 3)
    assert out["boredom"] == round(0.4 * 0.25 + 0.3, 3)  # +0.30 まで
    assert out["current_mode"] == "b"
    assert out["voice_emotion"] == {"joy": 0.2, "anger": 0.0, "sorrow": 0.0, "fun": 0.3}


def test_public_safe_valves():
    modes = {"sweet_core": {}, "pamper_tease_stream": {}, "toxic_jealous": {}, "tease_spook": {}}
    meta = {"mode": "toxic_jealous", "voice": {"joy": 0.0, "anger": 0.9, "sorrow": 0.6, "fun": 0.1}}
    pub = turn_meta.apply_hybrid({"current_mode": "sweet_core"}, meta, modes=modes, private=False)
    assert pub["current_mode"] == "pamper_tease_stream"
    assert pub["voice_emotion"]["sorrow"] == 0.6 and pub["voice_emotion"]["fun"] == 0.5  # sorrow の上限は無い
    priv = turn_meta.apply_hybrid({"current_mode": "sweet_core"}, meta, modes=modes, private=True)
    assert priv["current_mode"] == "toxic_jealous"
    assert priv["voice_emotion"] == {"joy": 0.0, "anger": 0.9, "sorrow": 0.6, "fun": 0.1}


def test_affection_off_does_not_move():
    out = turn_meta.apply_hybrid({"affection": 0.5}, {"delta": {"affection": 0.05}}, modes={}, private=True,
                                 affection_on=False)
    assert out["affection"] == 0.5


def test_affection_delta_without_levels():
    """段階を持たないキャラ（たすこ）：turn_meta.affection_delta で affection を delta だけで動かす。♡ OFF は守る。"""
    tasko = {"turn_meta": {"affection_delta": True}}
    assert turn_meta.affection_moves(tasko) is True
    assert turn_meta.affection_moves({}) is False
    assert turn_meta.affection_moves({"turn_meta": {}}) is False
    assert turn_meta.affection_moves({"turn_meta": {"affection_delta": True}, "affection": {"enabled": False}}) is False
    assert turn_meta.affection_moves({"affection": {"enabled": True}}) is True
    out = turn_meta.apply_hybrid({"affection": 0.9}, {"delta": {"affection": 0.04}}, modes={}, private=True,
                                 affection_on=turn_meta.affection_moves(tasko), levels=[])
    assert out["affection"] == pytest.approx(0.94)


def test_elapsed_pre_state():
    now = 1_800_000_000
    pre = turn_meta.compute_elapsed_pre_state({"last_chat_time": now - 3 * 3600, "boredom": 0.0}, now_epoch=now)
    assert pre["_elapsed_min"] == 180.0
    assert pre["boredom"] == 0.95
    assert pre["anxiety"] == 0.45 and pre["curiosity_wait"] == 0.75
    fresh = turn_meta.compute_elapsed_pre_state({"last_chat_time": now - 60}, now_epoch=now)
    assert fresh["boredom"] == 0.0 and fresh["anxiety"] == 0.0
    assert turn_meta.compute_elapsed_pre_state({"last_chat_time": "壊れ"}, now_epoch=now)["_elapsed_min"] == 0.0


def test_instruction_is_character_generic(kernel):
    iroha = kernel.registry.get("nanakiba_iroha")
    text = turn_meta.instruction(iroha)
    assert "cheeky_appraise" in text and "<turn_meta>" in text
    assert "せんせー" not in text and "たすこ" not in text  # キャラ固有・個人の呼び名を持ち込まない
    claude = kernel.registry.get("claude")
    assert turn_meta.enabled(iroha) and not turn_meta.enabled(claude)


def test_instruction_supports_inner_and_gate_hints(kernel):
    from conftest import REPO
    from ttl import characters

    kabane = characters.load_character(REPO / "characters" / "domeki_kabane")
    assert kabane is not None
    text = turn_meta.instruction(kabane)
    assert "3〜5文で饒舌に" in text
    assert "HOLD_SHY" in text and "CLUMSY_APPROACH" in text
    iroha = kernel.registry.get("nanakiba_iroha")
    assert "1〜2文" in turn_meta.instruction(iroha)


def test_snap_level_mode_blocks_locked_but_allows_unlocked():
    levels = [
        {"min": 0.0, "mode": "quiet_fixture"},
        {"min": 0.3, "mode": "quiet_warm"},
        {"min": 0.55, "mode": "shy_hesitate"},
        {"min": 0.76, "mode": "clumsy_affection"},
    ]
    assert turn_meta.snap_level_mode("clumsy_affection", levels, 0.2) == "quiet_fixture"
    assert turn_meta.snap_level_mode("shy_hesitate", levels, 0.50) == "quiet_warm"
    assert turn_meta.snap_level_mode("quiet_warm", levels, 0.80) == "quiet_warm"
    assert turn_meta.snap_level_mode("shy_hesitate", levels, 0.80) == "shy_hesitate"


# ------------------------------------------------------------------ カーネルで通す


def _iroha(kernel):
    return kernel.registry.get("nanakiba_iroha")


def _set_state(kernel, **kw):
    iroha = _iroha(kernel)
    st = memory.load_state(iroha)
    st.update(kw)
    memory.save_state(iroha, st)
    return iroha


async def _say(kernel, reply, text="設計の話しよ"):
    mock.SCRIPT.append(reply)
    await kernel.post(DM, text)
    await kernel.wait(DM)


@pytest.mark.parametrize("name", sorted(LEAK_CASES))
async def test_kernel_hides_meta_everywhere(kernel, paths, name):
    """表面ログ（画面・声・拡張）、ルーム履歴、手元メモ③のどこにも inner が出ない（mock は7文字ずつ流す）。"""
    iroha = _iroha(kernel)
    await _say(kernel, LEAK_CASES[name])
    recs = surface_records(paths)
    spoken = "".join(r.get("text", "") for r in recs if r["type"] == "speech")
    assert not _leaks(json.dumps(recs, ensure_ascii=False)), name
    assert "面白いじゃん" in spoken
    hist = kernel.rooms.history(DM)
    assert not _leaks(json.dumps(hist, ensure_ascii=False))
    assert not _leaks(memory.read_scratchpad(iroha, DM))


async def test_kernel_applies_voice_from_first_chunk_and_updates_state(kernel, paths):
    iroha = _set_state(kernel, affection=0.4, combat_focus=0.5, anxiety=0.2, boredom=0.4,
                       current_mode="casual_banter")
    before = memory.load_state(iroha)
    await _say(kernel, LEAK_CASES["normal"])
    recs = surface_records(paths)
    ts = [r for r in recs if r["type"] == "turn_state"]
    speech = [r for r in recs if r["type"] == "speech" and r["text"]]
    assert len(ts) == 1 and set(ts[0]) >= {"mode", "voice_emotion"} and "inner" not in ts[0]
    assert recs.index(ts[0]) < recs.index(speech[0])  # 最初の言葉より先に声色
    # PUBLIC_SAFE（呼び方がまだ）でも sorrow はそのまま（上限は廃止）
    want = {"joy": 0.7, "anger": 0.1, "sorrow": 0.6, "fun": 0.9}
    assert speech[0]["voice_emotion"] == want and speech[0]["mode"] == "casual_banter"
    after = memory.load_state(iroha)
    # 好感度：話しかけた分（+0.01）＋ meta の delta（+0.04）
    assert after["affection"] == pytest.approx(before["affection"] + 0.01 + 0.04, abs=1e-6)
    assert after["combat_focus"] == round(0.5 * 0.85 + 0.075 + 0.4, 3)
    assert after["anxiety"] != before["anxiety"]
    assert after["boredom"] == 0.0  # 入力で 0 → 0*0.25 - 0.2 → 0
    assert after["voice_emotion"] == want
    assert after["tone_anchor"]["tone"] == "設計の話でワクワク中"
    assert after["current_mode"] == "casual_banter"


async def test_kernel_level_mode_is_not_skipped(kernel, paths):
    """Lv.1（好感度 0.12）で沼のモードや private 専用モードを言っても、段階の基本モードのまま。"""
    iroha = _set_state(kernel, affection=0.12, current_mode="cheeky_appraise")
    meta = dict(META, mode="toxic_jealous")
    await _say(kernel, f"<turn_meta>{json.dumps(meta, ensure_ascii=False)}</turn_meta>\n{SPEECH}")
    assert memory.load_state(iroha)["current_mode"] == "cheeky_appraise"
    meta = dict(META, mode="pamper_tease_stream")
    await _say(kernel, f"<turn_meta>{json.dumps(meta, ensure_ascii=False)}</turn_meta>\n{SPEECH}")
    assert memory.load_state(iroha)["current_mode"] == "cheeky_appraise"


async def test_kernel_bad_numbers_keep_reply(kernel, paths):
    iroha = _iroha(kernel)
    await _say(kernel, LEAK_CASES["bad_numbers"])
    said = [m for m in kernel.rooms.history(DM) if m.get("kind") == "char"][-1]["text"]
    assert "面白いじゃん" in said
    st = memory.load_state(iroha)
    for k in ("affection", "combat_focus", "anxiety", "boredom"):
        assert math.isfinite(float(st[k]))


async def test_kernel_missing_and_repaired_meta_are_logged(kernel, paths):
    await _say(kernel, "タグ無しで話しちゃった。ごめんね！")
    await _say(kernel, LEAK_CASES["no_close"])
    log = paths.issue_log.read_text(encoding="utf-8")
    assert "M642" in log and "M643" in log and "no_close" in log


async def test_kernel_private_core_records_t13(kernel, paths):
    iroha = _set_state(kernel, private_mode_unlocked=True, affection=0.8, current_mode="pamper_tease_stream")
    meta = dict(META, mode="toxic_jealous", t13=True)
    await _say(kernel, f"<turn_meta>{json.dumps(meta, ensure_ascii=False)}</turn_meta>\n{SPEECH}", text="他の子の話")
    st = memory.load_state(iroha)
    assert st["voice_emotion"]["sorrow"] == 0.6  # PRIVATE_CORE は素のレンジ
    _, spill, _ = memory._kept_sections(memory.read_scratchpad(iroha, DM))
    assert len(spill) == 1 and "面白いじゃん" in spill[0] and "他の子の話" in spill[0]
    assert SECRET not in spill[0]
    # PUBLIC_SAFE（グループ・呼び方まだ）では刻まない
    _set_state(kernel, private_mode_unlocked=False)
    await _say(kernel, f"<turn_meta>{json.dumps(meta, ensure_ascii=False)}</turn_meta>\nまたね", text="つぎ")
    _, spill, _ = memory._kept_sections(memory.read_scratchpad(iroha, DM))
    assert len(spill) == 1


async def test_kernel_prompt_has_protocol_and_elapsed(kernel, paths):
    iroha = _set_state(kernel, last_chat_time=int(time.time()) - 3 * 3600, boredom=0.0, anxiety=0.0)
    await _say(kernel, LEAK_CASES["normal"], text="ただいま")
    asm = kernel.last_assembled[(DM, iroha.character_id)]
    assert "<turn_meta>" in asm.layer_a_static
    assert "前回発言からの経過時間: 3.0時間" in asm.layer_b_snapshot
    assert "anxiety: 0.45" in asm.layer_b_snapshot  # 放置不安（入力で下げる前の実効値）
    claude_room = "dm:claude"
    mock.SCRIPT.append("はい。")
    await kernel.post(claude_room, "こんにちは")
    await kernel.wait(claude_room)
    casm = kernel.last_assembled[(claude_room, "claude")]
    assert "<turn_meta>" not in casm.layer_a_static and "経過時間" not in casm.layer_b_snapshot


# ------------------------------------------------------------------ 手元メモ v2.1（おやすみ蒸留で直前3往復を残す）


def _diary(text):
    return json.dumps({"diary": text, "current_focus": "# 現在のフォーカス\n"}, ensure_ascii=False)


async def test_distill_keeps_last_three_turns_and_injects_on_cold_start(kernel, paths):
    iroha = _iroha(kernel)
    for i in range(1, 5):
        await _say(kernel, f"<turn_meta>{J}</turn_meta>\n返事その{i}だよ。", text=f"話その{i}")
    mock.SCRIPT.extend([f"<turn_meta>{J}</turn_meta>\nおやすみー、またね。", _diary("今日の日記")])
    await kernel.post(DM, "おやすみ")
    await kernel.wait(DM)
    text = memory.read_scratchpad(iroha, DM)
    _, _, recent = memory._kept_sections(text)
    assert len(recent) == 3
    assert "話その3" in recent[0] and "おやすみ" in recent[-1] and "話その1" not in text
    assert all(r.startswith("- [20") and "] " in r for r in recent)  # [YYYY-MM-DD HH:MM]
    assert memory.scratchpad_buffer(iroha, DM) == ""  # 次の蒸留には入らない
    assert not _leaks(text)

    # 別の端末・ルーム履歴が無い再開（コールドスタート）：直前3往復が日時つきで入る
    from ttl import context

    asm = context.ContextAssembler.assemble(
        iroha, kernel.rooms.get(DM), member_names=["いろは"], recent=[], model_kind="chat",
        state=memory.load_state(iroha), store=context.SessionStore(), heard="ただいま")
    assert "直前の生会話" in asm.layer_b_snapshot and "おやすみー、またね" in asm.layer_b_snapshot

    # 次の蒸留：直前の分を足し直して、また最後の3往復だけ（日記に二重には入らない）
    prompts = []
    from ttl import distill as distill_mod

    original = distill_mod.one_shot

    async def spy(adapter, spec, body):
        prompts.append(body)
        return await original(adapter, spec, body)

    distill_mod.one_shot = spy
    try:
        mock.SCRIPT.extend([f"<turn_meta>{J}</turn_meta>\nおかえり！", _diary("次の日記")])
        await kernel.post(DM, "おやすみ")
        await kernel.wait(DM)
    finally:
        distill_mod.one_shot = original
    assert prompts and "返事その3" not in prompts[-1]
    _, _, recent = memory._kept_sections(memory.read_scratchpad(iroha, DM))
    assert len(recent) == 3 and "おかえり" in recent[-1] and "返事その4" in recent[0]


def test_reset_keeps_recent_setting_zero(kernel):
    iroha = _iroha(kernel)
    p = memory.ensure_scratchpad(iroha, DM)
    p.write_text(p.read_text(encoding="utf-8")
                 + "\n### [2026-11-27 10:00:00] turn=1 id=x\n- **ぷるり区民**: やあ\n- **いろは**: やっほ\n",
                 encoding="utf-8")
    memory.reset_scratchpad(iroha, DM, keep_recent=0)
    assert memory._kept_sections(memory.read_scratchpad(iroha, DM))[2] == []


# ------------------------------------------------------------------ グループ・前の版の漏れ


async def test_group_hides_broken_tag_meta(kernel, paths):
    """グループでも同じパーサを通る：[turn_meta>…</turn_meta> も、turn_meta OFF のキャラ（claude）でも剥がす。"""
    kernel.rooms.create_group("dev", "開発会議", ["nanakiba_iroha", "claude"])
    mock.SCRIPT.clear()
    mock.SCRIPT.extend([LEAK_CASES["square_open"], LEAK_CASES["mid_text_square"]])
    await kernel.post("dev", "ふたりとも見てる？")
    await kernel.wait("dev")
    mock.SCRIPT.clear()
    recs = surface_records(paths)
    assert any(r["type"] == "speech" and r.get("text") for r in recs)
    assert not _leaks(json.dumps(recs, ensure_ascii=False))
    hist = kernel.rooms.history("dev")
    assert any(m["kind"] == "char" for m in hist)
    assert not _leaks(json.dumps(hist, ensure_ascii=False))
    assert not _leaks(memory.read_scratchpad(_iroha(kernel), "dev"))


def test_saved_leaks_are_scrubbed_on_load(kernel):
    """前の版で履歴・手元メモ③に残った meta は、読み込む時に剥がす（画面にも文脈にも戻さない）。"""
    kernel.rooms.create_group("old", "前の版", ["nanakiba_iroha"])
    kernel.rooms.append("old", speaker="nanakiba_iroha", name="いろは", text=LEAK_CASES["square_open"], kind="char")
    kernel.rooms._history.pop("old")
    hist = kernel.rooms.history("old")
    assert not _leaks(hist[-1]["text"]) and hist[-1]["text"].startswith("@いろは")
    iroha = _iroha(kernel)
    path = memory.ensure_scratchpad(iroha, "old")
    path.write_text(path.read_text(encoding="utf-8")
                    + f"\n### [2026-11-28 15:37] turn=1 id=x\n- **いろは**: {LEAK_CASES['square_open']}\n",
                    encoding="utf-8")
    pad = memory.read_scratchpad(iroha, "old")
    assert not _leaks(pad) and "- **いろは**: @いろは" in pad


def test_turn_meta_enabled_strips_duplicate_legacy_tag_rules(kernel):
    """turn_meta 有効キャラの文脈には旧 [EMO:]/[MODE:]/[EV: raw_spillover] の重複指示を入れない。"""
    from ttl import context

    iroha = _iroha(kernel)
    iroha.meta["memory"] = {"spillover_log": True}
    room = kernel.rooms.get("dm:nanakiba_iroha")
    state = memory.load_state(iroha)
    layer_b = context.ContextAssembler.build_layer_b(
        iroha, room, member_names=["いろは"], recent=[], model_kind="chat", state=state, has_store_history=False
    )
    assert "【TTL の出力ルール】" in layer_b
    assert "[EMO: joy+0.15" not in layer_b
    assert "[MODE: gamer_rage]" not in layer_b
    assert "[EV: raw_spillover]" not in layer_b

    # turn_meta を明示 OFF にしたキャラは従来どおり旧タグ指示を受け取る（後方互換）
    iroha.meta["turn_meta"] = {"enabled": False}
    try:
        layer_b_off = context.ContextAssembler.build_layer_b(
            iroha, room, member_names=["いろは"], recent=[], model_kind="chat", state=state, has_store_history=False
        )
        assert "[EMO: joy+0.15" in layer_b_off
        assert "[EV: raw_spillover]" in layer_b_off
    finally:
        iroha.meta.pop("turn_meta", None)
