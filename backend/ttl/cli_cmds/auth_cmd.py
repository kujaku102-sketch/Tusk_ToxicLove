"""CUI コマンド：外部サービスの鍵（いまは Google Drive だけ）。

  ttl auth drive status           ストアに鍵があるか、使えるか（refresh を 1 回試す）
  ttl auth drive login [--client credentials.json] [--no-browser]
                                  ブラウザで許可して鍵をストアへ（再ログインもこれ）
  ttl auth drive import <token.json>
                                  平文の authorized_user JSON をストアへ移す（元のファイルは消さない）
  ttl auth drive logout           ストアから消す

鍵は OS の資格情報ストア（Windows：資格情報マネージャー、macOS：キーチェーン）にしまい、ファイルには書かない。
--name で別の鍵（TTL/gdrive/<name>）を使える。memory_sync.json の "token_store": "<name>" と組で使う。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.server
import json
import secrets
import threading
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Optional

from .. import errors, gdrive_native, secret_store

AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"
LOGIN_WAIT_SEC = 300


def _out(text: str) -> None:
    from .. import cli

    cli._out(text)


def _client_from_file(path: Path) -> tuple[str, str, str]:
    """credentials.json（Google Cloud の「デスクトップ アプリ」OAuth クライアント）から client_id 等を読む。"""
    data = json.loads(path.read_text(encoding="utf-8"))
    body = data.get("installed") or data.get("web") or data
    cid, csec = str(body.get("client_id") or ""), str(body.get("client_secret") or "")
    if not (cid and csec):
        raise ValueError(f"oauth_client_missing:{path}")
    return cid, csec, str(body.get("token_uri") or gdrive_native.DEFAULT_TOKEN_URI)


def _account_of(cred: dict[str, Any]) -> str:
    """鍵で Drive の about を引いてアカウントのメールを返す（取れなければ空）。"""
    try:
        cli = gdrive_native.GDriveRestClient(cred=cred, timeout=30)
        raw = cli._authed(f"{gdrive_native.DRIVE_API_BASE}/about?fields=user(emailAddress)")
        return str(json.loads(raw.decode("utf-8")).get("user", {}).get("emailAddress") or "")
    except Exception:
        return ""


def _receive_code(state: str, open_browser: bool, build_url) -> tuple[str, str]:
    """127.0.0.1 の空きポートで 1 回だけ待ち受け、Google から戻ってくる code を受け取る。"""
    got: dict[str, str] = {}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if q.get("state", [""])[0] != state:
                self.send_response(400)
                self.end_headers()
                return
            got["code"] = q.get("code", [""])[0]
            got["error"] = q.get("error", [""])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = "TTL: Drive の許可を受け取った。このタブは閉じていい。" if got["code"] else "TTL: 許可されなかった。"
            self.wfile.write(f"<p>{msg}</p>".encode("utf-8"))

        def log_message(self, *a):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    redirect = f"http://127.0.0.1:{srv.server_address[1]}/"
    url = build_url(redirect)
    _out("ブラウザで Google の許可画面を開く。開かない時はこの URL を開いて：")
    _out(url)
    if open_browser:
        webbrowser.open(url)
    srv.timeout = LOGIN_WAIT_SEC
    t = threading.Thread(target=srv.handle_request, daemon=True)
    t.start()
    t.join(LOGIN_WAIT_SEC + 5)
    srv.server_close()
    if got.get("error"):
        raise ValueError(f"oauth_denied:{got['error']}")
    if not got.get("code"):
        raise ValueError("oauth_timeout")
    return got["code"], redirect


def _login(name: str, client_file: Optional[str], open_browser: bool) -> int:
    old = gdrive_native.load_stored(name) or {}
    if client_file:
        cid, csec, token_uri = _client_from_file(Path(client_file).expanduser())
    elif old.get("client_id") and old.get("client_secret"):
        cid, csec, token_uri = old["client_id"], old["client_secret"], old.get("token_uri") or gdrive_native.DEFAULT_TOKEN_URI
    else:
        _out("OAuth クライアントが分からない。--client で credentials.json（デスクトップ アプリ）を渡して")
        return 2
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)

    def build(redirect: str) -> str:
        return AUTH_URI + "?" + urllib.parse.urlencode({
            "client_id": cid, "redirect_uri": redirect, "response_type": "code", "scope": DRIVE_SCOPE,
            "access_type": "offline", "prompt": "consent", "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256",
        })

    code, redirect = _receive_code(state, open_browser, build)
    body = urllib.parse.urlencode({
        "grant_type": "authorization_code", "code": code, "redirect_uri": redirect,
        "client_id": cid, "client_secret": csec, "code_verifier": verifier,
    }).encode()
    req = urllib.request.Request(token_uri, data=body, method="POST",
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    with urllib.request.urlopen(req, timeout=60) as res:
        data = json.loads(res.read().decode("utf-8"))
    if not data.get("refresh_token"):
        raise ValueError("oauth_no_refresh_token")
    cred = {"refresh_token": data["refresh_token"], "client_id": cid, "client_secret": csec,
            "token_uri": token_uri, "scopes": str(data.get("scope") or DRIVE_SCOPE).split(),
            "token": data.get("access_token"), "expiry": None}
    cred["account"] = _account_of(cred)
    gdrive_native.save_stored(name, cred)
    _out(f"Drive: ストアに入れた（{secret_store.PREFIX}{name}、{cred['account'] or 'アカウント不明'}）")
    return 0


def _import(name: str, file: str) -> int:
    path = Path(file).expanduser()
    cred = json.loads(path.read_text(encoding="utf-8"))
    if not cred.get("refresh_token"):
        _out(f"{path} に refresh_token が無い")
        return 2
    cred["account"] = cred.get("account") or _account_of(cred)
    gdrive_native.save_stored(name, cred)
    _out(f"Drive: {path.name} をストアに入れた（{secret_store.PREFIX}{name}、{cred['account'] or 'アカウント不明'}）")
    _out(f"元のファイルは残してある。ほかの道具が使っていなければ消していい：{path}")
    return 0


def _status(name: str) -> int:
    cred = gdrive_native.load_stored(name)
    if cred is None:
        _out(f"Drive: {secret_store.PREFIX}{name} に鍵が無い（ttl auth drive login で入れる）")
        return 1
    try:
        gdrive_native.GDriveRestClient(cred=cred, timeout=30)._access_token(force_refresh=True)
        ok = "使える"
    except Exception as exc:
        ok = f"使えない（{str(exc)[:80]}）。ttl auth drive login でログインし直して"
    _out(f"Drive: {secret_store.PREFIX}{name}  {cred.get('account') or 'アカウント不明'}  {' '.join(cred.get('scopes') or [])}  {ok}")
    return 0 if ok == "使える" else 1


def cmd_auth(args: argparse.Namespace) -> int:
    if args.service != "drive":
        _out(f"知らないサービス：{args.service}")
        return 2
    if not secret_store.available():
        _out("この OS では資格情報ストアを使えない。memory_sync.json の token_path でファイルを指定して")
        return 2
    name = gdrive_native.STORE_PREFIX + (args.name or "default")
    try:
        if args.action == "status":
            return _status(name)
        if args.action == "login":
            return _login(name, args.client, not args.no_browser)
        if args.action == "import":
            if not args.file:
                _out("ttl auth drive import <token.json>")
                return 2
            return _import(name, args.file)
        if args.action == "logout":
            gone = secret_store.delete(name)
            _out(f"Drive: {secret_store.PREFIX}{name} を消した" if gone else f"Drive: {secret_store.PREFIX}{name} はもう無い")
            return 0
    except (OSError, ValueError) as exc:
        _out(errors.minor_line("M040", "cli", "auth", args.action, str(exc)[:200]))
        return 1
    return 2
