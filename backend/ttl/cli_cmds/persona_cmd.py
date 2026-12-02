"""CUI コマンド：ペルソナの閲覧・編集・バックアップ復元・同期（ttl persona）。"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

from .. import errors


def cmd_persona(args: argparse.Namespace) -> int:
    from .. import cli

    cid = str(args.char or "").strip()
    act = args.action
    if not cid:
        cli._out("キャラIDを指定して")
        return 2

    if act == "files":
        res = cli._core("persona.files", {"character_id": cid})
        for f in res.get("files") or []:
            cli._out(f"  [{f['group']:<17}] {f['path']:<48} {f['size']:>6}B")
        tmpl = res.get("template") or {}
        if tmpl.get("has_template"):
            ch = tmpl.get("changed") or []
            cli._out(f"テンプレート差分: {len(ch)}件" + (f" ({', '.join(ch)})" if ch else "（最新）"))
        return 0

    if act == "read":
        if not args.target:
            cli._out("ttl persona read <キャラID> <相対パス>")
            return 2
        res = cli._core("persona.read", {"character_id": cid, "path": args.target})
        sys.stdout.write(res["text"])
        if res["text"] and not res["text"].endswith("\n"):
            sys.stdout.write("\n")
        sys.stdout.flush()
        return 0

    if act == "write":
        if not args.target:
            cli._out("ttl persona write <キャラID> <相対パス> --file <ファイル|- >")
            return 2
        if args.file == "-" or not args.file:
            text = sys.stdin.read()
        else:
            text = Path(args.file).expanduser().read_text(encoding="utf-8")
        res = cli._core("persona.write", {"character_id": cid, "path": args.target, "text": text})
        ev = res.get("eval") or {}
        ctx = ev.get("context") or {}
        la_chars = ctx.get("layer_a_chars", 0)
        la_toks = (ctx.get("tokens") or {}).get("layer_a", 0)
        cli._out(
            f"保存した: {res['path']}（{res['size']}B / backup={res.get('backup_id') or '-'}）"
            + (f"  LayerA={la_chars:,}字 (~{la_toks:,}tok)" if la_chars else "")
        )
        for w in ev.get("warnings") or []:
            cli._out(f"  警告: {w}")
        return 0

    if act == "backups":
        rows = cli._core("persona.backups", {"character_id": cid})
        if not rows:
            cli._out("（バックアップなし）")
            return 0
        for b in rows:
            when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(b.get("ts") or 0))
            cli._out(f"  {b['id']}  {when}  [{b.get('reason')}]  {', '.join(b.get('files') or [])}")
        return 0

    if act == "restore":
        if not args.target:
            cli._out("ttl persona restore <キャラID> <バックアップID>")
            return 2
        res = cli._core("persona.restore", {"character_id": cid, "backup_id": args.target})
        cli._out(f"復元した: {', '.join(res.get('restored') or [])}（直前控え: {res.get('pre_backup') or '-'}）")
        return 0

    if act == "refresh":
        res = cli._core("persona.refresh", {"character_id": cid, "reset_affection": bool(args.reset_affection)})
        ch = res.get("changed") or []
        if not ch:
            cli._out(f"もうテンプレートと同じ: {cid}")
        else:
            for rel in ch:
                cli._out(f"  更新: {rel}")
            if res.get("backup"):
                cli._out(f"  退避先: {res['backup']}")
        return 0

    if act == "sync":
        has_cfg = any(
            getattr(args, k, None) is not None
            for k in ("mode", "provider", "repo", "path", "dir", "branch")
        ) or bool(getattr(args, "no_meta", False))
        if has_cfg:
            cur = cli._core("persona.sync_config", {"character_id": cid})
            nxt: dict[str, Any] = dict(cur or {})
            if args.mode is not None:
                nxt["mode"] = args.mode
            if args.provider is not None:
                nxt["provider"] = "" if args.provider == "inherit" else args.provider
            if args.repo is not None:
                nxt["repo"] = args.repo
                nxt.setdefault("provider", "github")
            if args.path is not None:
                nxt["path"] = args.path
                nxt.setdefault("provider", "drive")
            if args.dir is not None:
                nxt["dir"] = args.dir
            if args.branch is not None:
                nxt["branch"] = args.branch
            if args.no_meta:
                nxt["include_character_json"] = False
            saved = cli._core("persona.sync_config", {"character_id": cid, "config": nxt})
            cli._out(
                f"{cid}: persona_sync mode={saved['mode']} provider={saved.get('provider') or '(記憶同期先を継承)'}"
                + (f" repo={saved['repo']}" if saved.get("repo") else "")
                + (f" path={saved['path']}" if saved.get("path") else "")
                + (f" dir={saved['dir']}" if saved.get("dir") else "")
            )
            if args.config_only or saved["mode"] == "off":
                return 0
        res = cli._core("persona.sync", {"character_id": cid, "mode": args.mode})
        cli._out(
            f"{cid}: {res.get('result')} (mode={res.get('mode')}, "
            f"pulled={len(res.get('pulled') or [])}, pushed={len(res.get('pushed') or [])}, "
            f"conflicts={len(res.get('conflicts') or [])})"
        )
        for p in res.get("pulled") or []:
            cli._out(f"  ↓ {p}")
        for p in res.get("pushed") or []:
            cli._out(f"  ↑ {p}")
        for p in res.get("conflicts") or []:
            cli._out(f"  ! ぶつかり（手元保持）: {p}")
        return 0

    cli._out(errors.minor_line("M040", "cli", "persona", act, "unknown_action"))
    return 2
