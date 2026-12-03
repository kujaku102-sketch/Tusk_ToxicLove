"""CUI コマンド：ワークスペース（workspace）・AI 変更控え（changes）・ゴミ箱（trash）。"""

from __future__ import annotations

import argparse
import difflib
import json
import sys
import time

from .. import errors
from ..paths import Paths


def cmd_workspace(args: argparse.Namespace) -> int:
    from .. import cli
    from ..kernel import Kernel

    kernel = Kernel()
    try:
        if args.action == "add":
            kernel.add_workspace(args.name or "", args.path or "")
        elif args.action == "rm":
            kernel.remove_workspace(args.name or "")
    except ValueError as exc:
        cli._out(errors.minor_line("M040", "cli", "workspace", args.name or "-", str(exc)))
        return 1
    for name, path in kernel.workspace_roots().items():
        cli._out(f"{name:<16} {path}")
    return 0


def cmd_trash(args: argparse.Namespace) -> int:
    from .. import cli

    if args.action == "restore":
        if not args.id:
            cli._out("ttl trash restore <id>")
            return 2
        try:
            res = cli._core("workspace.restore", {"trash_id": args.id})
        except RuntimeError as exc:
            cli._out(str(exc))
            return 1
        cli._out(f"戻した: {res['path']}")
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
        cli._out("ゴミ箱は空")
    for tid, meta in rows:
        kind = "📁" if meta.get("dir") else "📄"
        cli._out(f"  {tid}  {kind} {meta.get('path')}  （{meta.get('workspace')}）")
    return 0


def cmd_changes(args: argparse.Namespace) -> int:
    from .. import cli
    from ..changes import ChangeStore
    from ..settings import Settings

    paths = Paths.resolve()
    st = Settings(paths.settings_file)
    store = ChangeStore(
        paths.runtime / "changes",
        keep_turns=int(st.get("changes.keep_turns", 300)),
        max_file_bytes=int(st.get("changes.max_file_kb", 2048)) * 1024,
    )
    act = args.action
    if act in (None, "list") or act not in ("show", "revert", "undo"):
        room = act if act not in (None, "list") else args.turn
        rows = store.list(room)
        if not rows:
            cli._out("書き換えの控えはまだない")
            return 0
        mark = {"applied": " ", "reverted": "↶", "changed": "~", "skipped": "?"}
        for r in rows[-args.n:]:
            when = time.strftime("%m-%d %H:%M", time.localtime(r["ts"] or 0))
            cli._out(f"{r['turn_id']}  {when}  {r['room_id']}  {r['speaker']}{'  （戻した）' if r['reverted'] else ''}")
            for f in r["files"]:
                kind = "+" if f["created"] else "-" if f["deleted"] else " "
                cli._out(f"   {mark.get(f['state'], ' ')}{kind} {f['path']}  +{f['plus']} -{f['minus']}")
        return 0
    if not args.turn:
        cli._out("発言ID を指定して（ttl changes で一覧）")
        return 2
    if act == "show":
        rec = store.load(args.turn)
        if not rec:
            raise errors.TTLError("F740", "cli", "changes", f"控えが無い（{args.turn}）")
        for rel in (args.paths or list(rec["files"])):
            d = store.show(args.turn, rel)
            if d["binary"] or d["skipped"]:
                cli._out(f"--- {rel}（{'控えなし' if d['skipped'] else '文字じゃない'}）")
                continue
            a, b = d["before"].splitlines(keepends=True), d["after"].splitlines(keepends=True)
            for line in difflib.unified_diff(a, b, f"a/{rel}", f"b/{rel}"):
                sys.stdout.write(line if line.endswith("\n") else line + "\n")
        return 0
    res = store.revert(args.turn, args.paths or None, force=args.force, undo=act == "undo")
    for rel in res["done"]:
        cli._out(f"{'戻し直した' if act == 'undo' else '戻した'}: {rel}")
    if res["conflicts"]:
        cli._out("あとで変わっているので触ってない（上書きするなら --force）:")
        for rel in res["conflicts"]:
            cli._out(f"  {rel}")
        return 1 if not res["done"] else 0
    if not res["done"]:
        cli._out("もうその中身になってる")
    return 0
