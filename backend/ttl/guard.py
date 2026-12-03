"""ローカル API の門番（docs/spec/01 §2.1）。ブラウザで開いた別のサイトからカーネルに話しかけさせない。

通すもの：
* Origin の無い接続（CUI・拡張などブラウザ以外。ブラウザは WebSocket と POST に必ず Origin を付ける）
* カーネル自身が配った画面（`ttl gui` / `TTL_GUI=src ttl serve`）＝ Origin が `http://<Host>` と同じ
* Tauri の殻（`tauri://localhost` / `http(s)://tauri.localhost`）
* settings.json の `server.allowed_origins` に書いた Origin（立ち絵のランタイムなど。`"null"` でファイル直開き）

Host も 127.0.0.1 / localhost / [::1] 以外は断る（DNS リバインディング対策）。
断った時は M661 を Origin ごとに1回だけ残す。
"""

from __future__ import annotations

from typing import Any, Callable, Iterable, Optional
from urllib.parse import parse_qs, urlsplit
import hmac

from . import errors

LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
TAURI_ORIGINS = {"tauri://localhost", "http://tauri.localhost", "https://tauri.localhost"}


def host_name(host: str) -> str:
    """`127.0.0.1:8765` / `[::1]:8765` / `localhost` からホスト名だけ取り出す。"""
    host = host.strip().lower()
    if host.startswith("["):
        return host[1:].split("]", 1)[0]
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def host_ok(host: str) -> bool:
    return host_name(host) in LOOPBACK_HOSTS


def origin_ok(origin: str | None, host: str, extra: Iterable[str] = ()) -> bool:
    if origin is None:
        return True
    origin = origin.strip().rstrip("/").lower()
    if origin in TAURI_ORIGINS or origin in {o.strip().rstrip("/").lower() for o in extra}:
        return True
    parts = urlsplit(origin)
    # 自分が配った画面：同じホスト・同じポート
    return parts.scheme == "http" and parts.netloc == host.strip().lower() and host_ok(parts.netloc)


class OriginGuard:
    """ASGI ミドルウェア。HTTP も WebSocket も同じ規則で Origin・Host・ローカル認証トークンを見る。"""

    PUBLIC_PREFIXES = ("/api/health", "/gui", "/vendor")

    def __init__(
        self,
        app: Any,
        extra_origins: Callable[[], Iterable[str]] = lambda: (),
        token_fn: Callable[[], Optional[str]] = lambda: None,
    ):
        self.app = app
        self.extra_origins = extra_origins
        self.token_fn = token_fn
        self._logged: set[str] = set()

    MAX_LOGGED = 256  # 断った Origin・パスの控え。外から好きな値を送れるので上限を付ける

    def _log_once(self, key: str) -> bool:
        """key を初めて見たなら True。控えが上限を超えたら空にして数え直す（記録が少し重複するだけ）。"""
        if key in self._logged:
            return False
        if len(self._logged) >= self.MAX_LOGGED:
            self._logged.clear()
        self._logged.add(key)
        return True

    @classmethod
    def _is_public(cls, path: str) -> bool:
        return path == "/" or any(path == p or path.startswith(p + "/") for p in cls.PUBLIC_PREFIXES)

    @staticmethod
    def _extract_token(headers: dict[str, str], query_bytes: bytes) -> str:
        auth = headers.get("authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        if headers.get("x-ttl-token"):
            return headers["x-ttl-token"].strip()
        if query_bytes:
            qs = parse_qs(query_bytes.decode("latin-1"))
            vals = qs.get("token")
            if vals:
                return vals[0].strip()
        return ""

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        host = headers.get("host", "")
        origin = headers.get("origin")
        if not (host_ok(host) and origin_ok(origin, host, self.extra_origins() or ())):
            key = f"{host}|{origin}"
            if self._log_once(key):
                errors.minor("M661", "server", "origin", origin or "-", f"host={host or '-'}")
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            body = b'{"ok":false,"error":"M661"}'
            await send({"type": "http.response.start", "status": 403,
                        "headers": [(b"content-type", b"application/json"),
                                    (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})
            return

        expected = (self.token_fn() or "").strip()
        path = str(scope.get("path") or "/")
        if expected and not self._is_public(path):
            got = self._extract_token(headers, scope.get("query_string") or b"")
            # 非 ASCII の文字列を compare_digest に渡すと TypeError（500）になるので bytes で比べる
            if not got or not hmac.compare_digest(got.encode("utf-8", "surrogatepass"), expected.encode("utf-8")):
                key = f"tok|{path}"
                if self._log_once(key):
                    errors.minor("M662", "server", "auth", path, "missing_or_invalid_token")
                if scope["type"] == "websocket":
                    await send({"type": "websocket.close", "code": 1008})
                    return
                body = b'{"ok":false,"error":"M662"}'
                await send({"type": "http.response.start", "status": 401,
                            "headers": [(b"content-type", b"application/json"),
                                        (b"content-length", str(len(body)).encode())]})
                await send({"type": "http.response.body", "body": body})
                return

        await self.app(scope, receive, send)
