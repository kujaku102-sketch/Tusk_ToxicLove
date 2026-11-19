"""ローカル API（docs/spec/01 §2.1）。127.0.0.1 の WebSocket（/ws）＋ REST。

WebSocket はクライアント → カーネルに {"id": n, "cmd": "room.post", "args": {...}}、
カーネル → クライアントに {"id": n, "ok": true, "result": ...} と {"event": "...", "data": {...}}。
画面は生トークンを受け取らない。表示も声も立ち絵も speech.chunk（＝表面ログ）だけを見る [E4]。
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
from contextlib import asynccontextmanager
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route, WebSocketRoute
from starlette.staticfiles import StaticFiles
from starlette.websockets import WebSocket, WebSocketDisconnect

from . import errors
from .kernel import Kernel
from .paths import Paths
from .tools import ToolError, _is_text, safe_path

WORKSPACE_LIST_MAX = 2000
WORKSPACE_READ_MAX = 2_000_000  # バイト。これより大きいファイルは画面に開かない


async def dispatch(kernel: Kernel, cmd: str, args: dict[str, Any]) -> Any:
    if cmd == "room.list":
        return kernel.room_list()
    if cmd == "room.post":
        await kernel.post(args["room_id"], args.get("text", ""), mentions=args.get("mentions"),
                          attachments=args.get("attachments"))
        return {"accepted": True}
    if cmd == "room.history":
        return kernel.rooms.page(args["room_id"], args.get("before"), int(args.get("limit", 50)))
    if cmd == "room.cancel":
        return {"cancelled": await kernel.cancel(args["room_id"])}
    if cmd == "room.create":
        room = kernel.rooms.create_group(args["room_id"], args.get("display_name") or args["room_id"],
                                         list(args.get("members", [])), args.get("purpose", "chat"),
                                         args.get("model", "chat"))
        return room.to_json()
    if cmd == "character.list":
        return kernel.character_list()
    if cmd == "character.enable":
        return {"enabled": _enable(kernel, args["character_id"])}
    if cmd == "character.create":
        from .characters import scaffold

        root = scaffold(kernel.paths.characters, args["character_id"], args.get("display_name") or args["character_id"],
                        args.get("adapter", "gemini"), aliases=list(args.get("aliases") or []),
                        model_chat=args.get("model_chat"), model_work=args.get("model_work"),
                        first_person=args.get("first_person"), call_user=args.get("call_user"))
        if args.get("enable", True):
            _enable(kernel, root.name)
        return {"path": str(root), "character_id": root.name}
    if cmd == "character.import":
        from pathlib import Path

        from .characters import import_character

        root = import_character(Path(args["path"]), kernel.paths.characters, args.get("character_id"))
        if args.get("enable", True):
            _enable(kernel, root.name)
        return {"path": str(root), "character_id": root.name}
    if cmd == "memory.status":
        from . import memsync

        return {"sync": kernel.settings.get("memory.sync", "local"), **memsync.status(kernel.paths.characters)}
    if cmd == "memory.init":
        from . import memsync

        st = await asyncio.to_thread(memsync.init, kernel.paths.characters, remote=args.get("remote"),
                                     create=args.get("create"))
        kernel.settings.set("memory.sync", "github")
        return st
    if cmd == "memory.sync":
        from . import memsync

        return {"result": await asyncio.to_thread(memsync.sync, kernel.paths.characters,
                                                  "memory(manual): memory.sync")}
    if cmd == "reminder.list":
        from dataclasses import asdict

        return [asdict(r) for r in kernel.reminders.list(args.get("character_id"))]
    if cmd == "reminder.cancel":
        return {"cancelled": kernel.reminders.cancel(args["reminder_id"])}
    if cmd == "distill.run":
        char = kernel.registry.resolve(args["character_id"])
        if char is None:
            raise ValueError(f"character_not_found:{args['character_id']}")
        return {"distilled": await kernel.run_distill(char, args.get("room_id"))}
    if cmd == "settings.get":
        return kernel.settings.get(args["key"]) if args.get("key") else kernel.settings.data
    if cmd == "settings.set":
        kernel.settings.set(args["key"], args["value"])
        return {"ok": True}
    if cmd == "approval.respond":
        return {"accepted": kernel.resolve_approval(args["request_id"], bool(args.get("approved")))}
    if cmd == "artifact.open":
        kernel.emit("artifact.open", {"path": args["path"], "range": args.get("range")})
        return {"ok": True}
    if cmd == "gui.config":
        return _gui_config(kernel)
    if cmd == "workspace.list":
        return _ws_list(kernel)
    if cmd == "workspace.read":
        return _ws_read(kernel, args["path"])
    if cmd == "workspace.write":
        return _ws_write(kernel, args["path"], args.get("text", ""))
    raise ValueError(f"unknown_command:{cmd}")


# ---------------------------------------------------------------- 画面の設定・トーク画面（docs/spec/09）

def _gui_config(kernel: Kernel) -> dict[str, Any]:
    """画面が最初に聞くこと。Tauri の殻は別オリジンなので fetch でなく WebSocket でも取れるようにしてある。"""
    monaco_local = (kernel.paths.monaco / "vs" / "loader.js").is_file()
    return {"monaco_base": "/vendor/monaco/vs" if monaco_local else None,
            "workspace": str(kernel.paths.workspace)}


def talk_screen_name(value: str | None) -> str:
    """character.json / ルームの talk_screen（"vanilla"、"iroha"、"talk_screens/iroha.css" など）を名前にそろえる。"""
    name = (value or "vanilla").replace("\\", "/").rsplit("/", 1)[-1]
    if name.endswith(".css"):
        name = name[:-4]
    return name or "vanilla"


def talk_screen_file(paths: Paths, value: str):
    """ユーザーデータの talk_screens/<名前>.css。無ければ配布物。名前は英数字・_・- だけ。"""
    name = talk_screen_name(value)
    if not name.replace("_", "").replace("-", "").isalnum() or not name.isascii():
        return None
    for d in (paths.talk_screens, paths.talk_screen_templates):
        p = d / f"{name}.css"
        if p.is_file():
            return p
    return None


# ---------------------------------------------------------------- ワークスペース（アーティファクト画面用）
# 画面が自分でファイルを開いたり保存したりする口。キャラの Tools と同じく、ワークスペースの外は触れない。


def _ws_path(kernel: Kernel, rel: str):
    try:
        return safe_path(kernel.paths.workspace, rel)
    except ToolError as exc:
        raise ValueError(str(exc)) from None


def _ws_list(kernel: Kernel) -> dict[str, Any]:
    root = kernel.paths.workspace.resolve()
    files = []
    for p in sorted(root.rglob("*")):
        if p.is_file() and ".git" not in p.relative_to(root).parts:
            files.append({"path": p.relative_to(root).as_posix(), "size": p.stat().st_size})
            if len(files) >= WORKSPACE_LIST_MAX:
                break
    return {"root": str(root), "files": files, "truncated": len(files) >= WORKSPACE_LIST_MAX}


def _ws_read(kernel: Kernel, rel: str) -> dict[str, Any]:
    p = _ws_path(kernel, rel)
    if not p.is_file():
        raise ValueError(f"not_found:{rel}")
    size = p.stat().st_size
    out: dict[str, Any] = {"path": p.relative_to(kernel.paths.workspace.resolve()).as_posix(), "size": size}
    if size > WORKSPACE_READ_MAX:
        return {**out, "text": None, "reason": "too_large"}
    if not _is_text(p):
        return {**out, "text": None, "reason": "binary"}
    # 改行コード（CRLF など）はそのまま渡す。保存した時に変わらないように
    return {**out, "text": p.read_bytes().decode("utf-8", errors="replace")}


def _ws_write(kernel: Kernel, rel: str, text: str) -> dict[str, Any]:
    p = _ws_path(kernel, rel)
    existed = p.exists()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="")
    return {"path": p.relative_to(kernel.paths.workspace.resolve()).as_posix(), "size": p.stat().st_size,
            "created": not existed}


def _enable(kernel: Kernel, char_id: str) -> list[str]:
    enabled = list(kernel.settings.get("characters.enabled", []))
    if char_id not in enabled:
        enabled.append(char_id)
        kernel.settings.set("characters.enabled", enabled)
        kernel.reload()
    return enabled


def create_app(kernel: Kernel) -> Starlette:
    async def ws_endpoint(ws: WebSocket) -> None:
        await ws.accept()
        queue: asyncio.Queue = asyncio.Queue()
        unsubscribe = kernel.subscribe(lambda ev, data: queue.put_nowait({"event": ev, "data": data}))

        async def pump() -> None:
            while True:
                await ws.send_json(await queue.get())

        pumper = asyncio.create_task(pump())
        try:
            while True:
                msg = await ws.receive_json()
                mid = msg.get("id")
                try:
                    result = await dispatch(kernel, msg.get("cmd", ""), msg.get("args") or {})
                    queue.put_nowait({"id": mid, "ok": True, "result": result})
                except errors.TTLError as exc:
                    queue.put_nowait({"id": mid, "ok": False, "error": exc.code, "marker": exc.marker})
                except (KeyError, ValueError, OSError, TypeError) as exc:
                    queue.put_nowait({"id": mid, "ok": False, "error": "M040", "detail": str(exc)})
        except (WebSocketDisconnect, json.JSONDecodeError, RuntimeError):
            pass
        finally:
            unsubscribe()
            pumper.cancel()

    async def rest_rooms(_: Request) -> JSONResponse:
        return JSONResponse(kernel.room_list())

    async def rest_history(req: Request) -> JSONResponse:
        rid = req.path_params["room_id"]
        return JSONResponse(kernel.rooms.page(rid, req.query_params.get("before"),
                                              int(req.query_params.get("limit", 50))))

    async def rest_post(req: Request) -> JSONResponse:
        body = await req.json()
        try:
            await kernel.post(req.path_params["room_id"], body.get("text", ""), mentions=body.get("mentions"),
                              attachments=body.get("attachments"))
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
        # Monaco を手元に置いていればそこから、無ければ GUI が CDN から読む
        return JSONResponse(_gui_config(kernel))

    async def rest_talk_screen(req: Request) -> Response:
        p = talk_screen_file(kernel.paths, req.path_params["name"])
        if p is None:
            return Response("/* no such talk screen */", status_code=404, media_type="text/css")
        return Response(p.read_text(encoding="utf-8"), media_type="text/css; charset=utf-8",
                        headers={"Cache-Control": "no-cache"})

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
        Route("/api/rooms", rest_rooms),
        Route("/api/rooms/{room_id:path}/history", rest_history),
        Route("/api/rooms/{room_id:path}/post", rest_post, methods=["POST"]),
        Route("/api/ext/event", rest_ext_event, methods=["POST"]),
    ]
    if kernel.paths.gui.is_dir():
        routes += [Route("/", root), Mount("/gui", StaticFiles(directory=kernel.paths.gui, html=True), name="gui")]
    if monaco_local:
        routes.append(Mount("/vendor/monaco", StaticFiles(directory=kernel.paths.monaco), name="monaco"))
    return Starlette(routes=routes, lifespan=lifespan)


def pick_port(host: str, preferred: int) -> int:
    """既定ポートが使用中なら空きを探す。"""
    for port in [preferred] + list(range(preferred + 1, preferred + 50)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            if os.name != "nt":
                # 落としたばかりのカーネルの TIME_WAIT で既定ポートを飛ばさない（uvicorn も同じ設定で bind する）。
                # Windows の SO_REUSEADDR は使用中のポートまで奪えてしまうので付けない
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                s.bind((host, port))
                return port
            except OSError:
                continue
    raise errors.TTLError("F260", "server", "bind", f"no_free_port_from_{preferred}")


def serve(kernel: Kernel, open_browser: bool = False) -> None:
    import threading
    import webbrowser

    import uvicorn

    host = "127.0.0.1"  # LAN への公開はしない
    port = pick_port(host, int(kernel.settings.get("server.port", 8765)))
    kernel.paths.port_file.write_text(str(port), encoding="utf-8")
    print(f"ttl-core: http://{host}:{port}  (ws: /ws)", flush=True)
    if kernel.paths.gui.is_dir():
        url = f"http://{host}:{port}/gui/"
        print(f"GUI: {url}", flush=True)
        if open_browser:
            threading.Timer(1.0, webbrowser.open, args=(url,)).start()
    try:
        uvicorn.run(create_app(kernel), host=host, port=port, log_level="warning")
    finally:
        try:
            kernel.paths.port_file.unlink()
        except OSError:
            pass
