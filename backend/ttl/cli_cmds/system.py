"""CUI コマンド：設定（config）・キー設定（setup）・キャッシュ確認（cache）・評価（eval）・拡張（ext）・生 RPC（call）。"""

from __future__ import annotations

import argparse
import getpass
import json
import time
from pathlib import Path
from typing import Any

from .. import errors
from ..paths import Paths


def cmd_config(args: argparse.Namespace) -> int:
    from .. import cli
    from ..settings import Settings

    paths = Paths.resolve()
    paths.ensure()
    s = Settings(paths.settings_file)
    if args.action == "get":
        v = s.get(args.key) if args.key else s.data
        cli._out(json.dumps(v, ensure_ascii=False, indent=2))
        return 0
    if args.action == "set":
        if args.key is None or args.value is None:
            cli._out("ttl config set <key> <value>")
            return 2
        s.set(args.key, args.value)
        cli._out(f"{args.key} = {json.dumps(s.get(args.key), ensure_ascii=False)}")
        return 0
    return 2


def _setup_cli(user_data) -> int:
    from .. import cli, keys

    cli._out("API キーを貼って Enter（画面には出ない）。空で Enter なら今の値のまま、- で消す。")
    for name, label in keys.KEYS:
        cli._out(f"{label}  [{keys.mask(keys.stored(name, user_data))}]")
        value = getpass.getpass(f"  {name}: ").strip()
        if value == "-":
            keys.save(name, None, user_data)
            cli._out("  消した")
        elif value:
            keys.save(name, value, user_data)
            cli._out(f"  保存した（{keys.mask(value)}）")
    cli._out(f"保存先：{keys.where(user_data)}")
    return 0


def cmd_setup(args: argparse.Namespace) -> int:
    from .. import cli

    paths = Paths.resolve()
    paths.ensure()
    if not args.cli:
        from .. import setup_gui

        rc = setup_gui.run(cli._running_port(paths), cli._remote_call, cli._out)
        if rc is not None:
            return rc
        cli._out("（画面を開けなかったのでターミナルで聞く）")
    return _setup_cli(paths.user_data)


def cmd_cache(args: argparse.Namespace) -> int:
    from .. import cli, usage_log

    path = Paths.resolve().cache_log
    if args.clear:
        if path.exists():
            path.unlink()
        cli._out("消した")
        return 0
    if args.n < 0:
        cli._out(errors.minor_line("M040", "cli", "cache", "-n", f"negative:{args.n}"))
        return 2
    rows = usage_log.read(path)
    if not rows and not args.follow:
        cli._out(f"まだ記録なし（{path}）。カーネル経由で何か話すと溜まる")
        return 0
    if rows:
        for s in usage_log.summary(rows):
            cli._out(s)
        cli._out("")
        for r in (rows[-args.n:] if args.n > 0 else []):  # -n 0 は 0 行（rows[-0:] は全件になる）
            cli._out(usage_log.line(r))
    if not args.follow:
        return 0
    seen = path.stat().st_size if path.exists() else 0
    while True:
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
                    cli._out(usage_log.line(json.loads(ln)))
                except ValueError:
                    continue


async def cmd_eval(args: argparse.Namespace) -> int:
    from .. import cli, persona_eval
    from ..settings import Settings

    paths = Paths.resolve()
    settings = Settings(paths.settings_file)
    prompts = None
    if args.prompts:
        try:
            prompts = json.loads(Path(args.prompts).expanduser().read_text(encoding="utf-8"))
        except OSError as exc:
            cli._out(errors.minor_line("M040", "cli", "eval", args.prompts, f"prompts_unreadable:{type(exc).__name__}"))
            return 2
        except (ValueError, UnicodeDecodeError) as exc:
            cli._out(errors.minor_line("M040", "cli", "eval", args.prompts, f"prompts_invalid_json:{exc}"))
            return 2
        if not isinstance(prompts, list):
            cli._out(errors.minor_line("M040", "cli", "eval", args.prompts, "prompts_must_be_array"))
            return 2
    chars = persona_eval.load_characters_for_eval(paths, settings, args.char)
    reports: list[dict[str, Any]] = []
    for ch in chars:
        rep = persona_eval.evaluate_offline(paths, ch, settings=settings, model_kind=args.kind)
        if args.live:
            rep["live"] = await persona_eval.evaluate_live(
                paths, ch, settings=settings, prompts=prompts, model_kind=args.kind
            )
        reports.append(rep)
    if args.as_json:
        cli._out(json.dumps(reports, ensure_ascii=False, indent=2))
    else:
        for rep in reports:
            cli._out(persona_eval.format_report(rep))
    return 0 if all(r.get("ok", True) for r in reports) else 1


def cmd_ext(args: argparse.Namespace) -> int:
    from .. import cli

    try:
        if args.action in ("on", "off"):
            if not args.id:
                cli._out(f"ttl ext {args.action} <id>")
                return 2
            rows = cli._core("extension.set", {"extension_id": args.id, "enabled": args.action == "on"})
        else:
            rows = cli._core("extension.list")
    except RuntimeError as exc:
        cli._out(str(exc))
        return 1
    for r in rows or []:
        rid = r.get("extension_id") or r.get("id")
        bad = "  ※" + " / ".join(r["problems"]) if r.get("problems") else ""
        cli._out(f"  {rid}: {'ON ' if r.get('enabled') else 'OFF'}  {r.get('kind') or '-'}{bad}")
    return 0


def cmd_call(args: argparse.Namespace) -> int:
    from .. import cli

    try:
        cargs = json.loads(args.json) if args.json else {}
    except json.JSONDecodeError as exc:
        cli._out(errors.minor_line("M040", "cli", "call", "-", f"json:{exc}"))
        return 2
    if not isinstance(cargs, dict):
        cli._out(errors.minor_line("M040", "cli", "call", "-", "args_must_be_object"))
        return 2
    try:
        res = cli._core(args.cmd, cargs)
    except RuntimeError as exc:
        cli._out(str(exc))
        return 1
    print(json.dumps(res, ensure_ascii=False, indent=2), flush=True)
    return 0
