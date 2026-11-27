"""TTL 外部記憶同期 CLI（GitHub 個別リポジトリ / Google Drive 双方向・非破壊同期）。

使い方:
    python tools/memory_sync/ttl_memory_sync.py status
    python tools/memory_sync/ttl_memory_sync.py sync --char nanakiba_tasko --dry-run
    python tools/memory_sync/ttl_memory_sync.py pull --char hiro_personal
    python tools/memory_sync/ttl_memory_sync.py sync --char all
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Optional

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from gdrive_sync import sync_gdrive_character
from github_sync import sync_github_character


def default_ttl_home() -> Path:
    if os.environ.get("TTL_HOME"):
        return Path(os.environ["TTL_HOME"])
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "Tusk_ToxicLove"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Tusk_ToxicLove"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "Tusk_ToxicLove"


def default_config_path() -> Path:
    if os.environ.get("TTL_MEMORY_SYNC_CONFIG"):
        return Path(os.environ["TTL_MEMORY_SYNC_CONFIG"])
    return default_ttl_home() / "memory_sync.json"


def load_sync_config(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise FileNotFoundError(
            f"同期設定ファイルが見つかりません: {path}\n"
            f"見本 {HERE / 'targets.example.json'} をコピーして配置してください。"
        )
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("characters"), dict):
        raise ValueError(f"memory_sync.json の形式が不正です（characters オブジェクトが必要）: {path}")
    return data


def run_sync(
    *,
    mode: str,
    char_selector: str = "all",
    dry_run: bool = False,
    config_path: Optional[Path] = None,
    ttl_home: Optional[Path] = None,
) -> list[dict[str, Any]]:
    home = ttl_home or default_ttl_home()
    cfg_path = config_path or default_config_path()
    cfg = load_sync_config(cfg_path)
    chars_cfg: dict[str, Any] = cfg["characters"]

    if char_selector == "all":
        targets = list(chars_cfg.keys())
    else:
        if char_selector not in chars_cfg:
            raise KeyError(f"設定にキャラ '{char_selector}' がありません（登録済み: {', '.join(chars_cfg)}）")
        targets = [char_selector]

    results: list[dict[str, Any]] = []
    for cid in targets:
        c_cfg = dict(chars_cfg[cid] or {})
        if not c_cfg.get("enabled", True):
            results.append({"character_id": cid, "skipped": "disabled"})
            continue
        provider = str(c_cfg.get("provider") or "").lower()
        char_root = Path(c_cfg["local_root"]) if c_cfg.get("local_root") else (home / "characters" / cid)
        if not char_root.is_dir():
            raise FileNotFoundError(f"キャラフォルダが存在しません: {char_root}")

        if provider == "github":
            res = sync_github_character(char_id=cid, char_root=char_root, cfg=c_cfg, mode=mode, dry_run=dry_run)
        elif provider == "gdrive":
            res = sync_gdrive_character(char_id=cid, char_root=char_root, cfg=c_cfg, mode=mode, dry_run=dry_run)
        elif provider == "drive":
            # フォルダ（Drive のパソコン版など）は TTL 本体が送る（backend/ttl/memtargets.py）
            results.append({"character_id": cid, "skipped": "ttl_core"})
            continue
        else:
            raise ValueError(f"未対応の provider: {provider}（github / gdrive）")
        results.append(res)
    return results


def _print_human(results: list[dict[str, Any]]) -> None:
    for r in results:
        cid = r.get("character_id", "?")
        if r.get("skipped"):
            print(f"[{cid}] skipped ({r['skipped']})")
            continue
        prov = r.get("provider")
        tag = "DRY-RUN " if r.get("dry_run") else ""
        acts = r.get("actions") or []
        print(f"[{cid}] ({prov} / {tag}{r.get('mode')}) scanned={r.get('scanned')} actions={len(acts)}")
        for a in acts:
            label = a.get("path") or a.get("local_path") or a.get("drive_name")
            extra = {k: v for k, v in a.items() if k not in ("path", "local_path", "action")}
            print(f"  - {a.get('action')}: {label} {extra if extra else ''}")


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="TTL キャラ記憶の GitHub / Google Drive 非破壊同期")
    parser.add_argument("mode", choices=["status", "pull", "push", "sync"], help="実行モード")
    parser.add_argument("--char", default="all", help="対象キャラID（既定: all）")
    parser.add_argument("--dry-run", action="store_true", help="書き換えを行わず差分だけ確認")
    parser.add_argument("--config", type=Path, default=None, help="memory_sync.json のパス")
    parser.add_argument("--ttl-home", type=Path, default=None, help="TTL ユーザーデータフォルダ")
    parser.add_argument("--json", action="store_true", dest="as_json", help="JSON 形式で出力")
    args = parser.parse_args(argv)

    try:
        results = run_sync(
            mode=args.mode,
            char_selector=args.char,
            dry_run=args.dry_run,
            config_path=args.config,
            ttl_home=args.ttl_home,
        )
    except Exception as exc:
        if args.as_json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.as_json:
        print(json.dumps({"ok": True, "results": results}, ensure_ascii=False, indent=2))
    else:
        _print_human(results)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
