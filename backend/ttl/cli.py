"""Headless CUI（docs/spec/01 §3）。

サブコマンド本体は `backend/ttl/cli_cmds/` にドメイン別分割されている：
  chat.py        chat / distill
  char_room.py   char / room / models / icon / import / kit
  memory_ops.py  memory / hints
  ide_ops.py     workspace / changes / trash
  auto_hub.py    heartbeat / hub / reminder / module
  system.py      config / setup / cache / eval / ext / call
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import urllib.parse
from typing import Any, Optional

from . import errors
from .cli_cmds.chat import KEY_HINT  # noqa: F401（互換エクスポート）
from .paths import Paths

EXIT_FORCE_STOP = 1
EXIT_USER_STOP = 130

# 書き込むサブコマンドと、その中で書き込む action（None＝action を問わず書き込む）。
# 読むだけの action（char list・config get・memory status・changes list など）では、動いているカーネルを reload しない。
MUTATING: dict[str, Optional[frozenset[str]]] = {
    "char": frozenset({"enable", "disable", "new", "add", "refresh", "workspace", "model", "affection"}),
    "room": frozenset({"new", "set", "rm"}),
    "workspace": frozenset({"add", "rm"}),
    "config": frozenset({"set"}),
    "import": None,
    "icon": None,
    "memory": frozenset({"target", "sync", "git", "resolve"}),
    "heartbeat": frozenset({"on", "off", "preset", "set"}),
    "reminder": frozenset({"cancel"}),
    "changes": frozenset({"revert", "undo"}),
    "persona": frozenset({"write", "restore", "refresh", "sync"}),
}
# action の後ろに値が無い時は「今の値を見るだけ」になるもの（ttl char workspace いろは 等）
_READ_WITHOUT_VALUE = {("char", "workspace"), ("char", "model"), ("char", "affection")}


def _is_mutating(args: argparse.Namespace) -> bool:
    """このコマンドが設定・キャラ・ルームを書き換えたか（＝動いているカーネルに読み直させるか）。"""
    command = getattr(args, "command", None)
    if command not in MUTATING:
        return False
    actions = MUTATING[command]
    if actions is None:
        return True
    action = getattr(args, "action", None)
    if command == "heartbeat":  # ttl heartbeat <char> [on|off|preset|set]：action 省略は一覧・表示
        return action in actions and (action in ("on", "off") or bool(getattr(args, "value", None)))
    if action not in actions:
        return False
    if (command, action) in _READ_WITHOUT_VALUE and not getattr(args, "value", None):
        return False
    return True


def _remote_errors() -> tuple[type[BaseException], ...]:
    """動いているカーネルとの通信で起きうる例外（websockets が無い環境でも import で落ちない）。"""
    errs: tuple[type[BaseException], ...] = (OSError, TimeoutError, RuntimeError)
    try:
        from websockets.exceptions import WebSocketException

        errs += (WebSocketException,)
    except ImportError:
        pass
    return errs


REMOTE_ERRORS = _remote_errors()


def _out(line: str) -> None:
    print(line, flush=True)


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


def _core(cmd: str, cargs: Optional[dict[str, Any]] = None) -> Any:
    """画面と同じ口（server.dispatch）を呼ぶ。カーネルが動いていればそこへ、無ければこのプロセスで。"""
    port = _running_port(Paths.resolve())
    if port:
        return _remote_call(port, cmd, cargs or {})
    from .kernel import Kernel
    from .server import dispatch

    return asyncio.run(dispatch(Kernel(), cmd, cargs or {}))


def _poke_running(args: "argparse.Namespace | str") -> None:
    """CUI で設定・キャラ・ルームを書いたら、動いているカーネルに読み直させる。

    コマンド名だけ（文字列）を渡された時は、action が分からないので書き込むコマンドかどうかだけで決める（旧呼び方）。
    """
    if not (args in MUTATING if isinstance(args, str) else _is_mutating(args)):
        return
    port = _running_port(Paths.resolve())
    if not port:
        return
    try:
        _remote_call(port, "kernel.reload", timeout=10)
    except Exception as exc:
        _out(errors.minor_line("M040", "cli", "reload_running", str(port), repr(exc)[:120]))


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
    ch.add_argument("value", nargs="?", help=argparse.SUPPRESS)
    ch.add_argument("value2", nargs="?", help=argparse.SUPPRESS)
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

    mod = sub.add_parser("module", help="組み込み機能モジュールの一覧・ON/OFF")
    mod.add_argument("action", nargs="?", default="list", choices=["list", "on", "off"])
    mod.add_argument("id", nargs="?", help="モジュールID（ide_workspace / neutral_hub 等）")

    ps = sub.add_parser("persona", help="ペルソナの閲覧・編集・バックアップ復元・同期")
    ps.add_argument("action", choices=["files", "read", "write", "backups", "restore", "refresh", "sync"])
    ps.add_argument("char", help="キャラID")
    ps.add_argument("target", nargs="?", help="read/write：相対パス、restore：バックアップID")
    ps.add_argument("--file", help="write の入力ファイル（- で標準入力）")
    ps.add_argument("--reset-affection", action="store_true", help="refresh 時に好感度も初期化")
    ps.add_argument("--mode", choices=["off", "pull", "bidirectional"], help="sync のモード")
    ps.add_argument("--provider", choices=["github", "drive", "inherit"], help="sync の接続先種別（inherit で記憶同期先を流用）")
    ps.add_argument("--repo", help="sync GitHub リポ（owner/repo）")
    ps.add_argument("--branch", help="sync GitHub ブランチ")
    ps.add_argument("--path", help="sync ローカル/Drive フォルダ")
    ps.add_argument("--dir", help="sync サブディレクトリ（例: characters/domeki_kabane）")
    ps.add_argument("--no-meta", action="store_true", help="character.json を同期対象から外す")
    ps.add_argument("--config-only", action="store_true", help="設定保存だけして今すぐ同期しない")

    au = sub.add_parser("auth", help="外部サービスの鍵（Drive）。OS の資格情報ストアにしまう")
    au.add_argument("service", choices=["drive"])
    au.add_argument("action", choices=["status", "login", "import", "logout"])
    au.add_argument("file", nargs="?", help="import：平文の token.json")
    au.add_argument("--client", help="login：OAuth クライアントの credentials.json（初回だけ要る）")
    au.add_argument("--name", help="鍵の名前（既定 default。memory_sync.json の token_store と同じ名前）")
    au.add_argument("--no-browser", action="store_true", help="login：ブラウザを開かず URL だけ出す")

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
    kt.add_argument("dest", nargs="?", help="書き出し先（省略するとワークスペースの kits/。git リポジトリの中なら止める）")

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
        _poke_running(build_parser().parse_args(argv))
    return rc


def _main(argv: Optional[list[str]] = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    args = build_parser().parse_args(argv)
    from .cli_cmds import auth_cmd, auto_hub, char_room, chat, ide_ops, memory_ops, persona_cmd, system

    try:
        if args.command == "gui":
            port = _running_port(Paths.resolve())
            if port:
                import webbrowser

                url = f"http://127.0.0.1:{port}/gui/"
                print(f"GUI: {url}", flush=True)
                webbrowser.open(url)
                return 0
        if args.command == "serve":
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
            return asyncio.run(chat.chat_remote(args, port) if port else chat.chat_local(args))
        if args.command == "distill":
            return asyncio.run(chat.cmd_distill(args))
        if args.command == "hub":
            return asyncio.run(auto_hub.cmd_hub(args))
        if args.command == "eval":
            return asyncio.run(system.cmd_eval(args))
        if args.command == "room" and args.action == "new" and not args.id:
            _out("ルームIDを指定して")
            return 2

        sync_handlers = {
            "char": char_room.cmd_char,
            "room": char_room.cmd_room,
            "models": char_room.cmd_models,
            "import": char_room.cmd_import,
            "kit": char_room.cmd_kit,
            "icon": char_room.cmd_icon,
            "memory": memory_ops.cmd_memory,
            "hints": memory_ops.cmd_hints,
            "workspace": ide_ops.cmd_workspace,
            "changes": ide_ops.cmd_changes,
            "trash": ide_ops.cmd_trash,
            "heartbeat": auto_hub.cmd_heartbeat,
            "reminder": auto_hub.cmd_reminder,
            "module": auto_hub.cmd_module,
            "persona": persona_cmd.cmd_persona,
            "auth": auth_cmd.cmd_auth,
            "config": system.cmd_config,
            "setup": system.cmd_setup,
            "cache": system.cmd_cache,
            "ext": system.cmd_ext,
            "call": system.cmd_call,
        }
        fn = sync_handlers.get(args.command)
        if fn is not None:
            return fn(args)
    except errors.TTLError as exc:
        exc.record()
        _out(exc.marker)
        if exc.code == "F600":
            _out(KEY_HINT)
        return EXIT_FORCE_STOP
    except (ValueError, FileExistsError) as exc:
        _out(errors.minor_line("M040", "cli", args.command, "-", str(exc)))
        return 2
    except REMOTE_ERRORS as exc:
        # 動いているカーネルとの通信の失敗（つながらない・切れた・時間切れ・カーネルが断った）。
        # トレースバックではなく 1 行のマーカーで非0終了。カーネルが返したマーカーはそのまま出す
        text = str(exc)
        if isinstance(exc, RuntimeError) and text.startswith(("[TUSK_FORCE_STOP]", "[TUSK_MINOR_ISSUE]")):
            _out(text)
        else:
            _out(errors.force_stop_line("F000", "cli", args.command, f"{type(exc).__name__}:{text[:160]}"))
        return EXIT_FORCE_STOP
    except KeyboardInterrupt:
        _out(errors.force_stop_line("F182", "cli", args.command, "user_interrupt"))
        return EXIT_USER_STOP
    return 2


if __name__ == "__main__":
    sys.exit(main())
