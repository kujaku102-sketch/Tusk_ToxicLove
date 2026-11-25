"""Heartbeat（たすこの追加設計メモ §2）：Tick → キャラ別判定 → 発火した時だけ1回話す。"""

import random
import time

from ttl import heartbeat as hb
from ttl import memory
from ttl.adapters import mock

RULE = hb.rule_for({"heartbeat": {"enabled": True}})


class Always(random.Random):
    """出目がいつも 1（確率が 1% 以上なら必ず当たる）。"""

    def randint(self, a, b):
        return 1


class Never(random.Random):
    """出目がいつも 100（確率 100% の時だけ当たる）。"""

    def randint(self, a, b):
        return 100


class Fixed(random.Random):
    def __init__(self, n):
        super().__init__()
        self.n = n

    def randint(self, a, b):
        return self.n


def idle_state(minutes, **kw):
    return {"last_chat_time": time.time() - minutes * 60, **kw}


def test_boredom_and_anxiety_rise_with_idle():
    st = idle_state(60)
    hb.evaluate(RULE, st, time.time(), 60, Never(), hour=12)
    assert abs(st["boredom"] - 0.5) < 0.01
    assert abs(st["anxiety"] - 0.15) < 0.01  # 放置1時間で +0.15（たすこと同じ）


def test_dice_is_percent_of_boredom_like_tasko():
    # 放置60分 → boredom 0.5 → 出目 50 以下なら発火、51 なら見送り
    v = hb.evaluate(RULE, idle_state(60), time.time(), 60, Fixed(50), hour=12)
    assert v.fire and v.dice == 50 and abs(v.prob - 0.5) < 0.01
    v = hb.evaluate(RULE, idle_state(60), time.time(), 60, Fixed(51), hour=12)
    assert not v.fire and v.reason == "dice"


def test_dice_rolls_once_per_window():
    now = time.time()
    st = idle_state(60)
    assert hb.evaluate(RULE, st, now, 60, Fixed(99), hour=12).reason == "dice"
    assert hb.evaluate(RULE, st, now + 60, 60, Always(), hour=12).reason == "wait"  # 10分たつまで振らない
    assert hb.evaluate(RULE, st, now + 601, 60, Always(), hour=12).fire


def test_anxiety_drives_probability_and_mode():
    # 退屈は低いけど anxiety が高い → anxiety の確率で振って、不安のモードを優先
    st = idle_state(30, anxiety=0.8)
    v = hb.evaluate(RULE, st, time.time(), 60, Fixed(75), hour=12)
    assert v.fire and v.mode == "panic_cling" and "すがる" in v.directive
    st = idle_state(30, anxiety=0.4)
    v = hb.evaluate(RULE, st, time.time(), 60, Fixed(35), hour=23)
    assert v.fire and v.mode == "quiet_cling"
    st = idle_state(30, anxiety=0.4)
    assert hb.evaluate(RULE, st, time.time(), 60, Fixed(35), hour=14).mode == "tease_spook"
    # 0.30 未満の anxiety は確率に入れない
    st = idle_state(30, anxiety=0.25)
    assert hb.resolve_anxiety_mode(0.25) is None
    assert not hb.evaluate(RULE, st, time.time(), 60, Fixed(30), hour=12).fire


def test_reply_lowers_anxiety_and_restores_mode():
    st = {"current_mode": "base_koakuma", "anxiety": 0.5}
    hb.apply_mode(st, "tease_spook", {"tease_spook": {}, "base_koakuma": {}})
    assert st["current_mode"] == "tease_spook"
    hb.reset_on_input(st)
    assert st["anxiety"] == 0.2 and st["current_mode"] == "base_koakuma"
    # キャラが持っていないモードには切り替えない
    st = {"current_mode": "default"}
    hb.apply_mode(st, "panic_cling", {"default": {}})
    assert st["current_mode"] == "default"


def test_new_characters_on_and_claude_off_by_default():
    # 新しいキャラ（heartbeat を書いていない）は ON、Claude はテンプレートで OFF（2026-11-19 文豪の決定）
    assert hb.rule_for({})["enabled"]
    v = hb.evaluate(hb.rule_for({"heartbeat": {"enabled": False}}), idle_state(300), time.time(), 60, Always())
    assert not v.fire and v.reason == "off"
    # character.json で明示的に OFF にしたら、settings で ON にしても鳴らない
    assert not hb.rule_for({"heartbeat": {"enabled": False}}, force_enabled=True)["enabled"]


def test_presets_change_personality():
    quiet = hb.rule_for({"heartbeat": {"preset": "quiet"}})
    clingy = hb.rule_for({"heartbeat": {"preset": "clingy", "max_pings": 5}})
    assert quiet["max_pings"] == 1 and quiet["minutes_to_max"] == 480 and "一言だけ" in quiet["directives"]["1"]
    assert clingy["minutes_to_max"] == 60 and clingy["max_pings"] == 5  # 数値は preset の上に重なる
    assert hb.rule_for({"heartbeat": {"preset": "???"}})["preset"] == "normal"
    # 同じ放置時間でも、甘えん坊のほうが確率が高い
    st = idle_state(60)
    assert hb.evaluate(clingy, dict(st), time.time(), 60, Never(), hour=12).prob > \
        hb.evaluate(hb.rule_for({}), dict(st), time.time(), 60, Never(), hour=12).prob
    # 静かは90分たつまで振らない
    assert hb.evaluate(quiet, idle_state(60), time.time(), 60, Always()).reason == "idle_short"


def test_template_rule_used_when_user_copy_has_none():
    tmpl = {"heartbeat": {"enabled": False, "preset": "quiet"}}
    assert not hb.rule_for({}, template_meta=tmpl)["enabled"]
    assert hb.rule_for({"heartbeat": {"enabled": True}}, template_meta=tmpl)["preset"] == "normal"


def test_pings_stop_at_max():
    now = time.time()
    st = idle_state(200, consecutive_pings=3)
    assert hb.evaluate(RULE, st, now, 60, Always()).reason == "max_pings"
    st = idle_state(200, consecutive_pings=1)
    calm = hb.rule_for({"heartbeat": {"anxiety_per_hour": 0}})  # 不安が溜まらなければ連投の段階で話す
    v = hb.evaluate(calm, st, now, 60, Always(), target="ぷるり区民", hour=12)
    assert v.fire and v.ping == 2 and "2回目" in v.directive
    assert st["boredom"] == 0.85  # 鳴いたぶん 0.15 下がる


def _make_idle(kernel, cid, minutes):
    char = kernel.registry.get(cid)
    st = memory.load_state(char)
    st["last_chat_time"] = int(time.time() - minutes * 60)
    memory.save_state(char, st)
    return char


async def test_tick_fires_once_in_dm_and_ping_is_not_user_input(kernel):
    iroha = _make_idle(kernel, "nanakiba_iroha", 180)
    mock.SCRIPT.append("ねぇ〜、放置しすぎじゃない？")
    fired = await kernel.heartbeat_tick(dt=600, rng=Always())
    assert fired == ["nanakiba_iroha"]
    await kernel.wait("dm:nanakiba_iroha")
    hist = kernel.rooms.history("dm:nanakiba_iroha")
    assert [m["kind"] for m in hist] == ["heartbeat", "char"]
    assert hist[0]["text"].startswith(hb.PING_TAG)
    st = memory.load_state(iroha)
    assert st["consecutive_pings"] == 1 and st["boredom"] == 0.85  # ping は入力に数えない（退屈は鳴いたぶんだけ下がる）
    # ping の文は全メモに入らず、キャラの返事だけ残る
    buf = memory.scratchpad_buffer(iroha, "dm:nanakiba_iroha")
    assert hb.PING_TAG not in buf and "放置しすぎ" in buf
    # Claude は既定で OFF
    assert ("dm:claude", "claude", "chat") not in kernel.sessions


async def test_user_reply_resets_pings(kernel):
    iroha = _make_idle(kernel, "nanakiba_iroha", 180)
    mock.SCRIPT.extend(["ねぇ〜", "おかえり♡"])
    await kernel.heartbeat_tick(dt=600, rng=Always())
    await kernel.wait("dm:nanakiba_iroha")
    await kernel.post("dm:nanakiba_iroha", "ただいま")
    await kernel.wait("dm:nanakiba_iroha")
    st = memory.load_state(iroha)
    assert st["consecutive_pings"] == 0 and st["boredom"] == 0.0


async def test_guards_hold_fire(kernel):
    _make_idle(kernel, "nanakiba_iroha", 180)
    # 直近にユーザー入力があった
    kernel.last_user_input = time.time()
    assert await kernel.heartbeat_tick(dt=600, rng=Always()) == []
    kernel.last_user_input = 0.0
    # 誰かが鳴った直後はクールダウン
    kernel._last_ping_at = time.time()
    assert await kernel.heartbeat_tick(dt=600, rng=Always()) == []
    kernel._last_ping_at = 0.0
    # 全体 OFF
    kernel.settings.set("heartbeat.enabled", False)
    assert await kernel.heartbeat_tick(dt=600, rng=Always()) == []


async def test_only_one_character_per_tick(kernel):
    _make_idle(kernel, "nanakiba_iroha", 180)
    _make_idle(kernel, "claude", 180)
    kernel.set_heartbeat("claude", enabled=True)
    mock.SCRIPT.extend(["ねぇ〜"])
    fired = await kernel.heartbeat_tick(dt=600, rng=Always())
    assert len(fired) == 1


async def test_group_input_counts_as_reply(kernel):
    iroha = _make_idle(kernel, "nanakiba_iroha", 180)
    kernel.rooms.create_group("dev", "開発会議", ["nanakiba_iroha"])
    mock.SCRIPT.append("はーい")
    await kernel.post("dev", "いろは見てる？")
    await kernel.wait("dev")
    assert memory.load_state(iroha)["boredom"] == 0.0


async def test_clock_starts_and_stops(kernel):
    import asyncio

    kernel.settings.set("reminders.check_interval_sec", 0.01)
    await kernel.start()
    await asyncio.sleep(0.05)
    assert kernel._clock is not None and not kernel._clock.done()
    await kernel.stop()
    assert kernel._clock is None



async def test_set_heartbeat_writes_character_json(kernel, paths):
    import json

    f = paths.characters / "claude" / "character.json"
    meta = json.loads(f.read_text(encoding="utf-8"))
    meta.pop("heartbeat", None)  # 前の版で入れた（heartbeat を持っていない）Claude
    f.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    kernel.registry.get("claude").meta.pop("heartbeat", None)
    brief = {c["character_id"]: c["heartbeat"] for c in kernel.character_list()}
    assert brief["claude"]["enabled"] is False and brief["claude"]["preset"] == "quiet"  # テンプレートのルールが効く
    assert brief["nanakiba_iroha"]["enabled"]
    on = kernel.set_heartbeat("claude", enabled=True)
    assert on["enabled"] and on["preset"] == "quiet" and on["max_pings"] == 1
    assert json.loads(f.read_text(encoding="utf-8"))["heartbeat"] == {"enabled": True, "preset": "quiet"}
    assert kernel.set_heartbeat("claude", preset="shy")["preset"] == "shy"
    import pytest

    with pytest.raises(ValueError):
        kernel.set_heartbeat("claude", preset="loud")
    with pytest.raises(ValueError):
        kernel.set_heartbeat("../x", enabled=True)


async def test_claude_off_never_fires(kernel):
    _make_idle(kernel, "claude", 600)
    kernel.set_heartbeat("nanakiba_iroha", enabled=False)
    assert await kernel.heartbeat_tick(dt=600, rng=Always()) == []


async def test_kernel_switches_to_anxiety_mode_and_back(kernel):
    iroha = _make_idle(kernel, "nanakiba_iroha", 30)
    st = memory.load_state(iroha)
    st["anxiety"] = 0.8
    st["affection"] = 0.8  # Lv.3（沼）：テンプレートの甘い不安の指示がそのまま出る
    st["current_mode"] = "base_koakuma"
    memory.save_state(iroha, st)
    mock.SCRIPT.extend(["こわいよぉ…はやく戻ってきて", "おかえり♡", "うん♡"])
    assert await kernel.heartbeat_tick(dt=600, rng=Always()) == ["nanakiba_iroha"]
    await kernel.wait("dm:nanakiba_iroha")
    st = memory.load_state(iroha)
    assert st["current_mode"] == "panic_cling"
    sess = kernel.sessions[("dm:nanakiba_iroha", "nanakiba_iroha", "chat")].session
    assert "すがる" in sess.received[-1] or "すがりつく" in sess.received[-1]
    await kernel.post("dm:nanakiba_iroha", "ただいま")
    await kernel.wait("dm:nanakiba_iroha")
    st = memory.load_state(iroha)
    assert abs(st["anxiety"] - 0.5) < 1e-6  # 返事で -0.30
    assert st["current_mode"] in ("tease_spook", "quiet_cling")  # まだ不安なので一段やわらげたモード
    await kernel.post("dm:nanakiba_iroha", "ここにいるよ")
    await kernel.wait("dm:nanakiba_iroha")
    st = memory.load_state(iroha)
    assert st["current_mode"] == "base_koakuma" and "heartbeat_prev_mode" not in st



async def test_limits_from_settings_and_per_character(kernel):
    # 全キャラ共通の上限・間隔は settings、キャラごとは character.json。キャラが勝つ
    kernel.settings.set("heartbeat.limits.max_pings", 5)
    kernel.settings.set("heartbeat.limits.min_gap_min", 30)
    iroha = kernel.registry.get("nanakiba_iroha")
    rule = kernel.heartbeat_rule(iroha)
    assert rule["max_pings"] == 5 and rule["min_gap_min"] == 30
    b = kernel.set_heartbeat("nanakiba_iroha", values={"max_pings": 0, "min_gap_min": "12"})
    assert b["max_pings"] == 0 and b["min_gap_min"] == 12
    # 0 は上限なし：何回連投していても止めない
    st = idle_state(300, consecutive_pings=50)
    assert hb.evaluate(kernel.heartbeat_rule(iroha), st, time.time(), 60, Always(), hour=12).fire
    # None で消すと設定の値に戻る
    assert kernel.set_heartbeat("nanakiba_iroha", values={"max_pings": None})["max_pings"] == 5
    import pytest

    with pytest.raises(ValueError):
        kernel.set_heartbeat("nanakiba_iroha", values={"tick_sec": 1})
    with pytest.raises(ValueError):
        kernel.set_heartbeat("nanakiba_iroha", values={"max_pings": -1})


async def test_api_character_heartbeat(kernel):
    from ttl.server import dispatch

    r = await dispatch(kernel, "character.heartbeat", {"character_id": "claude", "enabled": True, "max_pings": 2})
    assert r["enabled"] and r["max_pings"] == 2


def test_state_values_span_full_0_to_1_range():
    """状態値に 0〜1 より狭い個別の上限（0.6 / 0.95）や下限（0.3）を掛けない。"""
    st = idle_state(600)  # 10時間放置 → anxiety=1.0, curiosity_wait<1.0
    hb.evaluate(RULE, st, time.time(), 60, Never(), hour=12)
    assert st["anxiety"] == 1.0

    st_long = idle_state(900)  # 15時間放置 → curiosity_wait=1.0
    hb.evaluate(RULE, st_long, time.time(), 60, Never(), hour=12)
    assert st_long["curiosity_wait"] == 1.0

    # 短い放置で発火したとき boredom は 0.3 で止まらず 0.0 まで下がる
    st_low = idle_state(12)  # boredom = 0.1
    v = hb.evaluate(RULE, st_low, time.time(), 60, Always(), hour=12)
    assert v.fire and st_low["boredom"] == 0.0

    # 一時的な危機モード（s5_crisis）を通常戻り先（heartbeat_prev_mode）として上書きしない
    st_crisis = {"current_mode": "s5_crisis", "anxiety": 0.9}
    hb.apply_mode(st_crisis, "panic_cling", {"s5_crisis": {}, "panic_cling": {}, "s1_inquiry": {}})
    assert st_crisis["current_mode"] == "panic_cling"
    assert "heartbeat_prev_mode" not in st_crisis


def test_memory_recall_picks_and_deduplicates_with_privacy(tmp_path):
    char_root = tmp_path / "char"
    (char_root / "long_term_memory" / "people" / "文豪").mkdir(parents=True)
    (char_root / "long_term_memory" / "projects").mkdir(parents=True)
    (char_root / "focus_cache").mkdir(parents=True)

    (char_root / "long_term_memory" / "people" / "文豪" / "diary_log.md").write_text(
        "# 日記\n\n## 2026-11-21 プリンの約束\n画面テストのお礼に固めプリンをおごってもらう約束をした。絶対忘れないからね。\n",
        encoding="utf-8",
    )
    (char_root / "long_term_memory" / "projects" / "public_note.md").write_text(
        "# 知識\n\n## カードゲーム企画\nSiege÷Zeke の7色チュートリアル台本と盤面演出をみんなで詰めていた。\n",
        encoding="utf-8",
    )
    (char_root / "focus_cache" / "current_focus.md").write_text(
        "# Focus\n\n## 進行中の制作\nTTL の Webhook 連携と立ち絵ランタイムの動作確認を続けているところ。\n",
        encoding="utf-8",
    )

    rule = {"memory_recall": True, "memory_recall_prob": 1.0}
    # 未解禁（private_unlocked=False）では people/ 配下の私的日記を拾わない
    st_pub = {}
    seen_pub = set()
    for i in range(6):
        rec = hb.pick_recall_snippet(char_root, st_pub, rule=rule, rng=random.Random(i), private_unlocked=False)
        assert rec is not None
        seen_pub.add(rec["id"])
    assert not any("people/" in x for x in seen_pub)

    # 解禁済み（private_unlocked=True）では日記も拾い、重複回避で順に回る
    st_priv = {}
    r1 = hb.pick_recall_snippet(char_root, st_priv, rule=rule, rng=random.Random(1), private_unlocked=True, target="文豪")
    r2 = hb.pick_recall_snippet(char_root, st_priv, rule=rule, rng=random.Random(1), private_unlocked=True, target="文豪")
    assert r1 is not None and r2 is not None and r1["id"] != r2["id"]
    assert len(st_priv["heartbeat_recent_recalls"]) == 2

    # panic_cling 中は思い出を混ぜない
    assert hb.pick_recall_snippet(char_root, st_priv, rule=rule, mode="panic_cling", rng=random.Random(1), private_unlocked=True) is None

    # ping_text に自然に組み込まれる
    txt = hb.ping_text(hb.Verdict(True, "fire", directive="様子を覗く"), recall=r1)
    assert hb.PING_TAG in txt and r1["title"] in txt


async def test_kernel_heartbeat_includes_recalled_memory(kernel):
    iroha = _make_idle(kernel, "nanakiba_iroha", 180)
    st = memory.load_state(iroha)
    st["private_mode_unlocked"] = True
    st["active_target_person"] = "文豪"
    memory.save_state(iroha, st)
    diary = iroha.root / "long_term_memory" / "people" / "文豪" / "diary_log.md"
    diary.parent.mkdir(parents=True, exist_ok=True)
    diary.write_text(
        "# 日記\n\n## 2026-11-21 固めプリンの約束\nテストに付き合ったお礼に固めプリンをおごってもらう大事な約束をした。\n",
        encoding="utf-8",
    )
    # 必ず思い出を引くようにテスト用確率を 1.0 に設定
    iroha.meta.setdefault("heartbeat", {})["memory_recall_prob"] = 1.0
    mock.SCRIPT.append("ねえねえ、プリンの約束忘れてないよね？")
    class AlwaysLow(Always):
        def random(self):  # 思い出を添える確率（夜は 0.4 まで下がる）も必ず当てる
            return 0.0

    fired = await kernel.heartbeat_tick(dt=600, rng=AlwaysLow())
    assert fired == ["nanakiba_iroha"]
    await kernel.wait("dm:nanakiba_iroha")
    hb_msg = kernel.rooms.history("dm:nanakiba_iroha")[0]["text"]
    assert "ふと思い出した過去の記憶" in hb_msg or "いま気になっている進行中の話題" in hb_msg
    assert memory.load_state(iroha).get("heartbeat_recent_recalls")
