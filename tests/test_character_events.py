"""キャラクターイベント機構（docs/spec/10）と iroha_events Phase 1 のテスト。"""

from __future__ import annotations

import importlib.util
import json
import random
import shutil
from pathlib import Path
from typing import Any

import pytest

from ttl import characters, extensions, memory, surface

REPO_ROOT = Path(__file__).resolve().parents[1]
IROHA_EXT_SRC = REPO_ROOT / "extensions" / "iroha_events"


def _load_iroha_module():
    spec = importlib.util.spec_from_file_location("test_iroha_events_mod", IROHA_EXT_SRC / "main.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_shaper_strips_event_tags_and_records_them():
    captured: list[str] = []
    shaper = surface.Shaper(
        room_id="dm:nanakiba_iroha",
        turn_id="t1",
        speaker="nanakiba_iroha",
        speaker_name="虹牙 いろは",
        mode="casual_banter",
        modes={"casual_banter": {"joy": 0.6, "anger": 0.0, "sorrow": 0.0, "fun": 0.75},
               "jealous_sulk": {"joy": 0.05, "anger": 0.55, "sorrow": 0.45, "fun": 0.05}},
        on_event=captured.append,
    )
    recs = shaper.feed("[EV: jealous][MODE: jealous_sulk]画面、見えちゃったんだけど。浮気したでしょ……ばか。\n")
    recs += shaper.finish()
    speech_text = "".join(r["text"] for r in recs if r["type"] == "speech")
    assert "[EV:" not in speech_text
    assert "[MODE:" not in speech_text
    assert "浮気したでしょ" in speech_text
    assert shaper.event_tags == ["jealous"]
    assert captured == ["jealous"]
    assert shaper.mode == "jealous_sulk"


def test_memory_merge_event_state(tmp_path: Path):
    char_root = characters.scaffold(tmp_path, "nanakiba_iroha", "虹牙 いろは", "mock")
    char = characters.load_character(char_root)
    assert char is not None

    st = memory.merge_event_state(
        char,
        {
            "events_cleared": ["intro_tuskbatch"],
            "event_cooldowns": {"gamerseye_peek_last_ts": 1234.5},
            "pending_event": {"id": "gamerseye_peek", "phase": "ask", "turns": 0},
            "event_flags": {"k1": True, "k2": "v"},
            "jealous_sulk_active": True,
        },
    )
    assert st["events_cleared"] == ["intro_tuskbatch"]
    assert st["event_cooldowns"]["gamerseye_peek_last_ts"] == 1234.5
    assert st["pending_event"]["id"] == "gamerseye_peek"
    assert st["event_flags"] == {"k1": True, "k2": "v"}
    assert st["jealous_sulk_active"] is True

    # Dedupe events_cleared and delete flag with None
    st2 = memory.merge_event_state(
        char,
        {
            "events_cleared": ["intro_tuskbatch", "name_unlock"],
            "pending_event": None,
            "event_flags": {"k1": None},
            "jealous_sulk_active": False,
        },
    )
    assert st2["events_cleared"] == ["intro_tuskbatch", "name_unlock"]
    assert st2["pending_event"] is None
    assert st2["event_flags"] == {"k2": "v"}
    assert st2["jealous_sulk_active"] is False


def test_extension_host_loads_iroha_events_and_scopes_speakers(tmp_path: Path):
    ext_base = tmp_path / "extensions"
    shutil.copytree(IROHA_EXT_SRC, ext_base / "iroha_events")

    host = extensions.ExtensionHost.load(ext_base, ["iroha_events"])
    assert "iroha_events" in host.modules
    assert not host.problems

    # Non-Iroha speaker should be skipped
    res_hiro = host.on_before_turn({
        "room_id": "dm:hiro_personal",
        "room_kind": "private",
        "speaker": "hiro_personal",
        "state": {"affection": 0.5, "private_mode_unlocked": False},
        "user_messages": [{"kind": "user", "text": "おはよう"}],
        "is_heartbeat": False,
    })
    assert res_hiro["prompt_notes"] == []

    # Iroha at affection 0.50 with private_mode_unlocked=False triggers name_unlock_serious
    res_iroha = host.on_before_turn({
        "room_id": "dm:nanakiba_iroha",
        "room_kind": "private",
        "speaker": "nanakiba_iroha",
        "state": {"affection": 0.50, "private_mode_unlocked": False},
        "user_messages": [{"kind": "user", "text": "今日も話そ"}],
        "is_heartbeat": False,
    })
    assert res_iroha["mode"] == "name_unlock_serious"
    assert any("名前呼び解禁" in n for n in res_iroha["prompt_notes"])


def test_iroha_intro_tuskbatch_flow():
    mod = _load_iroha_module()
    ext = mod.IrohaEventsExtension(observer=lambda _cfg: {"titles": [], "images": []})

    # Turn 1 after_turn: multiple files edited -> schedules intro_tuskbatch
    after1 = ext.on_after_turn({
        "speaker": "nanakiba_iroha",
        "state": {"affection": 0.20, "events_cleared": []},
        "touched_files": ["a.py", "b.py"],
        "tool_names": ["edit_file", "edit_file"],
        "event_tags": [],
        "interrupted": False,
    })
    pending = after1["state_patch"]["pending_event"]
    assert pending["id"] == "intro_tuskbatch"
    assert pending["phase"] == "offer"

    # Turn 2 before_turn: injects /tuskbatch onboarding prompt
    before2 = ext.on_before_turn({
        "room_kind": "private",
        "speaker": "nanakiba_iroha",
        "state": {"affection": 0.20, "pending_event": pending, "events_cleared": []},
        "user_messages": [{"kind": "user", "text": "やっと終わった〜"}],
        "is_heartbeat": False,
    })
    assert "/tuskbatch" in before2["prompt_note"]
    pending2 = before2["state_patch"]["pending_event"]
    assert pending2["phase"] == "offered"

    # Turn 3 before_turn + after_turn: user tries /tuskbatch -> clears & awards affection
    before3 = ext.on_before_turn({
        "room_kind": "private",
        "speaker": "nanakiba_iroha",
        "state": {"affection": 0.20, "pending_event": pending2, "events_cleared": []},
        "user_messages": [{"kind": "user", "text": "/tuskbatch って何？"}],
        "is_heartbeat": False,
    })
    assert "intro_tuskbatch" in before3["state_patch"]["events_cleared"]
    assert before3["state_patch"]["pending_event"] is None

    after3 = ext.on_after_turn({
        "speaker": "nanakiba_iroha",
        "state": {
            "affection": 0.20,
            "events_cleared": ["intro_tuskbatch"],
            "event_flags": before3["state_patch"]["event_flags"],
        },
        "touched_files": [],
        "tool_names": [],
        "event_tags": [],
        "interrupted": False,
    })
    assert after3["state_deltas"]["affection"] == pytest.approx(0.03)
    assert after3["state_patch"]["event_flags"]["tuskbatch_bonus_pending"] is None


def test_iroha_gamerseye_jealous_and_comfort_recovery():
    mod = _load_iroha_module()
    fake_png = ("image/png", b"\x89PNG\r\n\x1a\nFAKE")
    ext = mod.IrohaEventsExtension(
        observer=lambda _cfg: {"titles": ["ホロライブ切り抜き - YouTube"], "images": [fake_png]},
        now_fn=lambda: 100_000.0,
        rng=random.Random(0),
    )

    # Step 1: Heartbeat organically asks to peek desktop
    state: dict[str, Any] = {
        "affection": 0.40,
        "private_mode_unlocked": True,
        "events_cleared": ["milestone_lv2", "name_unlock"],
        "event_cooldowns": {},
    }
    b1 = ext.on_before_turn({
        "room_kind": "private",
        "speaker": "nanakiba_iroha",
        "state": state,
        "user_messages": [{"kind": "heartbeat", "text": "ping"}],
        "is_heartbeat": True,
    })
    assert b1["state_patch"]["pending_event"]["id"] == "gamerseye_peek"
    assert b1["state_patch"]["pending_event"]["phase"] == "ask"
    assert "デスクトップ見ていい" in b1["prompt_note"]

    # Step 2: User agrees -> read-only observe -> jealous_sulk triggered + image attached
    state["pending_event"] = b1["state_patch"]["pending_event"]
    b2 = ext.on_before_turn({
        "room_kind": "private",
        "speaker": "nanakiba_iroha",
        "state": state,
        "user_messages": [{"kind": "user", "text": "いいよ、見てみな"}],
        "is_heartbeat": False,
    })
    assert b2["mode"] == "jealous_sulk"
    assert b2["images"] == [fake_png]
    assert b2["state_patch"]["jealous_sulk_active"] is True
    assert b2["state_patch"]["pending_event"]["phase"] == "sulk"

    # Step 3: 1st comfort ("ごめん") -> still sulking (1/2)
    state["pending_event"] = b2["state_patch"]["pending_event"]
    b3 = ext.on_before_turn({
        "room_kind": "private",
        "speaker": "nanakiba_iroha",
        "state": state,
        "user_messages": [{"kind": "user", "text": "ごめんって！"}],
        "is_heartbeat": False,
    })
    assert b3["mode"] == "jealous_sulk"
    assert b3["state_patch"]["pending_event"]["comfort"] == 1

    # Step 4: 2nd comfort (/pat) -> recovers to blush + awards +0.08 affection in after_turn
    state["pending_event"] = b3["state_patch"]["pending_event"]
    b4 = ext.on_before_turn({
        "room_kind": "private",
        "speaker": "nanakiba_iroha",
        "state": state,
        "user_messages": [{"kind": "action", "text": "（頭を撫でられた）"}],
        "is_heartbeat": False,
    })
    assert b4["mode"] == "blush"
    assert b4["state_patch"]["jealous_sulk_active"] is False
    assert b4["state_patch"]["pending_event"] is None

    state["event_flags"] = b4["state_patch"]["event_flags"]
    a4 = ext.on_after_turn({
        "speaker": "nanakiba_iroha",
        "state": state,
        "touched_files": [],
        "tool_names": [],
        "event_tags": [],
        "interrupted": False,
    })
    assert a4["state_deltas"]["affection"] == pytest.approx(0.08)


def test_iroha_gamerseye_normal_work_and_llm_vision_jealous():
    mod = _load_iroha_module()
    ext = mod.IrohaEventsExtension(
        observer=lambda _cfg: {"titles": ["Visual Studio Code"], "images": []},
        now_fn=lambda: 200_000.0,
    )
    state: dict[str, Any] = {
        "affection": 0.40,
        "private_mode_unlocked": True,
        "events_cleared": ["milestone_lv2", "name_unlock"],
    }
    # Explicit peek request skips ask phase
    b1 = ext.on_before_turn({
        "room_kind": "private",
        "speaker": "nanakiba_iroha",
        "state": state,
        "user_messages": [{"kind": "user", "text": "デスクトップ見ていいよ"}],
        "is_heartbeat": False,
    })
    assert b1["state_patch"]["pending_event"]["phase"] == "peek_eval"
    assert "Visual Studio Code" in b1["prompt_note"]

    # Case A: LLM emits [EV: peek_ok] -> normal work completion +0.04
    state["pending_event"] = b1["state_patch"]["pending_event"]
    a_ok = ext.on_after_turn({
        "speaker": "nanakiba_iroha",
        "state": state,
        "touched_files": [],
        "tool_names": [],
        "event_tags": ["peek_ok"],
        "interrupted": False,
    })
    assert a_ok["state_patch"]["pending_event"] is None
    assert a_ok["state_deltas"]["affection"] == pytest.approx(0.04)

    # Case B: LLM sees another girl in screenshot and emits [EV: jealous] -> enters sulk
    a_j = ext.on_after_turn({
        "speaker": "nanakiba_iroha",
        "state": state,
        "touched_files": [],
        "tool_names": [],
        "event_tags": ["jealous"],
        "interrupted": False,
    })
    assert a_j["mode"] == "jealous_sulk"
    assert a_j["state_patch"]["jealous_sulk_active"] is True
    assert a_j["state_patch"]["pending_event"]["phase"] == "sulk"


def test_iroha_name_unlock_completes_on_private_mode():
    mod = _load_iroha_module()
    ext = mod.IrohaEventsExtension()
    a1 = ext.on_after_turn({
        "speaker": "nanakiba_iroha",
        "state": {
            "affection": 0.60,
            "private_mode_unlocked": True,
            "events_cleared": [],
            "pending_event": {"id": "name_unlock_serious", "phase": "ask", "turns": 1},
        },
        "touched_files": [],
        "tool_names": [],
        "event_tags": [],
        "interrupted": False,
    })
    assert "name_unlock" in a1["state_patch"]["events_cleared"]
    assert a1["state_patch"]["pending_event"] is None


async def test_kernel_runs_extension_before_and_after_turn(kernel, paths):
    from ttl.adapters import mock

    ext_dir = paths.extensions / "probe_ext"
    ext_dir.mkdir(parents=True, exist_ok=True)
    (ext_dir / "extension.json").write_text(
        json.dumps({
            "extension_id": "probe_ext",
            "kind": "module",
            "entry": "main.py",
            "speakers": ["nanakiba_iroha"],
            "core_compatibility": {"ttl_surface_schema": 1},
        }),
        encoding="utf-8",
    )
    (ext_dir / "main.py").write_text(
        """
seen = {}
def on_before_turn(ctx):
    seen["before"] = ctx["speaker"]
    return {
        "prompt_note": "【イベントテスト】プロット指示",
        "mode": "jealous_sulk",
        "state_patch": {"pending_event": {"id": "test_ev", "phase": "active"}},
    }
def on_after_turn(ctx):
    seen["after_tags"] = list(ctx.get("event_tags") or [])
    return {
        "state_patch": {"pending_event": None, "events_cleared": ["test_ev"]},
        "state_deltas": {"affection": 0.05},
    }
""",
        encoding="utf-8",
    )
    kernel.ext = extensions.ExtensionHost.load(paths.extensions, ["probe_ext"])
    char = kernel.registry.get("nanakiba_iroha")
    assert char is not None
    state0 = memory.load_state(char)
    state0["affection"] = 0.40
    memory.save_state(char, state0)

    mock.SCRIPT.append("[EV: done]テスト返答だよ")
    await kernel.post("dm:nanakiba_iroha", "やっほー")
    await kernel.wait("dm:nanakiba_iroha")

    st = memory.load_state(char)
    assert "test_ev" in (st.get("events_cleared") or [])
    assert st.get("pending_event") is None
    assert st["affection"] >= 0.45
    mod = kernel.ext.modules["probe_ext"]
    assert mod.seen["before"] == "nanakiba_iroha"
    assert mod.seen["after_tags"] == ["done"]
    # Prompt note was injected into session input and [EV: done] was stripped from history
    sess = kernel.sessions[("dm:nanakiba_iroha", "nanakiba_iroha", "chat")].session
    assert "【イベントテスト】プロット指示" in sess.received[-1]
    hist = kernel.rooms.history("dm:nanakiba_iroha")
    assert "[EV:" not in hist[-1]["text"]
    assert "テスト返答だよ" in hist[-1]["text"]


# ---------------------------------------------------------------- Phase 2（Tusk Family 小ネタ）


class _FixedRng:
    """random() はいつも同じ値、choice() は先頭を返す。"""

    def __init__(self, value: float):
        self.value = value

    def random(self) -> float:
        return self.value

    def choice(self, seq):
        return seq[0]


def _phase2_ext(mod, tmp_path: Path, now: float = 1_000_000.0, rng_value: float = 0.99, **cfg):
    conf = json.loads((IROHA_EXT_SRC / "config.json").read_text(encoding="utf-8"))
    conf["gamerseye_peek_enabled"] = False  # 覗き見のランダムを止めて Phase 2 だけ見る
    conf.update(cfg)
    path = tmp_path / "config.json"
    path.write_text(json.dumps(conf, ensure_ascii=False), encoding="utf-8")
    offline = mod.SiegeZekeNeta(fetch=_no_net, cache_path=tmp_path / "neta_cache.json")
    return mod.IrohaEventsExtension(config_path=path, observer=lambda _c: {"titles": [], "images": []},
                                    now_fn=lambda: now, rng=_FixedRng(rng_value), neta=offline)


def _no_net(url: str, timeout: float) -> bytes:
    raise OSError("offline")


def _before(ext, state: dict[str, Any], text: str = "", *, hb: bool = False, kind: str = "private"):
    msgs = [{"kind": "heartbeat", "text": "ping"}] if hb else [{"kind": "user", "text": text}]
    return ext.on_before_turn({"room_kind": kind, "speaker": "nanakiba_iroha", "state": state,
                               "user_messages": msgs, "is_heartbeat": hb})


_LV2_STATE = {"affection": 0.35, "private_mode_unlocked": True,
              "events_cleared": ["milestone_lv2", "name_unlock", "intro_tuskbatch"]}


def test_iroha_cameo_act4_on_layout_and_tuskfolio_on_memory(tmp_path: Path):
    mod = _load_iroha_module()
    ext = _phase2_ext(mod, tmp_path)
    r = _before(ext, dict(_LV2_STATE), "この段組のマージンどう思う？")
    assert "Act4.1" in r["prompt_note"] and "1ミリ" in r["prompt_note"]
    cds = r["state_patch"]["event_cooldowns"]
    assert cds["cameo_act4_tuskfolio_last_ts"] == 1_000_000.0 and cds["cameo_last_ts"] == 1_000_000.0

    r = _before(ext, dict(_LV2_STATE), "このアプリメモリ食いすぎ")
    assert "Tuskfolio" in r["prompt_note"] and "脂肪" in r["prompt_note"]

    # クールダウン中は出ない（共通の間隔だけ過ぎても、ネタ自身の12時間が残っている）
    st = dict(_LV2_STATE, event_cooldowns={"cameo_last_ts": 1_000_000.0 - 7200,
                                           "cameo_act4_tuskfolio_last_ts": 1_000_000.0 - 7200})
    assert _before(ext, st, "レイアウト見て") == {}
    # 急ぎの作業中も出ない
    assert _before(ext, dict(_LV2_STATE), "レイアウトのバグ修正して") == {}


def test_iroha_cameo_act4_from_touched_layout_file(tmp_path: Path):
    mod = _load_iroha_module()
    ext = _phase2_ext(mod, tmp_path)
    after = ext.on_after_turn({"speaker": "nanakiba_iroha", "state": dict(_LV2_STATE),
                               "touched_files": ["book/main.folio"], "tool_names": ["write_file"],
                               "event_tags": [], "interrupted": False})
    assert after["state_patch"]["event_flags"]["cameo_act4_ready"] is True
    st = dict(_LV2_STATE, event_flags={"cameo_act4_ready": True})
    r = _before(ext, st, "できた")
    assert "Act4.1" in r["prompt_note"]
    assert r["state_patch"]["event_flags"] == {"cameo_act4_ready": None}


def test_iroha_cameo_kageokuri_after_image(tmp_path: Path):
    mod = _load_iroha_module()
    ext = _phase2_ext(mod, tmp_path)
    after = ext.on_after_turn({"speaker": "nanakiba_iroha", "state": dict(_LV2_STATE),
                               "touched_files": ["images/a.png"], "tool_names": ["generate_image"],
                               "event_tags": [], "interrupted": False})
    assert after["state_patch"]["event_flags"]["cameo_kageokuri_ready"] is True

    st = dict(_LV2_STATE, event_flags={"cameo_kageokuri_ready": True})
    assert _before(ext, st, hb=True) == {}  # Heartbeat では出さない（ジーグの乱数は外れ）
    r = _before(ext, st, "かわいいじゃん")
    assert "KAGEOKURI" in r["prompt_note"] and "generate_image" in r["prompt_note"]
    assert r["state_patch"]["event_flags"] == {"cameo_kageokuri_ready": None}
    assert r["state_patch"]["event_cooldowns"]["cameo_kageokuri_last_ts"] == 1_000_000.0

    # 自撮りを描いたターン自体ではクールダウン中なので次を予約しない
    st2 = dict(_LV2_STATE, event_cooldowns=r["state_patch"]["event_cooldowns"])
    after2 = ext.on_after_turn({"speaker": "nanakiba_iroha", "state": st2, "touched_files": [],
                                "tool_names": ["generate_image"], "event_tags": [], "interrupted": False})
    assert "cameo_kageokuri_ready" not in (after2.get("state_patch") or {}).get("event_flags", {})

    ext_off = _phase2_ext(mod, tmp_path, cameo_kageokuri_selfie=False)
    r = _before(ext_off, st, "かわいいじゃん")
    assert "generate_image" not in r["prompt_note"]


def test_iroha_cameo_siege_zeke_random_and_bored(tmp_path: Path):
    mod = _load_iroha_module()
    miss = _phase2_ext(mod, tmp_path, rng_value=0.99)
    assert _before(miss, dict(_LV2_STATE), hb=True) == {}
    assert _before(miss, dict(_LV2_STATE), "おはよ") == {}
    r = _before(miss, dict(_LV2_STATE), "ひまー")  # 退屈は必ず
    assert "7色TCG" in r["prompt_note"]
    assert r["state_patch"]["event_cooldowns"]["cameo_siege_zeke_last_ts"] == 1_000_000.0

    hit = _phase2_ext(mod, tmp_path, rng_value=0.1, siege_zeke_cards=["赤の突撃兵"], siege_zeke_promo="体験会あるよ")
    r = _before(hit, dict(_LV2_STATE), hb=True)
    assert "ジーグ" in r["prompt_note"] and "赤の突撃兵" in r["prompt_note"] and "体験会あるよ" in r["prompt_note"]

    # 小ネタ全部を OFF
    off = _phase2_ext(mod, tmp_path, rng_value=0.1, cameos_enabled=False)
    assert _before(off, dict(_LV2_STATE), "ひまー") == {}
    assert _before(off, dict(_LV2_STATE), "レイアウト見て") == {}


def test_iroha_sister_tasko_once_at_055(tmp_path: Path):
    mod = _load_iroha_module()
    ext = _phase2_ext(mod, tmp_path, sister_tasko_hint="YouTubeで名前を検索")
    assert _before(ext, dict(_LV2_STATE, affection=0.54), "おはよ") == {}
    st = dict(_LV2_STATE, affection=0.56)
    r = _before(ext, st, "おはよ")
    assert "たすこ" in r["prompt_note"] and "浮気" in r["prompt_note"] and "YouTubeで名前を検索" in r["prompt_note"]
    assert r["state_patch"]["events_cleared"] == ["cameo_sister_tasko"]
    # グループ・Heartbeat では出さない、済んだら二度と出ない
    assert _before(ext, st, "おはよ", kind="group") == {}
    assert _before(ext, st, hb=True) == {}
    done = dict(st, events_cleared=st["events_cleared"] + ["cameo_sister_tasko"])
    assert _before(ext, done, "おはよ") == {}
    # 名前呼び解禁が先
    first = _before(ext, dict(st, private_mode_unlocked=False, events_cleared=["milestone_lv2"]), "おはよ")
    assert first["mode"] == "name_unlock_serious"


# ---------------------------------------------------------------- ジーグの小ネタの仕入れ口

_STD_EX = (
    'import * as std_001 from "./std/std_001.js";\n'
    'import * as std_003_effects from "./std/std_003_effects.js";\n'
    'import * as sztb_090 from "./sztb/sztb_090.js";\n'
)
_STD_001 = """// STD-001
export const definition = {
  "id": "STD-001",
  "name": "マテリアル・スナイプ",
  "category": "Script",
  "color": null,
  "cost": 2,
  "classes": [],
  "text": "[if:相手がカードを配置した時]Ob以外のカード1枚を破壊する。"
};
"""


def test_siege_zeke_neta_from_repo_with_cache(tmp_path: Path):
    mod = _load_iroha_module()
    assert mod.parse_card_index(_STD_EX) == ["std/std_001.js", "sztb/sztb_090.js"]
    calls: list[str] = []
    base = "https://raw.githubusercontent.com/kujaku102-sketch/Siege_Zeke_openbeta/main/"

    def fetch(url: str, timeout: float) -> bytes:
        calls.append(url)
        if url == base + "src/cards/std_ex.js":
            return _STD_EX.encode()
        if url == base + "src/cards/std/std_001.js":
            return _STD_001.encode()
        raise OSError("404")

    cache = tmp_path / "neta_cache.json"
    neta = mod.SiegeZekeNeta(fetch=fetch, cache_path=cache)
    cfg = mod._load_config(tmp_path / "missing.json")
    line = neta.pick(cfg, _FixedRng(0.1), 1000.0)
    assert line.startswith("『マテリアル・スナイプ』（Script・コスト2）") and "破壊する" in line
    assert base + "src/cards/sztb_ex.js" in calls  # 取れない索引は飛ばす

    # 索引は1日1回だけ、つながらない時は控えから
    calls.clear()
    neta2 = mod.SiegeZekeNeta(fetch=_no_net, cache_path=cache)
    assert neta2.pick(cfg, _FixedRng(0.1), 2000.0) == line
    neta3 = mod.SiegeZekeNeta(fetch=fetch, cache_path=cache)
    neta3.pick(cfg, _FixedRng(0.1), 3000.0)
    assert not any(u.endswith("_ex.js") for u in calls)


def test_siege_zeke_neta_from_crawler_file_and_manual(tmp_path: Path):
    mod = _load_iroha_module()
    neta = mod.SiegeZekeNeta(fetch=_no_net, cache_path=tmp_path / "c.json")
    jl = tmp_path / "crawl.jsonl"
    jl.write_text('{"title": "β0.9.2 予定", "summary": "新色追加の噂", "url": "https://example.com/n"}\n', encoding="utf-8")
    cfg = {"siege_zeke_neta": {"source": "file", "path": str(jl)}}
    assert neta.pick(cfg, _FixedRng(0.1), 0.0) == "『β0.9.2 予定』 新色追加の噂（https://example.com/n）"
    arr = tmp_path / "crawl.json"
    arr.write_text(json.dumps({"items": ["ジーグが大会に出たらしい"]}, ensure_ascii=False), encoding="utf-8")
    cfg["siege_zeke_neta"]["path"] = str(arr)
    assert neta.pick(cfg, _FixedRng(0.1), 0.0) == "ジーグが大会に出たらしい"
    # 仕入れ口が空なら手書きの一覧
    cfg = {"siege_zeke_neta": {"source": "off"}, "siege_zeke_cards": ["赤の突撃兵"]}
    assert neta.pick(cfg, _FixedRng(0.1), 0.0) == "赤の突撃兵"
    assert neta.pick({"siege_zeke_neta": {"source": "repo"}}, _FixedRng(0.1), 0.0) == ""


def test_siege_zeke_cameo_carries_repo_card(tmp_path: Path):
    mod = _load_iroha_module()
    ext = _phase2_ext(mod, tmp_path, rng_value=0.1)
    ext.neta = mod.SiegeZekeNeta(
        fetch=lambda url, t: (_STD_EX if url.endswith("_ex.js") else _STD_001).encode(),
        cache_path=tmp_path / "n.json",
    )
    r = _before(ext, dict(_LV2_STATE), hb=True)
    assert "マテリアル・スナイプ" in r["prompt_note"]


_TASKO_CARD = """export const definition = {
  "id": "STD-215",
  "name": "虹牙 たすこ",
  "category": "Ob",
  "color": "黒",
  "cost": 5,
  "text": "限定配布。"
};
"""


def test_siege_zeke_special_tasko_card_once(tmp_path: Path):
    mod = _load_iroha_module()
    index = _STD_EX + 'import * as std_215 from "./std/std_215.js";\n'
    has_tasko = {"v": False}

    def fetch(url: str, timeout: float) -> bytes:
        if url.endswith("std_ex.js"):
            return (index if has_tasko["v"] else _STD_EX).encode()
        if url.endswith("std_215.js"):
            return _TASKO_CARD.encode()
        if url.endswith("std_001.js"):
            return _STD_001.encode()
        raise OSError("404")

    clock = {"t": 1_000_000.0}
    ext = _phase2_ext(mod, tmp_path, rng_value=0.1)
    ext.now_fn = lambda: clock["t"]
    ext.neta = mod.SiegeZekeNeta(fetch=fetch, cache_path=tmp_path / "n.json")

    # まだリポに無い：普通のカード
    r = _before(ext, dict(_LV2_STATE), hb=True)
    assert "お姉様" not in r["prompt_note"]

    # 次の日、索引に足された → 新しいカードだけ中身を見て、一度だけ特別セリフ
    has_tasko["v"] = True
    clock["t"] += 86400 + 60
    st = dict(_LV2_STATE, active_target_person="せんせー")
    r = _before(ext, st, hb=True)
    note = r["prompt_note"]
    assert "『虹牙 たすこ』（Ob・黒・コスト5）" in note
    assert "限定配布カード、せんせーもちゃんと手に入れてね。約束" in note
    assert "♡" not in note.split("「", 1)[1].split("」", 1)[0]  # Lv.3 前は♡を外す
    assert r["state_patch"]["events_cleared"] == ["cameo_card_sister_tasko"]

    done = dict(st, events_cleared=st["events_cleared"] + ["cameo_card_sister_tasko"], affection=0.7)
    clock["t"] += 86400
    r = _before(ext, done, hb=True)
    assert "お姉様" not in r["prompt_note"]

    # Lv.3 なら♡ありのまま
    ext2 = _phase2_ext(mod, tmp_path, rng_value=0.1)
    ext2.neta = ext.neta
    r = _before(ext2, dict(st, affection=0.7), hb=True)
    assert "約束♡" in r["prompt_note"]
