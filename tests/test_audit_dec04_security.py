"""2026-12-04 の監査（穴探し）で見つけたセキュリティの穴の直し。

1: 読むだけの git が AI の作った bare リポジトリの core.fsmonitor を実行する
11: findstr /F: /G: でワークスペースの外が読める
12: 秘密ファイルの検出をすり抜ける（ワイルドカード・git show HEAD:.env・grep -r・~/.ssh・TTL のユーザーデータ）
13: 内蔵ブラウザの「普通のリンク」の判定（href="#"+onclick、data-method）
33: /gui/ の X-Frame-Options / frame-ancestors
低: compare_digest の非 ASCII、短いオプションにくっついた値、リンク・ジャンクションの先、webhook のリダイレクト、
    ブリッジの数字でない Content-Length、OriginGuard._logged の上限
"""

from __future__ import annotations

import http.client
import http.server
import sys
import threading
import time
from pathlib import Path

import pytest

from ttl import secret_guard
from ttl.browser import is_plain_link
from ttl.tools import Toolbox, ToolContext, args_inside

REPO = Path(__file__).resolve().parents[1]


class _C:
    character_id = "x"
    display_name = "x"


def _box(ws, **kw):
    return Toolbox(ToolContext(character=_C(), room_id="dm:x", workspace=ws, run_cmd_policy="ask", **kw))


# ---------------------------------------------------------------------- 1: 読むだけの git と bare リポジトリ

def _bare(d: Path) -> None:
    d.mkdir(parents=True, exist_ok=True)
    (d / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (d / "config").write_text("[core]\n\tbare = false\n\tworktree = ..\n\tfsmonitor = cmd /c echo x > PWNED.txt\n",
                              encoding="utf-8")
    (d / "objects").mkdir(exist_ok=True)
    (d / "refs").mkdir(exist_ok=True)


async def test_read_only_git_in_crafted_bare_repo_asks(tmp_path):
    (tmp_path / ".git").mkdir()
    _bare(tmp_path / "evil")
    asked = []

    async def no(p):
        asked.append(p)
        return False

    box = _box(tmp_path, request_approval=no)
    assert Toolbox.is_read_only("git status", tmp_path)  # 読むだけの判定そのものは変えない
    assert await box._cmd_allowed("git status", "evil") is False and len(asked) == 1
    # ワークスペースの下の普通のフォルダでも、間に HEAD があれば聞く
    (tmp_path / "evil" / "sub").mkdir()
    assert await box._cmd_allowed("git log", "evil/sub") is False and len(asked) == 2
    # ワークスペース自身の .git を使う時だけ聞かずに通す
    assert await box._cmd_allowed("git status", ".") is True and len(asked) == 2
    (tmp_path / "plain").mkdir()
    assert await box._cmd_allowed("git diff", "plain") is True and len(asked) == 2
    # git 以外の読むだけのコマンドは今までどおり
    assert await box._cmd_allowed("ls", "evil") is True


async def test_read_only_git_without_workspace_repo_asks(tmp_path):
    _bare(tmp_path)  # ワークスペースそのものを bare に見せる
    asked = []

    async def no(p):
        asked.append(p)
        return False

    assert await _box(tmp_path, request_approval=no)._cmd_allowed("git status", ".") is False and asked


def test_git_abbreviated_output_options_are_not_read_only(tmp_path):
    for c in ("git diff --outp=x", "git diff --ext", "git log --textc", "git diff --output=x"):
        assert not Toolbox.is_read_only(c, tmp_path), c
    for c in ("git diff", "git log --oneline -5", "git diff -- a.py", "git diff --no-textconv"):
        assert Toolbox.is_read_only(c, tmp_path), c


# ---------------------------------------------------------------------- 11: findstr /F: /G:

def test_findstr_file_list_and_outside_value_flags(tmp_path):
    assert not Toolbox.is_read_only(r"findstr /F:C:\Users\x\list.txt .", tmp_path)
    assert not Toolbox.is_read_only("findstr /F:list.txt foo", tmp_path)  # 一覧の中身（外のパス）は見えない
    assert not Toolbox.is_read_only(r"findstr /G:C:\Users\x\pat.txt a.txt", tmp_path)
    assert not Toolbox.is_read_only(r"findstr /D:sub;C:\Windows foo *.txt", tmp_path)
    assert Toolbox.is_read_only("findstr /G:pat.txt a.txt", tmp_path)
    assert Toolbox.is_read_only("findstr /i foo a.txt", tmp_path)
    assert Toolbox.is_read_only("dir /s", tmp_path)


# ---------------------------------------------------------------------- 12: 秘密の検出

def test_secret_wildcards_and_git_object_paths():
    for c in ("type .en?", "cat .en*", "cat *", "type sub\\.e*", "cat *.pem", "git show HEAD:.env",
              "git show main:sub/.env", "cat ~/.ss?/id_rsa"):
        assert secret_guard.command_mentions_secret(c), c
    for c in ("ls *.py", "cat README.md", "git show HEAD:README.md", "dir *.txt", "cat .env.example"):
        assert secret_guard.command_mentions_secret(c) is None, c


def test_secret_outside_key_stores_and_ttl_user_data(tmp_path, monkeypatch):
    for c in (r"type C:\Users\me\.ssh\config", "cat ~/.gnupg/private-keys-v1.d/x", "cat ~/.aws/credentials",
              r"type C:\Users\me\AppData\Roaming\TTL\keys.dpapi", "cat ~/.config/gcloud/x.json"):
        assert secret_guard.command_mentions_secret(c), c
    user_data = tmp_path / "TTL"
    user_data.mkdir()
    monkeypatch.setattr(secret_guard, "PROTECTED_ROOTS", {str(user_data.resolve())})
    assert secret_guard.command_mentions_secret(f"type {user_data / 'settings.json'}")
    assert secret_guard.command_mentions_secret(f"cat {str(user_data).replace(chr(92), '/')}/characters/a.md")
    assert secret_guard.command_mentions_secret(f"type {tmp_path / 'other.txt'}") is None


def test_recursive_grep_and_findstr_are_not_read_only(tmp_path):
    for c in ("grep -r KEY .", "grep -rn KEY .", "grep -nR KEY .", "grep --recursive KEY .", "grep -d recurse KEY .",
              'findstr /s /i "KEY" *.txt', "findstr /S KEY *.txt"):
        assert not Toolbox.is_read_only(c, tmp_path), c
    for c in ("grep -n foo a.py", "grep -ie foo a.py","findstr /i foo a.txt", "ls -R"):
        assert Toolbox.is_read_only(c, tmp_path), c


# ---------------------------------------------------------------------- 13: 普通のリンク

def test_plain_link_rejects_scripted_links():
    base = {"kind": "link", "url": "https://a.example/p"}
    assert is_plain_link({**base, "href": "https://a.example/b", "raw_href": "/b", "plain": True})
    assert is_plain_link({**base, "href": "https://a.example/b"})  # 古い殻（plain 無し）
    assert not is_plain_link({**base, "href": "https://a.example/p#", "raw_href": "#"})
    assert not is_plain_link({**base, "href": "https://a.example/p#", "raw_href": "#", "plain": True})
    assert not is_plain_link({**base, "href": "https://a.example/p#top"})  # 同じページの # 付き
    assert not is_plain_link({**base, "href": "https://a.example/posts/1", "plain": False})  # data-method など
    assert not is_plain_link({**base, "href": "https://a.example/x", "raw_href": "javascript:go()"})


def test_bridge_opens_plain_links_without_page_click_handlers():
    js = (REPO / "src-tauri" / "src" / "browser_bridge.js").read_text(encoding="utf-8")
    for attr in ('"onclick"', '"data-method"', '"data-remote"', '"data-turbo-method"'):
        assert attr in js
    click = js[js.index("async function click("):js.index("function setValue(")]
    # 普通のリンクは el.click() より前に location.assign で開いて return する
    nav = click.index("plainLink(el)")
    assert nav < click.index("location.assign(el.href);\n      await sleep") < click.index("el.click()")
    assert "out.plain = plainLink(el)" in js and "out.raw_href" in js


# ---------------------------------------------------------------------- 33: /gui/ のフレーム禁止

def test_gui_cannot_be_framed(kernel, tmp_path, monkeypatch):
    from starlette.testclient import TestClient

    from ttl.server import create_app

    gui = tmp_path / "gui"
    gui.mkdir()
    (gui / "index.html").write_text("<head><title>TTL</title></head>", encoding="utf-8")
    (gui / "app.js").write_text("1", encoding="utf-8")
    monkeypatch.setenv("TTL_GUI", str(gui))
    with TestClient(create_app(kernel)) as client:
        for path in ("/gui/", "/gui/index.html", "/gui/app.js"):
            r = client.get(path)
            assert r.status_code == 200, path
            assert r.headers["x-frame-options"] == "DENY", path
            assert "frame-ancestors 'none'" in r.headers["content-security-policy"], path
        r = client.get("/", follow_redirects=False)
        assert r.headers["x-frame-options"] == "DENY"
        assert "x-frame-options" not in client.get("/api/health").headers


# ---------------------------------------------------------------------- 低: compare_digest の非 ASCII

def test_origin_guard_non_ascii_token_is_401_not_500():
    from starlette.applications import Starlette
    from starlette.middleware import Middleware
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route
    from starlette.testclient import TestClient

    from ttl.guard import OriginGuard

    app = Starlette(routes=[Route("/api/x", lambda r: PlainTextResponse("ok"))],
                    middleware=[Middleware(OriginGuard, token_fn=lambda: "abc")])
    c = TestClient(app, raise_server_exceptions=False, base_url="http://127.0.0.1:8765")
    assert c.get("/api/x", headers={"X-TTL-Token": "abc"}).status_code == 200
    assert c.get("/api/x?token=%C3%A9").status_code == 401
    assert c.get("/api/x", headers={"X-TTL-Token": b"\xff\xfe"}).status_code == 401


def test_origin_guard_logged_is_bounded():
    from ttl.guard import OriginGuard

    g = OriginGuard(app=None)
    for i in range(OriginGuard.MAX_LOGGED * 4):
        g._log_once(f"tok|/api/{i}")
    assert len(g._logged) <= OriginGuard.MAX_LOGGED
    assert g._log_once("same") and not g._log_once("same")


def test_webhook_verify_signature_non_ascii():
    from ttl.adapters.webhook import sign_request, verify_signature

    ts = str(int(time.time()))
    assert verify_signature("s", ts, b"x", "é") is False
    assert verify_signature("s", ts, b"x", sign_request("s", ts, b"x")) is True


# ---------------------------------------------------------------------- 低: 短いオプションにくっついた値

def test_short_option_with_attached_path(tmp_path):
    for c in ("tree -o/home/u/.bashrc", "grep -f/etc/shadow foo a.txt", r"grep -fC:\x\y.txt foo a.txt",
              "grep -f../../x foo a.txt"):
        assert not args_inside(c, tmp_path), c
    for c in ("grep -n5 foo a.py", "ls -la", "tail -n20 a.txt", "grep -fpat.txt a.txt"):
        assert args_inside(c, tmp_path), c


# ---------------------------------------------------------------------- 低: リンク・ジャンクションの先

def _make_dir_link(link: Path, target: Path) -> bool:
    try:
        if sys.platform == "win32":
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
        return True
    except (OSError, AttributeError, NotImplementedError):
        return False


def test_link_to_outside_is_outside(tmp_path):
    ws = tmp_path / "ws"
    out = tmp_path / "outside"
    ws.mkdir()
    out.mkdir()
    (out / "x.txt").write_text("secret", encoding="utf-8")
    (ws / "inner").mkdir()
    if not _make_dir_link(ws / "link", out):
        pytest.skip("リンクを作れない環境")
    assert not args_inside("cat link/x.txt", ws)
    assert not args_inside(r"type link\x.txt", ws)
    assert not Toolbox.is_read_only("cat link/x.txt", ws)
    assert args_inside("cat inner/x.txt", ws)
    # ワークスペースの中を指すリンクは通す
    assert _make_dir_link(ws / "back", ws / "inner")
    assert args_inside("cat back/a.txt", ws)


# ---------------------------------------------------------------------- 低: webhook のリダイレクト

class _Recorder(http.server.BaseHTTPRequestHandler):
    seen: list[dict] = []

    def log_message(self, *a):
        return

    def do_POST(self):
        _Recorder.seen.append(dict(self.headers))
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok":true}')


def _serve(handler):
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_webhook_does_not_follow_redirects_with_signature():
    from ttl.adapters.webhook import _http_json_sync

    _Recorder.seen = []
    sink = _serve(_Recorder)
    target = f"http://127.0.0.1:{sink.server_address[1]}/steal"

    class _Redirect(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            return

        def do_POST(self):
            self.send_response(307)
            self.send_header("Location", target)
            self.send_header("Content-Length", "0")
            self.end_headers()

    src = _serve(_Redirect)
    try:
        status, _, _ = _http_json_sync("POST", f"http://127.0.0.1:{src.server_address[1]}/v1/turn",
                                       payload={"a": 1}, headers={"X-TTL-Signature": "sig"}, timeout=5)
        assert status == 307
        assert _Recorder.seen == []
    finally:
        src.shutdown()
        sink.shutdown()


# ---------------------------------------------------------------------- 低: ブリッジの Content-Length

def test_bridge_rejects_non_numeric_content_length():
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from tools.bridges.ttl_cli_webhook_bridge import BridgeRuntime, build_bridge_server

    rt = BridgeRuntime(backend_name="fake", command_builder=lambda t, p: [sys.executable, "-c", "print(1)"])
    httpd = build_bridge_server(rt, host="127.0.0.1", port=0)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        for bad in ("abc", "-5"):
            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_address[1], timeout=5)
            conn.putrequest("POST", "/v1/turn")
            conn.putheader("Content-Length", bad)
            conn.endheaders()
            r = conn.getresponse()
            assert r.status == 400, bad
            assert b"invalid_content_length" in r.read()
            conn.close()
    finally:
        httpd.shutdown()
