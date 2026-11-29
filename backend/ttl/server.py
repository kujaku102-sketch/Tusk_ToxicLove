"""ローカル API（docs/spec/01 §2.1）。127.0.0.1 の WebSocket（/ws）＋ REST。

WebSocket はクライアント → カーネルに {"id": n, "cmd": "room.post", "args": {...}}、
カーネル → クライアントに {"id": n, "ok": true, "result": ...} と {"event": "...", "data": {...}}。
画面は生トークンを受け取らない。表示も声も立ち絵も speech.chunk（＝表面ログ）だけを見る [E4]。
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import socket
import threading
from contextlib import asynccontextmanager
from pathlib import Path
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
from .paths import Paths
from .tools import ToolError, _is_text, safe_path

WORKSPACE_LIST_MAX = 2000
WORKSPACE_READ_MAX = 2_000_000  # バイト。これより大きいファイルは画面に開かない

# コマンドレジストリ（新機能や拡張 RPC は巨大 if 連鎖を伸ばさずここへ登録する）
COMMANDS: dict[str, Callable[[Kernel, dict[str, Any]], Any]] = {}


def register_command(name: str, fn: Callable[[Kernel, dict[str, Any]], Any]) -> None:
    COMMANDS[str(name)] = fn


async def _cmd_mcp_status(kernel: Kernel, _args: dict[str, Any]) -> dict[str, Any]:
    return kernel.mcp.status()


async def _cmd_mcp_reload(kernel: Kernel, _args: dict[str, Any]) -> dict[str, Any]:
    return await kernel.mcp.reload()


register_command("mcp.status", _cmd_mcp_status)
register_command("mcp.reload", _cmd_mcp_reload)


async def dispatch(kernel: Kernel, cmd: str, args: dict[str, Any]) -> Any:
    handler = COMMANDS.get(cmd)
    if handler is not None:
        res = handler(kernel, args)
        return await res if asyncio.iscoroutine(res) else res
    if cmd == "room.list":
        return kernel.room_list()
    if cmd == "room.post":
        await kernel.post(args["room_id"], args.get("text", ""), mentions=args.get("mentions"),
                          attachments=args.get("attachments"))
        return {"accepted": True}
    if cmd == "room.history":
        return kernel.rooms.page(args["room_id"], args.get("before"), int(args.get("limit", 50)))
    if cmd == "room.search":
        return await asyncio.to_thread(
            kernel.rooms.search, args["room_id"], str(args.get("query") or ""), int(args.get("limit") or 40)
        )
    if cmd == "room.rewind":
        return await kernel.rewind_room(args["room_id"], regenerate=bool(args.get("regenerate")))
    if cmd == "room.cancel":
        return {"cancelled": await kernel.cancel(args["room_id"])}
    if cmd == "room.create":
        room = kernel.create_group(args["room_id"], args.get("display_name") or args["room_id"],
                                   list(args.get("members", [])), args.get("purpose", "chat"),
                                   args.get("model", "chat"), args.get("workspace"))
        return room.to_json()
    if cmd == "room.update":
        changes = {k: v for k, v in args.items() if k != "room_id"}
        return (await kernel.update_room(args["room_id"], changes)).to_json()
    if cmd == "room.delete":
        return {"deleted": await kernel.delete_room(args["room_id"])}
    if cmd == "room.focus":
        kernel.focus_room(args["room_id"])
        return {"ok": True}
    if cmd == "character.list":
        return kernel.character_list()
    if cmd == "character.enable":
        return {"enabled": _enable(kernel, args["character_id"])}
    if cmd == "character.disable":
        return {"enabled": await _disable(kernel, args["character_id"])}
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
    if cmd == "character.export":
        import base64

        from . import bundles

        root = _char_root(kernel, str(args["character_id"]))
        name, data = await asyncio.to_thread(
            bundles.export_character, root, include_memory=bool(args.get("include_memory", False))
        )
        return {"name": name, "data": base64.b64encode(data).decode("ascii")}
    if cmd == "memory.status":
        # 同期先はキャラごと・グループごと（memtargets.py）。ネットにはつながない
        return await asyncio.to_thread(kernel.memory_sync_status)
    if cmd == "memory.target":
        return await _memory_target(kernel, args)
    if cmd == "memory.sync":
        try:
            if args.get("scope"):
                return {"result": await kernel.memory_target_sync(args["scope"], str(args["id"]),
                                                                 "memory(manual): 同期")}
            return {"result": await kernel.memory_sync_all()}
        finally:
            kernel.emit_memory_conflicts()
    if cmd == "memory.conflicts":
        return await asyncio.to_thread(kernel.memory_conflicts)
    if cmd == "memory.conflict":
        from . import memgit

        return await asyncio.to_thread(memgit.conflict, _char_root(kernel, args["character_id"]), args["path"])
    if cmd == "memory.resolve":
        return await _memory_resolve(kernel, args)
    if cmd == "changes.list":
        # AI が書き換えたファイルの控え（発言ごと）。turn_ids を渡せばその発言だけ
        ids = args.get("turn_ids")
        return await asyncio.to_thread(kernel.changes.list, args.get("room_id"), list(ids) if ids else None)
    if cmd == "changes.show":
        return await asyncio.to_thread(kernel.changes.show, args["turn_id"], args["path"])
    if cmd == "changes.revert":
        # undo=true は「戻したのを取り消す」。あとで変わったファイルは conflicts に返す（force で上書き）
        res = await asyncio.to_thread(kernel.changes.revert, args["turn_id"], args.get("paths"),
                                      force=bool(args.get("force")), undo=bool(args.get("undo")))
        if res["done"]:
            rec = kernel.changes.load(args["turn_id"]) or {}
            kernel.emit("changes.reverted", {**res, "room_id": rec.get("room_id")})
        return res
    if cmd == "character.heartbeat":
        # キャラごとの Heartbeat：enabled（ON/OFF）と preset（clingy / normal / shy / quiet）。片方だけでもいい
        # 上限・間隔（max_pings / min_gap_min など）もキャラごとに。null を渡すと性格・設定のままに戻す
        from .heartbeat import LIMIT_KEYS

        on = args.get("enabled")
        values = {k: args[k] for k in LIMIT_KEYS if k in args}
        return kernel.set_heartbeat(args["character_id"], enabled=None if on is None else bool(on),
                                    preset=args.get("preset"), values=values or None)
    if cmd == "character.affection":
        # キャラごとの好感度の段階の ON/OFF（character.json の affection.enabled）
        return kernel.set_affection_enabled(args["character_id"], bool(args.get("on")))
    if cmd == "character.split_reply":
        # キャラごとの「短く連投」の ON/OFF（TTL の settings に持つ。グループは room.update の split_reply が勝つ）
        return kernel.set_split_reply(args["character_id"], bool(args.get("on")))
    if cmd == "character.workspace":
        # キャラの既定の場所。個チャと新しく作る部屋の初期値（"default" か null で外す）
        return kernel.set_char_workspace(args["character_id"], args.get("workspace"))
    if cmd == "character.models":
        # Chat / Work のモデル。chat・work は {"adapter": "gemini" | "anthropic", "model": ID}。work 省略で Chat と同じ
        return await kernel.set_char_models(args["character_id"], args.get("chat") or {}, args.get("work"))
    if cmd == "models.list":
        # API で使えるモデルの一覧（アダプタごと）。refresh で取り直す
        from . import models

        adapters = [a for a in kernel.settings.get("adapters.enabled", []) if a in models.FETCHERS]
        return await asyncio.to_thread(
            models.list_models,
            adapters,
            refresh=bool(args.get("refresh")),
            openai_options=kernel.settings.get("adapters.openai_compat"),
        )
    if cmd == "character.memory_git":
        return await _memory_git(kernel, args["character_id"], bool(args.get("on")))
    if cmd == "character.bond_snapshot":
        from . import bond

        cid = str(args.get("character_id") or "")
        char = kernel.registry.get(cid)
        if char is None:
            from .characters import load_character

            char = load_character(_char_root(kernel, cid))
        if char is None:
            raise ValueError(f"not_found:{cid}")
        return await asyncio.to_thread(bond.bond_snapshot, char, template_meta=kernel._template_meta(cid))
    if cmd == "character.portraits":
        from . import bond

        cid = str(args.get("character_id") or "")
        char = kernel.registry.get(cid)
        if char is None:
            from .characters import load_character

            char = load_character(_char_root(kernel, cid))
        if char is None:
            raise ValueError(f"not_found:{cid}")
        return await asyncio.to_thread(bond.portraits_catalog, char)
    if cmd == "hub.status":
        # 中立ハブ（サバスちゃん）：ON/OFF・使うモデル・シード・付箋・命令ログ・吹き出しの今
        return await asyncio.to_thread(kernel.hub_status)
    if cmd == "hub.crawl":
        res = await kernel.hub_crawl(reason="manual")
        return {"added": len(res.get("added") or []), "skipped": res.get("skipped"), "report": res.get("report")}
    if cmd == "hub.remove":
        return {"removed": await asyncio.to_thread(kernel.hub.remove, args["seed_id"])}
    if cmd == "hub.command":
        return await kernel.hub_command(str(args.get("text") or ""))
    if cmd == "hub.sticky_add":
        return kernel.hub_sticky_add(str(args.get("text") or ""), owner=str(args.get("owner") or "user"))
    if cmd == "hub.sticky_done":
        hit = kernel.hub_sticky_done(str(args.get("sticky_id") or args.get("target") or ""))
        return {"done": hit is not None, "sticky": hit}
    if cmd == "hub.sticky_rm":
        return {"removed": kernel.hub_sticky_remove(str(args.get("sticky_id") or ""))}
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
        kernel.settings.refresh()
        return kernel.settings.get(args["key"]) if args.get("key") else kernel.settings.data
    if cmd == "kernel.reload":
        # CUI（ttl room / char / config など）が別のプロセスでファイルを書いた後に、動いているカーネルに読み直させる
        kernel.settings.refresh()
        kernel.reload()
        kernel.emit("characters.changed", {"added": []})
        kernel.emit("rooms.changed", {})
        return {"ok": True}
    if cmd == "settings.set":
        kernel.settings.set(args["key"], args["value"])
        return {"ok": True}
    if cmd == "browser.respond":
        return {"accepted": kernel.browser.resolve(args["request_id"], bool(args.get("ok")),
                                                   args.get("result"), args.get("error"))}
    if cmd == "approval.respond":
        return {"accepted": kernel.resolve_approval(args["request_id"], bool(args.get("approved")),
                                                    bool(args.get("always")))}
    if cmd == "artifact.open":
        kernel.emit("artifact.open", {"path": args["path"], "range": args.get("range")})
        return {"ok": True}
    if cmd == "command.list":
        from . import actions

        return actions.listing()
    if cmd == "gui.config":
        return _gui_config(kernel)
    if cmd == "workspace.list":
        root = _ws_root(kernel, args)
        res = _ws_list(root)
        res["origins"] = _ws_origins(kernel, root, res["files"])
        return res
    if cmd == "workspace.read":
        return _ws_read(_ws_root(kernel, args), args["path"])
    if cmd == "workspace.write":
        root = _ws_root(kernel, args)
        res = _ws_write(root, args["path"], args.get("text", ""))
        if res.get("created"):
            kernel.origins.mark(root, res["path"], args.get("room_id"), "user")
            _ws_changed(kernel, args)
        return res
    if cmd == "workspace.create":
        root = _ws_root(kernel, args)
        res = _ws_create(root, args["path"], args.get("text", ""))
        kernel.origins.mark(root, res["path"], args.get("room_id"), "user")
        _ws_changed(kernel, args)
        return res
    if cmd == "workspace.mkdir":
        res = _ws_mkdir(_ws_root(kernel, args), args["path"])
        _ws_changed(kernel, args)
        return res
    if cmd == "workspace.rename":
        root = _ws_root(kernel, args)
        res = _ws_rename(root, args["old_path"], args["new_path"])
        kernel.origins.move(root, res["old_path"], res["new_path"])
        _ws_changed(kernel, args)
        return res
    if cmd == "workspace.delete":
        root = _ws_root(kernel, args)
        res = _ws_trash(kernel, root, args["path"])
        _ws_changed(kernel, args)
        return res
    if cmd == "workspace.restore":
        res = _ws_restore(kernel, str(args["trash_id"]))
        _ws_changed(kernel, args)
        return res
    if cmd == "workspace.search":
        return await asyncio.to_thread(
            _ws_search, _ws_root(kernel, args), str(args.get("query") or ""), int(args.get("limit") or 100)
        )
    if cmd == "workspace.git_status":
        return await asyncio.to_thread(_ws_git_status, _ws_root(kernel, args))
    if cmd == "workspace.git_diff":
        return await asyncio.to_thread(_ws_git_diff, _ws_root(kernel, args), str(args["path"]))
    if cmd == "workspace.exec":
        return await _ws_exec(
            kernel,
            _ws_root(kernel, args),
            str(args.get("command") or ""),
            cwd=args.get("cwd"),
            timeout_sec=int(args.get("timeout_sec") or 0),
            room_id=args.get("room_id"),
            exec_id=args.get("id"),
        )
    if cmd == "workspace.exec_stop":
        from . import console

        return {"stopped": console.stop(str(args["id"]))}
    if cmd == "workspace.exec_input":
        from . import console

        text = str(args.get("text") or "")[:100_000]
        return {"ok": await asyncio.to_thread(console.write_input, str(args["id"]), text, bool(args.get("eof")))}
    if cmd == "workspace.roots":
        return {k: str(v) for k, v in kernel.workspace_roots().items()}
    if cmd == "workspace.add":
        return kernel.add_workspace(args["name"], args["path"])
    if cmd == "workspace.remove":
        return kernel.remove_workspace(args["name"])
    if cmd == "talk_screen.list":
        return _talk_screen_list(kernel.paths)
    if cmd == "talk_screen.read":
        p = talk_screen_file(kernel.paths, args["name"])
        if p is None:
            raise ValueError(f"not_found:{args['name']}")
        return {"name": talk_screen_name(args["name"]), "css": p.read_text(encoding="utf-8"),
                "edited": p.parent == kernel.paths.talk_screens}
    if cmd == "talk_screen.save":
        return _talk_screen_save(kernel, args["name"], args.get("css", ""))
    if cmd == "keys.status":
        from . import keys

        return [{"name": n, "label": label, "set": bool(os.environ.get(n)), "hint": keys.mask(os.environ.get(n))}
                for n, label in keys.KEYS]
    if cmd == "usage.summary":
        from . import usage_log

        return await asyncio.to_thread(
            usage_log.summary_json,
            kernel.paths.cache_log,
            days=int(args.get("days") or 7),
            limits=dict(kernel.settings.get("limits") or {}),
        )
    if cmd == "gui.open":
        # ttl setup などから「画面でここを開いて」。開いている画面の数を返す（0 ならアプリを立てる側へ）
        view = {"view": str(args.get("view") or "settings"), "tab": str(args.get("tab") or "keys")}
        kernel.emit("gui.open", view)
        return kernel.gui_clients
    if cmd == "keys.set":
        from . import keys

        await asyncio.to_thread(keys.save, args["name"], args.get("value"), kernel.paths.user_data)
        kernel.adapters = type(kernel.adapters)(kernel.settings.get("adapters.enabled", []))  # 新しいキーで作り直す
        return {"ok": True, "set": bool(os.environ.get(args["name"]))}
    if cmd == "voice.transcribe":
        from . import voice

        try:
            text = await voice.transcribe(args["data"], args.get("mime", "audio/webm"),
                                          kernel.settings.get("voice.model"))
        except voice.VoiceError as exc:
            raise ValueError(f"M330 {exc}") from None
        return {"text": text}
    if cmd == "icon.set":
        return _icon_set(kernel, args)
    if cmd == "ui_icons.list":
        from . import bundles

        return bundles.ui_icons(kernel.paths.ui_icons)
    if cmd == "ui_icons.save":
        from . import bundles

        bundles.save_ui_icon(kernel.paths.ui_icons, args["name"], args.get("svg"))
        kernel.emit("ui_icons.changed", {"names": [args["name"]]})
        return {"ok": True}
    if cmd == "bundle.import":
        return await _bundle_import(kernel, args)
    if cmd == "bundle.kit":
        import base64

        from . import bundles

        name, data = await asyncio.to_thread(bundles.build_kit, kernel, args["kind"], args.get("icons"))
        return {"name": name, "data": base64.b64encode(data).decode("ascii")}
    if cmd == "extension.list":
        return kernel.ext.list()
    if cmd == "extension.set":
        enabled = [e for e in kernel.settings.get("extensions.enabled", []) if e != args["extension_id"]]
        if args.get("enabled"):
            enabled.append(args["extension_id"])
        kernel.settings.set("extensions.enabled", enabled)
        kernel.ext = type(kernel.ext).load(kernel.paths.extensions, enabled)
        return kernel.ext.list()
    raise ValueError(f"unknown_command:{cmd}")


# ---------------------------------------------------------------- アイコン・フォルダごと取り込み

async def _memory_git(kernel: Kernel, cid: str, on: bool) -> dict[str, Any]:
    """キャラごとの裏の git の ON/OFF（character.json の memory_git）。OFF でも .git は残す。"""
    from . import memgit

    root = kernel.paths.characters / cid
    if not re.match(r"^[A-Za-z0-9_-]+$", cid) or not (root / "character.json").is_file():
        raise ValueError(f"not_found:{cid}")
    meta = memgit.set_on(root, on)
    live = kernel.registry.get(cid)
    if live is not None:
        live.meta["memory_git"] = meta["memory_git"]
    ready = False
    if on and memgit.available():
        await asyncio.to_thread(memgit.ensure_repo, root)
        ready = True
    kernel.emit("character.updated", {"character_id": cid, "memory_git": on})
    return {"memory_git": on, "ready": ready or memgit.is_repo(root)}


async def _memory_target(kernel: Kernel, args: dict[str, Any]) -> dict[str, Any]:
    """キャラかグループの同期先を決める（target が null なら外して手元だけ）。決めたらその場で1回合わせる。

    args: scope（character / group）, id, target（{provider: github, repo, branch?} / {provider: drive, path}）
    """
    from . import memtargets

    scope, key = str(args.get("scope") or ""), str(args.get("id") or "")
    if scope == "character":
        _char_root(kernel, key)
    elif scope == "group":
        room = kernel.rooms.get(key)
        if room is None or room.kind != "group":
            raise ValueError(f"room_not_found:{key}")
    else:
        raise ValueError(f"scope は character / group: {scope}")
    target = args.get("target")
    if not target:
        await asyncio.to_thread(memtargets.set_target, kernel.paths.user_data, scope, key, None)
        memtargets.forget_state(kernel.paths.runtime, scope, key)
        memtargets.save_base(kernel.paths.runtime, scope, key, None, None)
        kernel.emit("memory.targets", {"scope": scope, "id": key})
        return {"target": None, "result": "local"}
    t = memtargets.normalize(dict(target), kernel.paths.user_data)
    if t["provider"] in memtargets.PROVIDERS:
        default_dir = "" if (t["provider"] == "github" and scope == "character") else \
            (key if scope == "character" else f"{memtargets.GROUP_DIR}/{key}")
        await asyncio.to_thread(memtargets.make_store(t, default_dir, who=key).check)
    t = await asyncio.to_thread(memtargets.set_target, kernel.paths.user_data, scope, key, t)
    kernel.emit("memory.targets", {"scope": scope, "id": key})
    out: dict[str, Any] = {"target": t, "label": memtargets.label(t)}
    try:
        out["result"] = await kernel.memory_target_sync(scope, key, "memory(ttl): 同期先を決めた")
    except errors.TTLError as exc:
        out["error"] = exc.reason
    return out


def _char_root(kernel: Kernel, cid: str):
    root = kernel.paths.characters / cid
    if not re.match(r"^[A-Za-z0-9_-]+$", cid) or not (root / "character.json").is_file():
        raise ValueError(f"not_found:{cid}")
    return root


async def _memory_resolve(kernel: Kernel, args: dict[str, Any]) -> dict[str, Any]:
    """記憶のぶつかりを1つ直す（pick：ours / theirs / merged / base、または text）。github 同期なら送る。"""
    from . import memgit

    cid = args["character_id"]
    root = _char_root(kernel, cid)
    text = args.get("text")
    out = await asyncio.to_thread(memgit.resolve, root, args["path"], pick=args.get("pick"),
                                  text=text if isinstance(text, str) else None)
    out["synced"] = None
    if out["committed"] and kernel.memory_target("character", cid):
        try:
            r = await kernel.memory_target_sync("character", cid, "memory(fix): ぶつかりを直した")
            out["synced"] = r["result"]
        except errors.TTLError as exc:
            out["synced"] = exc.marker
    if out["committed"]:
        kernel.drop_pipes(cid)  # しおりの索引などを数え直す
    kernel.emit_memory_conflicts()
    return out


def _icon_set(kernel: Kernel, args: dict[str, Any]) -> dict[str, Any]:
    """キャラ（character_id）かグループ（room_id）のアイコンを置く。data が無ければ消して頭文字に戻す。"""
    from . import bundles
    from .characters import load_character

    data = args.get("data") or None
    if args.get("character_id"):
        cid = args["character_id"]
        char = load_character(kernel.paths.characters / cid) if re.match(r"^[A-Za-z0-9_-]+$", cid) else None
        if char is None:
            raise ValueError(f"not_found:{cid}")
        name = bundles.set_char_icon(char.root, data)
        live = kernel.registry.get(cid)
        if live is not None:
            live.meta["icon"] = name
        room = kernel.rooms.get(f"dm:{cid}")
        if room is not None:
            room.icon = name
        kernel.emit("icon.updated", {"character_id": cid})
        return {"icon": name}
    room = kernel.rooms.get(args.get("room_id") or "")
    if room is None:
        raise ValueError(f"not_found:{args.get('room_id')}")
    if room.kind == "private":
        return _icon_set(kernel, {"character_id": room.members[0], "data": data})
    name = bundles.set_room_icon(kernel.paths.rooms, room.room_id, data)
    kernel.rooms.update(room.room_id, {"icon": name}, known=None)
    kernel.emit("icon.updated", {"room_id": room.room_id})
    return {"icon": name}


async def _bundle_import(kernel: Kernel, args: dict[str, Any]) -> dict[str, Any]:
    """フォルダごと取り込む。画面からは files（[{path, data}]）、CUI やローカルからは path。"""
    from pathlib import Path

    from . import bundles

    enable = args.get("enable", True)
    try:
        if args.get("files"):
            added = await asyncio.to_thread(bundles.import_upload, kernel, args["files"], enable)
        else:
            added = await asyncio.to_thread(bundles.import_folder, kernel, Path(args["path"]).expanduser(), enable)
    except bundles.ImportCheckError as exc:
        # 足りない物を画面に出せるように、例外にせず中身で返す（何も入れていない）
        return {"added": [], "check": exc.check}
    if any(a["kind"] == "character" for a in added):
        kernel.emit("characters.changed", {"added": [a["id"] for a in added if a["kind"] == "character"]})
    return {"added": added}


# ---------------------------------------------------------------- 画面の設定・トーク画面（docs/spec/09）

def _gui_config(kernel: Kernel) -> dict[str, Any]:
    """画面が最初に聞くこと。Tauri の殻は別オリジンなので fetch でなく WebSocket でも取れるようにしてある。"""
    monaco_local = (kernel.paths.monaco / "vs" / "loader.js").is_file()
    return {"monaco_base": "/vendor/monaco/vs" if monaco_local else None,
            "workspace": str(kernel.workspace_for()),
            "workspaces": {k: str(v) for k, v in kernel.workspace_roots().items()}}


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


TALK_SCREEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
TALK_SCREEN_MAX = 64_000


def _talk_screen_list(paths: Paths) -> list[dict[str, Any]]:
    names: dict[str, dict[str, Any]] = {}
    for d, edited in ((paths.talk_screen_templates, False), (paths.talk_screens, True)):
        for p in sorted(d.glob("*.css")) if d.is_dir() else []:
            if TALK_SCREEN_RE.match(p.stem):
                names[p.stem] = {"name": p.stem, "edited": edited or names.get(p.stem, {}).get("edited", False)}
    return sorted(names.values(), key=lambda x: (x["name"] != "vanilla", x["name"]))


def _talk_screen_save(kernel: Kernel, name: str, css: str) -> dict[str, Any]:
    """トーク画面を足す・編集する（docs/spec/09 §2）。ユーザーデータの talk_screens/ にだけ書く。"""
    if not TALK_SCREEN_RE.match(name or ""):
        raise ValueError(f"トーク画面の名前は英数字・_・- だけ: {name}")
    if len(css) > TALK_SCREEN_MAX:
        raise ValueError("大きすぎる")
    if re.search(r"</|@import|url\(\s*['\"]?\s*(javascript|https?):", css, re.IGNORECASE):
        # トーク画面は CSS 変数だけ。外から読み込む書き方は断る（背景画像は data: か相対パスで）
        raise ValueError("@import と外部の url() は使えない")
    kernel.paths.talk_screens.mkdir(parents=True, exist_ok=True)
    p = kernel.paths.talk_screens / f"{name}.css"
    existed = p.exists()
    p.write_text(css, encoding="utf-8")
    kernel.emit("talk_screen.saved", {"name": name})
    return {"name": name, "created": not existed}


# ---------------------------------------------------------------- ワークスペース（アーティファクト画面用）
# 画面が自分でファイルを開いたり保存したりする口。キャラの Tools と同じく、ワークスペースの外は触れない。


def _ws_root(kernel: Kernel, args: dict[str, Any]):
    """workspace（名前）か room_id（そのルームのワークスペース）で選ぶ。どちらも無ければ default。"""
    if args.get("workspace"):
        if args["workspace"] not in kernel.workspace_roots():
            raise ValueError(f"unknown_workspace:{args['workspace']}")
        return kernel.workspace_for(name=args["workspace"])
    room = kernel.rooms.get(args["room_id"]) if args.get("room_id") else None
    return kernel.workspace_for(room)


def _ws_path(root, rel: str):
    try:
        return safe_path(root, rel)
    except ToolError as exc:
        raise ValueError(str(exc)) from None


IMAGE_PREVIEW_MAX = 8_000_000
PREVIEW_IMAGES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
                  ".webp": "image/webp", ".svg": "image/svg+xml", ".bmp": "image/bmp"}


def _ws_list(root) -> dict[str, Any]:
    """SKIP_DIRS を os.walk でディレクトリ単位に枝刈りして高速一覧する（docs/IDE_BACKLOG_AND_PERF.md）。"""
    from .changes import SKIP_DIRS

    root = root.resolve()
    files = []
    dirs = []  # 空のフォルダも木に出すため
    truncated = False
    if root.is_dir():
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for d in dirnames:
                dirs.append(Path(dirpath, d).relative_to(root).as_posix())
            for name in sorted(filenames):
                p = Path(dirpath, name)
                try:
                    size = p.stat().st_size
                except OSError:
                    continue
                files.append({"path": p.relative_to(root).as_posix(), "size": size})
                if len(files) >= WORKSPACE_LIST_MAX:
                    truncated = True
                    break
            if truncated:
                break
    return {"root": str(root), "files": files, "dirs": dirs, "truncated": truncated}


def _ws_changed(kernel: Kernel, args: dict[str, Any]) -> None:
    kernel.emit("workspace.changed", {"room_id": args.get("room_id"), "workspace": args.get("workspace")})


def _ws_origins(kernel: Kernel, root, files: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """一覧に出ているファイルのうち、作った会話窓がわかっている分。"""
    known = kernel.origins.all(root)
    return {f["path"]: known[f["path"]] for f in files if f["path"] in known}


def _ws_read(root, rel: str) -> dict[str, Any]:
    p = _ws_path(root, rel)
    if not p.is_file():
        raise ValueError(f"not_found:{rel}")
    size = p.stat().st_size
    out: dict[str, Any] = {"path": p.relative_to(root.resolve()).as_posix(), "size": size}
    mime = PREVIEW_IMAGES.get(p.suffix.lower())
    if mime:
        # 右画面のプレビュー用。Tauri の殻は別オリジンなので、URL でなく data: で渡す
        if size > IMAGE_PREVIEW_MAX:
            return {**out, "text": None, "reason": "too_large"}
        import base64

        data = base64.b64encode(p.read_bytes()).decode("ascii")
        return {**out, "text": None, "reason": "image", "data_url": f"data:{mime};base64,{data}"}
    if size > WORKSPACE_READ_MAX:
        return {**out, "text": None, "reason": "too_large"}
    if not _is_text(p):
        return {**out, "text": None, "reason": "binary"}
    # 改行コード（CRLF など）はそのまま渡す。保存した時に変わらないように
    return {**out, "text": p.read_bytes().decode("utf-8", errors="replace")}


def _ws_write(root, rel: str, text: str) -> dict[str, Any]:
    p = _ws_path(root, rel)
    existed = p.exists()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="")
    return {"path": p.relative_to(root.resolve()).as_posix(), "size": p.stat().st_size,
            "created": not existed}


def _ws_create(root, rel: str, text: str = "") -> dict[str, Any]:
    p = _ws_path(root, rel)
    if p.exists():
        raise ValueError(f"already_exists:{rel}")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="")
    return {"path": p.relative_to(root.resolve()).as_posix(), "size": p.stat().st_size, "created": True}


def _ws_mkdir(root, rel: str) -> dict[str, Any]:
    p = _ws_path(root, rel)
    if p.is_file():
        raise ValueError(f"already_exists_file:{rel}")
    p.mkdir(parents=True, exist_ok=True)
    return {"path": p.relative_to(root.resolve()).as_posix(), "created": True}


def _ws_rename(root, old_rel: str, new_rel: str) -> dict[str, Any]:
    base = root.resolve()
    src = _ws_path(base, old_rel)
    dst = _ws_path(base, new_rel)
    if src == base:
        raise ValueError("cannot_rename_root")
    if not src.exists():
        raise ValueError(f"not_found:{old_rel}")
    if dst.exists():
        raise ValueError(f"already_exists:{new_rel}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dst)
    return {
        "old_path": src.relative_to(base).as_posix(),
        "new_path": dst.relative_to(base).as_posix(),
    }


def _ws_delete(root, rel: str) -> dict[str, Any]:
    import shutil

    base = root.resolve()
    target = _ws_path(base, rel)
    if target == base:
        raise ValueError("cannot_delete_root")
    if not target.exists():
        raise ValueError(f"not_found:{rel}")
    rel_out = target.relative_to(base).as_posix()
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()
    return {"path": rel_out, "deleted": True}


TRASH_KEEP = 50


def _ws_trash(kernel: Kernel, root, rel: str) -> dict[str, Any]:
    """画面から消したものは、すぐ消さずに runtime/trash/<id>/ へ移す（↶ で戻せる）。古いものから50件を超えた分を捨てる。"""
    import json
    import shutil
    import time as _time
    import uuid

    base = root.resolve()
    target = _ws_path(base, rel)
    if target == base:
        raise ValueError("cannot_delete_root")
    if not target.exists():
        raise ValueError(f"not_found:{rel}")
    rel_out = target.relative_to(base).as_posix()
    trash = kernel.paths.runtime / "trash"
    tid = f"{int(_time.time() * 1000)}-{uuid.uuid4().hex[:6]}"
    box = trash / tid
    box.mkdir(parents=True)
    shutil.move(str(target), str(box / target.name))
    origins = {k: v for k, v in kernel.origins.all(base).items() if k == rel_out or k.startswith(rel_out + "/")}
    kernel.origins.drop(base, rel_out)
    (box / "meta.json").write_text(json.dumps({"workspace": str(base), "path": rel_out, "name": target.name,
                                               "dir": box.joinpath(target.name).is_dir(), "origins": origins,
                                               "ts": _time.time()}, ensure_ascii=False), encoding="utf-8")
    boxes = sorted(p for p in trash.iterdir() if p.is_dir())
    for old in boxes[:-TRASH_KEEP]:
        shutil.rmtree(old, ignore_errors=True)
    return {"path": rel_out, "deleted": True, "trash_id": tid}


def _ws_restore(kernel: Kernel, tid: str) -> dict[str, Any]:
    import json
    import shutil
    from pathlib import Path as _P

    if not tid or "/" in tid or "\\" in tid or tid.startswith("."):
        raise ValueError(f"not_found:{tid}")
    box = kernel.paths.runtime / "trash" / tid
    try:
        meta = json.loads((box / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError(f"not_found:{tid}") from None
    base = _P(meta["workspace"])
    dst = _ws_path(base, meta["path"])
    if dst.exists():
        raise ValueError(f"already_exists:{meta['path']}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(box / meta["name"]), str(dst))
    for rel, o in (meta.get("origins") or {}).items():
        kernel.origins.mark(base, rel, o.get("room_id"), o.get("speaker") or "user")
    shutil.rmtree(box, ignore_errors=True)
    return {"path": meta["path"], "restored": True}


# ワークスペースごとの検索の番号。打ち直して新しい検索が来たら、古いほうは途中でやめる
_SEARCH_GEN: dict[str, int] = {}
_SEARCH_LOCK = threading.Lock()


def _search_begin(base: Path) -> Callable[[], bool]:
    key = str(base)
    with _SEARCH_LOCK:
        gen = _SEARCH_GEN.get(key, 0) + 1
        _SEARCH_GEN[key] = gen
    return lambda: _SEARCH_GEN.get(key) != gen


def _ws_search(root, query: str, limit: int = 100, *, rg: Optional[str] = "auto") -> dict[str, Any]:
    """全文検索（大文字小文字は見ない、そのままの文字列）。ripgrep があれば使い、無ければ自前で読む。

    同じワークスペースで次の検索が来たら、これは捨てて cancelled を返す。
    """
    base = root.resolve()
    stale = _search_begin(base)
    q = (query or "").strip()
    if not q:
        return {"query": "", "hits": [], "truncated": False}
    cap = max(1, min(int(limit or 100), 300))
    res = None
    if base.is_dir():
        exe = shutil.which("rg") if rg == "auto" else rg
        if exe:
            res = _search_rg(exe, base, q, cap, stale)
        if res is None:
            res = _search_walk(base, q, cap, stale)
    hits, truncated = res or ([], False)
    if stale():
        return {"query": q, "hits": [], "truncated": False, "cancelled": True}
    return {"query": q, "hits": hits, "truncated": truncated}


def _search_ok(rel: str) -> bool:
    from . import secret_guard
    from .changes import SKIP_DIRS

    parts = rel.split("/")
    return not any(p in SKIP_DIRS for p in parts[:-1]) and secret_guard.denied_reason(rel) is None


def _search_rg(exe: str, base: Path, q: str, cap: int, stale) -> Optional[tuple[list[dict[str, Any]], bool]]:
    """ripgrep で探す。.gitignore は見ない（自前と同じ範囲）。動かなければ None（自前に回す）。"""
    import base64
    import subprocess

    from . import secret_guard
    from .changes import SKIP_DIRS

    args = [exe, "--json", "--fixed-strings", "--ignore-case", "--no-ignore", "--hidden", "--no-messages",
            "--sort", "path", "--max-filesize", str(WORKSPACE_READ_MAX)]
    for d in sorted(SKIP_DIRS | set(secret_guard.DENIED_SEGMENTS)):
        args += ["--iglob", f"!{d}"]
    args += ["--", q, "."]
    kw: dict[str, Any] = {}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.Popen(args, cwd=str(base), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL, **kw)
    except OSError:
        return None
    hits: list[dict[str, Any]] = []
    truncated = False
    try:
        for raw in proc.stdout:
            if stale():
                break
            try:
                ev = json.loads(raw)
            except ValueError:
                continue
            if ev.get("type") != "match":
                continue
            d = ev.get("data") or {}
            path = (d.get("path") or {}).get("text")
            if not path:
                continue
            rel = path.replace("\\", "/")
            while rel.startswith("./"):
                rel = rel[2:]
            if not _search_ok(rel):
                continue
            lines = d.get("lines") or {}
            text = lines.get("text")
            if text is None:
                text = base64.b64decode(lines.get("bytes") or "").decode("utf-8", errors="replace")
            hits.append({"path": rel, "line": int(d.get("line_number") or 0), "text": text.strip()[:200]})
            if len(hits) >= cap:
                truncated = True
                break
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.stdout.close()
        proc.wait()
    if not hits and not truncated and proc.returncode not in (0, 1) and not stale():
        return None  # rg が転んだ（古い版で引数が通らない等）
    return hits, truncated


def _search_walk(base: Path, q: str, cap: int, stale) -> tuple[list[dict[str, Any]], bool]:
    from . import secret_guard
    from .changes import SKIP_DIRS

    q_low = q.lower()
    hits: list[dict[str, Any]] = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in SKIP_DIRS and secret_guard.denied_reason(Path(dirpath, d).relative_to(base)) is None
        )
        for name in sorted(filenames):
            if stale():
                return hits, False
            p = Path(dirpath, name)
            rel = p.relative_to(base)
            if secret_guard.denied_reason(rel) is not None:
                continue
            try:
                if p.stat().st_size > WORKSPACE_READ_MAX or not _is_text(p):
                    continue
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for idx, line in enumerate(lines, 1):
                if q_low in line.lower():
                    hits.append({"path": rel.as_posix(), "line": idx, "text": line.strip()[:200]})
                    if len(hits) >= cap:
                        return hits, True
    return hits, False


def _ws_git_status(root) -> dict[str, Any]:
    import subprocess

    base = root.resolve()
    if not (base / ".git").exists():
        return {"is_repo": False, "branch": "", "entries": []}
    r = subprocess.run(
        ["git", "-c", "core.quotepath=false", "status", "--porcelain", "-b", "--untracked-files=all"],
        cwd=str(base),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=10,
    )
    if r.returncode != 0:
        return {"is_repo": True, "branch": "", "entries": [], "error": (r.stderr or r.stdout).strip()[:200]}
    branch = ""
    entries: list[dict[str, str]] = []
    for ln in r.stdout.splitlines():
        if ln.startswith("## "):
            branch = ln[3:].strip()
            continue
        if len(ln) >= 4:
            status = ln[:2].strip() or "?"
            path = ln[3:].strip().strip('"')
            if " -> " in path:
                path = path.split(" -> ", 1)[1].strip('"')
            entries.append({"status": status, "path": path})
    return {"is_repo": True, "branch": branch, "entries": entries}


def _ws_git_diff(root, rel: str) -> dict[str, Any]:
    """最後のコミット（HEAD）と今の中身。差分画面（changes.js）でそのまま出す。"""
    import subprocess

    base = root.resolve()
    p = _ws_path(base, rel)
    rel = p.relative_to(base).as_posix()
    r = subprocess.run(["git", "-c", "core.quotepath=false", "show", f"HEAD:{rel}"], cwd=str(base),
                       capture_output=True, timeout=10)
    before = r.stdout if r.returncode == 0 else b""
    after = p.read_bytes() if p.is_file() else b""
    if max(len(before), len(after)) > WORKSPACE_READ_MAX:
        return {"path": rel, "skipped": True}
    if b"\0" in before[:8192] or b"\0" in after[:8192]:
        return {"path": rel, "binary": True}
    return {"path": rel, "before": before.decode("utf-8", errors="replace"),
            "after": after.decode("utf-8", errors="replace"),
            "created": r.returncode != 0, "deleted": not p.exists()}


async def _ws_exec(
    kernel: Kernel,
    root,
    command: str,
    *,
    cwd: Optional[str] = None,
    timeout_sec: int = 0,
    room_id: Optional[str] = None,
    exec_id: Optional[str] = None,
) -> dict[str, Any]:
    """画面のコンソールから打ったコマンド。出た分から console.chunk で流し、■（workspace.exec_stop）で止められる。
    標準入力は workspace.exec_input で渡す（対話するコマンドも答えられる）。

    ユーザーが自分で打つので確認は挟まない。時間切れは既定なし（■で止める）、timeout_sec を渡せばその秒数。
    """
    import time as _time
    from . import console, secret_guard

    cmd = (command or "").strip()
    if not cmd:
        raise ValueError("empty_command")
    base = root.resolve()
    wd = _ws_path(base, cwd) if cwd else base
    if not wd.is_dir():
        raise ValueError(f"not_a_directory:{cwd}")
    timeout = max(1, min(int(timeout_sec), 3600)) if timeout_sec else None
    pass_env = list(kernel.settings.get("tools.run_cmd.pass_env") or [])
    eid = str(exec_id or console.new_id())[:40]
    rel_cwd = "." if wd == base else wd.relative_to(base).as_posix()
    head = {"id": eid, "room_id": room_id, "source": "user", "command": cmd, "cwd": rel_cwd}
    env = secret_guard.child_env(pass_env)
    env.setdefault("PYTHONUNBUFFERED", "1")  # 聞き返すスクリプトの問いが、答える前に見えるように
    proc = console.popen(cmd, str(wd), env, stdin=True)
    kernel.emit("console.start", {**head, "stdin": True, "ts": _time.time()})
    stdout, stderr, timed_out, stopped = await console.run(
        proc, exec_id=eid, timeout=timeout,
        on_chunk=lambda stream, text: kernel.emit("console.chunk", {"id": eid, "stream": stream, "text": text}),
    )
    stdout, _ = secret_guard.redact(stdout)
    stderr, _ = secret_guard.redact(stderr)
    payload = {
        **head,
        "exit_code": -1 if timed_out or stopped else int(proc.returncode or 0),
        "timed_out": timed_out,
        "stopped": stopped,
        "stdout": console.tail(stdout),
        "stderr": console.tail(stderr),
        "ts": _time.time(),
    }
    kernel.emit("console.output", payload)
    kernel.emit("workspace.changed", {"room_id": room_id})  # コマンドでファイルが増えたり消えたりするので
    return payload


def _enable(kernel: Kernel, char_id: str) -> list[str]:
    enabled = list(kernel.settings.get("characters.enabled", []))
    if char_id not in enabled:
        enabled.append(char_id)
        kernel.settings.set("characters.enabled", enabled)
        kernel.reload()
    return enabled


async def _disable(kernel: Kernel, char_id: str) -> list[str]:
    """有効化を外す。キャラのフォルダと記憶は消さない。個チャは隠れ、グループのメンバーからも外れて見える。"""
    enabled = [c for c in kernel.settings.get("characters.enabled", []) if c != char_id]
    if len(enabled) != len(kernel.settings.get("characters.enabled", [])):
        for rid in [r.room_id for r in kernel.rooms.list() if char_id in r.members]:
            await kernel.cancel(rid)
        await kernel.drop_sessions(char_id)
        kernel.settings.set("characters.enabled", enabled)
        kernel.reload()
    return enabled


BACKGROUND_CMDS = {"workspace.exec", "workspace.search"}  # 検索も待たない（打ち直したら前のを捨てる）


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
                queue.put_nowait({"id": mid, "ok": False, "error": "M040",
                                  "detail": f"{type(exc).__name__}: {exc}"[:300]})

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
                    if detach_browser is None:
                        detach_browser = kernel.browser.attach(
                            lambda d: queue.put_nowait({"event": "browser.cmd", "data": d}))
                    queue.put_nowait({"id": msg.get("id"), "ok": True, "result": True})
                    continue
                if msg.get("cmd") in BACKGROUND_CMDS:
                    # 長く走るもの（コンソールのコマンド）は待たない。走っている間も ■ やほかの操作を受ける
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
    # 別のサイトのページと未認証ローカルプロセスからは話しかけさせない（guard.py）
    guard = Middleware(
        OriginGuard,
        extra_origins=lambda: kernel.settings.get("server.allowed_origins") or [],
        token_fn=lambda: auth_token,
    )
    return Starlette(routes=routes, lifespan=lifespan, middleware=[guard])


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
    kernel.core_port = port  # 開発者モードの browser_open でも、ここだけは開かない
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
