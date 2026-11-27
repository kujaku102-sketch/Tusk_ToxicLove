"""ttl setup：アプリの設定（キー）を開く。開けない時はターミナルで聞く。"""

import os

import pytest

from ttl import keys, setup_gui
from ttl.cli import main


@pytest.fixture(autouse=True)
def file_backend(monkeypatch):
    monkeypatch.setenv("TTL_KEYS_FILE_BACKEND", "1")
    for name, _ in keys.KEYS:
        monkeypatch.delenv(name, raising=False)
    yield
    for name, _ in keys.KEYS:
        os.environ.pop(name, None)


def test_open_running_screen(paths, monkeypatch):
    """画面が開いていれば gui.open で頼むだけ（アプリは立てない）。"""
    calls = []
    monkeypatch.setattr("ttl.cli._running_port", lambda _p: 8800)
    monkeypatch.setattr("ttl.cli._remote_call", lambda port, cmd, args=None, timeout=0: calls.append((cmd, args)) or 1)
    monkeypatch.setattr(setup_gui, "_launch", lambda app: pytest.fail("アプリを立てた"))
    assert main(["setup"]) == 0
    assert calls == [("gui.open", {"view": "settings", "tab": "keys"})]


def test_launch_desktop_app(paths, monkeypatch, tmp_path):
    """画面が無ければデスクトップアプリを --settings keys で立てる。"""
    app = tmp_path / "tusk-toxiclove"
    app.write_text("")
    launched = []
    monkeypatch.setattr("ttl.cli._running_port", lambda _p: None)
    monkeypatch.setenv("TTL_DESKTOP", str(app))
    monkeypatch.setattr(setup_gui, "_has_display", lambda: True)
    monkeypatch.setattr(setup_gui, "_launch", launched.append)
    assert main(["setup"]) == 0
    assert launched == [app]


def test_desktop_next_to_core_exe(monkeypatch, tmp_path):
    exe = "tusk-toxiclove" + (".exe" if os.name == "nt" else "")
    (tmp_path / exe).write_text("")
    monkeypatch.delenv("TTL_DESKTOP", raising=False)
    monkeypatch.setenv("TTL_CORE_EXE", str(tmp_path / "ttl-core.exe"))
    assert setup_gui.desktop_app() == tmp_path / exe


def test_falls_back_to_terminal(paths, monkeypatch, capsys):
    """画面もアプリも無い（Headless）時はターミナルで聞く。"""
    monkeypatch.setattr("ttl.cli._running_port", lambda _p: None)
    monkeypatch.setattr(setup_gui, "desktop_app", lambda: None)
    answers = iter(["AIza-term-7777", ""])
    monkeypatch.setattr("getpass.getpass", lambda _prompt="": next(answers))
    assert main(["setup"]) == 0
    assert "AIza-term-7777" not in capsys.readouterr().out
    assert keys.stored("GEMINI_API_KEY", paths.user_data) == "AIza-term-7777"


def test_screen_counts_and_gets_open_event(kernel):
    """本番の画面は gui.hello で数に入り、gui.open のイベントを受ける。CUI の接続は数えない。"""
    from starlette.testclient import TestClient

    from ttl.server import create_app

    with TestClient(create_app(kernel)) as client:
        with client.websocket_connect("/ws") as cui:
            cui.send_json({"id": 1, "cmd": "gui.open", "args": {}})
            assert cui.receive_json()["event"] == "gui.open"
            assert cui.receive_json()["result"] == 0
        with client.websocket_connect("/ws") as screen:
            screen.send_json({"id": 1, "cmd": "gui.hello", "args": {}})
            assert screen.receive_json()["ok"] is True
            with client.websocket_connect("/ws") as cui:
                cui.send_json({"id": 2, "cmd": "gui.open", "args": {"tab": "keys"}})
                msgs = [cui.receive_json(), cui.receive_json()]
                assert {"id": 2, "ok": True, "result": 1} in msgs
            ev = screen.receive_json()
            assert ev == {"event": "gui.open", "data": {"view": "settings", "tab": "keys"}}
        # 画面を閉じたら数から外れる
        with client.websocket_connect("/ws") as cui:
            cui.send_json({"id": 3, "cmd": "gui.open", "args": {}})
            msgs = [cui.receive_json(), cui.receive_json()]
            assert {"id": 3, "ok": True, "result": 0} in msgs
