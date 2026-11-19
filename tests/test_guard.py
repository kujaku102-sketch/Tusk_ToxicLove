"""ローカル API の門番：別のサイトのページからは /ws も REST も通さない。"""

import pytest
from starlette.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from ttl import guard
from ttl.server import create_app

HOST = "127.0.0.1:8765"


@pytest.mark.parametrize("origin,host,ok", [
    (None, HOST, True),                                   # CUI・拡張（Origin を付けない）
    ("http://127.0.0.1:8765", HOST, True),                # ttl gui / TTL_GUI=src ttl serve
    ("http://localhost:8765", "localhost:8765", True),
    ("http://[::1]:8765", "[::1]:8765", True),
    ("tauri://localhost", HOST, True),                    # 殻（mac / Linux）
    ("http://tauri.localhost", HOST, True),               # 殻（Windows）
    ("https://tauri.localhost", HOST, True),
    ("https://evil.example", HOST, False),
    ("http://127.0.0.1:3000", HOST, False),               # 同じ PC の別のサーバー
    ("http://localhost:8765", HOST, False),               # Host と食い違う
    ("https://127.0.0.1:8765", HOST, False),
    ("null", HOST, False),                                # サンドボックス iframe / ファイル直開き
    (None, "evil.example:8765", False),                   # DNS リバインディング
    ("http://evil.example:8765", "evil.example:8765", False),
])
def test_rules(origin, host, ok):
    assert guard.host_ok(host) and guard.origin_ok(origin, host) if ok else \
        not (guard.host_ok(host) and guard.origin_ok(origin, host))


def test_extra_origins():
    assert guard.origin_ok("http://localhost:5173", HOST, ["http://localhost:5173/"])
    assert guard.origin_ok("null", HOST, ["null"])


def _ws(client, **headers):
    return client.websocket_connect("/ws", headers=headers)


def test_ws_refuses_other_sites(kernel, monkeypatch):
    seen = []
    monkeypatch.setattr(guard.errors, "minor", lambda code, *a: seen.append(code))
    with TestClient(create_app(kernel)) as client:
        with pytest.raises(WebSocketDisconnect) as e:
            with _ws(client, origin="https://evil.example"):
                pass
        assert e.value.code == 1008
        with pytest.raises(WebSocketDisconnect):
            with _ws(client, origin="null"):
                pass
        with pytest.raises(WebSocketDisconnect):
            with _ws(client, host="evil.example:8765"):
                pass
        # 殻・自分の画面・CUI は通る
        for headers in ({"origin": "tauri://localhost"}, {"origin": "http://tauri.localhost"},
                        {"host": HOST, "origin": f"http://{HOST}"}, {}):
            with _ws(client, **headers) as ws:
                ws.send_json({"id": 1, "cmd": "room.list"})
                assert ws.receive_json()["ok"] is True
    assert seen == ["M261"] * 3  # 断った相手ごとに1回


def test_rest_refuses_other_sites(kernel):
    with TestClient(create_app(kernel)) as client:
        # 別のサイトのフォームや fetch(no-cors) から投稿させない
        r = client.post("/api/rooms/dm:nanakiba_iroha/post", content='{"text":"x"}',
                        headers={"origin": "https://evil.example", "content-type": "text/plain"})
        assert r.status_code == 403 and r.json()["error"] == "M261"
        assert client.post("/api/ext/event", json={}, headers={"origin": "null"}).status_code == 403
        assert client.get("/api/rooms", headers={"host": "evil.example:8765"}).status_code == 403
        assert client.get("/gui/", headers={"host": "evil.example"}).status_code == 403
        # 履歴に何も増えていない
        assert client.get("/api/rooms/dm:nanakiba_iroha/history").json() == []
        assert client.get("/api/health", headers={"origin": "tauri://localhost"}).status_code == 200
        assert client.get("/api/rooms", headers={"host": HOST, "origin": f"http://{HOST}"}).status_code == 200


def test_allowed_origins_setting(kernel):
    with TestClient(create_app(kernel)) as client:
        assert client.get("/api/rooms", headers={"origin": "http://localhost:5173"}).status_code == 403
        kernel.settings.set("server.allowed_origins", ["http://localhost:5173"])
        assert client.get("/api/rooms", headers={"origin": "http://localhost:5173"}).status_code == 200
