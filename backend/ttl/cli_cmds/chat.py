"""CUI コマンド：対話（chat local/remote）・手動蒸留（distill）。"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import urllib.parse
from typing import Any, Optional

from .. import errors
from ..paths import Paths

KEY_HINT = "APIキーが入ってない。`ttl setup` で入れて（Windows なら setup_api_keys.bat をダブルクリックでも可）"


def _render(event: str, data: dict[str, Any], room_id: str, names: dict[str, str]) -> None:
    from .. import cli

    if data.get("room_id") not in (None, room_id):
        return
    who = names.get(data.get("speaker", ""), data.get("speaker_name") or data.get("speaker", ""))
    if event == "speech.chunk" and data.get("text"):
        cli._out(f"{who}｜{data['text']}")
    elif event == "surface.attachment":
        preview = str(data.get("preview", ""))
        head = preview.splitlines()[0] if preview else ""
        n = len(preview.splitlines())
        cli._out(
            f"{who}｜[{data.get('kind')}{' ' + data['language'] if data.get('language') else ''}] {head[:60]}"
            + (f" …（{n}行）" if n > 1 else "")
        )
        if data.get("kind") == "code":
            for line in preview.splitlines():
                cli._out(f"    {line}")
    elif event == "surface.cancel":
        cli._out(f"{who}｜（止めた）")
    elif event == "artifact.open":
        cli._out(f"[artifact] {data.get('path')} {data.get('range') or ''}".rstrip())
    elif event == "notice":
        line = str(data.get("line", ""))
        print(line, file=sys.stderr, flush=True)
        if "code=F600 " in line:
            print(KEY_HINT, file=sys.stderr, flush=True)
    elif event == "reminder.fired":
        cli._out(f"[リマインダー] {data.get('text', '')}" + ("（遅れて）" if data.get("late") else ""))
    elif event == "distill.end" and data.get("ok") and data.get("diary"):
        cli._out(f"[蒸留] {data.get('character_id')} → {data['diary']}")


def _uncancel() -> None:
    task = asyncio.current_task()
    if task is not None:
        while task.uncancel():
            pass


async def _ask_yes_no(req: dict[str, Any]) -> tuple[bool, bool]:
    from .. import cli

    who = req.get("speaker_name") or req.get("character_id", "")
    tool = str(req.get("tool") or "run_cmd")
    if tool == "outside_path":
        cli._out(f"[確認] {who} がワークスペースの外を触ろうとしてる（{req.get('op', '')}）")
        cli._out(f"    {req.get('path', '')}")
    elif tool.startswith("browser_"):
        cli._out(f"[確認] {who} がブラウザで{'入力' if tool == 'browser_type' else '押'}そうとしてる（{req.get('url') or ''}）")
        cli._out(f"    {req.get('command', '')}")
    else:
        cli._out(f"[確認] {who} がコマンドを実行しようとしてる（場所: {req.get('cwd', '.')}）")
        cli._out(f"    {req.get('command', '')}")
    always = (req.get("always") or {}).get("value")
    hint = f" [y/N/a=「{always}」を常に許可] " if always else " [y/N] "
    try:
        ans = (await asyncio.to_thread(input, "  いい？" + hint)).strip().lower()
    except EOFError:
        return False, False
    if always and ans in ("a", "always", "常に"):
        return True, True
    return ans in ("y", "yes", "はい", "うん"), False


async def _await_local(kernel: Any, room_id: str, approvals: asyncio.Queue) -> None:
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
            ok, always = await _ask_yes_no(req)
            kernel.resolve_approval(req["request_id"], ok, always)


def _match_char(chars: list[dict[str, Any]], want: str) -> Optional[dict[str, Any]]:
    """character.list の行から、ID・表示名・別名（aliases）で引く。ローカルの registry.resolve と同じ当て方。"""
    name = want.strip().lstrip("@＠")
    for c in chars:
        if name in (c.get("character_id"), c.get("display_name")):
            return c
    low = name.lower()
    for c in chars:
        if any(str(a).lower() == low for a in c.get("aliases") or []):
            return c
    return None


def _is_own_force_stop(data: dict[str, Any], room_id: str, own_turn_running: bool) -> bool:
    """強制停止の notice が、このルームの発言のものか。

    room_id が付いていればそれで決める。付いていない notice（今のカーネルはそう）は、
    このルームの発言を待っている間に来たものだけを数える（よそのルームの停止で非0にしない）。
    """
    if not str(data.get("line", "")).startswith("[TUSK_FORCE_STOP]"):
        return False
    rid = data.get("room_id")
    if rid is not None:
        return rid == room_id
    return own_turn_running


async def chat_local(args: argparse.Namespace) -> int:
    from .. import cli
    from ..kernel import Kernel

    kernel = Kernel()
    room = kernel.find_room(args.room or args.char)
    if room is None:
        cli._out(errors.force_stop_line("F680", "cli", "chat", f"room_not_found:{args.room or args.char}"))
        return cli.EXIT_FORCE_STOP
    names = {c.character_id: c.short_name for c in kernel.registry}
    stopped: list[str] = []
    approvals: asyncio.Queue = asyncio.Queue()

    def listener(ev: str, data: dict[str, Any]) -> None:
        run = kernel.runs.get(room.room_id)
        if ev == "notice" and _is_own_force_stop(data, room.room_id, run is not None and not run.task.done()):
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
            return cli.EXIT_FORCE_STOP if stopped else 0
        cli._out(f"── {room.display_name}（{room.room_id}）  /quit で終わる・返事中の Ctrl+C で止める・/distill で蒸留")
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
            try:
                await _await_local(kernel, room.room_id, approvals)
            except asyncio.CancelledError:
                _uncancel()
                await kernel.cancel(room.room_id)
    finally:
        await kernel.stop()


async def _wait_idle(call, room_id: str, approvals: Optional[asyncio.Queue] = None) -> None:
    await asyncio.sleep(0.2)
    while True:
        while approvals is not None and not approvals.empty():
            req = approvals.get_nowait()
            ok, always = await _ask_yes_no(req)
            await call("approval.respond", request_id=req["request_id"], approved=ok, always=always)
        rooms = await call("room.list")
        if not any(r["room_id"] == room_id and r.get("busy") for r in rooms):
            return
        await asyncio.sleep(0.3)


async def chat_remote(args: argparse.Namespace, port: int) -> int:
    import websockets

    from .. import cli

    token = ""
    try:
        token = Paths.resolve().token_file.read_text(encoding="utf-8").strip()
    except OSError:
        pass
    qs = f"?token={urllib.parse.quote(token)}" if token else ""
    async with websockets.connect(f"ws://127.0.0.1:{port}/ws{qs}", max_size=None) as ws:
        seq = 0
        pending: dict[int, asyncio.Future] = {}
        done_turns: asyncio.Queue = asyncio.Queue()
        state: dict[str, Any] = {"room": None, "names": {}, "stopped": False, "waiting": False, "closed": None}
        approvals: asyncio.Queue = asyncio.Queue()

        async def call(cmd: str, **kw: Any) -> Any:
            nonlocal seq
            if state["closed"] is not None:  # 読み手が終わった後に頼んでも、返事は永久に来ない
                raise ConnectionError(f"kernel_connection_closed:{state['closed']}")
            seq += 1
            fut = asyncio.get_running_loop().create_future()
            pending[seq] = fut
            await ws.send(json.dumps({"id": seq, "cmd": cmd, "args": kw}, ensure_ascii=False))
            return await fut

        def fail_pending(why: str) -> None:
            state["closed"] = why
            for fut in pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError(f"kernel_connection_closed:{why}"))
            pending.clear()

        async def reader() -> None:
            why = "closed"
            try:
                async for raw in ws:
                    on_message(json.loads(raw))
            except asyncio.CancelledError:
                why = "cancelled"
                raise
            except Exception as exc:  # 切断（ConnectionClosedError）・壊れた JSON でも、待っている人を起こす
                why = type(exc).__name__
            finally:
                fail_pending(why)

        def on_message(msg: dict[str, Any]) -> None:
            if "id" in msg and msg["id"] in pending:
                fut = pending.pop(msg["id"])
                if fut.done():
                    return
                if msg.get("ok"):
                    fut.set_result(msg.get("result"))
                else:
                    fut.set_exception(RuntimeError(msg.get("marker") or msg.get("detail") or msg.get("error")))
            elif "event" in msg and state["room"]:
                if msg["event"] == "approval.request" and msg["data"].get("room_id") == state["room"]:
                    approvals.put_nowait(msg["data"])
                if msg["event"] == "notice" and _is_own_force_stop(msg["data"], state["room"], state["waiting"]):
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
                c = _match_char(chars, want)
                if c is not None:
                    room = next((r for r in rooms if r["room_id"] == f"dm:{c['character_id']}"), None)
            if room is None:
                cli._out(errors.force_stop_line("F680", "cli", "chat", f"room_not_found:{want}"))
                return cli.EXIT_FORCE_STOP
            state["room"] = room["room_id"]
            if args.message is not None:
                state["waiting"] = True
                await call("room.post", room_id=room["room_id"], text=args.message)
                await _wait_idle(call, room["room_id"], approvals)
                return cli.EXIT_FORCE_STOP if state["stopped"] else 0
            cli._out(f"── {room['display_name']}（{room['room_id']}・接続先 :{port}）  /quit で終わる・返事中の Ctrl+C で止める")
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
                state["waiting"] = True
                await call("room.post", room_id=room["room_id"], text=line)
                try:
                    await _wait_idle(call, room["room_id"], approvals)
                except asyncio.CancelledError:
                    _uncancel()
                    await call("room.cancel", room_id=room["room_id"])
                finally:
                    state["waiting"] = False
        finally:
            rtask.cancel()


async def cmd_distill(args: argparse.Namespace) -> int:
    from .. import cli
    from ..kernel import Kernel

    port = cli._running_port(Paths.resolve())
    if port:
        res = await asyncio.to_thread(
            cli._remote_call, port, "distill.run", {"character_id": args.char, "room_id": args.room}
        )
        if not (res or {}).get("distilled"):
            cli._out("蒸留するものがなかった（手元メモが空）")
        return 0
    kernel = Kernel()
    char = kernel.registry.resolve(args.char)
    if char is None:  # キャラ名の打ち間違いは入力の問題（記憶の置き場の壊れ＝F620 ではない）。他の CUI と同じ M040
        cli._out(errors.minor_line("M040", "cli", "distill", args.char, "not_found"))
        return 1
    room_id = None
    if args.room:
        room = kernel.find_room(args.room)
        room_id = room.room_id if room else args.room
    kernel.subscribe(lambda ev, data: _render(ev, data, data.get("room_id", ""), {}))
    ok = await kernel.run_distill(char, room_id)
    if not ok:
        cli._out("蒸留するものがなかった（手元メモが空）")
    return 0
