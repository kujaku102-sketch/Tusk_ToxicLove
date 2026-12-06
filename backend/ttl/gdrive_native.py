"""Google Drive（Google Docs / Markdown / JSON）のネイティブ非破壊記憶同期（標準ライブラリのみ）。

外部依存（google-api-python-client / google-auth）を増やさずに単体配布バイナリ（ttl-core.exe）
から直接動くよう、urllib + OAuth2 token.json（refresh_token 自動更新）で Drive API v3 REST を叩く。

memory_sync.json の既存 `provider: "gdrive"` 形式（tools/memory_sync/gdrive_sync.py と共通）をそのまま使う：
  - token_path: OAuth2 authorized_user JSON（省略時は環境変数 TTL_GDRIVE_TOKEN）
  - mappings: [{file_id, local_path, extra_local_sources?, kind?}]
    kind: "diary_union" | "doc_sync" | "pull_only" | "state_json"

原則：
  - 削除は絶対にしない（非破壊マージ＋更新前に .sync_backups/<日時>/ へ退避）。
  - token_path が存在しない環境ではネイティブ同期を試みず、呼び出し元で外部委譲へフォールバックする。
"""

from __future__ import annotations

import json
import os
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from . import errors, memmerge

GDOC_MIME = "application/vnd.google-apps.document"
FOLDER_MIME = "application/vnd.google-apps.folder"
DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"
DRIVE_UPLOAD_BASE = "https://www.googleapis.com/upload/drive/v3"
DEFAULT_TOKEN_URI = "https://oauth2.googleapis.com/token"
HTTP_TIMEOUT_SEC = 25


def resolve_token_path(target: dict[str, Any]) -> Optional[Path]:
    raw = str(target.get("token_path") or os.environ.get("TTL_GDRIVE_TOKEN") or "").strip()
    return Path(raw).expanduser() if raw else None


def folder_token_path(target: dict[str, Any]) -> Path:
    """フォルダ指定の Drive で使う token.json：送り先の token_path → TTL_GDRIVE_TOKEN →
    TTL_GDRIVE_CREDENTIALS_DIR/token.json → ~/.ttl_gateway/google/token.json（tools/gateways と同じ置き場）。"""
    p = resolve_token_path(target)
    if p is not None:
        return p
    d = str(os.environ.get("TTL_GDRIVE_CREDENTIALS_DIR") or "").strip()
    return (Path(d).expanduser() if d else Path.home() / ".ttl_gateway" / "google") / "token.json"


def can_sync_native(target: dict[str, Any]) -> bool:
    """ネイティブ Drive 同期が実行可能か（mappings があり、token.json がローカルに存在する）。"""
    if not isinstance(target, dict) or target.get("provider") != "gdrive":
        return False
    mappings = target.get("mappings")
    if not isinstance(mappings, list) or not mappings:
        return False
    tok = resolve_token_path(target)
    return tok is not None and tok.is_file()


def _parse_expiry(val: Any) -> float:
    if not val:
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    try:
        s = str(val).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0


class GDriveRestClient:
    """Google Drive API v3 の標準ライブラリ専用クライアント（テスト時は偽クライアントに差替可）。"""

    def __init__(self, token_path: Path, *, opener: Optional[Any] = None, timeout: float = HTTP_TIMEOUT_SEC):
        self.token_path = Path(token_path)
        self._opener = opener
        self.timeout = float(timeout)
        if not self.token_path.is_file():
            raise FileNotFoundError(f"gdrive_token_not_found:{self.token_path}")
        self._cred: dict[str, Any] = json.loads(self.token_path.read_text(encoding="utf-8"))

    def _http(self, req: urllib.request.Request) -> bytes:
        if self._opener is not None:
            return self._opener(req, self.timeout)
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            return resp.read()

    def _refresh_token(self) -> str:
        refresh = str(self._cred.get("refresh_token") or "").strip()
        cid = str(self._cred.get("client_id") or "").strip()
        csec = str(self._cred.get("client_secret") or "").strip()
        uri = str(self._cred.get("token_uri") or DEFAULT_TOKEN_URI).strip()
        if not (refresh and cid and csec):
            raise RuntimeError("gdrive_oauth_missing_refresh_fields")
        body = urllib.parse.urlencode({
            "grant_type": "refresh_token",
            "refresh_token": refresh,
            "client_id": cid,
            "client_secret": csec,
        }).encode("utf-8")
        req = urllib.request.Request(
            uri,
            data=body,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        raw = self._http(req)
        data = json.loads(raw.decode("utf-8"))
        access = str(data.get("access_token") or "").strip()
        if not access:
            raise RuntimeError("gdrive_oauth_no_access_token")
        expires_in = int(data.get("expires_in") or 3600)
        exp_iso = datetime.fromtimestamp(time.time() + max(60, expires_in - 30), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._cred["token"] = access
        self._cred["expiry"] = exp_iso
        try:
            tmp = self.token_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._cred, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.token_path)
        except OSError:
            pass  # 読み取り専用環境でもメモリ内の新トークンで続行する
        return access

    def _access_token(self, *, force_refresh: bool = False) -> str:
        token = str(self._cred.get("token") or self._cred.get("access_token") or "").strip()
        exp = _parse_expiry(self._cred.get("expiry"))
        if not force_refresh and token and (exp == 0.0 or exp > time.time() + 60):
            return token
        return self._refresh_token()

    def _authed(self, url: str, *, method: str = "GET", data: Optional[bytes] = None,
                content_type: Optional[str] = None) -> bytes:
        for attempt in range(2):
            tok = self._access_token(force_refresh=attempt > 0)
            headers = {"Authorization": f"Bearer {tok}"}
            if content_type:
                headers["Content-Type"] = content_type
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                return self._http(req)
            except urllib.error.HTTPError as exc:
                if exc.code == 401 and attempt == 0 and self._cred.get("refresh_token"):
                    continue
                detail = ""
                try:
                    detail = exc.read().decode("utf-8", errors="replace")[:200]
                except Exception:
                    pass
                raise RuntimeError(f"gdrive_http_{exc.code}:{detail or exc.reason}") from exc
        raise RuntimeError("gdrive_auth_failed")

    def get_meta(self, file_id: str) -> dict[str, Any]:
        fid = urllib.parse.quote(file_id, safe="")
        url = f"{DRIVE_API_BASE}/files/{fid}?fields=id,name,mimeType,modifiedTime&supportsAllDrives=true"
        raw = self._authed(url)
        return json.loads(raw.decode("utf-8"))

    def read_text(self, file_id: str, mime_type: str) -> str:
        fid = urllib.parse.quote(file_id, safe="")
        if mime_type == GDOC_MIME:
            try:
                url = f"{DRIVE_API_BASE}/files/{fid}/export?mimeType=text%2Fmarkdown"
                return self._authed(url).decode("utf-8", errors="replace")
            except RuntimeError:
                url = f"{DRIVE_API_BASE}/files/{fid}/export?mimeType=text%2Fplain"
                return self._authed(url).decode("utf-8", errors="replace")
        url = f"{DRIVE_API_BASE}/files/{fid}?alt=media"
        return self._authed(url).decode("utf-8", errors="replace")

    def write_text(self, file_id: str, mime_type: str, text: str) -> None:
        fid = urllib.parse.quote(file_id, safe="")
        upload_mime = "text/markdown" if mime_type == GDOC_MIME else (mime_type or "text/plain")
        url = f"{DRIVE_UPLOAD_BASE}/files/{fid}?uploadType=media"
        self._authed(url, method="PATCH", data=text.encode("utf-8"), content_type=f"{upload_mime}; charset=utf-8")


    # ---- フォルダ（URL で指定した Drive フォルダへ、GitHub と同じ形でファイルを並べる時に使う）

    def list_children(self, folder_id: str) -> list[dict[str, Any]]:
        q = urllib.parse.quote(f"'{folder_id}' in parents and trashed=false", safe="")
        out: list[dict[str, Any]] = []
        token = ""
        while True:
            url = (f"{DRIVE_API_BASE}/files?q={q}&pageSize=1000&supportsAllDrives=true&includeItemsFromAllDrives=true"
                   f"&fields=nextPageToken,files(id,name,mimeType,md5Checksum)")
            if token:
                url += "&pageToken=" + urllib.parse.quote(token, safe="")
            data = json.loads(self._authed(url).decode("utf-8"))
            out += [f for f in data.get("files") or [] if isinstance(f, dict)]
            token = str(data.get("nextPageToken") or "")
            if not token:
                return out

    def read_bytes(self, file_id: str) -> bytes:
        fid = urllib.parse.quote(file_id, safe="")
        return self._authed(f"{DRIVE_API_BASE}/files/{fid}?alt=media&supportsAllDrives=true")

    def create(self, name: str, parent: str, *, folder: bool = False, text: Optional[str] = None) -> str:
        meta: dict[str, Any] = {"name": name, "parents": [parent]}
        if folder:
            meta["mimeType"] = FOLDER_MIME
            raw = self._authed(f"{DRIVE_API_BASE}/files?supportsAllDrives=true&fields=id", method="POST",
                               data=json.dumps(meta).encode("utf-8"), content_type="application/json; charset=utf-8")
            return str(json.loads(raw.decode("utf-8"))["id"])
        boundary = "ttl" + os.urandom(8).hex()
        body = (f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(meta)}\r\n"
                f"--{boundary}\r\nContent-Type: text/plain; charset=UTF-8\r\n\r\n").encode("utf-8") + \
            (text or "").encode("utf-8") + f"\r\n--{boundary}--\r\n".encode("utf-8")
        raw = self._authed(f"{DRIVE_UPLOAD_BASE}/files?uploadType=multipart&supportsAllDrives=true&fields=id",
                           method="POST", data=body, content_type=f"multipart/related; boundary={boundary}")
        return str(json.loads(raw.decode("utf-8"))["id"])


def _safe_local(char_root: Path, rel: str) -> Optional[Path]:
    rel_clean = rel.replace("\\", "/").strip("/")
    if not rel_clean or ".." in rel_clean.split("/"):
        return None
    full = (char_root / rel_clean).resolve()
    try:
        full.relative_to(char_root.resolve())
    except ValueError:
        return None
    return full


def _backup_local(char_root: Path, rel: str, stamp: str) -> None:
    src = _safe_local(char_root, rel)
    if src is None or not src.is_file():
        return
    dst = char_root / ".sync_backups" / stamp / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _norm(text: str) -> str:
    return memmerge.normalize_newlines(text).strip()


def sync_gdrive_target(
    char_root: Path,
    target: dict[str, Any],
    *,
    client: Optional[Any] = None,
    who: str = "",
) -> dict[str, Any]:
    """memtargets.sync_character と同じ結果形式で Google Drive マッピングを非破壊同期する。"""
    tok = resolve_token_path(target)
    if client is None:
        if tok is None or not tok.is_file():
            raise errors.TTLError("F622", "memtargets", "gdrive", "token_not_found")
        try:
            client = GDriveRestClient(tok)
        except Exception as exc:
            raise errors.TTLError("F622", "memtargets", "gdrive", f"auth:{exc}") from exc

    mappings = list(target.get("mappings") or [])
    stamp = time.strftime("%Y%m%d-%H%M%S")
    pulled: list[str] = []
    pushed: list[str] = []
    kept: list[str] = []

    for item in mappings:
        if not isinstance(item, dict):
            continue
        file_id = str(item.get("file_id") or "").strip()
        local_rel = str(item.get("local_path") or "").strip().replace("\\", "/")
        sync_kind = str(item.get("kind") or "doc_sync").strip()
        extra_locals = [str(p).strip().replace("\\", "/") for p in (item.get("extra_local_sources") or []) if str(p).strip()]
        if not file_id or not local_rel:
            continue
        local_path = _safe_local(char_root, local_rel)
        if local_path is None:
            continue

        try:
            meta = client.get_meta(file_id)
            mime = str(meta.get("mimeType") or "text/plain")
            r_text = client.read_text(file_id, mime)
        except Exception as exc:
            raise errors.TTLError("F622", "memtargets", "gdrive", f"{who or char_root.name}:{local_rel}:{exc}") from exc

        l_text = local_path.read_text(encoding="utf-8", errors="replace") if local_path.is_file() else ""
        extra_texts = []
        for ep in extra_locals:
            ep_path = _safe_local(char_root, ep)
            if ep_path is not None and ep_path.is_file():
                extra_texts.append(ep_path.read_text(encoding="utf-8", errors="replace"))

        if sync_kind == "diary_union":
            merged_text, _ = memmerge.merge_markdown_diary(r_text, l_text, extra_incoming_texts=extra_texts)
            if _norm(merged_text) != _norm(l_text):
                _backup_local(char_root, local_rel, stamp)
                local_path.parent.mkdir(parents=True, exist_ok=True)
                local_path.write_text(merged_text, encoding="utf-8")
                pulled.append(local_rel)
            if _norm(merged_text) != _norm(r_text):
                try:
                    client.write_text(file_id, mime, merged_text)
                except Exception as exc:
                    raise errors.TTLError("F622", "memtargets", "gdrive_push", f"{local_rel}:{exc}") from exc
                pushed.append(local_rel)
            continue

        if sync_kind == "state_json":
            try:
                l_obj = json.loads(l_text) if l_text.strip() else {}
                r_obj = json.loads(r_text) if r_text.strip() else {}
                merged_obj, _ = memmerge.merge_state_json(l_obj, r_obj)
                merged_str = json.dumps(merged_obj, ensure_ascii=False, indent=2) + "\n"
                if merged_obj != l_obj:
                    _backup_local(char_root, local_rel, stamp)
                    local_path.parent.mkdir(parents=True, exist_ok=True)
                    local_path.write_text(merged_str, encoding="utf-8")
                    pulled.append(local_rel)
                if merged_obj != r_obj:
                    client.write_text(file_id, mime, merged_str)
                    pushed.append(local_rel)
            except (json.JSONDecodeError, Exception):
                kept.append(local_rel)
            continue

        if _norm(l_text) == _norm(r_text):
            continue

        # 長い方を採るのはやめる（片方にしかない行が落ちる）。pull_only 以外は両方の行を残して合わせる
        merged = r_text if sync_kind == "pull_only" else memmerge.merge_text(l_text, r_text)
        if _norm(merged) != _norm(l_text):
            _backup_local(char_root, local_rel, stamp)
            local_path.parent.mkdir(parents=True, exist_ok=True)
            local_path.write_text(merged, encoding="utf-8")
            pulled.append(local_rel)
        if sync_kind != "pull_only" and _norm(merged) != _norm(r_text):
            try:
                client.write_text(file_id, mime, merged)
            except Exception as exc:
                raise errors.TTLError("F622", "memtargets", "gdrive_push", f"{local_rel}:{exc}") from exc
            pushed.append(local_rel)

    res: dict[str, Any] = {"pulled": pulled, "pushed": pushed, "kept": kept, "conflicts": []}
    if pulled and pushed:
        res["result"] = "merged"
    elif pushed:
        res["result"] = "pushed"
    elif pulled:
        res["result"] = "pulled"
    else:
        res["result"] = "up_to_date"
    return res
