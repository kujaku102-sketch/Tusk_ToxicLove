"""TTL 用 Google Drive 限定ゲートウェイ（許可フォルダID固定・削除/共有変更禁止）。

許可アクション：
* list     : 許可フォルダ配下のファイル一覧（読み取り専用）
* search   : 許可フォルダ配下の名前検索（読み取り専用）
* download : 許可フォルダ配下のファイルを inbox_dir 内へ安全に保存
* upload   : 指定ファイルを許可フォルダへアップロード（policy.gdrive.allow_upload=true 必須）

delete / trash / permissions（公開・共有変更）は設計上そもそも実装しない。
"""

from __future__ import annotations

import argparse
import io
import json
import re
from pathlib import Path
from typing import Any, Optional, Protocol

from .common import GatewayPolicyError, append_audit, load_policy, redact_text, safe_subpath


def credentials_dir(cfg: dict[str, Any]) -> Path:
    """Google の資格情報フォルダ。設定 gdrive.credentials_dir → 環境変数 TTL_GDRIVE_CREDENTIALS_DIR → ~/.ttl_gateway/google。"""
    import os

    raw = str(cfg.get("credentials_dir") or os.environ.get("TTL_GDRIVE_CREDENTIALS_DIR") or "").strip()
    return Path(raw).expanduser() if raw else Path.home() / ".ttl_gateway" / "google"

FOLDER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")


class DriveClient(Protocol):
    def list_files(self, folder_id: str, *, query: str = "", limit: int = 30) -> list[dict[str, Any]]: ...
    def get_file_meta(self, file_id: str) -> dict[str, Any]: ...
    def download_bytes(self, file_id: str) -> bytes: ...
    def upload_file(self, folder_id: str, src_path: Path, name: str) -> dict[str, Any]: ...


class GoogleDriveClient:
    """<資格情報フォルダ>/token.json を使う実クライアント（TTL本体には非可視）。"""

    def __init__(self, credentials_dir: Path):
        from google.oauth2.credentials import Credentials
        from googleapiclient.discovery import build

        token_path = credentials_dir / "token.json"
        if not token_path.is_file():
            raise GatewayPolicyError(f"gdrive_token_missing:{token_path.name}")
        creds = Credentials.from_authorized_user_file(str(token_path))
        self._service = build("drive", "v3", credentials=creds, cache_discovery=False)

    def list_files(self, folder_id: str, *, query: str = "", limit: int = 30) -> list[dict[str, Any]]:
        q_parts = [f"'{folder_id}' in parents", "trashed = false"]
        if query:
            safe_q = query.replace("\\", "\\\\").replace("'", "\\'")
            q_parts.append(f"name contains '{safe_q}'")
        resp = (
            self._service.files()
            .list(
                q=" and ".join(q_parts),
                pageSize=limit,
                fields="files(id, name, mimeType, modifiedTime, size, parents)",
            )
            .execute()
        )
        return list(resp.get("files") or [])

    def get_file_meta(self, file_id: str) -> dict[str, Any]:
        return (
            self._service.files()
            .get(fileId=file_id, fields="id, name, mimeType, parents, trashed")
            .execute()
        )

    def download_bytes(self, file_id: str) -> bytes:
        from googleapiclient.http import MediaIoBaseDownload

        req = self._service.files().get_media(fileId=file_id)
        buf = io.BytesIO()
        downloader = MediaIoBaseDownload(buf, req)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        return buf.getvalue()

    def upload_file(self, folder_id: str, src_path: Path, name: str) -> dict[str, Any]:
        from googleapiclient.http import MediaFileUpload

        media = MediaFileUpload(str(src_path), resumable=True)
        return (
            self._service.files()
            .create(body={"name": name, "parents": [folder_id]}, media_body=media, fields="id, name, webViewLink")
            .execute()
        )


def _check_folder(folder_id: str, cfg: dict[str, Any]) -> str:
    if not FOLDER_ID_RE.fullmatch(folder_id or ""):
        raise GatewayPolicyError(f"invalid_folder_id:{folder_id}")
    allowed = {str(x).strip() for x in (cfg.get("allowed_folder_ids") or []) if str(x).strip()}
    if folder_id not in allowed:
        raise GatewayPolicyError(f"folder_not_allowed:{folder_id}")
    return folder_id


def execute_gdrive_action(
    policy: dict[str, Any],
    action: str,
    *,
    folder_id: str,
    query: str = "",
    limit: int = 30,
    file_id: str = "",
    dest: str = "",
    src: str = "",
    workspace_root: Optional[Path] = None,
    client: Optional[DriveClient] = None,
) -> dict[str, Any]:
    cfg = dict(policy.get("gdrive") or {})
    audit = policy.get("audit_log")
    ws = (workspace_root or Path.cwd()).resolve()
    try:
        fid = _check_folder(folder_id, cfg)
        drv = client or GoogleDriveClient(credentials_dir(cfg))
        lim = max(1, min(100, int(limit)))

        if action == "list":
            files = drv.list_files(fid, limit=lim)
            append_audit(audit, gateway="gdrive", action=action, target=fid, ok=True, detail=f"count={len(files)}")
            return {"ok": True, "action": action, "folder_id": fid, "files": files}

        if action == "search":
            if not query.strip():
                raise GatewayPolicyError("query_required")
            files = drv.list_files(fid, query=query.strip(), limit=lim)
            append_audit(audit, gateway="gdrive", action=action, target=fid, ok=True, detail=f"count={len(files)}")
            return {"ok": True, "action": action, "folder_id": fid, "files": files}

        if action == "download":
            if not FOLDER_ID_RE.fullmatch(file_id or ""):
                raise GatewayPolicyError(f"invalid_file_id:{file_id}")
            meta = drv.get_file_meta(file_id)
            parents = set(meta.get("parents") or [])
            if fid not in parents:
                raise GatewayPolicyError(f"file_outside_allowed_folder:{file_id}")
            inbox_rel = str(cfg.get("inbox_dir") or "inbox")
            inbox_root = safe_subpath(ws, inbox_rel)
            inbox_root.mkdir(parents=True, exist_ok=True)
            rel_name = dest or Path(str(meta.get("name") or f"{file_id}.bin")).name
            out_path = safe_subpath(inbox_root, rel_name)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            data = drv.download_bytes(file_id)
            out_path.write_bytes(data)
            rel_out = out_path.relative_to(ws).as_posix()
            append_audit(audit, gateway="gdrive", action=action, target=file_id, ok=True, detail=f"saved={rel_out}")
            return {"ok": True, "action": action, "file_id": file_id, "saved": rel_out, "bytes": len(data)}

        if action == "upload":
            if not cfg.get("allow_upload"):
                raise GatewayPolicyError("gdrive_upload_disabled_by_policy")
            src_path = safe_subpath(ws, src)
            if not src_path.is_file():
                raise GatewayPolicyError(f"source_file_not_found:{src}")
            uploaded = drv.upload_file(fid, src_path, src_path.name)
            append_audit(audit, gateway="gdrive", action=action, target=fid, ok=True, detail=f"name={src_path.name}")
            return {"ok": True, "action": action, "folder_id": fid, "file": uploaded}

        raise GatewayPolicyError(f"action_not_allowed:{action}")
    except GatewayPolicyError as exc:
        append_audit(audit, gateway="gdrive", action=action, target=folder_id or "-", ok=False, detail=str(exc))
        raise
    except Exception as exc:
        detail = redact_text(repr(exc))
        append_audit(audit, gateway="gdrive", action=action, target=folder_id or "-", ok=False, detail=detail)
        return {"ok": False, "action": action, "folder_id": folder_id, "error": detail}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="TTL isolated Google Drive gateway")
    parser.add_argument("action", choices=["list", "search", "download", "upload"])
    parser.add_argument("--folder", required=True)
    parser.add_argument("--query", default="")
    parser.add_argument("--limit", type=int, default=30)
    parser.add_argument("--file-id", default="")
    parser.add_argument("--dest", default="")
    parser.add_argument("--src", default="")
    args = parser.parse_args(argv)
    try:
        policy = load_policy()
        res = execute_gdrive_action(
            policy,
            args.action,
            folder_id=args.folder,
            query=args.query,
            limit=args.limit,
            file_id=args.file_id,
            dest=args.dest,
            src=args.src,
        )
    except GatewayPolicyError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
