"""CUI コマンド：記憶同期（memory）・しおり引き当て確認（hints）。"""

from __future__ import annotations

import argparse
import time
from typing import Any

from .. import errors
from ..paths import Paths

SYNC_WORD = {
    "pushed": "送った", "pulled": "取り込んだ", "merged": "合わせた（取り込み＋送り）",
    "up_to_date": "もう同じ", "local": "同期先なし（手元だけ）", "external": "外部ツールの担当",
}


def _memory_key(name: str) -> tuple[str, str]:
    return ("group", name[5:]) if name.startswith("room:") else ("character", name)


def cmd_hints(args: argparse.Namespace) -> int:
    from .. import cli, keys
    from ..settings import Settings
    from ..toxic_pipes import SemanticIndex, ToxicPipes, make_embedder

    paths = Paths.resolve()
    keys.load_into_env(paths.user_data)
    root = paths.characters / args.char
    if not (root / "character.json").is_file():
        cli._out(errors.minor_line("M040", "cli", "hints", args.char, "not_found"))
        return 1
    cfg = dict(Settings(paths.settings_file).get("memory.semantic", {}) or {})
    if args.backend:
        cfg["backend"] = args.backend
    emb, code, why = make_embedder(cfg, cache_dir=paths.runtime / "models")
    if code:
        cli._out(errors.minor_line(code, "cli", "hints", str(cfg.get("backend")), why))
    idx = None
    if emb is not None:
        t = time.time()
        idx = SemanticIndex(
            root, emb, cache_dir=paths.runtime / "embeddings" / args.char,
            min_score=cfg.get("min_score"), min_chars=int(cfg.get("min_chars") or 4),
            on_issue=lambda c, d: cli._out(errors.minor_line(c, "cli", "hints", args.char, d)),
            background=False,
        )
        cli._out(f"意味検索: {emb.name}（閾値 {idx.min_score}、索引 {time.time() - t:.1f}秒）")
    else:
        cli._out(f"意味検索: なし（{why}）")
    pipes = ToxicPipes(root, semantic=idx, denied_scopes=set() if args.private else {"PRIVATE_CORE"})
    t = time.time()
    found = pipes.find_bookmark_hints(args.text)
    cli._out(f"{len(found)}件（{time.time() - t:.2f}秒）")
    for n, h in enumerate(found, start=1):
        cli._out(h.format_line(n))
    return 0


def cmd_memory(args: argparse.Namespace) -> int:
    from .. import cli, memgit

    paths = Paths.resolve()
    paths.ensure()
    root = paths.characters
    if args.action == "status":
        st = cli._core("memory.status")
        cli._out(f"設定: {st['config']}")
        rows = [(c["character_id"], c) for c in st["chars"]] + [(f"room:{g['room_id']}", g) for g in st["groups"]]
        for name, r in rows:
            last = r.get("last") or {}
            tail = f"  ×{last['error']}" if last.get("error") else (
                f"  {SYNC_WORD.get(last.get('result'), '')}" if last else ""
            )
            cli._out(f"  {name}: {r['label'] or '—'}{tail}")
        if st.get("legacy_remote"):
            cli._out(f"  前の版の TTL 全体の送り先（もう使わない）: {st['legacy_remote']}")
        return 0
    if args.action == "target":
        if not args.char or not args.value:
            cli._out("ttl memory target <キャラID | room:<グループID>> <GitHub リポか Drive フォルダの URL> [-y]")
            cli._out("ttl memory target <キャラID | room:<グループID>> github <owner/リポ> [--branch main]")
            cli._out("ttl memory target <キャラID | room:<グループID>> drive <フォルダ>")
            cli._out("ttl memory target <キャラID | room:<グループID>> none")
            return 2
        scope, key = _memory_key(args.char)
        target = None
        if args.value not in ("none", "github", "drive", "gdrive"):  # URL を貼った：確かめてから紐づける
            chk = cli._core("memory.target_check", {"scope": scope, "id": key, "url": args.value})
            if chk.get("error"):
                cli._out(f"{args.char}: ×{chk['error']}")
                return 1
            target = chk["target"]
            n = chk.get("files")
            cli._out(f"{args.char} → {chk['label']}" + (f"（向こうに {n} 件）" if n else ""))
            if chk.get("replaces"):
                cli._out(f"  いま: {chk['replaces']}")
            if not getattr(args, "yes", False):
                try:
                    ok = input("紐づける？ [y/N]: ").strip().lower() in ("y", "yes")
                except EOFError:
                    ok = False
                if not ok:
                    cli._out("キャンセル")
                    return 1
        elif args.value != "none":
            if not args.where:
                cli._out(errors.minor_line("M040", "cli", "memory_target", args.char, "no_repo_or_path"))
                return 2
            target = {"provider": args.value, "repo": args.where, "path": args.where}
            if args.branch:
                target["branch"] = args.branch
        res = cli._core("memory.target", {"scope": scope, "id": key, "target": target})
        if not res.get("target"):
            cli._out(f"{args.char}: 同期先なし（手元だけ）")
            return 0
        cli._out(f"{args.char}: {res['label']}")
        if res.get("error"):
            cli._out(f"  ×{res['error']}")
            return 1
        cli._out(f"  {SYNC_WORD.get((res.get('result') or {}).get('result'), '')}")
        return 0
    if args.action == "sync":
        cargs: dict[str, Any] = {}
        if args.char:
            scope, key = _memory_key(args.char)
            cargs = {"scope": scope, "id": key}
        res = cli._core("memory.sync", cargs)["result"]
        rows = [(args.char, res)] if args.char else \
            [(k, v) for k, v in res["characters"].items()] + [(f"room:{k}", v) for k, v in res["groups"].items()]
        if not rows:
            cli._out("同期先のあるキャラ・グループが無い（ttl memory target で決める）")
        for name, r in rows:
            line = f"  {name}: {SYNC_WORD.get(r['result'], r['result'])}"
            if r.get("kept"):
                line += f"  手元のまま: {', '.join(r['kept'])}"
            cli._out(line)
        return 0
    if args.action == "conflicts":
        rows = cli._core("memory.conflicts")
        if not rows:
            cli._out("記憶のぶつかりは無い")
        for r in rows or []:
            cli._out(f"  {r.get('character_id')}: {r.get('path')}")
        return 0
    if args.action == "resolve":
        if not args.char or not args.value or not args.pick:
            cli._out("ttl memory resolve <キャラ> <パス> --pick ours|theirs|merged|base")
            return 2
        res = cli._core("memory.resolve", {"character_id": args.char, "path": args.value, "pick": args.pick})
        cli._out(f"直した: {args.char} {args.value}（{args.pick}）" + ("" if res.get("committed") else "  ※コミットは無し"))
        return 0
    if args.action == "git":
        if not args.char or args.value not in ("on", "off"):
            cli._out("ttl memory git <キャラID> on|off")
            return 2
        root_c = root / args.char
        if not (root_c / "character.json").is_file():
            cli._out(errors.minor_line("M040", "cli", "memory_git", args.char, "not_found"))
            return 1
        memgit.set_on(root_c, args.value == "on")
        if args.value == "on" and memgit.available():
            memgit.ensure_repo(root_c)
        cli._out(f"{args.char}: 裏の git {args.value.upper()}")
        return 0
    return 2
