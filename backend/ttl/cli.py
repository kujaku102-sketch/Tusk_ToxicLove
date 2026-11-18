"""Headless CUI（docs/spec/01 §3）。

  ttl serve                          カーネルだけ起動（GUI なしで常駐）
  ttl chat --char iroha              いろはと個チャ
  ttl chat --room dev-meeting        グループルームに参加
  ttl chat --char iroha -m "おはよ"   1発言だけ送って返事を待って終わる
  ttl distill --char iroha           手動蒸留
  ttl char list | enable <id> | disable <id> | new <id> [--name 表示名] [--adapter gemini]
  ttl room list | new <id> --members a,b [--name 表示名] [--purpose chat|work|custom] [--model auto]
  ttl config get [key] | set <key> <value>
  ttl setup [--cli]                  API キーを入れる窓（--cli ならターミナルで伏せ字入力）

`ttl chat` は、`ttl serve` が動いていればそこへ接続し、無ければ自前でカーネルを起動する。
強制停止時は [TUSK_FORCE_STOP] を1行出して非0で終わる。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any, Optional

from . import errors
from .paths import Paths

EXIT_FORCE_STOP = 1
EXIT_USER_STOP = 130


def _out(line: str) -> None:
    print(line, flush=True)


def _render(event: str, data: dict[str, Any], room_id: str, names: dict[str, str]) -> None:
    if data.get("room_id") not in (None, room_id):
        return
    who = names.get(data.get("speaker", ""), data.get("speaker_name") or data.get("speaker", ""))
    if event == "speech.chunk" and data.get("text"):
        _out(f"{who}｜{data['text']}")
    elif event == "surface.attachment":
        preview = str(data.get("preview", ""))
        head = preview.splitlines()[0] if preview else ""
        n = len(preview.splitlines())
        _out(f"{who}｜[{data.get('kind')}{' ' + data['language'] if data.get('language') else ''}] {head[:60]}"
             + (f" …（{n}行）" if n > 1 else ""))
        if data.get("kind") == "code":
            for line in preview.splitlines():
                _out(f"    {line}")
    elif event == "surface.cancel":
        _out(f"{who}｜（止めた）")
    elif event == "artifact.open":
        _out(f"[artifact] {data.get('path')} {data.get('range') or ''}".rstrip())
    elif event == "notice":
        line = str(data.get("line", ""))
        print(line, file=sys.stderr, flush=True)
        if "code=F200 " in line:
            print(KEY_HINT, file=sys.stderr, flush=True)
    elif event == "distill.end" and data.get("ok") and data.get("diary"):
        _out(f"[蒸留] {data.get('character_id')} → {data['diary']}")


def _uncancel() -> None:
    """Ctrl+C で入った取り消しを打ち消して、チャットを続ける。"""
    task = asyncio.current_task()
    if task is not None:
        while task.uncancel():
            pass


async def _ask_yes_no(req: dict[str, Any]) -> bool:
    """run_cmd の実行前確認（policy=ask）。y 以外は断る。"""
    who = req.get("speaker_name") or req.get("character_id", "")
    _out(f"[確認] {who} がコマンドを実行しようとしてる（場所: {req.get('cwd', '.')}）")
    _out(f"    {req.get('command', '')}")
    try:
        ans = await asyncio.to_thread(input, "  実行していい？ [y/N] ")
    except EOFError:
        return False
    return ans.strip().lower() in ("y", "yes", "はい", "うん")


async def _await_local(kernel: Any, room_id: str, approvals: asyncio.Queue) -> None:
    """返事が終わるまで待つ。途中で実行前確認が来たら聞く。"""
    run = kernel.runs.get(room_id)
    if not run:
        return
    while not run.task.done():
        getter = asyncio.ensure_future(approvals.get())
        try:
            done, _ = await asyncio.wait({run.task, getter}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            if not getter.done():
                getter.cancel()
        if getter in done:
            req = getter.result()
            kernel.resolve_approval(req["request_id"], await _ask_yes_no(req))


# ---------------------------------------------------------------------- 自前カーネル

async def _chat_local(args: argparse.Namespace) -> int:
    from .kernel import Kernel

    kernel = Kernel()
    room = kernel.find_room(args.room or args.char)
    if room is None:
        _out(errors.force_stop_line("F280", "cli", "chat", f"room_not_found:{args.room or args.char}"))
        return EXIT_FORCE_STOP
    names = {c.character_id: c.short_name for c in kernel.registry}
    stopped: list[str] = []
    approvals: asyncio.Queue = asyncio.Queue()

    def listener(ev: str, data: dict[str, Any]) -> None:
        if ev == "notice" and str(data.get("line", "")).startswith("[TUSK_FORCE_STOP]"):
            stopped.append(data["line"])
        if ev == "approval.request" and data.get("room_id") == room.room_id:
            approvals.put_nowait(data)
        _render(ev, data, room.room_id, names)

    kernel.subscribe(listener)
    await kernel.start()
    try:
        if args.message is not None:
            await kernel.post(room.room_id, args.message)
            await _await_local(kernel, room.room_id, approvals)
            return EXIT_FORCE_STOP if stopped else 0
        _out(f"── {room.display_name}（{room.room_id}）  /quit で終わる・返事中の Ctrl+C で止める・/distill で蒸留")
        while True:
            try:
                line = await asyncio.to_thread(input, "> ")
            except EOFError:
                await kernel.wait(room.room_id)
                return 0
            line = line.strip()
            if not line:
                continue
            if line in ("/quit", "/exit"):
                return 0
            if line == "/cancel":
                await kernel.cancel(room.room_id)
                continue
            if line == "/distill":
                await kernel.wait(room.room_id)
                for cid in room.members:
                    char = kernel.registry.get(cid)
                    if char:
                        await kernel.run_distill(char, room.room_id)
                continue
            await kernel.post(room.room_id, line)
            # 返事が終わるまで次の入力を出さない。待っている間の Ctrl+C は「止める」
            try:
                await _await_local(kernel, room.room_id, approvals)
            except asyncio.CancelledError:
                _uncancel()
                await kernel.cancel(room.room_id)
    finally:
        await kernel.stop()


# ---------------------------------------------------------------------- 既存カーネルへ接続

def _running_port(paths: Paths) -> Optional[int]:
    try:
        port = int(paths.port_file.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1) as r:
            return port if r.status == 200 else None
    except OSError:
        return None


async def _chat_remote(args: argparse.Namespace, port: int) -> int:
    import websockets

    async with websockets.connect(f"ws://127.0.0.1:{port}/ws", max_size=None) as ws:
        seq = 0
        pending: dict[int, asyncio.Future] = {}
        done_turns: asyncio.Queue = asyncio.Queue()
        state: dict[str, Any] = {"room": None, "names": {}, "stopped": False}
        approvals: asyncio.Queue = asyncio.Queue()

        async def call(cmd: str, **kw: Any) -> Any:
            nonlocal seq
            seq += 1
            fut = asyncio.get_running_loop().create_future()
            pending[seq] = fut
            await ws.send(json.dumps({"id": seq, "cmd": cmd, "args": kw}, ensure_ascii=False))
            return await fut

        async def reader() -> None:
            async for raw in ws:
                msg = json.loads(raw)
                if "id" in msg and msg["id"] in pending:
                    fut = pending.pop(msg["id"])
                    if msg.get("ok"):
                        fut.set_result(msg.get("result"))
                    else:
                        fut.set_exception(RuntimeError(msg.get("marker") or msg.get("detail") or msg.get("error")))
                elif "event" in msg and state["room"]:
                    if msg["event"] == "approval.request" and msg["data"].get("room_id") == state["room"]:
                        approvals.put_nowait(msg["data"])
                    if msg["event"] == "notice" and str(msg["data"].get("line", "")).startswith("[TUSK_FORCE_STOP]"):
                        state["stopped"] = True
                    _render(msg["event"], msg["data"], state["room"], state["names"])
                    if msg["event"] == "turn.end" and msg["data"].get("room_id") == state["room"]:
                        done_turns.put_nowait(msg["data"])

        rtask = asyncio.create_task(reader())
        try:
            rooms = await call("room.list")
            chars = await call("character.list")
            state["names"] = {c["character_id"]: c["display_name"] for c in chars}
            want = args.room or args.char
            room = next((r for r in rooms if r["room_id"] in (want, f"dm:{want}")), None)
            if room is None:
                for c in chars:
                    if want in (c["character_id"], c["display_name"]):
                        room = next((r for r in rooms if r["room_id"] == f"dm:{c['character_id']}"), None)
            if room is None:
                _out(errors.force_stop_line("F280", "cli", "chat", f"room_not_found:{want}"))
                return EXIT_FORCE_STOP
            state["room"] = room["room_id"]
            if args.message is not None:
                await call("room.post", room_id=room["room_id"], text=args.message)
                await _wait_idle(call, room["room_id"], approvals)
                return EXIT_FORCE_STOP if state["stopped"] else 0
            _out(f"── {room['display_name']}（{room['room_id']}・接続先 :{port}）  /quit で終わる・返事中の Ctrl+C で止める")
            while True:
                try:
                    line = (await asyncio.to_thread(input, "> ")).strip()
                except EOFError:
                    return 0
                if not line:
                    continue
                if line in ("/quit", "/exit"):
                    return 0
                if line == "/cancel":
                    await call("room.cancel", room_id=room["room_id"])
                    continue
                await call("room.post", room_id=room["room_id"], text=line)
                try:
                    await _wait_idle(call, room["room_id"], approvals)
                except asyncio.CancelledError:
                    _uncancel()
                    await call("room.cancel", room_id=room["room_id"])
        finally:
            rtask.cancel()


async def _wait_idle(call, room_id: str, approvals: Optional[asyncio.Queue] = None) -> None:
    await asyncio.sleep(0.2)
    while True:
        while approvals is not None and not approvals.empty():
            req = approvals.get_nowait()
            await call("approval.respond", request_id=req["request_id"], approved=await _ask_yes_no(req))
        rooms = await call("room.list")
        if not any(r["room_id"] == room_id and r.get("busy") for r in rooms):
            return
        await asyncio.sleep(0.3)


# ---------------------------------------------------------------------- そのほか

async def _distill(args: argparse.Namespace) -> int:
    from .kernel import Kernel

    kernel = Kernel()
    char = kernel.registry.resolve(args.char)
    if char is None:
        _out(errors.force_stop_line("F220", "cli", "distill", f"character_not_found:{args.char}"))
        return EXIT_FORCE_STOP
    room_id = None
    if args.room:
        room = kernel.find_room(args.room)
        room_id = room.room_id if room else args.room
    kernel.subscribe(lambda ev, data: _render(ev, data, data.get("room_id", ""), {}))
    ok = await kernel.run_distill(char, room_id)
    if not ok:
        _out("蒸留するものがなかった（手元メモが空）")
    return 0


def _char(args: argparse.Namespace) -> int:
    from .characters import scaffold
    from .kernel import Kernel

    kernel = Kernel()
    enabled = list(kernel.settings.get("characters.enabled", []))
    if args.action == "list":
        for c in kernel.character_list():
            _out(f"{'*' if c['enabled'] else ' '} {c['character_id']:<20} {c['display_name']}  ({c['adapter']})")
        return 0
    if not args.id:
        _out("キャラIDを指定して")
        return 2
    if args.action == "enable":
        from .characters import install_templates

        install_templates(kernel.paths.templates, kernel.paths.characters, [args.id])
        if args.id not in enabled:
            enabled.append(args.id)
        kernel.settings.set("characters.enabled", enabled)
        kernel.reload()
        if not kernel.registry.get(args.id):
            _out(errors.minor_line("M040", "cli", "char_enable", args.id, "not_loaded_see_runtime/issues.log"))
            return 1
        _out(f"有効化した: {args.id}")
        return 0
    if args.action == "disable":
        kernel.settings.set("characters.enabled", [e for e in enabled if e != args.id])
        _out(f"無効化した: {args.id}")
        return 0
    if args.action == "new":
        root = scaffold(kernel.paths.characters, args.id, args.name or args.id, args.adapter)
        _out(f"作った: {root}（ttl char enable {args.id} で有効化）")
        return 0
    return 2


def _room(args: argparse.Namespace) -> int:
    from .kernel import Kernel

    kernel = Kernel()
    if args.action == "list":
        for r in kernel.room_list():
            _out(f"{r['room_id']:<28} {r['kind']:<8} {r['purpose']:<7} {r['display_name']}  [{', '.join(r['members'])}]")
        return 0
    if args.action == "new":
        members = []
        for m in (args.members or "").split(","):
            c = kernel.registry.resolve(m) if m.strip() else None
            if m.strip() and c is None:
                _out(errors.minor_line("M040", "cli", "room_new", m, "character_not_enabled"))
                return 1
            if c:
                members.append(c.character_id)
        room = kernel.rooms.create_group(args.id, args.name or args.id, members, args.purpose, args.model)
        _out(f"作った: {room.room_id}（{room.display_name}）")
        return 0
    return 2


def _config(args: argparse.Namespace) -> int:
    from .settings import Settings

    paths = Paths.resolve()
    paths.ensure()
    s = Settings(paths.settings_file)
    if args.action == "get":
        v = s.get(args.key) if args.key else s.data
        _out(json.dumps(v, ensure_ascii=False, indent=2))
        return 0
    if args.action == "set":
        if args.key is None or args.value is None:
            _out("ttl config set <key> <value>")
            return 2
        s.set(args.key, args.value)
        _out(f"{args.key} = {json.dumps(s.get(args.key), ensure_ascii=False)}")
        return 0
    return 2


def _setup_cli(user_data) -> int:
    import getpass

    from . import keys

    _out("API キーを貼って Enter（画面には出ない）。空で Enter なら今の値のまま、- で消す。")
    for name, label in keys.KEYS:
        _out(f"{label}  [{keys.mask(keys.stored(name, user_data))}]")
        value = getpass.getpass(f"  {name}: ").strip()
        if value == "-":
            keys.save(name, None, user_data)
            _out("  消した")
        elif value:
            keys.save(name, value, user_data)
            _out(f"  保存した（{keys.mask(value)}）")
    _out(f"保存先：{keys.where(user_data)}")
    return 0


def _setup(args: argparse.Namespace) -> int:
    paths = Paths.resolve()
    paths.ensure()
    if not args.cli:
        try:
            from . import setup_window

            return setup_window.run(paths.user_data)
        except Exception as exc:  # tkinter が無い・画面が無い時はターミナルで聞く
            _out(f"（窓を開けなかったのでターミナルで聞く: {type(exc).__name__}）")
    return _setup_cli(paths.user_data)


KEY_HINT = "APIキーが入ってない。`ttl setup` で入れて（Windows なら setup_api_keys.bat をダブルクリックでも可）"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ttl", description="Tusk_ToxicLove Headless CUI")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="カーネルだけ起動")
    c = sub.add_parser("chat", help="個チャ・グループで話す")
    g = c.add_mutually_exclusive_group(required=True)
    g.add_argument("--char")
    g.add_argument("--room")
    c.add_argument("-m", "--message", help="1発言だけ送って終わる")
    c.add_argument("--local", action="store_true", help="動いている ttl serve に繋がず自前で起動")
    d = sub.add_parser("distill", help="手動蒸留")
    d.add_argument("--char", required=True)
    d.add_argument("--room")
    ch = sub.add_parser("char", help="キャラの一覧・有効化・新規作成")
    ch.add_argument("action", choices=["list", "enable", "disable", "new"])
    ch.add_argument("id", nargs="?")
    ch.add_argument("--name")
    ch.add_argument("--adapter", default="gemini")
    r = sub.add_parser("room", help="グループルームの一覧・作成")
    r.add_argument("action", choices=["list", "new"])
    r.add_argument("id", nargs="?")
    r.add_argument("--name")
    r.add_argument("--members")
    r.add_argument("--purpose", default="chat", choices=["chat", "work", "custom"])
    r.add_argument("--model", default="chat", choices=["chat", "work", "auto"])
    st = sub.add_parser("setup", help="API キーを入れる")
    st.add_argument("--cli", action="store_true", help="窓を出さずターミナルで聞く")
    cf = sub.add_parser("config", help="設定")
    cf.add_argument("action", choices=["get", "set"])
    cf.add_argument("key", nargs="?")
    cf.add_argument("value", nargs="?")
    return p


def main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # Windows のコンソールで文字化けしないように
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    try:
        if args.command == "serve":
            from .kernel import Kernel
            from .server import serve

            serve(Kernel())
            return 0
        if args.command == "chat":
            port = None if args.local else _running_port(Paths.resolve())
            return asyncio.run(_chat_remote(args, port) if port else _chat_local(args))
        if args.command == "distill":
            return asyncio.run(_distill(args))
        if args.command == "char":
            return _char(args)
        if args.command == "room":
            if args.action == "new" and not args.id:
                _out("ルームIDを指定して")
                return 2
            return _room(args)
        if args.command == "config":
            return _config(args)
        if args.command == "setup":
            return _setup(args)
    except errors.TTLError as exc:
        exc.record()
        _out(exc.marker)
        if exc.code == "F200":
            _out(KEY_HINT)
        return EXIT_FORCE_STOP
    except (ValueError, FileExistsError) as exc:
        _out(errors.minor_line("M040", "cli", args.command, "-", str(exc)))
        return 2
    except KeyboardInterrupt:
        _out(errors.force_stop_line("F182", "cli", args.command, "user_interrupt"))
        return EXIT_USER_STOP
    return 2


if __name__ == "__main__":
    sys.exit(main())
