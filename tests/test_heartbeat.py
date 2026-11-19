"""Heartbeat（たすこの追加設計メモ §2）：Tick → キャラ別判定 → 発火した時だけ1回話す。"""

import random
import time

from ttl import heartbeat as hb
from ttl import memory
from ttl.adapters import mock

RULE = hb.rule_for({"heartbeat": {"enabled": True}})


class Always(random.Random):
    def random(self):
        return 0.0


class Never(random.Random):
    def random(self):
        return 0.999999


def idle_state(minutes, **kw):
    return {"last_chat_time": time.time() - minutes * 60, **kw}


def test_boredom_rises_with_idle_and_resets():
    st = idle_state(60)
    hb.evaluate(RULE, st, time.time(), 60, Never())
    assert abs(st["boredom"] - 0.5) < 0.01


def test_short_idle_never_fires():
    v = hb.evaluate(RULE, idle_state(5), time.time(), 60, Always())
    assert not v.fire and v.reason == "idle_short"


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
    # 同じ放置時間でも、甘えん坊のほうが鳴りやすい
    st = idle_state(60)
    pc = hb.evaluate(clingy, dict(st), time.time(), 600, Never()).prob
    pn = hb.evaluate(hb.rule_for({}), dict(st), time.time(), 600, Never()).prob
    assert pc > pn


def test_template_rule_used_when_user_copy_has_none():
    tmpl = {"heartbeat": {"enabled": False, "preset": "quiet"}}
    assert not hb.rule_for({}, template_meta=tmpl)["enabled"]
    assert hb.rule_for({"heartbeat": {"enabled": True}}, template_meta=tmpl)["preset"] == "normal"


def test_probability_does_not_depend_on_tick_length():
    st = idle_state(60)  # boredom 0.5 → 10分あたり 50%
    p60 = hb.evaluate(RULE, dict(st), time.time(), 60, Never()).prob
    p600 = hb.evaluate(RULE, dict(st), time.time(), 600, Never()).prob
    assert abs(p600 - 0.5) < 0.01
    assert abs(1 - (1 - p60) ** 10 - 0.5) < 0.01  # 1分 Tick を10回でも同じ 50%


def test_pings_stop_at_max_and_keep_gap():
    now = time.time()
    st = idle_state(200, consecutive_pings=3)
    assert hb.evaluate(RULE, st, now, 60, Always()).reason == "max_pings"
    st = idle_state(200, consecutive_pings=1, last_ping_time=now - 60)
    assert hb.evaluate(RULE, st, now, 60, Always()).reason == "gap"
    st = idle_state(200, consecutive_pings=1, last_ping_time=now - 3600)
    v = hb.evaluate(RULE, st, now, 60, Always(), target="ぷるり区民")
    assert v.fire and v.ping == 2 and "2回目" in v.directive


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
    assert st["consecutive_pings"] == 1 and st["boredom"] > 0.9  # ping で退屈は戻らない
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
    assert brief["claude"] == {"enabled": False, "preset": "quiet"}  # テンプレートのルールが効く
    assert brief["nanakiba_iroha"]["enabled"]
    assert kernel.set_heartbeat("claude", enabled=True) == {"enabled": True, "preset": "quiet"}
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
