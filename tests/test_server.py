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


def test_workspace_commands_stay_inside_workspace(kernel, paths):
    (paths.workspace / "docs").mkdir(parents=True, exist_ok=True)
    (paths.workspace / "docs" / "a.md").write_text("一行目\n二行目\n", encoding="utf-8", newline="\n")
    (paths.workspace / "bin.dat").write_bytes(b"\x00\x01\x02")
    with TestClient(create_app(kernel)) as client:
        with client.websocket_connect("/ws") as ws:
            def call(i, cmd, **args):
                ws.send_json({"id": i, "cmd": cmd, "args": args})
                while True:
                    m = ws.receive_json()
                    if m.get("id") == i:
                        return m

            files = call(1, "workspace.list")["result"]["files"]
            assert {f["path"] for f in files} == {"docs/a.md", "bin.dat"}
            r = call(2, "workspace.read", path="docs/a.md")["result"]
            assert r["text"] == "一行目\n二行目\n"
            assert call(3, "workspace.read", path="bin.dat")["result"]["reason"] == "binary"
            w = call(4, "workspace.write", path="new/b.py", text="print(1)\r\n")["result"]
            assert w["created"] is True and w["path"] == "new/b.py"
            assert (paths.workspace / "new" / "b.py").read_bytes() == b"print(1)\r\n"  # 改行はそのまま
            for i, (cmd, args) in enumerate([("workspace.read", {"path": "../secret.txt"}),
                                              ("workspace.write", {"path": "../x.txt", "text": "x"}),
                                              ("workspace.read", {"path": "nope.md"})], start=10):
                m = call(i, cmd, **args)
                assert m["ok"] is False
            assert not (paths.workspace.parent / "x.txt").exists()


def test_gui_is_served_from_root(kernel, paths, tmp_path, monkeypatch):
    gui = tmp_path / "gui"
    gui.mkdir()
    (gui / "index.html").write_text("<title>TTL</title>", encoding="utf-8")
    monkeypatch.setenv("TTL_GUI", str(gui))
    with TestClient(create_app(kernel)) as client:
        assert client.get("/", follow_redirects=False).headers["location"] == "/gui/"
        assert "<title>TTL</title>" in client.get("/gui/").text
        assert client.get("/api/gui/config").json()["monaco_base"] is None
