"""ローカル API の門番（docs/spec/01 §2.1）。ブラウザで開いた別のサイトからカーネルに話しかけさせない。

通すもの：
* Origin の無い接続（CUI・拡張などブラウザ以外。ブラウザは WebSocket と POST に必ず Origin を付ける）
* カーネル自身が配った画面（`ttl gui` / `TTL_GUI=src ttl serve`）＝ Origin が `http://<Host>` と同じ
* Tauri の殻（`tauri://localhost` / `http(s)://tauri.localhost`）
* settings.json の `server.allowed_origins` に書いた Origin（立ち絵のランタイムなど。`"null"` でファイル直開き）

Host も 127.0.0.1 / localhost / [::1] 以外は断る（DNS リバインディング対策）。
断った時は M261 を Origin ごとに1回だけ残す。
"""

from __future__ import annotations

from typing import Any, Callable, Iterable
from urllib.parse import urlsplit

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
    """ASGI ミドルウェア。HTTP も WebSocket も同じ規則で見る。"""

    def __init__(self, app: Any, extra_origins: Callable[[], Iterable[str]] = lambda: ()):
        self.app = app
        self.extra_origins = extra_origins
        self._logged: set[str] = set()

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}
        host = headers.get("host", "")
        origin = headers.get("origin")
        if host_ok(host) and origin_ok(origin, host, self.extra_origins() or ()):
            await self.app(scope, receive, send)
            return
        key = f"{host}|{origin}"
        if key not in self._logged:
            self._logged.add(key)
            errors.minor("M261", "server", "origin", origin or "-", f"host={host or '-'}")
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        body = b'{"ok":false,"error":"M261"}'
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})
