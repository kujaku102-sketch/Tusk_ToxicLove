"""ローカル API（docs/spec/01 §2.1）。127.0.0.1 の WebSocket（/ws）＋ REST。

WebSocket はクライアント → カーネルに {"id": n, "cmd": "room.post", "args": {...}}、
カーネル → クライアントに {"id": n, "ok": true, "result": ...} と {"event": "...", "data": {...}}。
画面は生トークンを受け取らない。表示も声も立ち絵も speech.chunk（＝表面ログ）だけを見る [E4]。
"""

from __future__ import annotations

import asyncio
import json
import socket
from contextlib import asynccontextmanager
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from . import errors
from .kernel import Kernel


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
    raise ValueError(f"unknown_command:{cmd}")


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
                except (KeyError, ValueError, FileExistsError, TypeError) as exc:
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

    @asynccontextmanager
    async def lifespan(_app):
        await kernel.start()
        yield
        await kernel.stop()

    return Starlette(
        routes=[
            WebSocketRoute("/ws", ws_endpoint),
            Route("/api/health", rest_health),
            Route("/api/rooms", rest_rooms),
            Route("/api/rooms/{room_id:path}/history", rest_history),
            Route("/api/rooms/{room_id:path}/post", rest_post, methods=["POST"]),
            Route("/api/ext/event", rest_ext_event, methods=["POST"]),
        ],
        lifespan=lifespan,
    )


def pick_port(host: str, preferred: int) -> int:
    """既定ポートが使用中なら空きを探す。"""
    for port in [preferred] + list(range(preferred + 1, preferred + 50)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind((host, port))
                return port
            except OSError:
                continue
    raise errors.TTLError("F260", "server", "bind", f"no_free_port_from_{preferred}")


def serve(kernel: Kernel) -> None:
    import uvicorn

    host = "127.0.0.1"  # LAN への公開はしない
    port = pick_port(host, int(kernel.settings.get("server.port", 8765)))
    kernel.paths.port_file.write_text(str(port), encoding="utf-8")
    print(f"ttl-core: http://{host}:{port}  (ws: /ws)", flush=True)
    try:
        uvicorn.run(create_app(kernel), host=host, port=port, log_level="warning")
    finally:
        try:
            kernel.paths.port_file.unlink()
        except OSError:
            pass
