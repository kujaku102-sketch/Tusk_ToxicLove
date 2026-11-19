"""好感度の段階（2026-11-19 いろはのペルソナ改定）：低めスタート、段階ごとの距離感、Heartbeat の指示、既存キャラへの移行。"""

import json
import random
import time

from ttl import affection
from ttl import characters as chars_mod
from ttl import heartbeat as hb
from ttl import memory
from ttl.adapters import mock

from conftest import REPO

IROHA = json.loads((REPO / "characters" / "nanakiba_iroha" / "character.json").read_text(encoding="utf-8"))


class Always(random.Random):
    def randint(self, a, b):
        return 1


def test_template_starts_low_in_appraise_mode():
    st = json.loads((REPO / "characters" / "nanakiba_iroha" / "focus_cache" / "state.json").read_text(encoding="utf-8"))
    assert 0.10 <= st["affection"] <= 0.15
    assert st["current_mode"] == "cheeky_appraise"
    assert st["current_mode"] in IROHA["emotion_modes"]


def test_levels_and_turn_note():
    lv = affection.levels(IROHA)
    assert [x["min"] for x in lv] == [0.0, 0.30, 0.65]
    assert affection.level_for(lv, 0.12)["label"].startswith("Lv.1")
    assert affection.level_for(lv, 0.30)["label"].startswith("Lv.2")
    assert affection.level_for(lv, 0.65)["label"].startswith("Lv.3")
    note = affection.turn_note(IROHA, {"affection": 0.12})
    assert note.startswith("[いまの距離感：Lv.1") and "30〜70字" in note
    assert affection.turn_note({}, {"affection": 0.9}) == ""  # 段階を持たないキャラは何も足さない


def test_template_fallback_for_user_copy_without_levels():
    user_meta = {k: v for k, v in IROHA.items() if k not in ("affection_levels", "affection_growth")}
    assert affection.levels(user_meta) == []
    assert len(affection.levels(user_meta, IROHA)) == 3


def test_growth_is_capped_per_day():
    rule = affection.growth_rule(IROHA)
    st = {"affection": 0.12}
    now = time.time()
    for _ in range(20):
        affection.grow(st, rule, now)
    assert abs(st["affection"] - 0.17) < 1e-6  # 1日 +0.05 まで
    affection.grow(st, rule, now + 86400)
    assert abs(st["affection"] - 0.18) < 1e-6  # 次の日はまた上がる


def test_mode_follows_level_but_not_other_modes():
    lv = affection.levels(IROHA)
    st = {"affection": 0.31, "current_mode": "cheeky_appraise"}
    affection.follow_mode(st, lv)
    assert st["current_mode"] == "casual_banter"
    st = {"affection": 0.31, "current_mode": "pamper_tease_stream"}  # 家PCの古い state（初期モードのまま）
    affection.follow_mode(st, lv)
    assert st["current_mode"] == "casual_banter"
    st = {"affection": 0.31, "current_mode": "gamer_rage"}
    affection.follow_mode(st, lv)
    assert st["current_mode"] == "gamer_rage"


def test_heartbeat_directive_follows_affection():
    rule = hb.rule_for(IROHA)
    low = {"last_chat_time": time.time() - 100 * 60, "affection": 0.12}
    v = hb.evaluate(rule, low, time.time(), 600, Always(), target="ぷるり区民", hour=12)
    assert v.fire and "♡も使わない" in v.directive
    high = {"last_chat_time": time.time() - 100 * 60, "affection": 0.8}
    v = hb.evaluate(rule, high, time.time(), 600, Always(), target="ぷるり区民", hour=12)
    assert v.fire and "小悪魔" in v.directive  # Lv.3 は元の甘いルール
    # 夜の静かな甘えも Lv.1 では甘えない
    night = {"last_chat_time": time.time() - 30 * 60, "affection": 0.12, "anxiety": 0.4}
    v = hb.evaluate(rule, night, time.time(), 600, Always(), target="ぷるり区民", hour=23)
    assert v.fire and v.mode == "quiet_cling" and "甘えない" in v.directive


async def test_tone_goes_right_before_the_message(kernel):
    mock.SCRIPT.append("あ、おはよ。新しく来たぷるり区民？")
    await kernel.post("dm:nanakiba_iroha", "おはよう")
    await kernel.wait("dm:nanakiba_iroha")
    sess = kernel.sessions[("dm:nanakiba_iroha", "nanakiba_iroha", "chat")].session
    assert sess.received[-1].startswith("[いまの距離感：Lv.1")
    assert sess.received[-1].rstrip().endswith("おはよう")
    st = memory.load_state(kernel.registry.get("nanakiba_iroha"))
    assert abs(st["affection"] - 0.13) < 1e-6
    # Claude は段階を持たないので、何も足さず好感度も動かない
    mock.SCRIPT.append("おはようございます")
    await kernel.post("dm:claude", "おはよう")
    await kernel.wait("dm:claude")
    sess = kernel.sessions[("dm:claude", "claude", "chat")].session
    assert "いまの距離感" not in sess.received[-1]
    assert memory.load_state(kernel.registry.get("claude"))["affection"] == 0.5


def test_refresh_copies_persona_and_rules_keeps_memory(paths):
    chars_mod.install_templates(paths.templates, paths.characters, ["nanakiba_iroha"])
    root = paths.characters / "nanakiba_iroha"
    # 家PCの古いいろはを再現：古いペルソナ、段階なし、ユーザーが決めた heartbeat、育った好感度
    persona = next((root / "00_AGENT").glob("00_PERSONA_*.md"))
    persona.write_text("古いペルソナ", encoding="utf-8")
    meta = json.loads((root / "character.json").read_text(encoding="utf-8"))
    for k in ("affection_levels", "affection_growth"):
        meta.pop(k)
    meta["emotion_modes"].pop("cheeky_appraise")
    meta["heartbeat"] = {"enabled": False, "preset": "shy", "directives": {"1": "古い甘い指示♡"}}
    meta["provider"]["model_chat"] = "my-model"
    (root / "character.json").write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    st = json.loads((root / "focus_cache" / "state.json").read_text(encoding="utf-8"))
    st.update(affection=0.3, current_mode="pamper_tease_stream", active_target_person="文ちゃん")
    (root / "focus_cache" / "state.json").write_text(json.dumps(st, ensure_ascii=False), encoding="utf-8")
    diary = root / "long_term_memory" / "people" / "ぷるり区民" / "profile_and_banter.md"
    diary.write_text("育った記憶", encoding="utf-8")

    res = chars_mod.refresh_from_template(paths.templates, paths.characters, "nanakiba_iroha")
    assert persona.relative_to(root).as_posix() in res["changed"] and "character.json" in res["changed"]
    assert "好感度" in persona.read_text(encoding="utf-8")
    assert diary.read_text(encoding="utf-8") == "育った記憶"
    meta = json.loads((root / "character.json").read_text(encoding="utf-8"))
    assert len(meta["affection_levels"]) == 3 and "cheeky_appraise" in meta["emotion_modes"]
    assert meta["heartbeat"]["enabled"] is False and meta["heartbeat"]["preset"] == "shy"
    assert meta["heartbeat"]["directives"] == IROHA["heartbeat"]["directives"]
    assert meta["provider"]["model_chat"] == "my-model"
    assert json.loads((root / "focus_cache" / "state.json").read_text(encoding="utf-8"))["affection"] == 0.3
    backup = paths.user_data / "backups"
    assert any(backup.rglob("00_PERSONA_*.md"))

    # 好感度も戻す（呼び方はそのまま）
    res = chars_mod.refresh_from_template(paths.templates, paths.characters, "nanakiba_iroha", reset_affection=True)
    st = json.loads((root / "focus_cache" / "state.json").read_text(encoding="utf-8"))
    assert st["affection"] == 0.12 and st["current_mode"] == "cheeky_appraise"
    assert st["active_target_person"] == "文ちゃん"
    assert res["state"]["affection"] == [0.3, 0.12]
    # 2回目はもう同じ
    assert chars_mod.refresh_from_template(paths.templates, paths.characters, "nanakiba_iroha")["changed"] == []


def test_cheat_values():
    lv = affection.levels(IROHA)
    assert affection.parse_cheat("/affection lv3") == ["lv3"]
    assert affection.parse_cheat("/好感度 いろは 0.5") == ["いろは", "0.5"]
    assert affection.parse_cheat("好感度あげて") is None
    assert affection.parse_value("lv2", lv, 0.1) == 0.30
    assert affection.parse_value("max", lv, 0.1) == 1.0
    assert abs(affection.parse_value("+0.2", lv, 0.12) - 0.32) < 1e-9
    assert affection.parse_value("-1", lv, 0.12) == 0.0
    st = {"affection": 0.12, "current_mode": "cheeky_appraise"}
    res = affection.set_affection(st, lv, "lv3")
    assert res["after"] == 0.65 and st["current_mode"] == "pamper_tease_stream" and res["level"].startswith("Lv.3")


async def test_chat_cheat_is_hidden_from_history_and_model(kernel):
    await kernel.post("dm:nanakiba_iroha", "/affection lv3")
    await kernel.wait("dm:nanakiba_iroha")
    assert kernel.rooms.history("dm:nanakiba_iroha") == []
    assert ("dm:nanakiba_iroha", "nanakiba_iroha", "chat") not in kernel.sessions
    st = memory.load_state(kernel.registry.get("nanakiba_iroha"))
    assert st["affection"] == 0.65 and st["current_mode"] == "pamper_tease_stream"
    mock.SCRIPT.append("おかえり♡")
    await kernel.post("dm:nanakiba_iroha", "ただいま")
    await kernel.wait("dm:nanakiba_iroha")
    sess = kernel.sessions[("dm:nanakiba_iroha", "nanakiba_iroha", "chat")].session
    assert "Lv.3" in sess.received[-1]
    # 段階を持たないキャラには効かない（何も起きない）
    await kernel.post("dm:claude", "/affection max")
    await kernel.wait("dm:claude")
    assert memory.load_state(kernel.registry.get("claude"))["affection"] == 0.5


async def test_passphrase_sets_075(kernel):
    await kernel.post("dm:nanakiba_iroha", "いろはだけのせんせー")
    await kernel.wait("dm:nanakiba_iroha")
    assert kernel.rooms.history("dm:nanakiba_iroha") == []
    st = memory.load_state(kernel.registry.get("nanakiba_iroha"))
    assert st["affection"] == 0.75 and st["current_mode"] == "pamper_tease_stream"
    # 文の途中に入っているだけなら普通の発言（合言葉は1発言まるごと）
    mock.SCRIPT.append("なにそれ")
    await kernel.post("dm:nanakiba_iroha", "ねえ、いろはだけのせんせーってなに？")
    await kernel.wait("dm:nanakiba_iroha")
    assert len(kernel.rooms.history("dm:nanakiba_iroha")) == 2
