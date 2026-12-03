"""キャラごとの記憶フォルダの裏で回す git（docs/spec/04 §4）。

character.json の `memory_git`（既定 true）で ON/OFF。ON のキャラは `characters/<id>/` がそれぞれ
1つの git リポジトリになって、記憶が変わるたびに（時計の見回り・蒸留・同期の前に）裏で commit する。
OFF のキャラは git を一切触らない（前と同じ、ファイルだけ）。

別の PC で育った記憶とぶつかった時は、止めずに git の履歴（共通の祖先）を使って合流させる。

  *.md / *.txt / *.jsonl ：git の union（両方の行を残す）。日記は追記なので両方の日が残る
  *.json                 ：キーごとの3方向マージ。片方だけ変えたキーはその値、両方変えたキーは
                           last_updated_iso が新しい方。id の付いた配列は id ごとに合わせる
  それ以外 / 片方で消した：残っている方（両方あれば手元）

合流させたファイルは M628 で記録する。合流できない壊れ方（merge 自体が始まらない）だけ F622。

両方の端末で変わっていたファイルは、合流のあとも「ぶつかり」として .git/ttl-conflicts.json に残す
（端末ごと。履歴にも同期にも乗らない）。画面で 手元／向こう／合流のまま／手で直す を選ぶと、
その中身で書いて commit し、記録から消す（conflicts / conflict / resolve）。
"""

from __future__ import annotations

import json
import shutil
import os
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
.sync_backups/
.sync_conflicts.json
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
    tmp = f.with_name(f.name + ".tmp")  # 途中で落ちても character.json を半端にしない
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, f)
    return meta


def is_repo(char_root: Path) -> bool:
    return (char_root / ".git").exists()


def _out(r: subprocess.CompletedProcess) -> str:
    return (r.stderr or r.stdout).strip()[:200]


def _must(root: Path, git: GitRunner, step: str, *args: str) -> subprocess.CompletedProcess:
    r = git(root, *args)
    if r.returncode != 0:
        raise errors.TTLError("F622", "memgit", step, f"git_{args[0]}:{_out(r)}")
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
        raise errors.TTLError("F622", "memgit", "commit", f"git_commit:{_out(r)}")
    return True


# ---------------------------------------------------------------- 合流

def merge(char_root: Path, ref: str, git: GitRunner = _git) -> list[str]:
    """ref（fetch してきた別 PC の記憶）を今の記憶に合流させる。手で合わせたファイルの一覧を返す。

    両方で変わっていたファイルは、合流後に ぶつかりの記録（CONFLICTS）へ残す。
    """
    before = _rev(char_root, "HEAD", git)
    theirs = _rev(char_root, ref, git)
    out = _merge_with_attrs(char_root, ref, git)
    after = _rev(char_root, "HEAD", git)
    if before and theirs and after and after not in (before, theirs):
        try:
            _record(char_root, before, theirs, after, git)
        except Exception as exc:  # 記録できなくても合流は済んでいる
            errors.minor("M000", "memgit", "record", char_root.name, repr(exc)[:120])
    return out


def _rev(char_root: Path, ref: str, git: GitRunner) -> Optional[str]:
    r = git(char_root, "rev-parse", "--verify", "-q", ref + "^{commit}")
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def _merge_with_attrs(char_root: Path, ref: str, git: GitRunner) -> list[str]:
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
        raise errors.TTLError("F622", "memgit", "merge", f"git_merge:{_out(r)}")
    try:
        for path in conflicted:
            _resolve(char_root, path, git)
        _must(char_root, git, "merge", "commit", "--no-edit", "-m",
              "memory(merge): 別の端末の記憶と合流（ぶつかりを自動で合わせた）")
    except Exception:
        git(char_root, "merge", "--abort")
        raise
    errors.minor("M628", "memgit", "merge", char_root.name, "files=" + ",".join(conflicted))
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
        except json.JSONDecodeError:
            bj = {}  # 共通の祖先だけ壊れていても、両方読めれば合わせられる
        try:
            merged = merge_json(bj, json.loads(o), json.loads(t))
            return (json.dumps(merged, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        except json.JSONDecodeError:
            # 行で混ぜると壊れた JSON ができて、読む側で状態が全部初期値に戻る。混ぜずに片方を残す
            # （手元が読めれば手元、手元が壊れていて向こうが読めれば向こう）。両方で変わったファイルは
            # 合流のあと _record がぶつかりとして残すので、画面で選び直せる
            keep = ours if _json_ok(o) or not _json_ok(t) else theirs
            errors.minor("M628", "memgit", "merge", path,
                         "broken_json:kept_" + ("ours" if keep is ours else "theirs"))
            return keep
    return union_text(b, o, t).encode("utf-8")


def _json_ok(text: str) -> bool:
    try:
        json.loads(text)
        return True
    except json.JSONDecodeError:
        return False


def union_text(base: Optional[str], ours: str, theirs: str) -> str:
    """両方の行を残して合わせる（git の union が使えなかった時の受け皿）。

    difflib で並びを見て、両方にある行は1回、片方にしかない行はその位置に残す。手元と同じ文字の行でも、
    向こうで別の場所に書き足された分（別の日の「- はい」など）は落とさない。
    """
    from . import memmerge

    return memmerge.merge_lines(ours, theirs)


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


# ---------------------------------------------------------------- ぶつかりの記録と、画面からの直し

CONFLICTS = "ttl-conflicts.json"  # .git の中。端末ごとのもので、履歴にも同期にも乗らない
TEXT_MAX = 400_000                # これより大きいファイルは記録しない（画面で差分を見られない）
PICKS = ("ours", "theirs", "merged", "base", "current")  # current：今のファイルのまま


LOOSE_CONFLICTS = ".sync_conflicts.json"  # 裏の git が OFF のキャラはキャラフォルダ直下（同期の対象外）


def _conflicts_file(char_root: Path) -> Path:
    if is_repo(char_root):
        loose = char_root / LOOSE_CONFLICTS
        if loose.is_file():  # 後から git を ON にした：直下の記録を .git の中へ寄せる
            try:
                os.replace(loose, char_root / ".git" / CONFLICTS)
            except OSError:
                pass
        return char_root / ".git" / CONFLICTS
    return char_root / LOOSE_CONFLICTS


def add_conflicts(char_root: Path, rows: list[dict[str, Any]]) -> list[str]:
    """同期先との合わせ（memtargets）で両方変わっていたファイルを記録する。rows は path / ours / theirs / merged / how。

    同じパスがまだ直されずに残っていれば、新しい方で置き換える。大きすぎる物は記録しない。
    """
    if not rows:
        return []
    items = {x["path"]: x for x in _load(char_root)}
    at = datetime.now().astimezone().isoformat(timespec="seconds")
    got = []
    for r in rows:
        texts = {k: r.get(k) for k in ("ours", "theirs", "merged")}
        if any(isinstance(v, str) and len(v.encode("utf-8")) > TEXT_MAX for v in texts.values()):
            continue
        items[r["path"]] = {"path": r["path"], "at": at, "how": r.get("how") or "lines", "base": None,
                             "origin": "target", **texts}
        got.append(r["path"])
    _save(char_root, list(items.values()))
    return got


def _load(char_root: Path) -> list[dict[str, Any]]:
    f = _conflicts_file(char_root)
    if not f.is_file():
        return []
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return [x for x in data if isinstance(x, dict) and isinstance(x.get("path"), str)] if isinstance(data, list) else []


def _save(char_root: Path, items: list[dict[str, Any]]) -> None:
    f = _conflicts_file(char_root)
    if not items:
        f.unlink(missing_ok=True)
        return
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f)


def _names(char_root: Path, git: GitRunner, *args: str) -> set[str]:
    r = git(char_root, *args, "-z")
    return {p for p in r.stdout.split("\0") if p} if r.returncode == 0 else set()


def _blob(char_root: Path, rev: Optional[str], path: str) -> Optional[bytes]:
    if not rev:
        return None
    r = subprocess.run(["git", "show", f"{rev}:{path}"], cwd=str(char_root), capture_output=True)
    return r.stdout if r.returncode == 0 else None


def _text(b: Optional[bytes]) -> Optional[str]:
    if b is None:
        return None
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _how(path: str, related: bool) -> str:
    if path.endswith(".json"):
        return "json"
    if path.endswith((".md", ".txt", ".jsonl")):
        return "union" if related else "lines"
    return "ours"


def _record(char_root: Path, ours_rev: str, theirs_rev: str, merged_rev: str, git: GitRunner) -> list[str]:
    """合流コミットを見て、両方の端末で変わっていたファイルを記録する。記録したパスを返す。"""
    r = git(char_root, "merge-base", ours_rev, theirs_rev)
    base_rev = r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None
    if base_rev:
        both = (_names(char_root, git, "diff", "--name-only", base_rev, ours_rev)
                & _names(char_root, git, "diff", "--name-only", base_rev, theirs_rev))
    else:  # 履歴がつながっていない：両方にあって中身が違うもの
        both = (_names(char_root, git, "ls-tree", "-r", "--name-only", ours_rev)
                & _names(char_root, git, "ls-tree", "-r", "--name-only", theirs_rev))
    both &= _names(char_root, git, "diff", "--name-only", ours_rev, theirs_rev)
    both -= {".gitignore", ".gitattributes"}
    if not both:
        return []
    items = {x["path"]: x for x in _load(char_root)}
    at = datetime.now().astimezone().isoformat(timespec="seconds")
    got = []
    for path in sorted(both):
        vers = {k: _blob(char_root, rev, path) for k, rev in
                (("base", base_rev), ("ours", ours_rev), ("theirs", theirs_rev), ("merged", merged_rev))}
        if any(v is not None and len(v) > TEXT_MAX for v in vers.values()):
            continue
        texts = {k: _text(v) for k, v in vers.items()}
        if any(vers[k] is not None and texts[k] is None for k in vers):
            continue  # 文字でないファイルは記録しない（手元のまま）
        # 直す前にまたぶつかったら、新しい方で置き換える（手元 = この合流の直前の手元）
        items[path] = {"path": path, "at": at, "how": _how(path, base_rev is not None), **texts}
        got.append(path)
    _save(char_root, list(items.values()))
    return got


def conflicts(char_root: Path) -> list[dict[str, Any]]:
    """残っているぶつかり（中身なし）。"""
    return [{"path": x["path"], "at": x.get("at"), "how": x.get("how")} for x in _load(char_root)]


def conflict(char_root: Path, path: str) -> dict[str, Any]:
    """1つのぶつかりの中身：base / ours / theirs / merged と、今のファイル（current）。"""
    for x in _load(char_root):
        if x["path"] == path:
            f = char_root / path
            cur = f.read_text(encoding="utf-8", errors="replace") if f.is_file() else None
            return {**x, "current": cur, "changed": cur != x.get("merged")}
    raise ValueError(f"conflict_not_found:{path}")


def resolve(char_root: Path, path: str, *, pick: Optional[str] = None, text: Optional[str] = None,
            git: GitRunner = _git) -> dict[str, Any]:
    """ぶつかりを直す。pick（ours / theirs / merged / base / current）か text（手で直した中身）。

    書いた中身で commit して記録から消す。merged を選んで今のファイルも合流のままなら commit しない。
    """
    items = _load(char_root)
    hit = next((x for x in items if x["path"] == path), None)
    if hit is None:
        raise ValueError(f"conflict_not_found:{path}")
    if text is None and pick not in PICKS:
        raise ValueError(f"bad_pick:{pick}")
    if text is None and pick == "base" and hit.get("origin") == "target":
        raise ValueError("no_base")  # 前の版を持っていない記録（同期先との合わせ）。消してしまわないように
    target = char_root / path
    if char_root.resolve() not in target.resolve().parents:
        raise ValueError(f"bad_path:{path}")
    if text is None and pick == "current":
        pass  # 書かない（記録を消して、変わっていれば commit するだけ）
    elif (body := text if text is not None else hit.get(pick)) is None:  # その版では消えていた
        target.unlink(missing_ok=True)
    else:
        target.parent.mkdir(parents=True, exist_ok=True)
        cur = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else None
        if cur != body:
            target.write_text(body, encoding="utf-8", newline="")
    committed = is_repo(char_root) and \
        commit(char_root, f"memory(fix): ぶつかりを直した {path} ({'text' if text is not None else pick})", git)
    _save(char_root, [x for x in items if x["path"] != path])
    return {"path": path, "committed": committed, "left": len(items) - 1}
