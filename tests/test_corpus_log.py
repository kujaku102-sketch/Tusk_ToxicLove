"""学習用 Append-Only 月別 JSONL コーパスロガー（corpus_log.py）の単体・Kernel 統合テスト。"""

import asyncio
import json
from datetime import datetime, timezone, timedelta

from ttl import corpus_log, memory
from ttl.adapters import mock
from ttl.kernel import Kernel
from ttl.paths import Paths
from ttl.settings import Settings

JST = timezone(timedelta(hours=9))
DM = "dm:nanakiba_iroha"

META_1 = {
    "inner": "ちゃんと甘えてくれて嬉しいな",
    "gate": "PASS_RAW: 素直に受け止める",
    "mode": "casual_banter",
    "delta": {"affection": 0.02, "combat_focus": 0.0, "anxiety": -0.1, "boredom": -0.2},
    "voice": {"joy": 0.85, "anger": 0.0, "sorrow": 0.0, "fun": 0.8},
    "t13": False,
    "tone_note": "ご機嫌",
}


def _enable_corpus(paths: Paths, char_id: str, enabled: bool = True, **extra) -> None:
    f = paths.characters / char_id / "character.json"
    meta = json.loads(f.read_text(encoding="utf-8"))
    meta["corpus_log"] = {"enabled": enabled, **extra}
    f.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")


def _read_corpus(paths: Paths, char_id: str) -> list[dict]:
    d = paths.corpus_dir / char_id
    if not d.is_dir():
        return []
    rows = []
    for p in sorted(d.glob("*.jsonl")):
        for line in p.read_text(encoding="utf-8").splitlines():
            if line.strip():
                rows.append(json.loads(line))
    return rows


def test_opt_in_default_off(kernel: Kernel, paths: Paths) -> None:
    mock.SCRIPT[:] = [f"<turn_meta>{json.dumps(META_1, ensure_ascii=False)}</turn_meta>\nおはよー！"]
    asyncio.run(_post_and_wait(kernel, DM, "おはよー"))
    assert _read_corpus(paths, "nanakiba_iroha") == []


def test_char_explicit_false_overrides_global_setting(kernel: Kernel, paths: Paths) -> None:
    kernel.settings.set("corpus_log", {"enabled": True})
    _enable_corpus(paths, "nanakiba_iroha", enabled=False)
    kernel.reload()
    mock.SCRIPT[:] = [f"<turn_meta>{json.dumps(META_1, ensure_ascii=False)}</turn_meta>\n記録しないよ"]
    asyncio.run(_post_and_wait(kernel, DM, "テスト"))
    assert _read_corpus(paths, "nanakiba_iroha") == []


def test_turn_pat_rewind_regenerate_and_compile(kernel: Kernel, paths: Paths) -> None:
    _enable_corpus(paths, "nanakiba_iroha", enabled=True, history_tail_turns=4)
    kernel.reload()
    char = kernel.registry.get("nanakiba_iroha")
    assert char is not None
    # PRIVATE_CORE を解禁してテスト
    st = memory.load_state(char)
    st["private_mode_unlocked"] = True
    memory.save_state(char, st)

    # 1ターン目：ボツになる返答 -> regenerate で再生成 -> 採用返答 -> /pat で reward +1
    bad_reply = f"<turn_meta>{json.dumps(META_1, ensure_ascii=False)}</turn_meta>\nちょっとぎこちない返答。"
    good_reply = f"<turn_meta>{json.dumps(META_1, ensure_ascii=False)}</turn_meta>\nよしよし、戻ってきてえらいじゃん♡"
    pat_reply = f"<turn_meta>{json.dumps(META_1, ensure_ascii=False)}</turn_meta>\nんっ、頭なでなで嬉しい！"

    async def scenario():
        mock.SCRIPT[:] = [bad_reply]
        await _post_and_wait(kernel, DM, "ただいま、甘やかして")
        mock.SCRIPT[:] = [good_reply]
        await kernel.rewind_room(DM, regenerate=True)
        await kernel.wait(DM)
        mock.SCRIPT[:] = [pat_reply]
        await _post_and_wait(kernel, DM, "/pat")

    asyncio.run(scenario())

    rows = _read_corpus(paths, "nanakiba_iroha")
    types = [r["type"] for r in rows]
    assert types == ["turn", "reject", "turn", "feedback", "turn"], types

    t_bad, rej, t_good, fb, t_pat = rows
    assert t_bad["v"] == corpus_log.SCHEMA_VERSION
    assert t_bad["scope"] == "PRIVATE_CORE"
    assert t_bad["user"] == "ただいま、甘やかして"
    assert t_bad["meta"]["inner"] == META_1["inner"]
    assert "ぎこちない" in t_bad["speech"]
    assert t_bad["persona_hash"]

    assert rej["target_turn_id"] == t_bad["turn_id"]
    assert rej["reason"] == "regenerate"

    assert t_good["user"] == "ただいま、甘やかして"
    assert "よしよし" in t_good["speech"]

    assert fb["target_turn_id"] == t_good["turn_id"]
    assert fb["kind"] == "pat"
    assert fb["source"] == "slash_action"
    assert fb["reward"] == 1.0

    # /pat への返答ターンには history_tail に直前の会話が入っている
    assert any("よしよし" in h["text"] for h in t_pat["history_tail"])

    # 学習前コンパイラ（SFT / DPO 結合）の検証
    compiled = corpus_log.compile_dataset(paths.corpus_dir / "nanakiba_iroha")
    assert compiled["stats"]["total_turns"] == 3
    assert compiled["stats"]["rejected_count"] == 1
    assert compiled["stats"]["sft_count"] == 2
    assert compiled["stats"]["dpo_pairs"] == 1
    assert compiled["stats"]["positive_reward_turns"] == 1

    sft_by_id = {x["turn_id"]: x for x in compiled["sft"]}
    assert t_bad["turn_id"] not in sft_by_id
    assert sft_by_id[t_good["turn_id"]]["reward"] == 1.0
    assert sft_by_id[t_good["turn_id"]]["feedback_kinds"] == ["pat"]

    pair = compiled["dpo"][0]
    assert pair["rejected_turn_id"] == t_bad["turn_id"]
    assert pair["chosen_turn_id"] == t_good["turn_id"]
    assert pair["chosen_reward"] == 1.0


def test_undo_without_regenerate_records_undo_reason(kernel: Kernel, paths: Paths) -> None:
    _enable_corpus(paths, "nanakiba_iroha", enabled=True)
    kernel.reload()

    async def scenario():
        mock.SCRIPT[:] = [f"<turn_meta>{json.dumps(META_1, ensure_ascii=False)}</turn_meta>\n消されるセリフ"]
        await _post_and_wait(kernel, DM, "テスト発言")
        await kernel.rewind_room(DM, regenerate=False)

    asyncio.run(scenario())
    rows = _read_corpus(paths, "nanakiba_iroha")
    assert [r["type"] for r in rows] == ["turn", "reject"]
    assert rows[1]["reason"] == "undo"
    assert rows[1]["target_turn_id"] == rows[0]["turn_id"]


def test_find_recent_char_turn_id_respects_user_boundary() -> None:
    hist = [
        {"kind": "user", "speaker": "user", "text": "やっほー"},
        {"kind": "char", "speaker": "nanakiba_tasko", "turn_id": "t1", "text": "やっほ！"},
        {"kind": "action", "speaker": "user", "text": "（頭を撫でられた）"},
    ]
    # action は跨いで t1 に紐づく
    assert corpus_log.find_recent_char_turn_id(hist, "nanakiba_tasko") == "t1"
    # 間に別の user 発言が挟まったら古いターンへ誤爆しない
    hist.append({"kind": "user", "speaker": "user", "text": "次の話"})
    assert corpus_log.find_recent_char_turn_id(hist, "nanakiba_tasko") is None


def test_month_path_uses_yyyy_mm(tmp_path) -> None:
    dt = datetime(2026, 12, 2, 13, 15, 0, tzinfo=JST)
    p = corpus_log.month_path(tmp_path, "nanakiba_tasko", now=dt)
    assert p == tmp_path / "nanakiba_tasko" / "2026-12.jsonl"


def test_ext_event_touch_records_feedback(kernel: Kernel, paths: Paths) -> None:
    _enable_corpus(paths, "nanakiba_iroha", enabled=True)
    ext_dir = paths.extensions / "fake_waifu"
    ext_dir.mkdir(parents=True, exist_ok=True)
    (ext_dir / "extension.json").write_text(json.dumps({
        "schema_version": 1,
        "extension_id": "fake_waifu",
        "kind": "log_reader",
        "display_name": "Fake Waifu",
        "capabilities": ["post_ext_event"],
        "sends_events": ["touch"],
    }, ensure_ascii=False), encoding="utf-8")
    kernel.settings.set("extensions.enabled", ["fake_waifu"])
    kernel.reload()

    async def scenario():
        mock.SCRIPT[:] = [f"<turn_meta>{json.dumps(META_1, ensure_ascii=False)}</turn_meta>\nやっほ！"]
        await _post_and_wait(kernel, DM, "こんにちは")
        mock.SCRIPT[:] = [f"<turn_meta>{json.dumps(META_1, ensure_ascii=False)}</turn_meta>\nえへへ、くすぐったい"]
        t = await kernel.ext_event({
            "extension_id": "fake_waifu",
            "type": "touch",
            "character_id": "nanakiba_iroha",
            "part": "head",
            "gesture": "pat",
        })
        assert t is not None
        await kernel.wait(DM)

    asyncio.run(scenario())
    rows = _read_corpus(paths, "nanakiba_iroha")
    assert [r["type"] for r in rows] == ["turn", "feedback", "turn"]
    fb = rows[1]
    assert fb["target_turn_id"] == rows[0]["turn_id"]
    assert fb["kind"] == "pat"
    assert fb["source"] == "ext_touch:fake_waifu"
    assert fb["detail"] == "head"
    assert fb["reward"] == 1.0


async def _post_and_wait(kernel: Kernel, room_id: str, text: str) -> None:
    await kernel.post(room_id, text)
    await kernel.wait(room_id)
