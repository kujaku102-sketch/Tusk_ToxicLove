"""ローカル API（docs/spec/01 §2.1）。127.0.0.1 の WebSocket（/ws）＋ REST。

WebSocket はクライアント → カーネルに {"id": n, "cmd": "room.post", "args": {...}}、
カーネル → クライアントに {"id": n, "ok": true, "result": ...} と {"event": "...", "data": {...}}。
画面は生トークンを受け取らない。表示も声も立ち絵も speech.chunk（＝表面ログ）だけを見る [E4]。

RPC コマンドは極小コア（`ttl.rpc.*` → `COMMANDS`）と、着脱可能な機能モジュール
（`ttl.modules.*` → `kernel.modules`）へ完全分離されている。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import socket
from contextlib import asynccontextmanager
from typing import Any, Callable, Optional

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect

from . import errors
from .guard import OriginGuard
from .kernel import Kernel
from .rpc import register_core_commands
from .rpc.core_assets import (  # noqa: F401（互換エクスポート）
    _icon_set,
    _talk_screen_save,
    talk_screen_file,
    talk_screen_name,
)
from .rpc.core_chars import _disable, _enable  # noqa: F401（互換エクスポート）
from .rpc.core_system import _gui_config
from .tools import _is_text  # noqa: F401（テスト互換エクスポート）

# 極小コア RPC レジストリ（新機能・拡張 RPC はここに登録する）
COMMANDS: dict[str, Callable[[Kernel, dict[str, Any]], Any]] = {}


def register_command(name: str, fn: Callable[[Kernel, dict[str, Any]], Any]) -> None:
    COMMANDS[str(name)] = fn


register_core_commands(register_command)


async def dispatch(kernel: Kernel, cmd: str, args: dict[str, Any]) -> Any:
    """RPC コマンドをコアレジストリ → 有効な機能モジュールの順に振り分ける。"""
    handler = COMMANDS.get(cmd)
    if handler is not None:
        res = handler(kernel, args)
        return await res if asyncio.iscoroutine(res) else res
    handled, res = await kernel.modules.dispatch_command(cmd, args)
    if handled:
        return res
    raise ValueError(f"unknown_command:{cmd}")


# 待たずに並列で回すコマンド。ネット・モデル・外部プロセスを待つものをここに入れておかないと、
# その間この画面の他の操作（承認の返事も）が全部止まる
BACKGROUND_CMDS = {
    "workspace.exec", "workspace.search",
    "distill.run", "memory.sync", "memory.target", "memory.target_check", "persona.sync", "persona.eval",
    "hub.crawl", "hub.command", "mcp.reload", "models.list", "character.models", "voice.transcribe",
}


def create_app(kernel: Kernel, *, auth_token: Optional[str] = None) -> Starlette:
    async def ws_endpoint(ws: WebSocket) -> None:
        await ws.accept()
        screen = False  # 本番の画面は最初に gui.hello を送ってくる（gui.open を受けられる印）
        detach_browser = None  # ブラウザを持つ画面（TTL のアプリ）は browser.attach を送ってくる
        queue: asyncio.Queue = asyncio.Queue()
        unsubscribe = kernel.subscribe(lambda ev, data: queue.put_nowait({"event": ev, "data": data}))

        async def pump() -> None:
            while True:
                await ws.send_json(await queue.get())

        async def answer(msg: dict[str, Any]) -> None:
            mid = msg.get("id")
            try:
                result = await dispatch(kernel, msg.get("cmd", ""), msg.get("args") or {})
                queue.put_nowait({"id": mid, "ok": True, "result": result})
            except errors.TTLError as exc:
                queue.put_nowait({"id": mid, "ok": False, "error": exc.code, "marker": exc.marker})
            except (KeyError, ValueError, OSError, TypeError) as exc:
                queue.put_nowait({"id": mid, "ok": False, "error": "M040", "detail": str(exc)})
            except Exception as exc:  # 想定外でも接続は切らない（切ると画面の操作が全部止まる）
                errors.minor("M040", "server", "dispatch", str(msg.get("cmd") or "-")[:60], repr(exc)[:200])
                queue.put_nowait({
                    "id": mid, "ok": False, "error": "M040",
                    "detail": f"{type(exc).__name__}: {exc}"[:300],
                })

        pumper = asyncio.create_task(pump())
        background: set[asyncio.Task] = set()
        try:
            while True:
                msg = await ws.receive_json()
                if msg.get("cmd") == "gui.hello":
                    if not screen:
                        screen = True
                        kernel.gui_clients += 1
                    queue.put_nowait({"id": msg.get("id"), "ok": True, "result": True})
                    continue
                if msg.get("cmd") == "browser.attach":
                    if getattr(kernel, "browser", None) is None:
                        queue.put_nowait({
                            "id": msg.get("id"), "ok": False, "error": "F795",
                            "detail": "module_disabled:browser_agent",
                        })
                        continue
                    if detach_browser is None:
                        detach_browser = kernel.browser.attach(
                            lambda d: queue.put_nowait({"event": "browser.cmd", "data": d})
                        )
                    queue.put_nowait({"id": msg.get("id"), "ok": True, "result": True})
                    continue
                if msg.get("cmd") in BACKGROUND_CMDS:
                    t = asyncio.create_task(answer(msg))
                    background.add(t)
                    t.add_done_callback(background.discard)
                else:
                    await answer(msg)
        except (WebSocketDisconnect, json.JSONDecodeError, RuntimeError):
            pass
        finally:
            kernel.gui_clients -= screen
            if detach_browser is not None:
                detach_browser()
            unsubscribe()
            pumper.cancel()

    async def rest_rooms(_: Request) -> JSONResponse:
        return JSONResponse(kernel.room_list())

    async def rest_history(req: Request) -> JSONResponse:
        rid = req.path_params["room_id"]
        return JSONResponse(kernel.rooms.page(rid, req.query_params.get("before"), int(req.query_params.get("limit", 50))))

    async def rest_post(req: Request) -> JSONResponse:
        body = await req.json()
        try:
            await kernel.post(
                req.path_params["room_id"], body.get("text", ""),
                mentions=body.get("mentions"), attachments=body.get("attachments"),
            )
        except errors.TTLError as exc:
            return JSONResponse({"ok": False, "error": exc.code, "marker": exc.marker}, status_code=404)
        return JSONResponse({"ok": True})

    async def rest_ext_event(req: Request) -> JSONResponse:
        task = await kernel.ext_event(await req.json())
        return JSONResponse({"ok": task is not None}, status_code=200 if task else 403)

    async def rest_health(_: Request) -> JSONResponse:
        return JSONResponse({"ok": True, "program_id": errors.PROGRAM_ID, "run_id": errors.RUN_ID})

    monaco_local = (kernel.paths.monaco / "vs" / "loader.js").is_file()

    async def rest_gui_config(_: Request) -> JSONResponse:
        return JSONResponse(_gui_config(kernel))

    async def rest_talk_screen(req: Request) -> Response:
        p = talk_screen_file(kernel.paths, req.path_params["name"])
        if p is None:
            return Response("/* no such talk screen */", status_code=404, media_type="text/css")
        return Response(p.read_text(encoding="utf-8"), media_type="text/css; charset=utf-8",
                        headers={"Cache-Control": "no-cache"})

    async def rest_icon(req: Request) -> Response:
        from . import bundles
        from .characters import load_character

        kind, key = req.path_params["kind"], req.path_params["key"]
        p = None
        if kind == "char" and re.match(r"^[A-Za-z0-9_-]+$", key):
            c = load_character(kernel.paths.characters / key)
            p = bundles.char_icon_file(c.root, c.meta) if c else None
        elif kind == "room":
            room = kernel.rooms.get(key)
            p = bundles.room_icon_file(kernel.paths.rooms, room.icon) if room and room.kind == "group" else None
        if p is None:
            return Response(status_code=404)
        return Response(p.read_bytes(), media_type=bundles.IMAGE_EXTS[p.suffix.lower()],
                        headers={"Cache-Control": "max-age=31536000"})

    async def rest_portrait(req: Request) -> Response:
        from . import bond
        from .characters import load_character

        cid, key = req.path_params["cid"], req.path_params["key"]
        if not re.match(r"^[A-Za-z0-9_-]+$", cid):
            return Response(status_code=404)
        c = kernel.registry.get(cid) or load_character(kernel.paths.characters / cid)
        p = bond.resolve_portrait_file(c, key) if c else None
        if p is None:
            return Response(status_code=404)
        return Response(p.read_bytes(), media_type=bond.PORTRAIT_EXTS[p.suffix.lower()],
                        headers={"Cache-Control": "max-age=300"})

    async def root(_: Request) -> RedirectResponse:
        return RedirectResponse("/gui/")

    @asynccontextmanager
    async def lifespan(_app):
        await kernel.start()
        yield
        await kernel.stop()

    routes = [
        WebSocketRoute("/ws", ws_endpoint),
        Route("/api/health", rest_health),
        Route("/api/gui/config", rest_gui_config),
        Route("/api/talk_screens/{name}", rest_talk_screen),
        Route("/api/icons/{kind}/{key}", rest_icon),
        Route("/api/portraits/{cid}/{key}", rest_portrait),
        Route("/api/rooms", rest_rooms),
        Route("/api/rooms/{room_id:path}/history", rest_history),
        Route("/api/rooms/{room_id:path}/post", rest_post, methods=["POST"]),
        Route("/api/ext/event", rest_ext_event, methods=["POST"]),
    ]

    async def gui_index(_: Request) -> Response:
        idx = kernel.paths.gui / "index.html"
        html = idx.read_text(encoding="utf-8")
        if auth_token:
            tag = f'<meta name="ttl-token" content="{auth_token}">'
            html = html.replace("<head>", f"<head>\n{tag}", 1) if "<head>" in html else tag + html
        return Response(html, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-store"})

    if kernel.paths.gui.is_dir():
        routes += [
            Route("/", root),
            Route("/gui/", gui_index),
            Route("/gui/index.html", gui_index),
            Mount("/gui", StaticFiles(directory=kernel.paths.gui, html=True), name="gui"),
        ]
    if monaco_local:
        routes.append(Mount("/vendor/monaco", StaticFiles(directory=kernel.paths.monaco), name="monaco"))
    guard = Middleware(
        OriginGuard,
        extra_origins=lambda: kernel.settings.get("server.allowed_origins") or [],
        token_fn=lambda: auth_token,
    )
    return Starlette(routes=routes, lifespan=lifespan, middleware=[Middleware(FrameGuard), guard])


class FrameGuard:
    """/gui/ を別のサイトの iframe に入れさせない（クリックジャッキング対策）。
    X-Frame-Options: DENY と CSP の frame-ancestors 'none' を、画面（/ と /gui/ 以下）の応答に付ける。"""

    HEADERS = [(b"x-frame-options", b"DENY"), (b"content-security-policy", b"frame-ancestors 'none'")]

    def __init__(self, app: Any):
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        path = str(scope.get("path") or "")
        if scope["type"] != "http" or not (path == "/" or path == "/gui" or path.startswith("/gui/")):
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message) -> None:
            if message["type"] == "http.response.start":
                names = {k.lower() for k, _ in message.get("headers", [])}
                extra = [(k, v) for k, v in self.HEADERS if k not in names]
                message = {**message, "headers": [*message.get("headers", []), *extra]}
            await send(message)

        await self.app(scope, receive, send_with_headers)


def pick_port(host: str, preferred: int) -> int:
    """既定ポートが使用中なら空きを探す。"""
    for port in [preferred] + list(range(preferred + 1, preferred + 50)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if os.name != "nt":
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((host, port))
                return port
            except OSError:
                continue
    raise errors.TTLError("F660", "server", "bind", f"no_free_port_from_{preferred}")


def serve(kernel: Kernel, open_browser: bool = False) -> None:
    import secrets
    import threading
    import webbrowser

    import uvicorn

    host = "127.0.0.1"  # LAN への公開はしない
    port = pick_port(host, int(kernel.settings.get("server.port", 8765)))
    kernel.paths.port_file.write_text(str(port), encoding="utf-8")
    token: Optional[str] = None
    if kernel.settings.get("server.require_token", True):
        token = secrets.token_hex(32)
        tp = kernel.paths.token_file
        tp.parent.mkdir(parents=True, exist_ok=True)
        tp.write_text(token, encoding="utf-8")
        if os.name != "nt":
            try:
                os.chmod(tp, 0o600)
            except OSError:
                pass
    kernel.core_port = port
    print(f"ttl-core: http://{host}:{port}  (ws: /ws)", flush=True)
    if kernel.paths.gui.is_dir():
        url = f"http://{host}:{port}/gui/"
        print(f"GUI: {url}", flush=True)
        if open_browser:
            threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    try:
        uvicorn.run(create_app(kernel, auth_token=token), host=host, port=port, log_level="warning")
    finally:
        for f in (kernel.paths.port_file, kernel.paths.token_file):
            try:
                f.unlink()
            except OSError:
                pass


_IDE_COMPAT_ATTRS = {
    "WORKSPACE_LIST_MAX", "WORKSPACE_READ_MAX", "TRASH_KEEP",
    "_ws_root", "_ws_path", "_ws_list", "_ws_changed", "_ws_origins",
    "_ws_read", "_ws_write", "_ws_create", "_ws_mkdir", "_ws_rename",
    "_ws_delete", "_ws_trash", "_ws_restore", "_ws_search",
    "_ws_git_status", "_ws_git_diff", "_ws_exec",
    "_search_ok", "_search_begin",
}


def __getattr__(name: str) -> Any:
    """テスト互換：IDE ワークスペース内部ヘルパへの直接参照を遅延転送する（最小コア起動時は読み込まない）。"""
    if name in _IDE_COMPAT_ATTRS:
        from .modules import ide_workspace

        return getattr(ide_workspace, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
