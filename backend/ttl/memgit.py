"""キャラごとの記憶フォルダの裏で回す git（docs/spec/04 §4）。

character.json の `memory_git`（既定 true）で ON/OFF。ON のキャラは `characters/<id>/` がそれぞれ
1つの git リポジトリになって、記憶が変わるたびに（時計の見回り・蒸留・同期の前に）裏で commit する。
OFF のキャラは git を一切触らない（前と同じ、ファイルだけ）。

別の PC で育った記憶とぶつかった時は、止めずに git の履歴（共通の祖先）を使って合流させる。

  *.md / *.txt / *.jsonl ：git の union（両方の行を残す）。日記は追記なので両方の日が残る
  *.json                 ：キーごとの3方向マージ。片方だけ変えたキーはその値、両方変えたキーは
                           last_updated_iso が新しい方。id の付いた配列は id ごとに合わせる
  それ以外 / 片方で消した：残っている方（両方あれば手元）

合流させたファイルは M228 で記録する。合流できない壊れ方（merge 自体が始まらない）だけ F222。
"""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from . import errors

# 手元メモ（短期記憶）は端末ごとのもので、蒸留すれば日記に入るので履歴に入れない
GITIGNORE = """\
# TTL 記憶の履歴。手元メモ（短期記憶）は端末ごとなので入れない
focus_cache/sessions/
focus_cache/session_scratchpad.md
*.tmp
.DS_Store
Thumbs.db
"""

# ぶつかった行は両方残す（git 組み込みの union）。json はここでは扱わず、merge 後に Python で合わせる
GITATTRIBUTES = """\
*.md merge=union
*.txt merge=union
*.jsonl merge=union
"""

GitRunner = Callable[..., subprocess.CompletedProcess]
STATE_ONLY = {"focus_cache/state.json"}  # これだけの変更は見回りでは commit しない（Heartbeat が毎分書く）


def _git(root: Path, *args: str, stdin: Optional[str] = None) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-c", "core.quotepath=false", *args], cwd=str(root), capture_output=True,
                          text=True, encoding="utf-8", errors="replace", input=stdin)


def available() -> bool:
    return shutil.which("git") is not None


def is_on(meta: dict[str, Any]) -> bool:
    return bool(meta.get("memory_git", True))


def set_on(char_root: Path, on: bool) -> dict[str, Any]:
    """character.json の memory_git を書き換える。OFF にしても .git は消さない（戻せるように）。"""
    f = char_root / "character.json"
    meta = json.loads(f.read_text(encoding="utf-8"))
    meta["memory_git"] = bool(on)
    f.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return meta


def is_repo(char_root: Path) -> bool:
    return (char_root / ".git").exists()


def _out(r: subprocess.CompletedProcess) -> str:
    return (r.stderr or r.stdout).strip()[:200]


def _must(root: Path, git: GitRunner, step: str, *args: str) -> subprocess.CompletedProcess:
    r = git(root, *args)
    if r.returncode != 0:
        raise errors.TTLError("F222", "memgit", step, f"git_{args[0]}:{_out(r)}")
    return r


def ensure_repo(char_root: Path, git: GitRunner = _git) -> bool:
    """キャラフォルダを git にする（もうなっていれば何もしない）。作ったら True。"""
    created = False
    if not is_repo(char_root):
        r = git(char_root, "init", "-b", "main")
        if r.returncode != 0:  # 古い git は -b を知らない
            _must(char_root, git, "init", "init")
            git(char_root, "checkout", "-b", "main")
        created = True
    for name, body in ((".gitignore", GITIGNORE), (".gitattributes", GITATTRIBUTES)):
        p = char_root / name
        if not p.exists():
            p.write_text(body, encoding="utf-8")
    if not git(char_root, "config", "user.email").stdout.strip():
        git(char_root, "config", "user.email", "ttl@localhost")
    if not git(char_root, "config", "user.name").stdout.strip():
        git(char_root, "config", "user.name", "TTL")
    if created:
        commit(char_root, "TTL: 記憶の履歴を始めた", git)
    return created


def dirty_files(char_root: Path, git: GitRunner = _git) -> list[str]:
    r = git(char_root, "status", "--porcelain", "-uall")
    if r.returncode != 0:
        return []
    return [ln[3:].strip().strip('"') for ln in r.stdout.splitlines() if ln.strip()]


def commit(char_root: Path, message: str, git: GitRunner = _git, *, skip_state_only: bool = False) -> bool:
    """変更があれば全部 commit。何もなければ False。"""
    files = dirty_files(char_root, git)
    if not files or (skip_state_only and set(files) <= STATE_ONLY):
        return False
    _must(char_root, git, "commit", "add", "-A")
    r = git(char_root, "commit", "-m", message)
    if r.returncode != 0:
        if "nothing to commit" in (r.stdout + r.stderr):
            return False
        raise errors.TTLError("F222", "memgit", "commit", f"git_commit:{_out(r)}")
    return True


# ---------------------------------------------------------------- 合流

def merge(char_root: Path, ref: str, git: GitRunner = _git) -> list[str]:
    """ref（fetch してきた別 PC の記憶）を今の記憶に合流させる。手で合わせたファイルの一覧を返す。"""
    # 履歴がつながっていない（別の PC で別々に始めた）時は共通の祖先が空なので、union だと
    # 同じ行が2回入る。その時だけ union を切って、下の _resolve で行ごとに重ねずに合わせる
    related = git(char_root, "merge-base", "HEAD", ref).returncode == 0
    info = char_root / ".git" / "info" / "attributes"
    saved = info.read_text(encoding="utf-8") if info.exists() else None
    if not related:
        info.parent.mkdir(parents=True, exist_ok=True)
        info.write_text("* merge=text\n", encoding="utf-8")
    try:
        return _merge_ref(char_root, ref, git)
    finally:
        if not related:
            if saved is None:
                info.unlink(missing_ok=True)
            else:
                info.write_text(saved, encoding="utf-8")


def _merge_ref(char_root: Path, ref: str, git: GitRunner) -> list[str]:
    r = git(char_root, "merge", "--no-edit", "--allow-unrelated-histories", "-m",
            "memory(merge): 別の端末の記憶と合流", ref)
    if r.returncode == 0:
        return []
    conflicted = [p for p in git(char_root, "diff", "--name-only", "--diff-filter=U", "-z").stdout.split("\0") if p]
    if not conflicted:  # ぶつかり以外の理由で merge が始まらなかった
        git(char_root, "merge", "--abort")
        raise errors.TTLError("F222", "memgit", "merge", f"git_merge:{_out(r)}")
    try:
        for path in conflicted:
            _resolve(char_root, path, git)
        _must(char_root, git, "merge", "commit", "--no-edit", "-m",
              "memory(merge): 別の端末の記憶と合流（ぶつかりを自動で合わせた）")
    except Exception:
        git(char_root, "merge", "--abort")
        raise
    errors.minor("M228", "memgit", "merge", char_root.name, "files=" + ",".join(conflicted))
    return conflicted


def _stage(char_root: Path, path: str, n: int) -> Optional[bytes]:
    """merge 中の1つの版（1=共通の祖先 2=手元 3=向こう）。バイトのまま取る。"""
    r = subprocess.run(["git", "show", f":{n}:{path}"], cwd=str(char_root), capture_output=True)
    return r.stdout if r.returncode == 0 else None


def _resolve(char_root: Path, path: str, git: GitRunner) -> None:
    base, ours, theirs = (_stage(char_root, path, n) for n in (1, 2, 3))
    target = char_root / path
    if ours is None or theirs is None:  # 片方で消して、もう片方で書き換えた → 残っている方
        keep = ours if ours is not None else theirs
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(keep or b"")
    else:
        target.write_bytes(merge_bytes(path, base, ours, theirs))
    _must(char_root, git, "merge", "add", "--", path)


def merge_bytes(path: str, base: Optional[bytes], ours: bytes, theirs: bytes) -> bytes:
    try:
        b = base.decode("utf-8") if base is not None else None
        o, t = ours.decode("utf-8"), theirs.decode("utf-8")
    except UnicodeDecodeError:
        return ours  # 文字じゃない物は手元を残す
    if path.endswith(".json"):
        try:
            bj = json.loads(b) if b else {}
            merged = merge_json(bj, json.loads(o), json.loads(t))
            return (json.dumps(merged, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        except json.JSONDecodeError:
            pass
    return union_text(b, o, t).encode("utf-8")


def union_text(base: Optional[str], ours: str, theirs: str) -> str:
    """手元の全行のあとに、向こうにしかない行を足す（git の union が使えなかった時の受け皿）。"""
    have = set(ours.splitlines())
    extra = [ln for ln in theirs.splitlines() if ln not in have]
    if not extra:
        return ours
    out = ours if ours.endswith("\n") or not ours else ours + "\n"
    return out + "\n".join(extra) + "\n"


_MISSING = object()
_ID_KEYS = ("id", "route_id", "key", "file", "name")


def _stamp(d: Any) -> Optional[datetime]:
    if isinstance(d, dict) and isinstance(d.get("last_updated_iso"), str):
        try:
            return datetime.fromisoformat(d["last_updated_iso"])
        except ValueError:
            return None
    return None


def merge_json(base: Any, ours: Any, theirs: Any) -> Any:
    """3方向マージ。両方変えた値は last_updated_iso が新しい方（分からなければ手元）。"""
    so, st = _stamp(ours), _stamp(theirs)
    try:
        prefer_theirs = bool(so and st and st > so)
    except TypeError:  # 時差あり／なしが混ざった
        prefer_theirs = False
    return _merge(base, ours, theirs, prefer_theirs)


def _merge(base: Any, ours: Any, theirs: Any, prefer_theirs: bool) -> Any:
    if ours == theirs:
        return ours
    if base is not _MISSING and base == ours:
        return theirs
    if base is not _MISSING and base == theirs:
        return ours
    if isinstance(ours, dict) and isinstance(theirs, dict):
        b = base if isinstance(base, dict) else {}
        out: dict[str, Any] = {}
        for k in list(ours) + [k for k in theirs if k not in ours]:
            v = _merge(b.get(k, _MISSING), ours.get(k, _MISSING), theirs.get(k, _MISSING), prefer_theirs)
            if v is not _MISSING:
                out[k] = v
        return out
    if isinstance(ours, list) and isinstance(theirs, list):
        return _merge_list(base if isinstance(base, list) else [], ours, theirs, prefer_theirs)
    if ours is _MISSING:  # 手元で消して、向こうで書き換えた → 書き換えた方
        return theirs
    if theirs is _MISSING:
        return ours
    return theirs if prefer_theirs else ours


def _id_key(*lists: list) -> Optional[str]:
    items = [x for lst in lists for x in lst]
    if not items or not all(isinstance(x, dict) for x in items):
        return None
    for k in _ID_KEYS:
        if all(k in x for x in items):
            return k
    return None


def _merge_list(base: list, ours: list, theirs: list, prefer_theirs: bool) -> list:
    key = _id_key(base, ours, theirs)
    if key:
        bm = {x[key]: x for x in base}
        om = {x[key]: x for x in ours}
        tm = {x[key]: x for x in theirs}
        out = []
        for k in list(om) + [k for k in tm if k not in om]:
            v = _merge(bm.get(k, _MISSING), om.get(k, _MISSING), tm.get(k, _MISSING), prefer_theirs)
            if v is not _MISSING:
                out.append(v)
        return out
    # id の無い配列：どちらかが消した物は消し、どちらかが足した物は足す
    out = [x for x in ours if not (x in base and x not in theirs)]
    out += [x for x in theirs if x not in ours and x not in base]
    return out
