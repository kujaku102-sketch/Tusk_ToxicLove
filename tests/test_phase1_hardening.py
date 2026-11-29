"""Phase 1 品質底上げ：即効バグ2件・split_reply個チャwork対応・過去ログ遡り/検索/巻き戻し・tool.status・使用量集計。"""

from __future__ import annotations

import time

from ttl import heartbeat, keys, rooms as rooms_mod, split_reply, usage_log
from ttl.adapters import ToolCall, mock
from ttl.rooms import Room


def test_heartbeat_seed_prompt_is_neutral():
    v = type("V", (), {"directive": "様子を聞く"})()
    text = heartbeat.ping_text(v, {"kind": "seed", "title": "新作", "excerpt": "話題になった"})
    assert "ユーザー" in text
    assert "せんせー" not in text
    assert all("いろは" not in label for _, label in keys.KEYS)


async def test_split_reply_private_work_and_override(kernel):
    dm = kernel.rooms.get("dm:nanakiba_iroha")
    assert dm is not None and dm.kind == "private"
    # 個チャは work モードでも既定で連投 ON
    assert split_reply.enabled(kernel.settings, "nanakiba_iroha", dm, kind="work") is True
    # 個チャのルーム設定で明示 OFF できる
    updated = await kernel.update_room("dm:nanakiba_iroha", {"purpose": "work", "split_reply": False})
    assert updated.split_reply is False
    assert split_reply.enabled(kernel.settings, "nanakiba_iroha", updated, kind="work") is False
    # 明示 ON ならグループ work でも分割する
    g = Room(room_id="g", kind="group", display_name="G", members=["nanakiba_iroha"], split_reply=True)
    assert split_reply.enabled(kernel.settings, "nanakiba_iroha", g, kind="work") is True


def test_room_page_beyond_memory_window_and_search(tmp_path, monkeypatch):
    monkeypatch.setattr(rooms_mod, "HISTORY_KEEP", 5)
    store = rooms_mod.RoomStore(tmp_path / "rooms")
    ids = []
    for i in range(12):
        m = store.append("dm:test", speaker="user", name="U", text=f"メッセージ番号 {i} キーワード_{i}", kind="user")
        ids.append(m["id"])
    # 最新ページは窓の末尾から取れる
    p1 = store.page("dm:test", limit=5)
    assert [m["id"] for m in p1] == ids[7:12]
    # before に窓先頭を渡しても JSONL 全体からさらに遡れる
    p2 = store.page("dm:test", before=p1[0]["id"], limit=5)
    assert [m["id"] for m in p2] == ids[2:7]
    p3 = store.page("dm:test", before=p2[0]["id"], limit=5)
    assert [m["id"] for m in p3] == ids[0:2]
    # 全文検索は窓より古い 0 番目もヒットし、新しい順で返る
    hits = store.search("dm:test", "キーワード_0")
    assert len(hits) == 1 and hits[0]["id"] == ids[0]
    all_hits = store.search("dm:test", "メッセージ番号", limit=3)
    assert [h["id"] for h in all_hits] == [ids[11], ids[10], ids[9]]


async def test_rewind_room_undo_and_regenerate(kernel):
    events = []
    kernel.subscribe(lambda ev, d: events.append((ev, d)))
    mock.SCRIPT.append("1回目の返事だよ")
    await kernel.post("dm:nanakiba_iroha", "こんにちは")
    await kernel.wait("dm:nanakiba_iroha")
    assert len(kernel.rooms.history("dm:nanakiba_iroha")) == 2

    # 取り消しのみ（ユーザー発言は残る）
    res_undo = await kernel.rewind_room("dm:nanakiba_iroha", regenerate=False)
    assert res_undo["removed"] == 1 and res_undo["regenerated"] is False
    hist = kernel.rooms.history("dm:nanakiba_iroha")
    assert len(hist) == 1 and hist[0]["kind"] == "user"
    assert any(ev == "room.rewound" for ev, _ in events)

    # 再び返答させてから再生成
    mock.SCRIPT.append("2回目の返事")
    await kernel.post("dm:nanakiba_iroha", "もう一回")
    await kernel.wait("dm:nanakiba_iroha")
    mock.SCRIPT.append("やり直した返事！")
    res_reg = await kernel.rewind_room("dm:nanakiba_iroha", regenerate=True)
    await kernel.wait("dm:nanakiba_iroha")
    assert res_reg["regenerated"] is True
    last = kernel.rooms.history("dm:nanakiba_iroha")[-1]
    assert last["kind"] == "char" and "やり直した返事" in last["text"]


async def test_tool_status_events_emitted(kernel):
    events = []
    kernel.subscribe(lambda ev, d: events.append((ev, d)))
    mock.SCRIPT.extend([
        {"tool": "list_files", "args": {"glob": "*"}},
        "確認したよ。",
    ])
    await kernel.post("dm:nanakiba_iroha", "ファイル一覧見て")
    await kernel.wait("dm:nanakiba_iroha")
    ts = [d for ev, d in events if ev == "tool.status"]
    assert len(ts) == 2
    assert ts[0]["state"] == "start" and ts[0]["tool"] == "list_files"
    assert ts[1]["state"] == "end" and ts[1]["tool"] == "list_files" and ts[1]["is_error"] is False


def test_usage_summary_json(tmp_path):
    log = tmp_path / "cache.jsonl"
    usage_log.configure(log)
    usage_log.record("usage", who="nanakiba_iroha", model="gemini-3.5-flash-lite",
                     prompt=10000, cached=8000, output=500, total=10500)
    usage_log.record("usage", who="claude", model="claude-opus-5-5",
                     prompt=4000, cached=0, output=1000, total=5000)
    res = usage_log.summary_json(log, days=7, limits={"auto_daily_tokens": 500000, "daily_tokens": 0})
    assert res["today"]["calls"] == 2
    assert res["today"]["total"] == 15500
    assert res["today"]["est_usd"] > 0
    assert len(res["by_char"]) == 2
    assert res["limits"]["auto_daily_tokens"] == 500000
