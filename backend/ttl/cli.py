"""Headless CUI（docs/spec/01 §3）。

  ttl serve                          カーネルだけ起動（GUI なしで常駐。仮 GUI は http://127.0.0.1:8765/ で開ける）
  ttl gui                            仮 GUI をブラウザで開く（ttl serve が動いてなければカーネルも起動）
  ttl chat --char iroha              いろはと個チャ
  ttl chat --room dev-meeting        グループルームに参加
  ttl chat --char iroha -m "おはよ"   1発言だけ送って返事を待って終わる
  ttl distill --char iroha           手動蒸留
  ttl char list | enable <id> | disable <id>
  ttl char new <id> [--name 表示名] [--adapter gemini] [--alias 呼び名]...   聞きながら雛形を作って有効化
  ttl char add <フォルダ> [--id 新ID]   育成キットなどで作ったキャラフォルダを取り込んで有効化
  ttl char workspace <id> [<名前>|default]   キャラの既定の場所（個チャと新しく作る部屋の初期値）
  ttl char model <id> [chat|work <モデル> [--adapter gemini|anthropic]]   Chat / Work のモデル（work same で Chat と同じ）
  ttl models [--refresh]             API で使えるモデルの一覧（Gemini / Claude）
  ttl memory status | target <キャラ|room:<ID>> github <owner/リポ>|drive <フォルダ>|none | sync [<キャラ|room:<ID>>]   記憶の同期先
  ttl memory git <キャラ> on|off                                     キャラごとの裏の git
  ttl reminder list | cancel <id> | test
  ttl heartbeat [status] | <キャラ> on|off | <キャラ> preset clingy|normal|shy|quiet   自分から話しかけるか・性格
  ttl heartbeat <キャラ> set max_pings=5 min_gap_min=20   上限・最短の間隔をキャラごとに（=だけで戻す。全キャラ共通は heartbeat.limits）
  ttl room list | new <id> --members a,b [--name 表示名] [--purpose chat|work|custom] [--model auto] [--workspace 名前]
  ttl room set <id> key=value...     部屋の設定を変える（purpose=work talk_screen=iroha members=いろは,claude a2a.max_hops=2 など）
  ttl room rm <id>                   グループを消す（会話履歴は残す）
  ttl workspace list | add <名前> <絶対パス> | rm <名前>   ワークスペースの登録
  ttl import <フォルダ>               フォルダごと取り込む（キャラ・拡張・トーク画面の .css・画面アイコンの .svg を見分ける）
  ttl kit character|extension|talk_screens|ui_icons [保存先]   取り込み用の雛形（説明書つき）を書き出す
  ttl icon set <キャラID|ルームID> <画像> | rm <キャラID|ルームID>   アイコンを変える・頭文字に戻す
  ttl config get [key] | set <key> <value>
  ttl cache [-n 20] [-f] [--clear]   文脈キャッシュが効いてるか（作成・使い回し・応答ごとのキャッシュ済みトークン数）
  ttl changes [ルームID] | show <発言ID> [パス] | revert <発言ID> [パス…] [--force] | undo <発言ID>
                                     AI が書き換えたファイル（発言ごと）の一覧・差分・戻す・戻したのを取り消す
  ttl setup [--cli]                  API キーを入れる窓（--cli ならターミナルで伏せ字入力）
  ttl trash [list] | restore <id>    画面やキャラが消したファイル（ゴミ箱）の一覧・戻す
  ttl ext list | on <id> | off <id>  拡張機能の一覧・ON/OFF
  ttl memory conflicts | resolve <キャラ> <パス> --pick ours|theirs|merged|base   記憶のぶつかりを見る・直す
  ttl call <コマンド> ['{"引数": …}']   画面と同じ口（room.list・workspace.search など）を CUI から直接呼ぶ

`ttl chat` は、`ttl serve` が動いていればそこへ接続し、無ければ自前でカーネルを起動する。
強制停止時は [TUSK_FORCE_STOP] を1行出して非0で終わる。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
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
    elif event == "reminder.fired":
        _out(f"[リマインダー] {data.get('text', '')}" + ("（遅れて）" if data.get("late") else ""))
    elif event == "distill.end" and data.get("ok") and data.get("diary"):
        _out(f"[蒸留] {data.get('character_id')} → {data['diary']}")


def _uncancel() -> None:
    """Ctrl+C で入った取り消しを打ち消して、チャットを続ける。"""
    task = asyncio.current_task()
    if task is not None:
        while task.uncancel():
            pass


async def _ask_yes_no(req: dict[str, Any]) -> tuple[bool, bool]:
    """実行前確認（コマンド・ブラウザ・ワークスペースの外）。y で今回だけ、a で常に許可（出せる時だけ）、ほかは断る。"""
    who = req.get("speaker_name") or req.get("character_id", "")
    tool = str(req.get("tool") or "run_cmd")
    if tool == "outside_path":
        _out(f"[確認] {who} がワークスペースの外を触ろうとしてる（{req.get('op', '')}）")
        _out(f"    {req.get('path', '')}")
    elif tool.startswith("browser_"):
        _out(f"[確認] {who} がブラウザで{'入力' if tool == 'browser_type' else '押'}そうとしてる（{req.get('url') or ''}）")
        _out(f"    {req.get('command', '')}")
    else:
        _out(f"[確認] {who} がコマンドを実行しようとしてる（場所: {req.get('cwd', '.')}）")
        _out(f"    {req.get('command', '')}")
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
            ok, always = await _ask_yes_no(req)
            kernel.resolve_approval(req["request_id"], ok, always)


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


def _remote_call(port: int, cmd: str, args: Optional[dict[str, Any]] = None, timeout: float = 600.0) -> Any:
    """動いているカーネルに WebSocket で1回だけ頼む（返事が来るまで待つ）。"""
    import urllib.parse
    import websockets

    token = ""
    try:
        token = Paths.resolve().token_file.read_text(encoding="utf-8").strip()
    except OSError:
        pass
    qs = f"?token={urllib.parse.quote(token)}" if token else ""

    async def run() -> Any:
        async with websockets.connect(f"ws://127.0.0.1:{port}/ws{qs}", max_size=None) as ws:
            await ws.send(json.dumps({"id": 1, "cmd": cmd, "args": args or {}}, ensure_ascii=False))
            async with asyncio.timeout(timeout):
                async for raw in ws:
                    msg = json.loads(raw)
                    if msg.get("id") == 1:
                        if not msg.get("ok"):
                            raise RuntimeError(msg.get("marker") or msg.get("detail") or msg.get("error"))
                        return msg.get("result")

    return asyncio.run(run())


MUTATING = {"char", "room", "workspace", "config", "import", "icon", "memory", "heartbeat", "reminder", "changes"}


def _core(cmd: str, cargs: Optional[dict[str, Any]] = None) -> Any:
    """画面と同じ口（server.dispatch）を呼ぶ。カーネルが動いていればそこへ、無ければこのプロセスで。"""
    port = _running_port(Paths.resolve())
    if port:
        return _remote_call(port, cmd, cargs or {})
    from .kernel import Kernel
    from .server import dispatch

    return asyncio.run(dispatch(Kernel(), cmd, cargs or {}))


def _call(args: argparse.Namespace) -> int:
    try:
        cargs = json.loads(args.json) if args.json else {}
    except json.JSONDecodeError as exc:
        _out(errors.minor_line("M040", "cli", "call", "-", f"json:{exc}"))
        return 2
    if not isinstance(cargs, dict):
        _out(errors.minor_line("M040", "cli", "call", "-", "args_must_be_object"))
        return 2
    try:
        res = _core(args.cmd, cargs)
    except RuntimeError as exc:
        _out(str(exc))
        return 1
    print(json.dumps(res, ensure_ascii=False, indent=2), flush=True)
    return 0


def _trash(args: argparse.Namespace) -> int:
    if args.action == "restore":
        if not args.id:
            _out("ttl trash restore <id>")
            return 2
        try:
            res = _core("workspace.restore", {"trash_id": args.id})
        except RuntimeError as exc:
            _out(str(exc))
            return 1
        _out(f"戻した: {res['path']}")
        return 0
    box = Paths.resolve().runtime / "trash"
    rows = []
    for d in sorted(box.iterdir(), reverse=True) if box.is_dir() else []:
        try:
            meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        rows.append((d.name, meta))
    if not rows:
        _out("ゴミ箱は空")
    for tid, meta in rows:
        kind = "📁" if meta.get("dir") else "📄"
        _out(f"  {tid}  {kind} {meta.get('path')}  （{meta.get('workspace')}）")
    return 0


def _ext(args: argparse.Namespace) -> int:
    try:
        if args.action in ("on", "off"):
            if not args.id:
                _out(f"ttl ext {args.action} <id>")
                return 2
            rows = _core("extension.set", {"extension_id": args.id, "enabled": args.action == "on"})
        else:
            rows = _core("extension.list")
    except RuntimeError as exc:
        _out(str(exc))
        return 1
    for r in rows or []:
        rid = r.get("extension_id") or r.get("id")
        bad = "  ※" + " / ".join(r["problems"]) if r.get("problems") else ""
        _out(f"  {rid}: {'ON ' if r.get('enabled') else 'OFF'}  {r.get('kind') or '-'}{bad}")
    return 0


def _poke_running(command: str) -> None:
    """CUI で設定・キャラ・ルームを書いたら、動いているカーネルに読み直させる（古い中身で上書きされないように）。"""
    if command not in MUTATING:
        return
    port = _running_port(Paths.resolve())
    if not port:
        return
    try:
        _remote_call(port, "kernel.reload", timeout=10)
    except Exception as exc:  # 届かなくても CUI の結果は変えない
        _out(errors.minor_line("M040", "cli", "reload_running", str(port), repr(exc)[:120]))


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
            ok, always = await _ask_yes_no(req)
            await call("approval.respond", request_id=req["request_id"], approved=ok, always=always)
        rooms = await call("room.list")
        if not any(r["room_id"] == room_id and r.get("busy") for r in rooms):
            return
        await asyncio.sleep(0.3)


# ---------------------------------------------------------------------- そのほか

async def _distill(args: argparse.Namespace) -> int:
    from .kernel import Kernel

    port = _running_port(Paths.resolve())
    if port:  # 動いているカーネルに頼む（手元メモを2つのプロセスで同時に書かない）
        res = await asyncio.to_thread(_remote_call, port, "distill.run",
                                      {"character_id": args.char, "room_id": args.room})
        if not (res or {}).get("distilled"):
            _out("蒸留するものがなかった（手元メモが空）")
        return 0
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


def _models(args: argparse.Namespace) -> int:
    from . import keys, models
    from .settings import Settings

    paths = Paths.resolve()
    keys.load_into_env(paths.user_data)
    enabled = [a for a in Settings(paths.settings_file).get("adapters.enabled", []) if a in models.FETCHERS]
    for a, res in models.list_models(enabled, refresh=args.refresh).items():
        _out(f"[{a}]" + (f"  取れなかった: {res['error']}" if res["error"] else ""))
        for m in res["models"]:
            _out(f"  {m}")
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
        opts = _char_new_options(args)
        root = scaffold(kernel.paths.characters, args.id, opts.pop("display_name"), opts.pop("adapter"), **opts)
        _out(f"作った: {root}")
        _out("  ペルソナは 00_AGENT/00_PERSONA_*.md に書く。地雷は focus_cache/landmine.md。")
        return _enable_after_create(kernel, args.id, args.no_enable)
    if args.action == "workspace":  # ttl char workspace <キャラ> [<名前>|default]
        char = kernel.registry.get(args.id) or kernel.registry.resolve(args.id)
        cid = char.character_id if char else args.id
        if not args.value:
            meta = char.meta if char else {}
            _out(f"{cid}: {meta.get('workspace') or 'default'}")
            return 0
        try:
            res = kernel.set_char_workspace(cid, args.value)
        except ValueError as exc:
            _out(errors.minor_line("M040", "cli", "char_workspace", args.id, str(exc)))
            return 1
        _out(f"{cid}: 場所 {res['workspace']}")
        return 0
    if args.action == "model":  # ttl char model <キャラ> [chat|work <モデル>]
        char = kernel.registry.get(args.id) or kernel.registry.resolve(args.id)
        if char is None:
            _out(errors.minor_line("M040", "cli", "char_model", args.id, "not_loaded"))
            return 1
        cur = {k: {"adapter": char.adapter_for(k), "model": char.model_for(k)} for k in ("chat", "work")}
        if not args.value:
            for k, v in cur.items():
                _out(f"{k:<5} {v['adapter']:<10} {v['model']}")
            return 0
        if args.value not in ("chat", "work") or not args.value2:
            _out("ttl char model <キャラ> chat|work <モデル> [--adapter gemini|anthropic]")
            return 2
        work = cur["work"] if char.provider.get("model_work") else None
        if args.value == "work" and args.value2 == "same":
            work = None
        else:
            slot = {"model": args.value2,
                    "adapter": args.adapter or ("anthropic" if args.value2.startswith("claude") else "gemini")}
            if args.value == "chat":
                cur["chat"] = slot
            else:
                work = slot
        try:
            res = asyncio.run(kernel.set_char_models(char.character_id, cur["chat"], work))
        except ValueError as exc:
            _out(errors.minor_line("M040", "cli", "char_model", args.id, str(exc)))
            return 1
        _out(f"chat  {res['adapter_chat']:<10} {res['model_chat']}")
        _out(f"work  {res['adapter_work']:<10} {res['model_work']}")
        return 0
    if args.action == "affection":  # 裏コード（ヘルプには出さない）
        from . import affection, memory

        char = kernel.registry.get(args.id) or kernel.registry.resolve(args.id)
        if char is None:
            _out(errors.minor_line("M040", "cli", "affection", args.id, "not_loaded"))
            return 1
        if args.value in ("on", "off"):
            kernel.set_affection_enabled(char.character_id, args.value == "on")
            _out(f"{char.character_id}: 好感度 {args.value.upper()}")
            return 0
        if not args.value:
            st = memory.load_state(char)
            lv = affection.level_for(affection.levels(char.meta, kernel._template_meta(char.character_id)),
                                     float(st.get("affection") or 0.0)) or {}
            _out(f"{st.get('affection')}  {lv.get('label', '')}  {st.get('current_mode')}")
            return 0
        try:
            res = kernel.set_affection(char.character_id, args.value)
        except ValueError as exc:
            _out(errors.minor_line("M040", "cli", "affection", args.id, str(exc)))
            return 1
        _out(f"{res['before']} → {res['after']}  {res['level']}  {res['mode']}")
        return 0
    if args.action == "refresh":
        from .characters import refresh_from_template

        try:
            res = refresh_from_template(kernel.paths.templates, kernel.paths.characters, args.id,
                                        reset_affection=args.reset_affection)
        except FileNotFoundError as exc:
            _out(errors.minor_line("M040", "cli", "char_refresh", args.id, str(exc)))
            return 1
        if not res["changed"]:
            _out(f"もうテンプレートと同じ: {args.id}")
            return 0
        for rel in res["changed"]:
            _out(f"  更新: {rel}")
        if res["state"]:
            a, m = res["state"]["affection"], res["state"]["current_mode"]
            _out(f"  好感度 {a[0]} → {a[1]}、モード {m[0]} → {m[1]}")
        if res["backup"]:
            _out(f"前のは {res['backup']} に残した")
        _out("動いている TTL があれば再起動して")
        return 0
    if args.action == "add":
        from pathlib import Path

        from .characters import import_character

        root = import_character(Path(args.id), kernel.paths.characters, args.new_id)
        _out(f"取り込んだ: {root}")
        return _enable_after_create(kernel, root.name, args.no_enable)
    if args.action == "export":
        from pathlib import Path

        from . import bundles

        cid = str(args.id or "").strip()
        root = kernel.paths.characters / cid
        if not cid or not (root / "character.json").is_file():
            _out(errors.minor_line("M040", "cli", "char_export", cid or "-", "not_found"))
            return 1
        name, data = bundles.export_character(root, include_memory=bool(getattr(args, "include_memory", False)))
        dest = Path(args.out) if getattr(args, "out", None) else Path.cwd() / name
        dest.write_bytes(data)
        _out(f"書き出した: {dest}（{len(data):,} bytes）")
        return 0
    return 2


def _ask(prompt: str, default: str = "") -> str:
    try:
        ans = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
    except EOFError:
        return default
    return ans or default


def _char_new_options(args: argparse.Namespace) -> dict[str, Any]:
    """足りない所はターミナルで聞く（パイプやスクリプトからなら聞かずに既定値）。"""
    from .characters import DEFAULT_MODELS

    interactive = sys.stdin.isatty() and not args.yes
    name = args.name or (_ask("表示名", args.id) if interactive else args.id)
    adapter = args.adapter or (_ask(f"アダプタ（{' / '.join(k for k in DEFAULT_MODELS if k != 'mock')}）", "gemini")
                               if interactive else "gemini")
    if adapter not in DEFAULT_MODELS:
        raise ValueError(f"アダプタは {' / '.join(DEFAULT_MODELS)} のどれか: {adapter}")
    chat_default, work_default = DEFAULT_MODELS[adapter]
    model_chat = args.model_chat or (_ask("対話モデル", chat_default) if interactive else None)
    model_work = args.model_work or (_ask("作業モデル", work_default) if interactive else None)
    aliases = list(args.alias or [])
    if interactive and not aliases:
        aliases = [a for a in re.split(r"[,、\s]+", _ask("@で呼ぶ別名（カンマ区切り、無ければ空）")) if a]
    first_person = args.first_person or (_ask("一人称（空でもいい）") if interactive else None)
    call_user = args.call_user or (_ask("ユーザーの呼び方（空でもいい）") if interactive else None)
    return {"display_name": name, "adapter": adapter, "aliases": aliases, "model_chat": model_chat,
            "model_work": model_work, "first_person": first_person or None, "call_user": call_user or None}


def _enable_after_create(kernel: Any, char_id: str, no_enable: bool) -> int:
    if no_enable:
        _out(f"有効化はまだ（ttl char enable {char_id}）")
        return 0
    enabled = list(kernel.settings.get("characters.enabled", []))
    if char_id not in enabled:
        enabled.append(char_id)
    kernel.settings.set("characters.enabled", enabled)
    kernel.reload()
    char = kernel.registry.get(char_id)
    if not char:
        _out(errors.minor_line("M040", "cli", "char_enable", char_id, "not_loaded_see_runtime/issues.log"))
        return 1
    _out(f"有効化した: {char_id}（ttl chat --char {char_id} で話せる）")
    return 0


PRESET_WORDS = {"clingy": "甘えん坊", "normal": "普通", "shy": "控えめ", "quiet": "静か"}


def _hb_line(rule: dict[str, Any]) -> str:
    cap = f"最大{rule['max_pings']}回" if int(rule.get("max_pings") or 0) else "上限なし"
    return (f"{PRESET_WORDS.get(rule['preset'], rule['preset'])}（{rule['minutes_to_max']}分で退屈が満タン、"
            f"{rule['per_minutes']}分ごとにダイス、{cap}、間隔 {rule['min_gap_min']}分以上、放置 {rule['min_idle_min']}分から）")


def _hints(args: argparse.Namespace) -> int:
    """しおりの引き当てを試す（辞書・全文検索・意味検索のどれで当たったか）。キャラは話さない。"""
    import time

    from . import keys
    from .settings import Settings
    from .toxic_pipes import SemanticIndex, ToxicPipes, make_embedder

    paths = Paths.resolve()
    keys.load_into_env(paths.user_data)
    root = paths.characters / args.char
    if not (root / "character.json").is_file():
        _out(errors.minor_line("M040", "cli", "hints", args.char, "not_found"))
        return 1
    cfg = dict(Settings(paths.settings_file).get("memory.semantic", {}) or {})
    if args.backend:
        cfg["backend"] = args.backend
    emb, code, why = make_embedder(cfg, cache_dir=paths.runtime / "models")
    if code:
        _out(errors.minor_line(code, "cli", "hints", str(cfg.get("backend")), why))
    idx = None
    if emb is not None:
        t = time.time()
        idx = SemanticIndex(root, emb, cache_dir=paths.runtime / "embeddings" / args.char,
                            min_score=cfg.get("min_score"), min_chars=int(cfg.get("min_chars") or 4),
                            on_issue=lambda c, d: _out(errors.minor_line(c, "cli", "hints", args.char, d)),
                            background=False)
        _out(f"意味検索: {emb.name}（閾値 {idx.min_score}、索引 {time.time() - t:.1f}秒）")
    else:
        _out(f"意味検索: なし（{why}）")
    pipes = ToxicPipes(root, semantic=idx, denied_scopes=set() if args.private else {"PRIVATE_CORE"})
    t = time.time()
    found = pipes.find_bookmark_hints(args.text)
    _out(f"{len(found)}件（{time.time() - t:.2f}秒）")
    for n, h in enumerate(found, start=1):
        _out(h.format_line(n))
    return 0


def _heartbeat(args: argparse.Namespace) -> int:
    from . import characters as chars_mod
    from . import heartbeat as hb
    from .settings import Settings

    paths = Paths.resolve()
    s = Settings(paths.settings_file)
    forced = set(s.get("heartbeat.characters", []) or [])
    limits = s.get("heartbeat.limits") or {}
    if args.char == "status":
        _out(f"Heartbeat: {'ON' if s.get('heartbeat.enabled', True) else 'OFF（全体）'}")
        for p in sorted(paths.characters.iterdir()) if paths.characters.is_dir() else []:
            c = chars_mod.load_character(p) if p.is_dir() else None
            if c is None:
                continue
            rule = hb.rule_for(c.meta, c.character_id in forced, hb.template_meta(paths.templates, c.character_id),
                               limits)
            _out(f"  {c.character_id}: {'ON ' if rule['enabled'] else 'OFF'}  {_hb_line(rule)}")
        return 0
    root = paths.characters / args.char
    if not (root / "character.json").is_file():
        _out(errors.minor_line("M040", "cli", "heartbeat", args.char, "not_found"))
        return 1
    if args.action in ("on", "off"):
        hb.write_setting(root, hb.template_meta(paths.templates, args.char), enabled=args.action == "on")
    elif args.action == "preset" and args.value:
        hb.write_setting(root, hb.template_meta(paths.templates, args.char), preset=args.value[0])
    elif args.action == "set" and args.value:
        values: dict[str, Any] = {}
        for pair in args.value:
            k, _, v = pair.partition("=")
            values[k] = v if v != "" else None
        hb.write_setting(root, hb.template_meta(paths.templates, args.char), values=values)
    else:
        _out("ttl heartbeat <キャラID> on|off  /  preset clingy|normal|shy|quiet  /  set max_pings=5 min_gap_min=20")
        return 2
    meta = json.loads((root / "character.json").read_text(encoding="utf-8"))
    rule = hb.rule_for(meta, args.char in forced, hb.template_meta(paths.templates, args.char), limits)
    _out(f"{args.char}: Heartbeat {'ON' if rule['enabled'] else 'OFF'}  {_hb_line(rule)}")
    return 0


def _memory_key(name: str) -> tuple[str, str]:
    """「room:<ID>」はグループ、それ以外はキャラ。"""
    return ("group", name[5:]) if name.startswith("room:") else ("character", name)


SYNC_WORD = {"pushed": "送った", "pulled": "取り込んだ", "merged": "合わせた（取り込み＋送り）",
             "up_to_date": "もう同じ", "local": "同期先なし（手元だけ）", "external": "外部ツールの担当"}


def _memory(args: argparse.Namespace) -> int:
    from . import memgit

    paths = Paths.resolve()
    paths.ensure()
    root = paths.characters
    if args.action == "status":
        st = _core("memory.status")
        _out(f"設定: {st['config']}")
        rows = [(c["character_id"], c) for c in st["chars"]] + [(f"room:{g['room_id']}", g) for g in st["groups"]]
        for name, r in rows:
            last = r.get("last") or {}
            tail = f"  ×{last['error']}" if last.get("error") else (f"  {SYNC_WORD.get(last.get('result'), '')}"
                                                                    if last else "")
            _out(f"  {name}: {r['label'] or '—'}{tail}")
        if st.get("legacy_remote"):
            _out(f"  前の版の TTL 全体の送り先（もう使わない）: {st['legacy_remote']}")
        return 0
    if args.action == "target":
        if not args.char or not args.value:
            _out("ttl memory target <キャラID | room:<グループID>> github <owner/リポ> [--branch main]")
            _out("ttl memory target <キャラID | room:<グループID>> drive <フォルダ>")
            _out("ttl memory target <キャラID | room:<グループID>> none")
            return 2
        scope, key = _memory_key(args.char)
        target = None
        if args.value != "none":
            if not args.where:
                _out(errors.minor_line("M040", "cli", "memory_target", args.char, "no_repo_or_path"))
                return 2
            target = {"provider": args.value, "repo": args.where, "path": args.where}
            if args.branch:
                target["branch"] = args.branch
        res = _core("memory.target", {"scope": scope, "id": key, "target": target})
        if not res.get("target"):
            _out(f"{args.char}: 同期先なし（手元だけ）")
            return 0
        _out(f"{args.char}: {res['label']}")
        if res.get("error"):
            _out(f"  ×{res['error']}")
            return 1
        _out(f"  {SYNC_WORD.get((res.get('result') or {}).get('result'), '')}")
        return 0
    if args.action == "sync":
        cargs: dict[str, Any] = {}
        if args.char:
            scope, key = _memory_key(args.char)
            cargs = {"scope": scope, "id": key}
        res = _core("memory.sync", cargs)["result"]
        rows = [(args.char, res)] if args.char else \
            [(k, v) for k, v in res["characters"].items()] + [(f"room:{k}", v) for k, v in res["groups"].items()]
        if not rows:
            _out("同期先のあるキャラ・グループが無い（ttl memory target で決める）")
        for name, r in rows:
            line = f"  {name}: {SYNC_WORD.get(r['result'], r['result'])}"
            if r.get("kept"):
                line += f"  手元のまま: {', '.join(r['kept'])}"
            _out(line)
        return 0
    if args.action == "conflicts":
        rows = _core("memory.conflicts")
        if not rows:
            _out("記憶のぶつかりは無い")
        for r in rows or []:
            _out(f"  {r.get('character_id')}: {r.get('path')}")
        return 0
    if args.action == "resolve":
        if not args.char or not args.value or not args.pick:
            _out("ttl memory resolve <キャラ> <パス> --pick ours|theirs|merged|base")
            return 2
        res = _core("memory.resolve", {"character_id": args.char, "path": args.value, "pick": args.pick})
        _out(f"直した: {args.char} {args.value}（{args.pick}）" + ("" if res.get("committed") else "  ※コミットは無し"))
        return 0
    if args.action == "git":
        if not args.char or args.value not in ("on", "off"):
            _out("ttl memory git <キャラID> on|off")
            return 2
        root_c = root / args.char
        if not (root_c / "character.json").is_file():
            _out(errors.minor_line("M040", "cli", "memory_git", args.char, "not_found"))
            return 1
        memgit.set_on(root_c, args.value == "on")
        if args.value == "on" and memgit.available():
            memgit.ensure_repo(root_c)
        _out(f"{args.char}: 裏の git {args.value.upper()}")
        return 0
    return 2


async def _hub(args: argparse.Namespace) -> int:
    from .neutral_hub import HubStore, pick_adapter
    from .settings import Settings

    paths = Paths.resolve()
    paths.ensure()
    s = Settings(paths.settings_file)
    store = HubStore(paths.user_data / "neutral_hub")
    store.ensure()
    port = _running_port(paths)
    act = args.action
    if act in ("on", "off"):
        s.set("neutral_hub.enabled", act == "on")
        if port:
            await asyncio.to_thread(_remote_call, port, "kernel.reload", {})
        _out(f"中立ハブ: {act.upper()}")
        return 0
    if act == "feed":
        feeds = [str(u) for u in (s.get("neutral_hub.feeds") or [])]
        sub_act = args.value[0] if args.value else "list"
        url = args.value[1] if len(args.value) > 1 else ""
        if sub_act == "add" and url:
            if url not in feeds:
                feeds.append(url)
        elif sub_act == "rm" and url:
            feeds = [u for u in feeds if u != url]
        elif sub_act != "list":
            _out("ttl hub feed add URL / rm URL / list")
            return 2
        if sub_act != "list":
            s.set("neutral_hub.feeds", feeds)
        for u in feeds:
            _out(f"  {u}")
        if not feeds:
            _out("  （フィードなし）")
        return 0
    if act == "rm":
        if not args.value:
            _out("ttl hub rm <シードID>")
            return 2
        ok = store.remove(args.value[0])
        _out("消した" if ok else "そのシードは無い")
        return 0 if ok else 1
    if act == "crawl":
        if port:
            res = await asyncio.to_thread(_remote_call, port, "hub.crawl", {})
            n = int(res.get("added") or 0)
            why = res.get("skipped")
        else:
            from .kernel import Kernel

            kernel = Kernel(paths, s)
            out = await kernel.hub_crawl(reason="cli")
            n, why = len(out.get("added") or []), out.get("skipped")
        _out(f"シードを {n} 枚作った" if n else {"nothing_new": "新しい材料なし", "no_key": "モデルのキーが無い（ttl setup）",
                                                 "busy": "もう回ってる"}.get(str(why), f"作れなかった（{why}）"))
        return 0
    seeds = store.seeds()
    if act == "seeds":
        for sd in reversed(seeds[-30:]):
            used = ",".join(sd.get("consumed_by") or []) or "-"
            _out(f"{sd['id']}  [{sd.get('source')}/{sd.get('scope')}]  {sd.get('topic')}  （使った: {used}）")
            _out(f"    {sd.get('summary')}")
        if not seeds:
            _out("（シードなし）")
        return 0
    adapter = pick_adapter(str(s.get("neutral_hub.adapter", "auto") or "auto"))
    st = store.state()
    last = st.get("last_crawl")
    _out(f"中立ハブ: {'ON' if s.get('neutral_hub.enabled', True) else 'OFF'}  モデル: {adapter or 'キーなし'}"
         f"  シード: {len(seeds)} 枚  最後の巡回: {time.strftime('%m/%d %H:%M', time.localtime(last)) if last else '-'}")
    _out(f"  置き場: {store.inbox}")
    return 0


def _reminder(args: argparse.Namespace) -> int:
    from .reminders import ReminderStore

    paths = Paths.resolve()
    paths.ensure()
    from .os_notify import Notifier, run_scheduled
    from .settings import Settings

    settings = Settings(paths.settings_file)
    notifier = Notifier(paths.user_data, paths.workspace, paths.templates,
                        enabled=lambda: bool(settings.get("reminders.os_notify", True)))
    store = ReminderStore(paths.user_data / "reminders.json", notifier)
    if args.action == "notify":  # OS のスケジューラから呼ばれる
        return run_scheduled(args.id or "")
    if args.action == "test":
        ok = notifier.test()
        _out(f"出した（{notifier.backend.name}）" if ok else f"出せなかった（{notifier.backend.name}）。runtime/issues.log の M322")
        return 0 if ok else 1
    if args.action == "list":
        items = store.list()
        if not items:
            _out("（リマインダーは無い）")
        for r in items:
            _out(f"{r.reminder_id}  {r.at_text()}  {'OS' if r.os_scheduled else '  '}  {r.character_id:<16} "
                 f"{r.room_id:<20} {r.text}")
        return 0
    if args.action == "cancel":
        if not args.id:
            _out("ttl reminder cancel <id>")
            return 2
        ok = store.cancel(args.id)
        _out("消した" if ok else f"見つからない: {args.id}")
        return 0 if ok else 1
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
        try:
            room = kernel.create_group(args.id, args.name or args.id, members, args.purpose, args.model,
                                       args.workspace)
        except ValueError as exc:
            _out(errors.minor_line("M040", "cli", "room_new", args.id or "-", str(exc)))
            return 1
        _out(f"作った: {room.room_id}（{room.display_name}）  場所: {room.workspace}")
        return 0
    if args.action == "set":
        room = kernel.find_room(args.id or "")
        if room is None or not args.pairs:
            _out("ttl room set <id> key=value...")
            return 2
        changes: dict[str, Any] = {}
        for pair in args.pairs:
            key, sep, raw = pair.partition("=")
            if not sep:
                _out(f"key=value の形で: {pair}")
                return 2
            if key == "members":
                value: Any = [kernel.registry.resolve(m).character_id if kernel.registry.resolve(m) else m
                              for m in raw.split(",") if m.strip()]
            elif raw in ("null", "none", ""):
                value = None
            else:
                try:
                    value = json.loads(raw)
                except json.JSONDecodeError:
                    value = raw
            if key.startswith("a2a."):
                changes.setdefault("a2a", dict(room.a2a or {}))[key[4:]] = value
            else:
                changes[key] = value
        try:
            room = asyncio.run(kernel.update_room(room.room_id, changes))
        except (KeyError, ValueError) as exc:
            _out(errors.minor_line("M040", "cli", "room_set", room.room_id, str(exc)))
            return 1
        _out(json.dumps(room.to_json(), ensure_ascii=False))
        return 0
    if args.action == "rm":
        ok = asyncio.run(kernel.delete_room(args.id or ""))
        _out("消した（会話履歴は残した）" if ok else f"消せない: {args.id}")
        return 0 if ok else 1
    return 2


def _workspace(args: argparse.Namespace) -> int:
    from .kernel import Kernel

    kernel = Kernel()
    try:
        if args.action == "add":
            kernel.add_workspace(args.name or "", args.path or "")
        elif args.action == "rm":
            kernel.remove_workspace(args.name or "")
    except ValueError as exc:
        _out(errors.minor_line("M040", "cli", "workspace", args.name or "-", str(exc)))
        return 1
    for name, path in kernel.workspace_roots().items():
        _out(f"{name:<16} {path}")
    return 0


def _import(args: argparse.Namespace) -> int:
    from pathlib import Path

    from . import bundles
    from .kernel import Kernel

    kernel = Kernel()
    try:
        added = bundles.import_folder(kernel, Path(args.path).expanduser(), enable=not args.no_enable)
    except bundles.ImportCheckError as exc:
        for line in _import_check_lines(exc.check):
            _out(line)
        return 1
    except (OSError, ValueError) as exc:
        _out(errors.minor_line("M040", "cli", "import", args.path, str(exc)))
        return 1
    for a in added:
        _out(f"{a['kind']:<12} {a['id']}")
    if any(a["kind"] == "extension" for a in added):
        _out("拡張は入れただけ。使うなら設定 > 拡張 で有効にする")
    return 0


def _kit(args: argparse.Namespace) -> int:
    import io
    import zipfile
    from pathlib import Path

    from . import bundles
    from .kernel import Kernel

    try:
        name, data = bundles.build_kit(Kernel(), args.kind)
    except ValueError as exc:
        _out(errors.minor_line("M040", "cli", "kit", args.kind, str(exc)))
        return 1
    dest = Path(args.dest or ".").expanduser()
    top = dest / name[:-4]
    if top.exists():
        _out(f"もうある: {top}")
        return 1
    zipfile.ZipFile(io.BytesIO(data)).extractall(dest)
    _out(str(top))
    return 0


def _import_check_lines(check: dict) -> list[str]:
    lines = []
    for c in check.get("children") or [check]:
        lines.append(f"[{c.get('kind') or '?'}] {c.get('id') or ''}")
        for i in c["items"]:
            mark = "OK" if i["ok"] else ("--" if i.get("optional") else "NG")
            lines.append(f"  {mark} {i['path']}" + (f"  {i['why']}" if i.get("why") and not i["ok"] else ""))
        if c.get("formats"):
            lines += [f"  {k}: {v}" for k, v in c["formats"].items()]
    return lines


def _icon(args: argparse.Namespace) -> int:
    import base64
    import mimetypes
    from pathlib import Path

    from .kernel import Kernel
    from .server import _icon_set

    kernel = Kernel()
    data = None
    if args.action == "set":
        if not args.file:
            _out("画像のパスを指定して")
            return 2
        f = Path(args.file).expanduser()
        mime = mimetypes.guess_type(f.name)[0] or ""
        data = f"data:{mime};base64," + base64.b64encode(f.read_bytes()).decode()
    target = {"room_id": args.id} if kernel.rooms.get(args.id) else {"character_id": args.id}
    try:
        res = _icon_set(kernel, {**target, "data": data})
    except (OSError, ValueError) as exc:
        _out(errors.minor_line("M040", "cli", "icon", args.id, str(exc)))
        return 1
    _out(res["icon"] or "頭文字に戻した")
    return 0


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
        from . import setup_gui

        rc = setup_gui.run(_running_port(paths), _remote_call, _out)
        if rc is not None:
            return rc
        _out("（画面を開けなかったのでターミナルで聞く）")
    return _setup_cli(paths.user_data)


def _changes(args: argparse.Namespace) -> int:
    import difflib
    import time

    from .changes import ChangeStore
    from .settings import Settings

    paths = Paths.resolve()
    st = Settings(paths.settings_file)
    store = ChangeStore(paths.runtime / "changes", keep_turns=int(st.get("changes.keep_turns", 300)),
                        max_file_bytes=int(st.get("changes.max_file_kb", 2048)) * 1024)
    act = args.action
    if act in (None, "list") or act not in ("show", "revert", "undo"):
        room = act if act not in (None, "list") else args.turn
        rows = store.list(room)
        if not rows:
            _out("書き換えの控えはまだない")
            return 0
        mark = {"applied": " ", "reverted": "↶", "changed": "~", "skipped": "?"}
        for r in rows[-args.n:]:
            when = time.strftime("%m-%d %H:%M", time.localtime(r["ts"] or 0))
            _out(f"{r['turn_id']}  {when}  {r['room_id']}  {r['speaker']}{'  （戻した）' if r['reverted'] else ''}")
            for f in r["files"]:
                kind = "+" if f["created"] else "-" if f["deleted"] else " "
                _out(f"   {mark.get(f['state'], ' ')}{kind} {f['path']}  +{f['plus']} -{f['minus']}")
        return 0
    if not args.turn:
        _out("発言ID を指定して（ttl changes で一覧）")
        return 2
    if act == "show":
        rec = store.load(args.turn)
        if not rec:
            raise errors.TTLError("F340", "cli", "changes", f"控えが無い（{args.turn}）")
        for rel in (args.paths or list(rec["files"])):
            d = store.show(args.turn, rel)
            if d["binary"] or d["skipped"]:
                _out(f"--- {rel}（{'控えなし' if d['skipped'] else '文字じゃない'}）")
                continue
            a, b = d["before"].splitlines(keepends=True), d["after"].splitlines(keepends=True)
            for line in difflib.unified_diff(a, b, f"a/{rel}", f"b/{rel}"):
                sys.stdout.write(line if line.endswith("\n") else line + "\n")
        return 0
    res = store.revert(args.turn, args.paths or None, force=args.force, undo=act == "undo")
    for rel in res["done"]:
        _out(f"{'戻し直した' if act == 'undo' else '戻した'}: {rel}")
    if res["conflicts"]:
        _out("あとで変わっているので触ってない（上書きするなら --force）:")
        for rel in res["conflicts"]:
            _out(f"  {rel}")
        return 1 if not res["done"] else 0
    if not res["done"]:
        _out("もうその中身になってる")
    return 0


def _cache(args: argparse.Namespace) -> int:
    import time

    from . import usage_log

    path = Paths.resolve().cache_log
    if args.clear:
        if path.exists():
            path.unlink()
        _out("消した")
        return 0
    rows = usage_log.read(path)
    if not rows and not args.follow:
        _out(f"まだ記録なし（{path}）。カーネル経由で何か話すと溜まる")
        return 0
    if rows:
        for s in usage_log.summary(rows):
            _out(s)
        _out("")
        for r in rows[-args.n:]:
            _out(usage_log.line(r))
    if not args.follow:
        return 0
    seen = path.stat().st_size if path.exists() else 0
    while True:  # Ctrl+C で抜ける
        time.sleep(0.5)
        if not path.exists():
            continue
        size = path.stat().st_size
        if size < seen:
            seen = 0
        if size > seen:
            with path.open("rb") as fh:
                fh.seek(seen)
                chunk = fh.read().decode("utf-8", errors="replace")
            seen = size
            for ln in chunk.splitlines():
                try:
                    _out(usage_log.line(json.loads(ln)))
                except ValueError:
                    continue


KEY_HINT = "APIキーが入ってない。`ttl setup` で入れて（Windows なら setup_api_keys.bat をダブルクリックでも可）"


async def _eval(args: argparse.Namespace) -> int:
    from . import persona_eval
    from .settings import Settings

    paths = Paths.resolve()
    settings = Settings(paths.settings_file)
    chars = persona_eval.load_characters_for_eval(paths, settings, args.char)
    prompts = None
    if args.prompts:
        from pathlib import Path

        prompts = json.loads(Path(args.prompts).read_text(encoding="utf-8"))
        if not isinstance(prompts, list):
            raise ValueError("prompts JSON は配列にして")
    reports: list[dict[str, Any]] = []
    for ch in chars:
        rep = persona_eval.evaluate_offline(paths, ch, settings=settings, model_kind=args.kind)
        if args.live:
            rep["live"] = await persona_eval.evaluate_live(
                paths, ch, settings=settings, prompts=prompts, model_kind=args.kind
            )
        reports.append(rep)
    if args.as_json:
        _out(json.dumps(reports, ensure_ascii=False, indent=2))
    else:
        for rep in reports:
            _out(persona_eval.format_report(rep))
    return 0 if all(r.get("ok", True) for r in reports) else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ttl", description="Tusk_ToxicLove Headless CUI")
    sub = p.add_subparsers(dest="command", required=True)
    sv = sub.add_parser("serve", help="カーネルだけ起動")
    sv.add_argument("--attach", action="store_true",
                    help="（今は既定。もう動いていれば、そのポートを1行出して終わる。カーネルを2つ立てない）")
    sub.add_parser("gui", help="仮 GUI をブラウザで開く（カーネルが無ければ起動）")
    c = sub.add_parser("chat", help="個チャ・グループで話す")
    g = c.add_mutually_exclusive_group(required=True)
    g.add_argument("--char")
    g.add_argument("--room")
    c.add_argument("-m", "--message", help="1発言だけ送って終わる")
    c.add_argument("--local", action="store_true", help="動いている ttl serve に繋がず自前で起動")
    d = sub.add_parser("distill", help="手動蒸留")
    d.add_argument("--char", required=True)
    d.add_argument("--room")
    ch = sub.add_parser("char", help="キャラの一覧・有効化・新規作成・配布書き出し")
    ch.add_argument("action", choices=["list", "enable", "disable", "new", "add", "export", "refresh", "workspace", "model", "affection"],
                    metavar="{list,enable,disable,new,add,export,refresh,workspace,model}")
    ch.add_argument("id", nargs="?", help="キャラID（add の時は取り込むフォルダ）")
    ch.add_argument("value", nargs="?", help=argparse.SUPPRESS)  # 裏コード：ttl char affection <キャラ> [値|on|off]
    ch.add_argument("value2", nargs="?", help=argparse.SUPPRESS)  # ttl char model <キャラ> chat|work <モデル>
    ch.add_argument("--name", help="表示名")
    ch.add_argument("--adapter", help="gemini / anthropic / openai_compat")
    ch.add_argument("-o", "--out", help="export の保存先 ZIP パス")
    ch.add_argument("--include-memory", action="store_true", help="export で個人記憶も含める（既定は記憶抜き）")
    ch.add_argument("--alias", action="append", help="@で呼ぶ別名（何回でも）")
    ch.add_argument("--model-chat")
    ch.add_argument("--model-work")
    ch.add_argument("--first-person", help="一人称")
    ch.add_argument("--call-user", help="ユーザーの呼び方")
    ch.add_argument("--id", dest="new_id", help="add の時、取り込み先のキャラIDを変える")
    ch.add_argument("--no-enable", action="store_true", help="作るだけで有効化しない")
    ch.add_argument("-y", "--yes", action="store_true", help="聞かずに既定値で作る")
    ch.add_argument("--reset-affection", action="store_true",
                    help="refresh の時、好感度とモードをテンプレートの初期値に戻す")
    mem = sub.add_parser("memory", help="記憶の同期先（キャラ・グループごと）と裏の git")
    mem.add_argument("action", choices=["status", "target", "sync", "git", "conflicts", "resolve"])
    mem.add_argument("char", nargs="?", help="キャラID、グループは room:<ID>")
    mem.add_argument("value", nargs="?", help="target：github / drive / none、git：on / off、resolve：ファイルのパス")
    mem.add_argument("where", nargs="?", help="target：github なら owner/リポ、drive ならフォルダ")
    mem.add_argument("--branch", help="target github：ブランチ（既定 main）")
    mem.add_argument("--pick", choices=["ours", "theirs", "merged", "base"], help="resolve の時：どれを残すか")
    hn = sub.add_parser("hints", help="しおりの引き当てを試す（辞書・全文検索・意味検索）")
    hn.add_argument("char", help="キャラID")
    hn.add_argument("text", help="発言")
    hn.add_argument("--private", action="store_true", help="個チャ解禁後のつもりで PRIVATE_CORE も出す")
    hn.add_argument("--backend", choices=["auto", "gemini", "local", "off"], help="意味検索の出どころを今回だけ変える")
    hbp = sub.add_parser("heartbeat", help="放っておかれた時に自分から話しかけるか（キャラごと）")
    hbp.add_argument("char", nargs="?", default="status", help="キャラID（省略か status で一覧）")
    hbp.add_argument("action", nargs="?", choices=["on", "off", "preset", "set"])
    hbp.add_argument("value", nargs="*", help="preset の時：clingy / normal / shy / quiet、set の時：key=value...")
    hub = sub.add_parser("hub", help="中立ハブ（サバスちゃんが集める話のタネ）")
    hub.add_argument("action", nargs="?", default="status",
                     choices=["status", "crawl", "seeds", "rm", "on", "off", "feed"])
    hub.add_argument("value", nargs="*", help="rm の時：シードID、feed の時：add URL / rm URL / list")
    rem = sub.add_parser("reminder", help="リマインダーの一覧・取り消し")
    rem.add_argument("action", choices=["list", "cancel", "test", "notify"],
                     help="test：OS の通知を今1回出してみる")
    rem.add_argument("id", nargs="?")
    r = sub.add_parser("room", help="グループルームの一覧・作成")
    r.add_argument("action", choices=["list", "new", "set", "rm"])
    r.add_argument("id", nargs="?")
    r.add_argument("pairs", nargs="*")
    r.add_argument("--name")
    r.add_argument("--members")
    r.add_argument("--purpose", default="chat", choices=["chat", "work", "custom"])
    r.add_argument("--model", default="chat", choices=["chat", "work", "auto"])
    r.add_argument("--workspace", help="場所（ワークスペース名）。省略するとメンバーのキャラの既定の場所")
    w = sub.add_parser("workspace", help="ワークスペースの一覧・登録")
    w.add_argument("action", choices=["list", "add", "rm"])
    w.add_argument("name", nargs="?")
    w.add_argument("path", nargs="?")
    im = sub.add_parser("import", help="フォルダごと取り込む")
    im.add_argument("path")
    im.add_argument("--no-enable", action="store_true", help="キャラを有効にしない")
    kt = sub.add_parser("kit", help="取り込み用の雛形を書き出す")
    kt.add_argument("kind", choices=["character", "extension", "talk_screens", "ui_icons"])
    kt.add_argument("dest", nargs="?")
    ic = sub.add_parser("icon", help="キャラ・グループのアイコン")
    ic.add_argument("action", choices=["set", "rm"])
    ic.add_argument("id")
    ic.add_argument("file", nargs="?")
    st = sub.add_parser("setup", help="API キーを入れる（画面の設定を開く。--cli でターミナル）")
    st.add_argument("--cli", action="store_true", help="画面を出さずターミナルで聞く")
    mo = sub.add_parser("models", help="API で使えるモデルの一覧")
    mo.add_argument("--refresh", action="store_true", help="覚えている一覧を捨てて取り直す")
    ca = sub.add_parser("cache", help="文脈キャッシュが効いてるか見る")
    ca.add_argument("-n", type=int, default=20, help="最後の何行を出すか")
    ca.add_argument("-f", "--follow", action="store_true", help="出たそばから流す（Ctrl+C で終わる）")
    ca.add_argument("--clear", action="store_true", help="記録を消す")
    ev = sub.add_parser("eval", help="ペルソナの診断・回帰チェック（規約重複・サイズ・--live 遵守率）")
    ev.add_argument("char", nargs="?", default="all", help="キャラID（省略または all で有効キャラ全員）")
    ev.add_argument("--live", action="store_true", help="実モデルへ隔離プロンプトを流して <turn_meta> 遵守率を測る")
    ev.add_argument("--kind", default="chat", choices=["chat", "work"], help="確認するモデル種別")
    ev.add_argument("--prompts", help="カスタム評価プロンプト JSON ファイル")
    ev.add_argument("--json", action="store_true", dest="as_json", help="JSON 形式で出力")
    chg = sub.add_parser("changes", help="AI が書き換えたファイル（発言ごと）の差分・戻す")
    chg.add_argument("action", nargs="?", help="list（既定、ルームIDでも可）/ show / revert / undo")
    chg.add_argument("turn", nargs="?", help="発言ID（list の時はルームID）")
    chg.add_argument("paths", nargs="*", help="そのファイルだけ")
    chg.add_argument("--force", action="store_true", help="あとで変わったファイルも上書きして戻す")
    chg.add_argument("-n", type=int, default=20, help="list で最後の何発言を出すか")
    tr = sub.add_parser("trash", help="ゴミ箱（消したファイル）の一覧・戻す")
    tr.add_argument("action", nargs="?", default="list", choices=["list", "restore"])
    tr.add_argument("id", nargs="?")
    ex = sub.add_parser("ext", help="拡張機能の一覧・ON/OFF")
    ex.add_argument("action", nargs="?", default="list", choices=["list", "on", "off"])
    ex.add_argument("id", nargs="?")
    cl = sub.add_parser("call", help="画面と同じ口を直接呼ぶ（上級者向け）")
    cl.add_argument("cmd")
    cl.add_argument("json", nargs="?", help="引数（JSON のオブジェクト）")
    cf = sub.add_parser("config", help="設定")
    cf.add_argument("action", choices=["get", "set"])
    cf.add_argument("key", nargs="?")
    cf.add_argument("value", nargs="?")
    return p


def main(argv: Optional[list[str]] = None) -> int:
    rc = _main(argv)
    if rc == 0:
        _poke_running(build_parser().parse_args(argv).command)
    return rc


def _main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # Windows のコンソールで文字化けしないように
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    try:
        if args.command == "gui":
            port = _running_port(Paths.resolve())
            if port:  # もう ttl serve が動いていれば、そこの画面を開くだけ（カーネルを2つ立てない）
                import webbrowser

                url = f"http://127.0.0.1:{port}/gui/"
                print(f"GUI: {url}", flush=True)
                webbrowser.open(url)
                return 0
        if args.command == "serve":
            # もう動いていればそれにつなぐだけ（カーネルを2つ立てると時計も2本になり、Heartbeat やリマインダーが二重に鳴る）
            port = _running_port(Paths.resolve())
            if port:
                print(f"ttl-core: http://127.0.0.1:{port}  (attached)", flush=True)
                return 0
        if args.command in ("serve", "gui"):
            from .kernel import Kernel
            from .server import serve

            serve(Kernel(), open_browser=args.command == "gui")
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
        if args.command == "workspace":
            return _workspace(args)
        if args.command == "config":
            return _config(args)
        if args.command == "import":
            return _import(args)
        if args.command == "icon":
            return _icon(args)
        if args.command == "kit":
            return _kit(args)
        if args.command == "memory":
            return _memory(args)
        if args.command == "reminder":
            return _reminder(args)
        if args.command == "heartbeat":
            return _heartbeat(args)
        if args.command == "hub":
            return asyncio.run(_hub(args))
        if args.command == "hints":
            return _hints(args)
        if args.command == "setup":
            return _setup(args)
        if args.command == "cache":
            return _cache(args)
        if args.command == "eval":
            return asyncio.run(_eval(args))
        if args.command == "models":
            return _models(args)
        if args.command == "changes":
            return _changes(args)
        if args.command == "trash":
            return _trash(args)
        if args.command == "ext":
            return _ext(args)
        if args.command == "call":
            return _call(args)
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
