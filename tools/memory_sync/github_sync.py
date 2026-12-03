"""GitHub リポジトリ ↔ TTL キャラ記憶フォルダのパス限定非破壊同期（例: Nanakiba-Tasko）。

- gh CLI 認証（`gh api`）を利用するため、トークンをファイルに持たない。
- 既定では Private リポジトリのみ許可（Public リポや配布リポ Tusk_ToxicLove は拒否）。
- 指定された記憶パス（long_term_memory/, focus_cache/current_focus.md 等）のみ同期し、
  リポ側の開発資産（scripts/, 3d/ 等）や TTL 側の sessions/ は一切触らない。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Optional

from merge_engine import merge_markdown_diary, merge_state_json, merge_text, normalize_newlines

DISTRIBUTION_REPOS = {"tusk_toxiclove"}

DEFAULT_INCLUDE_PREFIXES = [
    "long_term_memory/",
]
DEFAULT_INCLUDE_FILES = [
    "focus_cache/current_focus.md",
    "focus_cache/landmine.md",
    "focus_cache/state.json",
    "focus_cache/associative_routes.json",
]
FORBIDDEN_PREFIXES = (
    "focus_cache/sessions/",
    ".git/",
    ".sync_backups/",
)


def _default_gh_api(endpoint: str, *, method: str = "GET", body: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    cmd = ["gh", "api", endpoint]
    if method != "GET":
        cmd += ["-X", method]
    stdin_text = None
    if body is not None:
        cmd += ["--input", "-"]
        stdin_text = json.dumps(body, ensure_ascii=False)
    res = subprocess.run(
        cmd,
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if res.returncode != 0:
        raise RuntimeError(f"gh api {method} {endpoint} failed: {(res.stderr or res.stdout).strip()[:300]}")
    return json.loads(res.stdout or "{}")


def _git_blob_sha(data: bytes) -> str:
    header = f"blob {len(data)}\0".encode("utf-8")
    return hashlib.sha1(header + data).hexdigest()


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _is_in_scope(rel_posix: str, prefixes: list[str], files: list[str]) -> bool:
    norm = rel_posix.strip("/")
    if ".." in norm.replace("\\", "/").split("/") or ":" in norm or rel_posix.startswith("/"):
        return False  # キャラフォルダの外へ出るパス（リモートのツリーに混ざっていても書かない）
    if any(norm.startswith(fp) for fp in FORBIDDEN_PREFIXES):
        return False
    if norm in files:
        return True
    return any(norm.startswith(p) for p in prefixes)


def _backup_local(char_root: Path, rel_posix: str, stamp: str) -> None:
    src = char_root / rel_posix
    if not src.is_file():
        return
    dst = char_root / ".sync_backups" / stamp / rel_posix
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _is_diary_file(rel_posix: str) -> bool:
    name = Path(rel_posix).name.lower()
    return "diary_log" in name and name.endswith(".md")


def _is_state_json(rel_posix: str) -> bool:
    return rel_posix.replace("\\", "/") == "focus_cache/state.json"


def sync_github_character(
    *,
    char_id: str,
    char_root: Path,
    cfg: dict[str, Any],
    mode: str = "sync",  # "status" | "pull" | "push" | "sync"
    dry_run: bool = False,
    gh_api: Callable[..., dict[str, Any]] = _default_gh_api,
) -> dict[str, Any]:
    repo = str(cfg.get("repo") or "").strip()
    if "/" not in repo:
        raise ValueError(f"invalid github repo: {repo}")
    owner, repo_name = repo.split("/", 1)
    if repo_name.lower() in DISTRIBUTION_REPOS:
        raise ValueError(f"refused distribution repo: {repo}")

    branch = str(cfg.get("branch") or "main").strip()
    allow_public = bool(cfg.get("allow_public", False))
    prefixes = list(cfg.get("include_prefixes") or DEFAULT_INCLUDE_PREFIXES)
    inc_files = list(cfg.get("include_files") or DEFAULT_INCLUDE_FILES)
    exclude_files = set(cfg.get("exclude_files") or [])

    # 1. リポジトリ可視性チェック
    meta = gh_api(f"repos/{owner}/{repo_name}")
    is_private = bool(meta.get("private"))
    if not is_private and not allow_public:
        raise ValueError(f"refused public repo (set allow_public=true to override): {repo}")

    # 2. リモートツリー取得（対象パスのみ）
    tree_data = gh_api(f"repos/{owner}/{repo_name}/git/trees/{branch}?recursive=1")
    remote_blobs: dict[str, str] = {}
    for item in tree_data.get("tree") or []:
        if item.get("type") != "blob":
            continue
        p = str(item.get("path") or "")
        if p in exclude_files:
            continue
        if _is_in_scope(p, prefixes, inc_files):
            remote_blobs[p] = str(item.get("sha") or "")

    # 3. ローカル対象ファイル列挙
    local_files: dict[str, bytes] = {}
    for p in sorted(char_root.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(char_root).as_posix()
        if rel in exclude_files:
            continue
        if _is_in_scope(rel, prefixes, inc_files):
            local_files[rel] = p.read_bytes()

    all_paths = sorted(set(remote_blobs) | set(local_files))
    stamp = time.strftime("%Y%m%d-%H%M%S")
    actions: list[dict[str, Any]] = []

    def _fetch_remote_text(path: str) -> tuple[str, str]:
        obj = gh_api(f"repos/{owner}/{repo_name}/contents/{path}?ref={branch}")
        raw = base64.b64decode("".join(str(obj.get("content") or "").split()))
        return raw.decode("utf-8", errors="replace"), str(obj.get("sha") or "")

    def _put_remote_text(path: str, text: str, sha: Optional[str]) -> None:
        payload: dict[str, Any] = {
            "message": f"sync(ttl-memory): update {path} from TTL ({char_id})",
            "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
            "branch": branch,
        }
        if sha:
            payload["sha"] = sha
        gh_api(f"repos/{owner}/{repo_name}/contents/{path}", method="PUT", body=payload)

    for rel in all_paths:
        l_bytes = local_files.get(rel)
        r_sha = remote_blobs.get(rel)

        # 完全一致ならスキップ（API コスト節約）
        if l_bytes is not None and r_sha is not None and _git_blob_sha(l_bytes) == r_sha:
            continue

        if mode == "status":
            kind = "remote_only" if l_bytes is None else ("local_only" if r_sha is None else "diff")
            actions.append({"path": rel, "action": kind})
            continue

        # --- Remote only -> pull / sync で取得
        if l_bytes is None and r_sha is not None:
            if mode in ("pull", "sync"):
                r_text, _ = _fetch_remote_text(rel)
                if not dry_run:
                    dst = char_root / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_text(r_text, encoding="utf-8")
                actions.append({"path": rel, "action": "pull_new", "chars": len(r_text)})
            continue

        # --- Local only -> push / sync で作成
        if l_bytes is not None and r_sha is None:
            if mode in ("push", "sync"):
                l_text = l_bytes.decode("utf-8", errors="replace")
                if not dry_run:
                    _put_remote_text(rel, l_text, sha=None)
                actions.append({"path": rel, "action": "push_new", "chars": len(l_text)})
            continue

        # --- Both exist and differ
        assert l_bytes is not None and r_sha is not None
        l_text = l_bytes.decode("utf-8", errors="replace")
        r_text, content_sha = _fetch_remote_text(rel)

        if normalize_newlines(l_text).strip() == normalize_newlines(r_text).strip():
            continue

        if _is_diary_file(rel):
            # diary_log は常に非破壊ユニオンマージ
            merged_for_local, st_l = merge_markdown_diary(l_text, r_text)
            merged_for_remote, st_r = merge_markdown_diary(r_text, l_text)
            # 同じユニオン結果に収束させる（base=remote に local の差分を足したもの）
            final_text = merged_for_remote if len(merged_for_remote) >= len(merged_for_local) else merged_for_local
            need_local = normalize_newlines(final_text).strip() != normalize_newlines(l_text).strip()
            need_remote = normalize_newlines(final_text).strip() != normalize_newlines(r_text).strip()
            if mode in ("pull", "sync") and need_local:
                if not dry_run:
                    _backup_local(char_root, rel, stamp)
                    (char_root / rel).write_text(final_text, encoding="utf-8")
                actions.append({"path": rel, "action": "pull_merge_diary", "added": st_l.get("added_sections", 0)})
            if mode in ("push", "sync") and need_remote:
                if not dry_run:
                    _put_remote_text(rel, final_text, sha=content_sha)
                actions.append({"path": rel, "action": "push_merge_diary", "added": st_r.get("added_sections", 0)})
            continue

        if _is_state_json(rel):
            try:
                l_obj = json.loads(l_text)
                r_obj = json.loads(r_text)
                if not (isinstance(l_obj, dict) and isinstance(r_obj, dict)):
                    raise json.JSONDecodeError("state.json is not an object", l_text, 0)
                merged_obj, _ = merge_state_json(l_obj, r_obj)
                merged_str = json.dumps(merged_obj, ensure_ascii=False, indent=2) + "\n"
                if mode in ("pull", "sync") and merged_obj != l_obj:
                    if not dry_run:
                        _backup_local(char_root, rel, stamp)
                        (char_root / rel).write_text(merged_str, encoding="utf-8")
                    actions.append({"path": rel, "action": "pull_merge_state"})
                if mode in ("push", "sync") and merged_obj != r_obj:
                    if not dry_run:
                        _put_remote_text(rel, merged_str, sha=content_sha)
                    actions.append({"path": rel, "action": "push_merge_state"})
            except json.JSONDecodeError:
                actions.append({"path": rel, "action": "skip_invalid_json"})
            continue

        # その他の Markdown / JSON：pull はリモート優先、push はローカル優先、sync は長い方/非空優先（安全バックアップ付き）
        if mode == "pull":
            if not dry_run:
                _backup_local(char_root, rel, stamp)
                (char_root / rel).write_text(r_text, encoding="utf-8")
            actions.append({"path": rel, "action": "pull_update", "chars": len(r_text)})
        elif mode == "push":
            if not dry_run:
                _put_remote_text(rel, l_text, sha=content_sha)
            actions.append({"path": rel, "action": "push_update", "chars": len(l_text)})
        else:
            # sync 時は「長い方を採る」と手元にしかない行が落ちるので、本体（memtargets.merge_file）と同じく
            # 行単位で両方を残して両側へ書く
            merged_text = merge_text(l_text, r_text)
            if normalize_newlines(merged_text).strip() != normalize_newlines(l_text).strip():
                if not dry_run:
                    _backup_local(char_root, rel, stamp)
                    _atomic_write(char_root / rel, merged_text)
                actions.append({"path": rel, "action": "sync_pull_merge", "chars": len(merged_text)})
            if normalize_newlines(merged_text).strip() != normalize_newlines(r_text).strip():
                if not dry_run:
                    _put_remote_text(rel, merged_text, sha=content_sha)
                actions.append({"path": rel, "action": "sync_push_merge", "chars": len(merged_text)})

    return {
        "character_id": char_id,
        "provider": "github",
        "repo": repo,
        "branch": branch,
        "private": is_private,
        "mode": mode,
        "dry_run": dry_run,
        "scanned": len(all_paths),
        "actions": actions,
    }
