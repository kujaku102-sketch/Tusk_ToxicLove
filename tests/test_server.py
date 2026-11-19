from starlette.testclient import TestClient

from ttl.adapters import mock
from ttl.server import create_app


def test_ws_post_streams_speech_chunks(kernel):
    mock.SCRIPT.append("おはきば〜！今日も来たんだ♡")
    with TestClient(create_app(kernel)) as client:
        assert client.get("/api/health").json()["program_id"] == "TTL"
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"id": 1, "cmd": "room.list"})
            msg = ws.receive_json()
            assert msg["id"] == 1 and any(r["room_id"] == "dm:nanakiba_iroha" for r in msg["result"])
            ws.send_json({"id": 2, "cmd": "room.post", "args": {"room_id": "dm:nanakiba_iroha", "text": "おはよ"}})
            events, text = [], ""
            while True:
                m = ws.receive_json()
                if "event" in m:
                    events.append(m["event"])
                    if m["event"] == "speech.chunk":
                        text += m["data"]["text"]
                    if m["event"] == "turn.end":
                        break
            assert text == "おはきば〜！今日も来たんだ♡"
            assert events[0] == "turn.start"
            ws.send_json({"id": 3, "cmd": "nope"})
            while True:
                m = ws.receive_json()
                if m.get("id") == 3:
                    assert m["ok"] is False
                    break
        hist = client.get("/api/rooms/dm:nanakiba_iroha/history").json()
        assert [h["kind"] for h in hist] == ["user", "char"]
