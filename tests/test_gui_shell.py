"""本番 GUI の殻（Tauri）が使うカーネルの口：トーク画面・gui.config・serve --attach・ポート選び。"""

import socket

from starlette.testclient import TestClient

from ttl import cli
from ttl.server import create_app, pick_port, talk_screen_name


def _ws_call(ws, i, cmd, **args):
    ws.send_json({"id": i, "cmd": cmd, "args": args})
    while True:
        m = ws.receive_json()
        if m.get("id") == i:
            return m


def test_talk_screens_are_installed_without_overwriting(paths):
    vanilla = paths.talk_screens / "vanilla.css"
    assert vanilla.is_file() and (paths.talk_screens / "iroha.css").is_file()
    vanilla.write_text(":root { --talk-accent: #000; }\n", encoding="utf-8")
    paths.ensure()
    assert "#000" in vanilla.read_text(encoding="utf-8")  # ユーザーが編集したものはそのまま


def test_talk_screen_name_accepts_character_json_forms():
    assert talk_screen_name("talk_screens/iroha.css") == "iroha"
    assert talk_screen_name("talk_screens\\iroha.css") == "iroha"
    assert talk_screen_name("vanilla") == "vanilla"
    assert talk_screen_name(None) == "vanilla"


def test_talk_screen_endpoint_serves_css(kernel, paths):
    (paths.talk_screens / "mine.css").write_text(":root { --talk-accent: #123456; }\n", encoding="utf-8")
    (paths.talk_screens / "iroha.css").unlink()  # ユーザーデータに無ければ配布物から
    with TestClient(create_app(kernel)) as client:
        r = client.get("/api/talk_screens/iroha.css")
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/css")
        assert "--talk-accent" in r.text and r.headers["cache-control"] == "no-cache"
        assert client.get("/api/talk_screens/vanilla").status_code == 200
        assert "#123456" in client.get("/api/talk_screens/mine.css").text
        for bad in ("nope.css", "..%2Fsettings.json", "a.b.css", "%E3%81%82.css"):
            assert client.get(f"/api/talk_screens/{bad}").status_code == 404, bad


def test_gui_config_and_talk_screen_over_ws(kernel, paths):
    with TestClient(create_app(kernel)) as client:
        with client.websocket_connect("/ws") as ws:
            cfg = _ws_call(ws, 1, "gui.config")["result"]
            assert cfg == {"monaco_base": None, "workspace": str(paths.workspace),
                           "workspaces": {"default": str(paths.workspace)}}
            rooms = {r["room_id"]: r for r in _ws_call(ws, 2, "room.list")["result"]}
            assert talk_screen_name(rooms["dm:nanakiba_iroha"]["talk_screen"]) == "iroha"
            assert rooms["dm:claude"]["talk_screen"] == "vanilla"
            _ws_call(ws, 3, "room.create", room_id="dev", display_name="開発", members=["claude"])
            rooms = {r["room_id"]: r for r in _ws_call(ws, 4, "room.list")["result"]}
            assert rooms["dev"]["talk_screen"] == "vanilla"


def test_serve_attach_prints_running_port(paths, monkeypatch, capsys):
    monkeypatch.setattr(cli, "_running_port", lambda _paths: 8799)
    assert cli.main(["serve", "--attach"]) == 0
    assert capsys.readouterr().out.strip() == "ttl-core: http://127.0.0.1:8799  (attached)"


def test_pick_port_skips_a_port_in_use():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        assert pick_port("127.0.0.1", port) != port


def test_gui_scripts_do_not_redeclare_top_level_names():
    """本番 GUI の js は素の <script> で同じ場所に並ぶ。トップレベルの const/let/function/class が
    ファイルをまたいでかぶると、後から読む方が丸ごと読めなくなる（preview.js と syntax.js の INLINE_RE で
    Markdown プレビューが止まっていた）。"""
    import re
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src"
    files = re.findall(r'<script src="(js/[\w.]+\.js)"', (src / "index.html").read_text(encoding="utf-8"))
    seen: dict[str, str] = {}
    dup = []
    pat = re.compile(r"^(?:async\s+)?(?:const|let|class|function\*?)\s+([A-Za-z_$][\w$]*)", re.M)
    for f in files:
        for name in pat.findall((src / f).read_text(encoding="utf-8")):
            if name in seen and seen[name] != f:
                dup.append(f"{name}: {seen[name]} / {f}")
            seen.setdefault(name, f)
    assert not dup, dup
