"""記憶の GitHub 同期（docs/spec/04 §4、D5）。

`characters/`（キャラの記憶フォルダ全体）を、ユーザー個人の **非公開** リポジトリとして扱う。
配布物のリポジトリとは必ず別。公開リポジトリだと分かった時は繋がない。

  init   ：characters/ を git にして、push 先（非公開リポ）を繋ぐ。gh があればリポも作れる
  sync   ：pull --rebase してから commit & push（蒸留のたびに distill から呼ぶ）
  status ：今どうなっているか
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

from . import errors

# 短期記憶（手元メモ）は端末ごとのもので、蒸留すれば日記に入るので同期しない
GITIGNORE = """\
# TTL 記憶の保管庫。手元メモ（短期記憶）は端末ごとなので同期しない
*/focus_cache/sessions/
*/focus_cache/session_scratchpad.md
*.tmp
.DS_Store
Thumbs.db
"""

# 配布物のリポジトリ名。ここに記憶を入れるのは絶対にだめ
DISTRIBUTION_REPOS = {"tusk_toxiclove"}

GitRunner = Callable[..., subprocess.CompletedProcess]


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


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


def status(root: Path, git: GitRunner = _git) -> dict[str, Any]:
    out: dict[str, Any] = {"path": str(root), "is_repo": (root / ".git").exists(), "remote": None,
                           "branch": None, "dirty": 0, "upstream": False}
    if not out["is_repo"]:
        return out
    r = git(root, "remote", "get-url", "origin")
    out["remote"] = r.stdout.strip() if r.returncode == 0 else None
    r = git(root, "rev-parse", "--abbrev-ref", "HEAD")
    out["branch"] = r.stdout.strip() if r.returncode == 0 else None
    r = git(root, "status", "--porcelain")
    out["dirty"] = len([ln for ln in r.stdout.splitlines() if ln.strip()])
    r = git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}")
    out["upstream"] = r.returncode == 0
    return out


def _ensure_identity(root: Path, git: GitRunner) -> None:
    """コミットの名前が無い PC でも動くよう、このリポジトリだけに仮の名前を入れる。"""
    if not git(root, "config", "user.email").stdout.strip():
        git(root, "config", "user.email", "ttl@localhost")
    if not git(root, "config", "user.name").stdout.strip():
        git(root, "config", "user.name", "TTL")


def _run(root: Path, git: GitRunner, step: str, *args: str) -> subprocess.CompletedProcess:
    r = git(root, *args)
    if r.returncode != 0:
        raise _fail(step, f"git_{args[0]}:{(r.stderr or r.stdout).strip()[:200]}")
    return r


def init(
    root: Path,
    *,
    remote: Optional[str] = None,
    create: Optional[str] = None,
    git: GitRunner = _git,
    visibility: Callable[[str], Optional[str]] = github_visibility,
    gh: Optional[str] = None,
) -> dict[str, Any]:
    """characters/ を記憶の保管庫にする。remote か create（gh でリポを作る）のどちらか。"""
    if shutil.which("git") is None and git is _git:
        raise _fail("init", "git_not_installed")
    root.mkdir(parents=True, exist_ok=True)
    notes: list[str] = []
    if remote:
        notes += check_remote(remote, visibility)
    if not (root / ".git").exists():
        r = git(root, "init", "-b", "main")
        if r.returncode != 0:  # 古い git は -b を知らない
            _run(root, git, "init", "init")
            git(root, "checkout", "-b", "main")
    ignore = root / ".gitignore"
    if not ignore.exists():
        ignore.write_text(GITIGNORE, encoding="utf-8")
    _ensure_identity(root, git)
    _run(root, git, "init", "add", "-A")
    r = git(root, "commit", "-m", "TTL: 記憶の保管庫を作った")
    if r.returncode != 0 and "nothing to commit" not in (r.stdout + r.stderr):
        raise _fail("init", f"git_commit:{(r.stderr or r.stdout).strip()[:200]}")

    if create:
        gh = gh or shutil.which("gh")
        if not gh:
            raise _fail("create", "gh_not_installed")
        if create.split("/")[-1].lower() in DISTRIBUTION_REPOS:
            raise _fail("create", f"distribution_repo:{create}")
        if git(root, "remote", "get-url", "origin").returncode == 0:
            raise _fail("create", "origin_already_set")
        r = subprocess.run([gh, "repo", "create", create, "--private", "--source", str(root),
                            "--remote", "origin", "--push"], capture_output=True, text=True,
                           encoding="utf-8", errors="replace")
        if r.returncode != 0:
            raise _fail("create", f"gh_repo_create:{(r.stderr or r.stdout).strip()[:200]}")
    elif remote:
        if git(root, "remote", "get-url", "origin").returncode == 0:
            _run(root, git, "remote", "remote", "set-url", "origin", remote)
        else:
            _run(root, git, "remote", "remote", "add", "origin", remote)
        r = git(root, "push", "-u", "origin", "HEAD")
        if r.returncode != 0:
            raise _fail("push", f"git_push:{(r.stderr or r.stdout).strip()[:200]}")
    st = status(root, git)
    st["notes"] = notes
    return st


def sync(root: Path, message: str, git: GitRunner = _git) -> str:
    """pull --rebase → add → commit → push。失敗は F222（蒸留の Step 7）。"""
    if not (root / ".git").exists():
        raise errors.TTLError("F222", "memsync", "sync", "characters_dir_is_not_a_git_repo")

    def run(*args: str) -> subprocess.CompletedProcess:
        r = git(root, *args)
        if r.returncode != 0:
            raise errors.TTLError("F222", "memsync", "sync", f"git_{args[0]}:{(r.stderr or r.stdout).strip()[:200]}")
        return r

    has_upstream = git(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}").returncode == 0
    run("add", "-A")
    r = git(root, "commit", "-m", message)
    committed = r.returncode == 0
    if not committed and "nothing to commit" not in (r.stdout + r.stderr):
        raise errors.TTLError("F222", "memsync", "sync", f"git_commit:{(r.stderr or r.stdout).strip()[:200]}")
    if not has_upstream:
        if git(root, "remote", "get-url", "origin").returncode != 0:
            raise errors.TTLError("F222", "memsync", "sync", "no_remote_run_ttl_memory_init")
        run("push", "-u", "origin", "HEAD")
        return "pushed"
    # 別の PC で育った記憶があれば先に取り込む。ぶつかったら止めて手で直してもらう
    r = git(root, "pull", "--rebase", "--autostash")
    if r.returncode != 0:
        git(root, "rebase", "--abort")
        raise errors.TTLError("F222", "memsync", "sync", f"git_pull_conflict:{(r.stderr or r.stdout).strip()[:200]}")
    run("push")
    return "pushed" if committed else "up_to_date"
