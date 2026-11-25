"""2026-11-25 の全体監査で見つけた穴の直し（docs: メモリ ttl-audit-1125）。"""

import pytest

from ttl import errors
from ttl import rooms as rooms_mod
from ttl.adapters import mock

DM = "dm:nanakiba_iroha"


async def test_history_window_does_not_hide_new_messages(kernel, monkeypatch):
    # 履歴の窓（HISTORY_KEEP）を超えても、キャラには毎回いまの発言が届く
    monkeypatch.setattr(rooms_mod, "HISTORY_KEEP", 6)
    for i in range(6):
        mock.SCRIPT.append(f"返事{i}。")
        await kernel.post(DM, f"ユーザー発言{i}")
        await kernel.wait(DM)
        sess = kernel.sessions[(DM, "nanakiba_iroha", "chat")].session
        assert sess.assembled[-1].layer_d_current.endswith(f"ユーザー発言{i}")
    assert len(kernel.rooms.history(DM)) == 6
    assert kernel.rooms.count(DM) == 12


async def test_history_window_after_restart(kernel, paths, monkeypatch):
    # 再起動の後（窓から溢れた分のあるファイルを読み直した時）も同じ
    monkeypatch.setattr(rooms_mod, "HISTORY_KEEP", 4)
    for i in range(3):
        mock.SCRIPT.append(f"返事{i}。")
        await kernel.post(DM, f"前の発言{i}")
        await kernel.wait(DM)
    from ttl.kernel import Kernel

    k2 = Kernel(paths, kernel.settings)
    assert len(k2.rooms.history(DM)) == 4 and k2.rooms.count(DM) == 6
    mock.SCRIPT.append("おかえり。")
    await k2.post(DM, "再起動した")
    await k2.wait(DM)
    sess = k2.sessions[(DM, "nanakiba_iroha", "chat")].session
    assert sess.assembled[-1].layer_d_current.endswith("再起動した")
    # 直近の会話（初期文脈）に今回の発言が混ざらない
    assert all(m["text"] != "再起動した" for m in sess.spec.history)


async def test_unexpected_error_is_reported_not_swallowed(kernel, paths, monkeypatch):
    events = []
    kernel.subscribe(lambda e, d: events.append((e, d)))

    async def boom(self, text):
        raise ConnectionError("offline")
        yield  # noqa

    monkeypatch.setattr(mock.MockSession, "_reply", boom)
    await kernel.post(DM, "おはよ")
    await kernel.wait(DM)
    notices = [d["line"] for e, d in events if e == "notice"]
    assert any("code=F281" in n and "ConnectionError" in n for n in notices)
    assert "code=F281" in paths.issue_log.read_text(encoding="utf-8")
    end = [d for e, d in events if e == "turn.end"]
    assert end and end[-1]["reason"] == "error"


async def test_gemini_wraps_network_errors(monkeypatch):
    pytest.importorskip("google.genai")
    import httpx

    from ttl.adapters import gemini

    assert gemini._is_network_error(httpx.ConnectError("x"))
    assert gemini._is_network_error(ConnectionResetError())
    assert not gemini._is_network_error(ValueError("x"))
