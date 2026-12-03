"""AI が書き換えたファイルの控え（発言ごと）。差分を見せて、その発言の分を戻す。

write_artifact / edit_artifact は書く前の中身を、run_cmd は走らせる前後でワークスペースを見比べて拾う。
控えは runtime/changes/ に置く：

* turns/<turn_id>.json … その発言で変わったファイルごとに、前（before）と後（after）の中身の sha256
* blobs/<sha256>       … 中身そのもの（同じ中身は1つだけ）

before が null ＝その発言で新しく作ったファイル、after が null ＝消したファイル。
戻す時は「今の中身が after のまま」のファイルだけ戻す。あとで変わったファイルがあれば、
M341 を残して何もせずに返す（conflicts に並べる）。上書きしてよければ force で戻す。戻したら undo に戻す直前の中身を残すので、戻したのを取り消せる。
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from . import errors

# run_cmd の見比べで見ないフォルダ（作り直せる物・大きくなりがちな物）
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache", ".pytest_cache", ".ruff_cache",
             ".tox", "dist", "build", "target", ".next", ".cache", ".idea", ".vscode"}
# secret_guard（キーの保護）が入っていればそれに任せる。無ければ最低限これだけは控えに取らない
_FALLBACK_SECRET = {".git", ".ssh", ".gnupg", ".aws", "secrets", ".secrets"}


def _secret(rel: Path) -> bool:
    try:
        from . import secret_guard  # type: ignore[attr-defined]

        return secret_guard.denied_reason(rel) is not None
    except (ImportError, AttributeError):
        parts = [p.lower() for p in rel.parts]
        return any(p in _FALLBACK_SECRET or p == ".env" or p.startswith(".env.") for p in parts)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _read(p: Path) -> Optional[bytes]:
    try:
        return p.read_bytes() if p.is_file() else None
    except OSError:
        return None


def _text(data: Optional[bytes]) -> Optional[str]:
    """表示用の文字。無い時は ""、文字でない（NUL を含む・UTF-8 で読めない）時は None。"""
    if data is None:
        return ""
    if b"\0" in data[:8192]:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def line_counts(before: Optional[bytes], after: Optional[bytes]) -> tuple[int, int]:
    """足した行・消した行の数。文字でなければ (0, 0)。"""
    a, b = _text(before), _text(after)
    if a is None or b is None:
        return 0, 0
    plus = minus = 0
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a.splitlines(), b.splitlines(), autojunk=False).get_opcodes():
        if op in ("replace", "delete"):
            minus += i2 - i1
        if op in ("replace", "insert"):
            plus += j2 - j1
    return plus, minus


# ---------------------------------------------------------------- run_cmd の見比べ用（中身の手元控え）

class _ContentCache:
    """(path, mtime_ns, size) → 中身。run_cmd のたびにワークスペース全部を読み直さないため。"""

    def __init__(self, cap_bytes: int = 64 * 1024 * 1024):
        self.cap = cap_bytes
        self.data: dict[str, tuple[int, int, bytes]] = {}
        self.total = 0
        self.lock = threading.Lock()

    def get(self, p: Path, st: os.stat_result) -> Optional[bytes]:
        key = str(p)
        with self.lock:
            hit = self.data.get(key)
            if hit and hit[0] == st.st_mtime_ns and hit[1] == st.st_size:
                return hit[2]
        data = _read(p)
        if data is None:
            return None
        with self.lock:
            old = self.data.pop(key, None)
            if old:
                self.total -= len(old[2])
            if self.total + len(data) > self.cap:
                self.data.clear()
                self.total = 0
            self.data[key] = (st.st_mtime_ns, st.st_size, data)
            self.total += len(data)
        return data


_CACHE = _ContentCache()


@dataclass
class Snapshot:
    files: dict[str, tuple[int, int]] = field(default_factory=dict)  # rel -> (mtime_ns, size)
    content: dict[str, bytes] = field(default_factory=dict)
    partial: bool = False
    truncated: bool = False  # 件数の上限で打ち切った（載っていないファイルが「無い」とは限らない）


def snapshot(workspace: Path, *, max_files: int = 5000, max_bytes: int = 1024 * 1024) -> Snapshot:
    root = workspace.resolve()
    snap = Snapshot()
    if not root.is_dir():
        return snap
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not _secret(Path(dirpath, d).relative_to(root))]
        for name in filenames:
            p = Path(dirpath, name)
            rel = p.relative_to(root)
            if _secret(rel):
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            if len(snap.files) >= max_files:
                snap.partial = True
                snap.truncated = True
                return snap
            key = rel.as_posix()
            snap.files[key] = (st.st_mtime_ns, st.st_size)
            if st.st_size <= max_bytes:
                data = _CACHE.get(p, st)
                if data is not None:
                    snap.content[key] = data
            else:
                snap.partial = True
    return snap


# ---------------------------------------------------------------- 控えの置き場

class ChangeStore:
    def __init__(self, root: Path, *, keep_turns: int = 300, max_file_bytes: int = 2 * 1024 * 1024):
        self.root = root
        self.keep_turns = keep_turns
        self.max_file_bytes = max_file_bytes
        self.lock = threading.RLock()

    @property
    def turns_dir(self) -> Path:
        return self.root / "turns"

    @property
    def blobs_dir(self) -> Path:
        return self.root / "blobs"

    def turn(self, room_id: str, turn_id: str, speaker: str, workspace: Path) -> "TurnChanges":
        return TurnChanges(self, room_id, turn_id, speaker, workspace)

    # ---- 書く

    def put_blob(self, data: Optional[bytes]) -> Optional[str]:
        if data is None:
            return None
        h = _sha(data)
        p = self.blobs_dir / h
        if not p.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            tmp = p.with_suffix(".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, p)
        return h

    def blob(self, h: Optional[str]) -> Optional[bytes]:
        if h is None:
            return None
        return _read(self.blobs_dir / h)

    def _turn_path(self, turn_id: str) -> Path:
        safe = "".join(ch for ch in turn_id if ch.isalnum() or ch in "-_")
        return self.turns_dir / f"{safe}.json"

    def load(self, turn_id: str) -> Optional[dict[str, Any]]:
        try:
            return json.loads(self._turn_path(turn_id).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None

    def save(self, rec: dict[str, Any]) -> None:
        p = self._turn_path(rec["turn_id"])
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, p)

    def prune(self) -> None:
        """古い発言の控えから捨てる。どこからも指されなくなった中身も消す。"""
        with self.lock:
            turns = sorted(self.turns_dir.glob("*.json"), key=lambda p: p.stat().st_mtime) if self.turns_dir.is_dir() else []
            drop = turns[:-self.keep_turns] if self.keep_turns > 0 and len(turns) > self.keep_turns else []
            if not drop:
                return
            for p in drop:
                p.unlink(missing_ok=True)
            used: set[str] = set()
            for p in self.turns_dir.glob("*.json"):
                try:
                    rec = json.loads(p.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                for f in rec.get("files", {}).values():
                    used.update(h for h in (f.get("before"), f.get("after"), f.get("undo")) if h)
            for b in self.blobs_dir.glob("*"):
                if b.name not in used:
                    b.unlink(missing_ok=True)

    # ---- 読む

    def summary(self, rec: dict[str, Any]) -> dict[str, Any]:
        ws = Path(rec["workspace"])
        files = []
        for rel, f in rec.get("files", {}).items():
            now = _read(ws / rel)
            now_h = _sha(now) if now is not None else None
            if f.get("skipped"):
                state = "skipped"
            elif now_h == f.get("after"):
                state = "applied"
            elif now_h == f.get("before"):
                state = "reverted"
            else:
                state = "changed"  # あとで別の誰かが変えた
            files.append({"path": rel, "plus": f.get("plus", 0), "minus": f.get("minus", 0), "state": state,
                          "created": f.get("before") is None and not f.get("skipped"),
                          "deleted": f.get("after") is None and not f.get("skipped"), "how": f.get("how", [])})
        return {"turn_id": rec["turn_id"], "room_id": rec["room_id"], "speaker": rec.get("speaker"),
                "ts": rec.get("ts"), "reverted": any("undo" in f for f in rec.get("files", {}).values()), "partial": bool(rec.get("partial")),
                "files": files}

    def list(self, room_id: Optional[str] = None, turn_ids: Optional[list[str]] = None) -> list[dict[str, Any]]:
        out = []
        if turn_ids is not None:
            recs = [self.load(t) for t in turn_ids]
        else:
            recs = []
            if self.turns_dir.is_dir():
                for p in sorted(self.turns_dir.glob("*.json")):
                    try:
                        recs.append(json.loads(p.read_text(encoding="utf-8")))
                    except (OSError, json.JSONDecodeError):
                        continue
        for rec in recs:
            if rec and rec.get("files") and (room_id is None or rec.get("room_id") == room_id):
                out.append(self.summary(rec))
        return out

    def show(self, turn_id: str, path: str) -> dict[str, Any]:
        rec = self.load(turn_id)
        if not rec or path not in rec.get("files", {}):
            raise KeyError(f"{turn_id}:{path}")
        f = rec["files"][path]
        before, after = self.blob(f.get("before")), self.blob(f.get("after"))
        now = _read(Path(rec["workspace"]) / path)
        bt, at, nt = _text(before), _text(after), _text(now)
        return {"turn_id": turn_id, "path": path, "binary": bt is None or at is None,
                "before": bt, "after": at, "current": nt, "skipped": f.get("skipped"),
                "created": f.get("before") is None, "deleted": f.get("after") is None}

    # ---- 戻す・戻したのを取り消す

    def revert(self, turn_id: str, paths: Optional[list[str]] = None, *, force: bool = False,
               undo: bool = False) -> dict[str, Any]:
        """undo=False：その発言の前の中身に戻す。undo=True：戻す直前の中身に戻し直す（戻したのを取り消す）。"""
        with self.lock:
            rec = self.load(turn_id)
            if not rec:
                raise errors.TTLError("F340", "changes", "revert", f"控えが無い（{turn_id}）")
            ws = Path(rec["workspace"]).resolve()
            targets = [p for p in (paths or list(rec["files"])) if p in rec["files"] and not rec["files"][p].get("skipped")]
            conflicts, plan, refused = [], [], []
            for rel in targets:
                f = rec["files"][rel]
                dst = (ws / rel).resolve()
                if dst != ws and ws not in dst.parents:
                    raise errors.TTLError("F042", "changes", "revert", f"ワークスペースの外（{rel}）")
                now = _read(dst)
                now_h = _sha(now) if now is not None else None
                expect = f.get("undo_from") if undo else f.get("after")
                want = f.get("undo") if undo else f.get("before")
                if undo and "undo" not in f:
                    continue  # この時に戻していないファイル
                if now_h == want:
                    continue  # もうその中身
                if (not undo and want is None and _unproven_create(rec, f)):
                    # 打ち切った見比べでは「新しく作った」と言い切れない。既存のファイルを消さないよう断る
                    refused.append(rel)
                    continue
                if now_h != expect:
                    conflicts.append(rel)
                    if not force:
                        continue
                plan.append((rel, dst, now, now_h, want))
            if refused:
                errors.minor("M341", "changes", "revert", turn_id, ("unproven:" + ",".join(refused))[:200])
            if conflicts and not force:
                errors.minor("M341", "changes", "revert", turn_id, ",".join(conflicts)[:200])
                out = {"turn_id": turn_id, "done": [], "conflicts": conflicts}
                if refused:
                    out["refused"] = refused
                return out
            done = []
            for rel, dst, now, now_h, want in plan:
                f = rec["files"][rel]
                if not undo:
                    f["undo"] = self.put_blob(now)  # 戻す直前の中身（無ければ None）
                    f["undo_from"] = want
                if want is None:
                    dst.unlink(missing_ok=True)
                else:
                    data = self.blob(want)
                    if data is None:
                        raise errors.TTLError("F340", "changes", "revert", f"控えの中身が無い（{rel}）")
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    tmp = dst.with_name(dst.name + ".ttl-revert.tmp")
                    tmp.write_bytes(data)
                    os.replace(tmp, dst)
                if undo:
                    f.pop("undo", None)
                    f.pop("undo_from", None)
                done.append(rel)
            rec["reverted_at"] = time.time() if any("undo" in f for f in rec["files"].values()) else None
            self.save(rec)
            out = {"turn_id": turn_id, "done": done, "conflicts": conflicts}
            if refused:
                out["refused"] = refused
            return out


def _unproven_create(rec: dict[str, Any], f: dict[str, Any]) -> bool:
    """run_cmd の見比べだけで「新しく作った」とされたファイルで、その見比べが打ち切られていた（前の版の控えは
    partial としか分からないので、打ち切りとみなす）。"""
    if f.get("before") is not None or f.get("how") != ["run_cmd"]:
        return False
    return bool(rec.get("partial")) and bool(rec.get("truncated", True))


class TurnChanges:
    """1つの発言の分。最初に変わった時に turns/<turn_id>.json を作る。"""

    def __init__(self, store: ChangeStore, room_id: str, turn_id: str, speaker: str, workspace: Path):
        self.store = store
        self.room_id = room_id
        self.turn_id = turn_id
        self.speaker = speaker
        self.workspace = workspace.resolve()
        self.rec: Optional[dict[str, Any]] = None
        self.created: set[str] = set()  # この発言で新しくできたファイル（作った会話窓の控え用）
        self.removed: set[str] = set()

    @property
    def touched(self) -> bool:
        return bool(self.rec and self.rec.get("files"))

    def _record(self) -> dict[str, Any]:
        if self.rec is None:
            self.rec = {"turn_id": self.turn_id, "room_id": self.room_id, "speaker": self.speaker, "ts": time.time(),
                        "workspace": str(self.workspace), "files": {}, "reverted_at": None}
        return self.rec

    def note(self, rel: str, before: Optional[bytes], after: Optional[bytes], how: str) -> None:
        """rel の前後を控える。同じ発言で何度変えても before は最初のまま。"""
        if before is None and after is not None:
            self.created.add(rel)
            self.removed.discard(rel)
        elif after is None and before is not None:
            self.removed.add(rel)
            self.created.discard(rel)
        with self.store.lock:
            files = self._record()["files"]
            f = files.get(rel)
            big = max(len(before or b""), len(after or b"")) > self.store.max_file_bytes
            if f is None:
                if before == after:
                    return
                f = files[rel] = {"how": []}
                if big:
                    f["skipped"] = "too_big"
                    errors.minor("M340", "changes", how, rel, "too_big")
                else:
                    f["before"] = self.store.put_blob(before)
            if how not in f["how"]:
                f["how"].append(how)
            if not f.get("skipped"):
                if big:
                    f.pop("before", None)
                    f.pop("after", None)
                    f["skipped"] = "too_big"
                    errors.minor("M340", "changes", how, rel, "too_big")
                else:
                    f["after"] = self.store.put_blob(after)
                    f["plus"], f["minus"] = line_counts(self.store.blob(f.get("before")), after)
                    if f.get("before") == f.get("after"):
                        del files[rel]  # 同じ発言の中で元に戻った
            self.store.save(self.rec)
        self.store.prune()

    # ---- write_artifact / edit_artifact

    def before_file(self, path: Path) -> tuple[str, Optional[bytes]]:
        return path.resolve().relative_to(self.workspace).as_posix(), _read(path)

    def after_file(self, pending: tuple[str, Optional[bytes]], how: str) -> None:
        rel, before = pending
        self.note(rel, before, _read(self.workspace / rel), how)

    # ---- run_cmd

    def before_cmd(self) -> Snapshot:
        return snapshot(self.workspace)

    def after_cmd(self, before: Snapshot) -> None:
        after = snapshot(self.workspace)
        truncated = before.truncated or after.truncated
        if truncated:
            # 片方でも件数で打ち切っていたら、両方に載っているファイルだけを見比べる。
            # 片方に無いのは「作った・消した」ではなく「数え漏れ」かもしれないので控えない
            paths = set(before.files) & set(after.files)
        else:
            paths = set(before.files) | set(after.files)
        for rel in sorted(paths):
            if before.files.get(rel) == after.files.get(rel):
                continue
            if rel in before.files and rel not in before.content:
                self.note_skipped(rel, "run_cmd")  # 前の中身を持っていない（大きすぎた）
                continue
            new = after.content.get(rel) if rel in after.files else None
            if rel in after.files and new is None:
                self.note_skipped(rel, "run_cmd")
                continue
            self.note(rel, before.content.get(rel), new, "run_cmd")
        if before.partial or after.partial:
            with self.store.lock:
                if self.rec:
                    self.rec["partial"] = True
                    self.rec["truncated"] = bool(self.rec.get("truncated")) or truncated
                    self.store.save(self.rec)

    def note_skipped(self, rel: str, how: str) -> None:
        with self.store.lock:
            files = self._record()["files"]
            f = files.setdefault(rel, {"how": []})
            if how not in f["how"]:
                f["how"].append(how)
            f.pop("before", None)
            f.pop("after", None)
            f["skipped"] = "too_big"
            errors.minor("M340", "changes", how, rel, "too_big")
            self.store.save(self.rec)
