"""記憶の GitHub 同期（docs/spec/04 §4、D5）。

裏の git（memgit.py）が ON のキャラだけ、その履歴をユーザー個人の **非公開** リポジトリへ送る。
1つのリポに、キャラごとのブランチ（ブランチ名 = キャラID）で入れる。
配布物のリポジトリとは必ず別。公開リポジトリだと分かった時は繋がない。

  init   ：push 先（非公開リポ）を決めて、ON のキャラを全部送る。gh があればリポも作れる
  sync   ：commit → fetch → 合流（ぶつかったら memgit.merge が履歴で合わせる）→ push
  status ：今どうなっているか

前の版は characters/ 全体を1つのリポにしていた。その characters/.git は使わなくなったので
status の legacy に出すだけで触らない（push 先 URL だけ引き継ぐ）。
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Optional

from . import errors, memgit

# 配布物のリポジトリ名。ここに記憶を入れるのは絶対にだめ
DISTRIBUTION_REPOS = {"tusk_toxiclove"}

GitRunner = Callable[..., subprocess.CompletedProcess]


_git = memgit._git


def _fail(step: str, reason: str) -> errors.TTLError:
    return errors.TTLError("F223", "memsync", step, reason)


def parse_github(url: str) -> Optional[tuple[str, str]]:
    """https://github.com/o/r(.git) / git@github.com:o/r(.git) → (o, r)。GitHub 以外は None。"""
    m = re.match(r"^(?:https?://(?:[^@/]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)"
                 r"([^/]+)/([^/]+?)(?:\.git)?/?$", url.strip())
    return (m.group(1), m.group(2)) if m else None


def github_visibility(url: str, timeout: float = 6.0) -> Optional[str]:
    """"public" / "private_or_missing" / None（分からない）。

    キーなしで api.github.com を引く。200 で private=false なら公開。404 は非公開か、まだ無い。
    """
    parsed = parse_github(url)
    if not parsed:
        return None
    owner, repo = parsed
    req = urllib.request.Request(f"https://api.github.com/repos/{owner}/{repo}",
                                 headers={"Accept": "application/vnd.github+json", "User-Agent": "ttl-core"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return "private_or_missing" if data.get("private") else "public"
    except urllib.error.HTTPError as exc:
        return "private_or_missing" if exc.code == 404 else None
    except (urllib.error.URLError, OSError, ValueError):
        return None


def check_remote(url: str, visibility: Callable[[str], Optional[str]] = github_visibility) -> list[str]:
    """繋いでいいか確かめる。だめなら TTLError、注意だけなら文のリストを返す。"""
    notes: list[str] = []
    parsed = parse_github(url)
    if parsed and parsed[1].lower() in DISTRIBUTION_REPOS:
        raise _fail("check_remote", f"distribution_repo:{parsed[0]}/{parsed[1]}")
    vis = visibility(url)
    if vis == "public":
        raise _fail("check_remote", "remote_is_public")
    if vis is None:
        notes.append("push 先が非公開か確かめられなかった。GitHub で Private になっているか自分で見て。")
    return notes


def char_roots(root: Path, *, include_off: bool = False) -> list[Path]:
    """characters/ の中のキャラフォルダ（既定は裏の git が ON のものだけ）。"""
    out = []
    for p in sorted(root.iterdir()) if root.is_dir() else []:
        f = p / "character.json"
        if not f.is_file():
            continue
        try:
            meta = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if include_off or memgit.is_on(meta):
            out.append(p)
    return out


def legacy_remote(root: Path, git: GitRunner = _git) -> Optional[str]:
    """前の版の characters/.git の push 先（あれば引き継ぐ）。"""
    if not (root / ".git").exists():
        return None
    r = git(root, "remote", "get-url", "origin")
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def status(root: Path, remote: Optional[str] = None, git: GitRunner = _git) -> dict[str, Any]:
    chars = []
    for p in char_roots(root, include_off=True):
        meta = json.loads((p / "character.json").read_text(encoding="utf-8"))
        c: dict[str, Any] = {"character_id": p.name, "on": memgit.is_on(meta), "is_repo": memgit.is_repo(p),
                             "dirty": 0, "remote": None}
        if c["is_repo"]:
            c["dirty"] = len(memgit.dirty_files(p, git))
            r = git(p, "remote", "get-url", "origin")
            c["remote"] = r.stdout.strip() if r.returncode == 0 else None
        chars.append(c)
    legacy = (root / ".git").exists()
    return {"path": str(root), "remote": remote or legacy_remote(root, git), "git": memgit.available(),
            "gh": bool(shutil.which("gh")),
            "chars": chars, "dirty": sum(c["dirty"] for c in chars if c["on"]),
            "is_repo": any(c["is_repo"] for c in chars), "legacy": legacy}


def _connect(char_root: Path, remote: str, git: GitRunner) -> None:
    if git(char_root, "remote", "get-url", "origin").returncode == 0:
        memgit._must(char_root, git, "connect", "remote", "set-url", "origin", remote)
    else:
        memgit._must(char_root, git, "connect", "remote", "add", "origin", remote)


def _create_repo(name: str, gh: Optional[str]) -> str:
    gh = gh or shutil.which("gh")
    if not gh:
        raise _fail("create", "gh_not_installed")
    if name.split("/")[-1].lower() in DISTRIBUTION_REPOS:
        raise _fail("create", f"distribution_repo:{name}")
    r = subprocess.run([gh, "repo", "create", name, "--private"], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise _fail("create", f"gh_repo_create:{(r.stderr or r.stdout).strip()[:200]}")
    url = next((w for w in r.stdout.split() if w.startswith("https://github.com/")), "")
    if not url:
        raise _fail("create", "gh_repo_create:no_url")
    return url.rstrip("/") + ".git"


def init(
    root: Path,
    *,
    remote: Optional[str] = None,
    create: Optional[str] = None,
    git: GitRunner = _git,
    visibility: Callable[[str], Optional[str]] = github_visibility,
    gh: Optional[str] = None,
) -> dict[str, Any]:
    """push 先を決めて、裏の git が ON のキャラを全部送る。remote か create（gh でリポを作る）のどちらか。"""
    if not memgit.available() and git is _git:
        raise _fail("init", "git_not_installed")
    notes: list[str] = []
    if create:
        remote = _create_repo(create, gh)
    elif remote:
        notes += check_remote(remote, visibility)
    else:
        raise _fail("init", "no_remote")
    for p in char_roots(root):
        memgit.ensure_repo(p, git)
        _connect(p, remote, git)
        try:
            sync_char(p, "TTL: 記憶の保管庫へ送り始めた", git=git)
        except errors.TTLError as exc:
            raise _fail("push", f"{p.name}:{exc.reason}") from exc
    st = status(root, remote, git)
    st["notes"] = notes
    return st


def sync_char(char_root: Path, message: str, *, remote: Optional[str] = None, git: GitRunner = _git) -> dict[str, Any]:
    """1キャラ分：commit → fetch → 合流 → push。push 先が無ければ commit だけ（"local"）。"""
    memgit.ensure_repo(char_root, git)
    committed = memgit.commit(char_root, message, git)
    if git(char_root, "remote", "get-url", "origin").returncode != 0:
        if not remote:
            return {"result": "local", "committed": committed, "merged": []}
        _connect(char_root, remote, git)
    branch = char_root.name
    merged: list[str] = []
    for attempt in range(2):  # push の間に別の PC が先に送った時は、もう1回合流してから送る
        r = git(char_root, "ls-remote", "--heads", "origin", branch)
        if r.returncode != 0:
            raise errors.TTLError("F222", "memsync", "fetch", f"git_ls-remote:{memgit._out(r)}")
        before = git(char_root, "rev-parse", "HEAD").stdout.strip()
        if r.stdout.strip():
            memgit._must(char_root, git, "fetch", "fetch", "origin", branch)
            merged += memgit.merge(char_root, "FETCH_HEAD", git)
        pulled = git(char_root, "rev-parse", "HEAD").stdout.strip() != before
        r = git(char_root, "push", "origin", f"HEAD:refs/heads/{branch}")
        if r.returncode == 0:
            up = "pushed" if (committed or pulled or "Everything up-to-date" not in r.stderr) else "up_to_date"
            return {"result": up, "committed": committed, "merged": merged}
        if attempt:
            raise errors.TTLError("F222", "memsync", "push", f"git_push:{memgit._out(r)}")
    raise AssertionError("unreachable")


def sync(root: Path, message: str, *, remote: Optional[str] = None, only: Optional[list[str]] = None,
         git: GitRunner = _git) -> dict[str, Any]:
    """ON のキャラ全部（only で絞れる）を送る。1キャラ失敗しても残りは続けて、最後に F222 を投げる。"""
    if not memgit.available() and git is _git:
        raise errors.TTLError("F222", "memsync", "sync", "git_not_installed")
    remote = remote or legacy_remote(root, git)
    results: dict[str, Any] = {}
    failed: list[str] = []
    for p in char_roots(root):
        if only is not None and p.name not in only:
            continue
        try:
            results[p.name] = sync_char(p, message, remote=remote, git=git)
        except errors.TTLError as exc:
            exc.record()
            failed.append(f"{p.name}:{exc.reason}")
    if failed:
        raise errors.TTLError("F222", "memsync", "sync", ";".join(failed)[:300])
    return results
