"""Google Drive（Google Docs / Markdown / JSON）↔ TTL キャラ記憶フォルダの非破壊同期（例: 篠澤広 HIRO）。

- Google Docs（application/vnd.google-apps.document）は text/markdown でのエクスポート・更新に対応。
- diary_union モードでは、Drive 側の diary_log と TTL ローカル側のメイン日記＋追加日記（people/<相手>/diary_log.md）を
  見出し単位で非破壊ユニオンマージする（どちらの記憶も絶対に消さない）。
- 更新前には必ずローカルの .sync_backups/<日時>/ へバックアップを取る。
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Optional

from merge_engine import merge_markdown_diary, merge_state_json, merge_text, normalize_newlines

GDOC_MIME = "application/vnd.google-apps.document"


class DriveClient:
    """Google Drive API v3 の薄いラッパー（テスト時は偽クライアントへ差し替え可能）。"""

    def __init__(self, token_path: Path):
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        if not token_path.is_file():
            raise FileNotFoundError(f"Google Drive token.json が見つからない: {token_path}")
        creds = Credentials.from_authorized_user_file(str(token_path))
        self.svc = build("drive", "v3", credentials=creds)

    def get_meta(self, file_id: str) -> dict[str, Any]:
        return self.svc.files().get(fileId=file_id, fields="id,name,mimeType,modifiedTime").execute()

    def read_text(self, file_id: str, mime_type: str) -> str:
        if mime_type == GDOC_MIME:
            try:
                raw = self.svc.files().export(fileId=file_id, mimeType="text/markdown").execute()
            except Exception:
                raw = self.svc.files().export(fileId=file_id, mimeType="text/plain").execute()
        else:
            raw = self.svc.files().get_media(fileId=file_id).execute()
        return raw.decode("utf-8", errors="replace") if isinstance(raw, (bytes, bytearray)) else str(raw)

    def write_text(self, file_id: str, mime_type: str, text: str) -> None:
        from googleapiclient.http import MediaInMemoryUpload

        upload_mime = "text/markdown" if mime_type == GDOC_MIME else (mime_type or "text/plain")
        media = MediaInMemoryUpload(text.encode("utf-8"), mimetype=upload_mime, resumable=False)
        self.svc.files().update(fileId=file_id, media_body=media).execute()


def _backup_local(char_root: Path, rel_posix: str, stamp: str) -> None:
    src = char_root / rel_posix
    if not src.is_file():
        return
    dst = char_root / ".sync_backups" / stamp / rel_posix
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _default_user_data() -> Path:
    """TTL のユーザーデータ置き場（ttl_memory_sync.default_ttl_home と同じ決め方。PC 固有の絶対パスは持たない）。"""
    if os.environ.get("TTL_HOME"):
        return Path(os.environ["TTL_HOME"])
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "Tusk_ToxicLove"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "Tusk_ToxicLove"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "Tusk_ToxicLove"


def resolve_token_path(cfg: dict[str, Any]) -> Path:
    """token.json の場所：設定の token_path → 環境変数 TTL_GDRIVE_TOKEN → <ユーザーデータ>/google/token.json。"""
    raw = str(cfg.get("token_path") or os.environ.get("TTL_GDRIVE_TOKEN") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return _default_user_data() / "google" / "token.json"


def _safe_local(char_root: Path, local_rel: str) -> Optional[Path]:
    """mappings の local_path をキャラフォルダの中に限る。絶対パス・ドライブ指定・'..' で外へ出るものは None。"""
    raw = local_rel.replace("\\", "/").strip()
    if not raw or raw.startswith("/") or ":" in raw or ".." in raw.split("/"):
        return None
    root = char_root.resolve()
    p = (root / raw).resolve()
    if p == root or root not in p.parents:
        return None
    return p


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def sync_gdrive_character(
    *,
    char_id: str,
    char_root: Path,
    cfg: dict[str, Any],
    mode: str = "sync",  # "status" | "pull" | "push" | "sync"
    dry_run: bool = False,
    client: Optional[Any] = None,
) -> dict[str, Any]:
    drv = client if client is not None else DriveClient(resolve_token_path(cfg))
    mappings = list(cfg.get("mappings") or [])
    stamp = time.strftime("%Y%m%d-%H%M%S")
    actions: list[dict[str, Any]] = []

    for item in mappings:
        file_id = str(item.get("file_id") or "").strip()
        local_rel = str(item.get("local_path") or "").strip()
        sync_kind = str(item.get("kind") or "doc_sync").strip()  # diary_union | doc_sync | pull_only | state_json
        extra_locals = [str(p).strip() for p in (item.get("extra_local_sources") or []) if str(p).strip()]
        if not file_id or not local_rel:
            continue

        local_path = _safe_local(char_root, local_rel)
        if local_path is None:
            actions.append({"local_path": local_rel, "file_id": file_id, "action": "skip_unsafe_local_path"})
            continue
        extra_paths = [p for p in (_safe_local(char_root, ep) for ep in extra_locals) if p is not None]

        meta = drv.get_meta(file_id)
        mime = str(meta.get("mimeType") or "text/plain")
        r_name = str(meta.get("name") or file_id)
        r_text = drv.read_text(file_id, mime)

        l_text = local_path.read_text(encoding="utf-8", errors="replace") if local_path.is_file() else ""
        extra_texts = [
            ep.read_text(encoding="utf-8", errors="replace")
            for ep in extra_paths
            if ep.is_file()
        ]

        if mode == "status":
            diff = normalize_newlines(l_text).strip() != normalize_newlines(r_text).strip()
            actions.append({
                "local_path": local_rel,
                "drive_name": r_name,
                "file_id": file_id,
                "kind": sync_kind,
                "local_chars": len(l_text),
                "remote_chars": len(r_text),
                "extra_sources": len(extra_texts),
                "action": "diff" if diff or extra_texts else "in_sync",
            })
            continue

        if sync_kind == "diary_union":
            # Drive を正本ベースにローカルのメイン日記＋追加日記（TTL蒸留分）を非破壊ユニオン
            merged_text, st = merge_markdown_diary(r_text, l_text, extra_incoming_texts=extra_texts)
            need_local = normalize_newlines(merged_text).strip() != normalize_newlines(l_text).strip()
            need_remote = normalize_newlines(merged_text).strip() != normalize_newlines(r_text).strip()

            if mode in ("pull", "sync") and need_local:
                if not dry_run:
                    _backup_local(char_root, local_rel, stamp)
                    _atomic_write(local_path, merged_text)
                actions.append({
                    "local_path": local_rel,
                    "drive_name": r_name,
                    "action": "pull_merge_diary",
                    "local_chars_before": len(l_text),
                    "merged_chars": len(merged_text),
                    "total_sections": st.get("total_sections"),
                })

            if mode in ("push", "sync") and need_remote:
                if not dry_run:
                    drv.write_text(file_id, mime, merged_text)
                actions.append({
                    "local_path": local_rel,
                    "drive_name": r_name,
                    "action": "push_merge_diary",
                    "remote_chars_before": len(r_text),
                    "merged_chars": len(merged_text),
                    "added_to_remote": st.get("added_sections", 0),
                })
            continue

        if sync_kind == "state_json":
            try:
                l_obj = json.loads(l_text) if l_text.strip() else {}
                r_obj = json.loads(r_text) if r_text.strip() else {}
                if not (isinstance(l_obj, dict) and isinstance(r_obj, dict)):
                    raise json.JSONDecodeError("state.json is not an object", l_text if not isinstance(l_obj, dict) else r_text, 0)
                merged_obj, _ = merge_state_json(l_obj, r_obj)
                merged_str = json.dumps(merged_obj, ensure_ascii=False, indent=2) + "\n"
                if mode in ("pull", "sync") and merged_obj != l_obj:
                    if not dry_run:
                        _backup_local(char_root, local_rel, stamp)
                        _atomic_write(local_path, merged_str)
                    actions.append({"local_path": local_rel, "drive_name": r_name, "action": "pull_merge_state"})
                if mode in ("push", "sync") and merged_obj != r_obj:
                    if not dry_run:
                        drv.write_text(file_id, mime, merged_str)
                    actions.append({"local_path": local_rel, "drive_name": r_name, "action": "push_merge_state"})
            except json.JSONDecodeError:
                actions.append({"local_path": local_rel, "drive_name": r_name, "action": "skip_invalid_json"})
            continue

        # doc_sync / pull_only
        same = normalize_newlines(l_text).strip() == normalize_newlines(r_text).strip()
        if same:
            continue
        if sync_kind == "pull_only" or mode == "pull":
            if mode != "push":
                if not dry_run:
                    _backup_local(char_root, local_rel, stamp)
                    _atomic_write(local_path, r_text)
                actions.append({"local_path": local_rel, "drive_name": r_name, "action": "pull_doc", "chars": len(r_text)})
        elif mode == "push":
            if not dry_run:
                drv.write_text(file_id, mime, l_text)
            actions.append({"local_path": local_rel, "drive_name": r_name, "action": "push_doc", "chars": len(l_text)})
        else:
            # sync: 「長い方を採る」と手元にしかない行が落ちる（同じ長さの時の向き先も本体と違っていた）。
            # 本体（memtargets.merge_file）と同じく、行単位で両方を残して両側へ書く
            merged_text = merge_text(l_text, r_text)
            need_local = normalize_newlines(merged_text).strip() != normalize_newlines(l_text).strip()
            need_remote = normalize_newlines(merged_text).strip() != normalize_newlines(r_text).strip()
            if need_local:
                if not dry_run:
                    _backup_local(char_root, local_rel, stamp)
                    _atomic_write(local_path, merged_text)
                actions.append({"local_path": local_rel, "drive_name": r_name, "action": "sync_pull_doc", "chars": len(merged_text)})
            if need_remote:
                if not dry_run:
                    drv.write_text(file_id, mime, merged_text)
                actions.append({"local_path": local_rel, "drive_name": r_name, "action": "sync_push_doc", "chars": len(merged_text)})

    return {
        "character_id": char_id,
        "provider": "gdrive",
        "folder_id": cfg.get("folder_id"),
        "mode": mode,
        "dry_run": dry_run,
        "scanned": len(mappings),
        "actions": actions,
    }
