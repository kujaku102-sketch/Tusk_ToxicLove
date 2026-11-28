"""Phase 2 ギャルゲー体験（絆・思い出スナップショット／立ち絵カタログ／Heartbeat OS 通知）のテスト。"""

from __future__ import annotations

from ttl import bond, memory
from ttl.adapters import mock


def test_bond_snapshot_reads_state_spillovers_diaries_and_events(kernel):
    char = kernel.registry.get("nanakiba_iroha")
    assert char is not None
    st = memory.load_state(char)
    st["affection"] = 0.85
    st["current_mode"] = "sweet_core"
    st["tone_anchor"] = {"tone": "甘やかし全開", "updated_at": "2026-11-29T01:00:00+09:00"}
    st["events_cleared"] = ["first_spark", "zeke_card"]
    memory.save_state(char, st)

    # 本音ログと日記を1件ずつ配置
    memory.record_spillover(char, "dm:nanakiba_iroha", content="ほんとはずっと隣にいてほしいんだからね")
    diary = char.root / "long_term_memory" / "diary_log.md"
    diary.parent.mkdir(parents=True, exist_ok=True)
    diary.write_text("# 日記\n\n## 2026-11-28 夜\n\n一緒に TTL を直した。\n", encoding="utf-8")

    snap = bond.bond_snapshot(char, template_meta=kernel._template_meta(char.character_id))
    assert snap["state"]["affection"] == 0.85
    assert snap["state"]["tone_anchor"] == "甘やかし全開"
    assert any("ずっと隣にいてほしい" in s["text"] for s in snap["spillovers"])
    assert any("2026-11-28" in d["heading"] for d in snap["diaries"])
    assert "zeke_card" in snap["events"]["cleared"]


def test_portraits_catalog_discovers_dir_and_blocks_traversal(kernel):
    char = kernel.registry.get("nanakiba_iroha")
    assert char is not None
    pdir = char.root / "portraits"
    pdir.mkdir(parents=True, exist_ok=True)
    (pdir / "default.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (pdir / "sweet_core.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    char.meta["portraits"] = {"escape": "../character.json", "alias_happy": "portraits/sweet_core.png"}

    cat = bond.portraits_catalog(char)
    assert "default" in cat["available"]
    assert "sweet_core" in cat["available"]
    assert "alias_happy" in cat["available"]
    assert "escape" not in cat["available"]
    assert cat["default"] == "default"
    assert bond.resolve_portrait_file(char, "sweet_core") == (pdir / "sweet_core.png")
    assert bond.resolve_portrait_file(char, "../secret") is None


async def test_heartbeat_triggers_os_notify_when_enabled(kernel):
    sent: list[tuple[str, str, str | None]] = []

    class _FakeBackend:
        name = "fake"
        can_schedule = False

        def show(self, title: str, body: str, icon):
            sent.append((title, body, icon))

    kernel.notifier.backend = _FakeBackend()
    kernel.settings.set("heartbeat.os_notify", True)
    mock.SCRIPT.clear()
    mock.SCRIPT.append("ねえねえ、作業ひと段落した？")

    await kernel.post("dm:nanakiba_iroha", "[HEARTBEAT_PING] 軽く話しかけて", kind="heartbeat", target="nanakiba_iroha")
    await kernel.wait("dm:nanakiba_iroha")
    # asyncio.create_task の完了を待つ
    import asyncio

    await asyncio.sleep(0.05)
    mock.SCRIPT.clear()
    assert len(sent) == 1
    assert "作業ひと段落した" in sent[0][1]
