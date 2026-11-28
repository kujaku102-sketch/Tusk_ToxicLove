"""記憶の同期先：キャラごと・グループごとに別々（docs/spec/04 §4）。

TTL 全体で1つの送り先を持つのはやめた。キャラは自分の家（例：たすこ → Nanakiba-Tasko リポ）へ、
グループはグループの会話をグループの送り先へ。設定はユーザーデータの memory_sync.json
（tools/memory_sync と同じファイル・同じ書き方。リポ名やフォルダはリポジトリに書かない）。

    {"schema_version": 1,
     "characters": {"nanakiba_tasko": {"provider": "github", "repo": "<owner>/Nanakiba-Tasko", "branch": "main"}},
     "groups":     {"lab": {"provider": "drive", "path": "G:\\\\マイドライブ\\\\TTL"}}}

送り先の種類（PROVIDERS に足せば増やせる）
  github ：GitHub の非公開リポ。gh コマンドのログインで API を叩く（clone しない。リポの他のファイルは触らない）
  drive  ：フォルダ。Google ドライブ（パソコン版）の同期フォルダを選べば Drive に上がる
  gdrive ：Google の API で Docs と対応づける形（tools/memory_sync の外部ツールが受け持つ。本体は触らない）

送る物
  キャラ   ：long_term_memory/ と focus_cache の決まったファイル（include_prefixes / include_files で変えられる）。
            手元メモ（focus_cache/sessions/）は送らない
  グループ ：room.json（部屋の設定）と history.jsonl（会話）。送り先の中では ttl_rooms/<room_id>/ に置く

消さない：片方にしか無いファイルは向こうへ足す。
前回そろえた版の印（runtime/memory_sync_base.json、端末ごと）と比べて、片方だけ変わっていればその側を採る。
両方で変わっていた時（と、印がまだ無くて違う時）だけ合わせて（memmerge）、ぶつかり画面（memgit の記録）に載せる
  diary_log*.md → 見出しごとの和集合 / state.json → 新しい方＋累積の印は残す / *.jsonl → id ごとの和集合 /
  *.json → キーの和集合（ぶつかったキーは手元）/ ほか → 長い方（同じ長さで中身が違えば手元を送る、M232）
手元を書き換える前に .sync_backups/<日時>/ に控えを取る。
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Optional

from . import errors, memmerge

CONFIG_NAME = "memory_sync.json"
STATE_NAME = "memory_sync_state.json"  # runtime/ に置く、最後に同期した結果（画面に出すだけ）
PROVIDERS = ("github", "drive", "gdrive")  # 本体が送れる種類（gdrive は token.json＋mappings がある時ネイティブ実行）
EXTERNAL = ("gdrive",)  # token 不在などの環境では外部ツール（tools/memory_sync）へ委譲
_EXTERNAL_NOTED: set[tuple[str, str]] = set()  # 外部委譲の M232 は1プロセスにつき1回だけ記録してノイズを防ぐ
DISTRIBUTION_REPOS = {"tusk_toxiclove"}  # 配布物のリポ。ここに記憶を入れるのは絶対にだめ

DEFAULT_INCLUDE_PREFIXES = ["long_term_memory/"]
DEFAULT_INCLUDE_FILES = [
    "focus_cache/current_focus.md",
    "focus_cache/landmine.md",
    "focus_cache/state.json",
    "focus_cache/associative_routes.json",
]
FORBIDDEN_PREFIXES = ("focus_cache/sessions/", ".git/", ".sync_backups/")
GROUP_DIR = "ttl_rooms"

GhRunner = Callable[..., Any]


def _fail(step: str, reason: str) -> errors.TTLError:
    return errors.TTLError("F223", "memtargets", step, reason)


def _sync_fail(step: str, reason: str) -> errors.TTLError:
    return errors.TTLError("F222", "memtargets", step, reason)


# ---------------------------------------------------------------- 設定

def config_path(user_data: Path) -> Path:
    return user_data / CONFIG_NAME


def load_config(user_data: Path) -> dict[str, Any]:
    p = config_path(user_data)
    data: dict[str, Any] = {}
    if p.is_file():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise _fail("config", f"{CONFIG_NAME}:{exc}") from exc
    if not isinstance(data, dict):
        data = {}
    data.setdefault("schema_version", 1)
    for k in ("characters", "groups"):
        if not isinstance(data.get(k), dict):
            data[k] = {}
    return data


def save_config(user_data: Path, data: dict[str, Any]) -> None:
    p = config_path(user_data)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def _section(scope: str) -> str:
    if scope not in ("character", "group"):
        raise ValueError(f"scope は character / group: {scope}")
    return "characters" if scope == "character" else "groups"


def get_target(user_data: Path, scope: str, key: str) -> Optional[dict[str, Any]]:
    t = load_config(user_data)[_section(scope)].get(key)
    return t if isinstance(t, dict) and t.get("enabled", True) is not False else None


def parse_repo(text: str) -> Optional[tuple[str, str]]:
    """owner/repo、https://github.com/o/r(.git)、git@github.com:o/r(.git) → (o, r)。"""
    s = (text or "").strip()
    m = re.match(r"^(?:https?://(?:[^@/]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)?"
                 r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$", s)
    return (m.group(1), m.group(2)) if m else None


def normalize(target: dict[str, Any], user_data: Optional[Path] = None) -> dict[str, Any]:
    """画面・CUI から来た送り先を、保存する形にそろえる。おかしければ F223。"""
    kind = str(target.get("provider") or target.get("kind") or "").lower()
    keep = {k: target[k] for k in ("include_prefixes", "include_files", "exclude_files", "dir") if k in target}
    if kind == "github":
        parsed = parse_repo(str(target.get("repo") or target.get("url") or ""))
        if not parsed:
            raise _fail("target", "bad_repo")
        if parsed[1].lower() in DISTRIBUTION_REPOS:
            raise _fail("target", f"distribution_repo:{parsed[0]}/{parsed[1]}")
        out = {"provider": "github", "repo": f"{parsed[0]}/{parsed[1]}",
               "branch": str(target.get("branch") or "main").strip() or "main"}
        if target.get("allow_public"):
            out["allow_public"] = True
        return {**out, **keep}
    if kind == "drive":
        raw = str(target.get("path") or "").strip().strip('"')
        if not raw:
            raise _fail("target", "no_path")
        if user_data is not None:
            try:
                Path(raw).resolve().relative_to(Path(user_data).resolve())
                raise _fail("target", "inside_user_data")  # 自分の中へ写すのはだめ
            except ValueError:
                pass
        return {"provider": "drive", "path": raw, **keep}
    if kind in EXTERNAL:
        return dict(target)
    raise _fail("target", f"unknown_provider:{kind or '-'}")


def set_target(user_data: Path, scope: str, key: str, target: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """送り先を書く（None で外す＝手元だけ）。外部ツールの項目（mappings など）は残す。"""
    data = load_config(user_data)
    sec = data[_section(scope)]
    if target is None:
        sec.pop(key, None)
        save_config(user_data, data)
        return None
    t = normalize(target, user_data)
    old = sec.get(key) if isinstance(sec.get(key), dict) else {}
    if old.get("provider") == t["provider"]:
        t = {**{k: v for k, v in old.items() if k not in ("enabled",)}, **t}
    sec[key] = t
    save_config(user_data, data)
    return t


def label(t: Optional[dict[str, Any]]) -> str:
    if not t:
        return ""
    if t.get("provider") == "github":
        b = t.get("branch") or "main"
        return str(t.get("repo")) + ("" if b == "main" else f"@{b}")
    if t.get("provider") == "drive":
        return str(t.get("path"))
    return str(t.get("folder_id") or t.get("provider"))


def known(user_data: Path, legacy_remote: Optional[str] = None) -> list[dict[str, Any]]:
    """もう使っている送り先（画面の候補）。前の版の TTL 全体の push 先も1つ目に出す。"""
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    cand: list[dict[str, Any]] = []
    if legacy_remote and parse_repo(legacy_remote):
        o, r = parse_repo(legacy_remote)  # type: ignore[misc]
        cand.append({"provider": "github", "repo": f"{o}/{r}"})
    data = load_config(user_data)
    for sec in ("characters", "groups"):
        cand += [t for t in data[sec].values() if isinstance(t, dict)]
    for t in cand:
        p = t.get("provider")
        if p not in ("github", "drive"):
            continue
        k = (p, str(t.get("repo") if p == "github" else t.get("path")))
        if k in seen:
            continue
        seen.add(k)
        out.append({"provider": p, ("repo" if p == "github" else "path"): k[1]})
    return out


# ---------------------------------------------------------------- 最後の結果（画面用）

def _state_file(runtime: Path) -> Path:
    return runtime / STATE_NAME


def load_state(runtime: Path) -> dict[str, Any]:
    try:
        d = json.loads(_state_file(runtime).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_state(runtime: Path, scope: str, key: str, row: Optional[dict[str, Any]]) -> None:
    d = load_state(runtime)
    k = f"{scope}:{key}"
    if row is None:
        d.pop(k, None)
    else:
        d[k] = row
    runtime.mkdir(parents=True, exist_ok=True)
    _state_file(runtime).write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")


def forget_state(runtime: Path, scope: str, key: str) -> None:
    _save_state(runtime, scope, key, None)


# ---------------------------------------------------------------- 送り先（Store）

def blob_sha(data: bytes) -> str:
    return hashlib.sha1(f"blob {len(data)}\0".encode("utf-8") + data).hexdigest()


def gh_api(endpoint: str, *, method: str = "GET", body: Optional[dict[str, Any]] = None) -> Any:
    """gh api を叩く。ログインは gh のもの（トークンをファイルに持たない）。404 などは HTTP 番号を理由に入れる。"""
    gh = shutil.which("gh")
    if not gh:
        raise _fail("gh", "gh_not_installed")
    cmd = [gh, "api", endpoint, "-H", "Accept: application/vnd.github+json"]
    if method != "GET":
        cmd += ["-X", method]
    stdin = None
    if body is not None:
        cmd += ["--input", "-"]
        stdin = json.dumps(body, ensure_ascii=False)
    r = subprocess.run(cmd, input=stdin, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        msg = (r.stderr or r.stdout).strip()
        m = re.search(r"HTTP (\d{3})", msg)
        raise GhError(int(m.group(1)) if m else 0, msg[:200])
    return json.loads(r.stdout or "{}")


class GhError(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(f"HTTP {status}: {msg}" if status else msg)
        self.status = status


class GitHubStore:
    """リポの中の dir 以下だけを見る。書く時は1回の同期を1コミットにまとめる（Git Data API）。"""

    def __init__(self, repo: str, branch: str = "main", dir: str = "", *, allow_public: bool = False,
                 api: GhRunner = gh_api, who: str = "-"):
        self.repo, self.branch, self.allow_public, self.api, self.who = repo, branch, allow_public, api, who
        self.dir = dir.strip("/") + "/" if dir.strip("/") else ""
        self.head: Optional[str] = None
        self.blobs: dict[str, str] = {}
        self.pending: dict[str, str] = {}
        self.empty = False

    def _call(self, step: str, endpoint: str, **kw: Any) -> Any:
        try:
            return self.api(endpoint, **kw)
        except GhError as exc:
            if exc.status in (401, 403):
                raise _sync_fail(step, f"github_auth:{self.repo}") from exc
            raise
        except errors.TTLError:
            raise

    def check(self) -> None:
        try:
            meta = self._call("check", f"repos/{self.repo}")
        except GhError as exc:
            raise _fail("check", f"repo_not_found:{self.repo}" if exc.status == 404 else f"github:{exc}") from exc
        if not meta.get("private") and not self.allow_public:
            raise _fail("check", "remote_is_public")

    def list(self) -> dict[str, str]:
        try:
            ref = self._call("list", f"repos/{self.repo}/git/ref/heads/{self.branch}")
        except GhError as exc:
            if exc.status in (404, 409):  # 空のリポ（409）か、まだ無いブランチ
                self.empty, self.head, self.blobs = True, None, {}
                return {}
            raise _sync_fail("list", f"github:{exc}") from exc
        self.head = ref["object"]["sha"]
        try:
            tree = self._call("list", f"repos/{self.repo}/git/trees/{self.head}?recursive=1")
        except GhError as exc:
            raise _sync_fail("list", f"github:{exc}") from exc
        self.blobs = {}
        for item in tree.get("tree") or []:
            p = str(item.get("path") or "")
            if item.get("type") == "blob" and p.startswith(self.dir):
                self.blobs[p[len(self.dir):]] = str(item.get("sha") or "")
        return dict(self.blobs)

    def read(self, rel: str) -> bytes:
        try:
            obj = self._call("read", f"repos/{self.repo}/git/blobs/{self.blobs[rel]}")
        except GhError as exc:
            raise _sync_fail("read", f"github:{rel}:{exc}") from exc
        return base64.b64decode("".join(str(obj.get("content") or "").split()))

    def write(self, rel: str, text: str) -> None:
        self.pending[rel] = text

    def flush(self, message: str) -> None:
        if not self.pending:
            return
        try:
            if self.empty or self.head is None:
                # Git Data API は空のリポで使えないので、最初だけ1ファイルずつ作る
                for rel, text in self.pending.items():
                    body = {"message": message, "branch": self.branch,
                            "content": base64.b64encode(text.encode("utf-8")).decode("ascii")}
                    self._call("push", f"repos/{self.repo}/contents/{self.dir}{rel}", method="PUT", body=body)
            else:
                base = self._call("push", f"repos/{self.repo}/git/commits/{self.head}")["tree"]["sha"]
                tree = self._call("push", f"repos/{self.repo}/git/trees", method="POST", body={
                    "base_tree": base,
                    "tree": [{"path": self.dir + rel, "mode": "100644", "type": "blob", "content": text}
                             for rel, text in sorted(self.pending.items())]})
                commit = self._call("push", f"repos/{self.repo}/git/commits", method="POST", body={
                    "message": message, "tree": tree["sha"], "parents": [self.head]})
                # force なし：間に誰かが送っていたら 422 で断られる → 呼ぶ側で読み直してやり直す
                self._call("push", f"repos/{self.repo}/git/refs/heads/{self.branch}", method="PATCH",
                           body={"sha": commit["sha"], "force": False})
        except GhError as exc:
            if exc.status == 422:
                raise Retry() from exc
            raise _sync_fail("push", f"github:{exc}") from exc
        self.pending = {}


class Retry(Exception):
    """送る間に向こうが進んだ。読み直してもう1回。"""


class FolderStore:
    """ふつうのフォルダ（Google ドライブのパソコン版の同期フォルダなど）。"""

    def __init__(self, root: Path, dir: str = ""):
        self.base = Path(root)
        self.root = self.base / dir if dir else self.base

    def check(self) -> None:
        if not self.base.is_dir():
            raise _fail("check", "folder_missing")

    def list(self) -> dict[str, str]:
        out: dict[str, str] = {}
        if not self.root.is_dir():
            return out
        for p in sorted(self.root.rglob("*")):
            if p.is_file() and not p.name.endswith(".tmp"):
                try:
                    out[p.relative_to(self.root).as_posix()] = blob_sha(p.read_bytes())
                except OSError:
                    continue
        return out

    def read(self, rel: str) -> bytes:
        return (self.root / rel).read_bytes()

    def write(self, rel: str, text: str) -> None:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(text, encoding="utf-8", newline="")
        os.replace(tmp, p)

    def flush(self, message: str) -> None:
        return None


def make_store(t: dict[str, Any], dir: str, *, api: GhRunner = gh_api, who: str = "-") -> Any:
    p = t.get("provider")
    d = str(t.get("dir") if t.get("dir") is not None else dir)
    if p == "github":
        return GitHubStore(str(t["repo"]), str(t.get("branch") or "main"), d,
                           allow_public=bool(t.get("allow_public")), api=api, who=who)
    if p == "drive":
        return FolderStore(Path(str(t["path"])), d)
    raise _fail("target", f"unknown_provider:{p}")


# ---------------------------------------------------------------- 手元のファイル

def char_scope(t: dict[str, Any]) -> Callable[[str], bool]:
    prefixes = list(t.get("include_prefixes") or DEFAULT_INCLUDE_PREFIXES)
    files = set(t.get("include_files") or DEFAULT_INCLUDE_FILES)
    excl = set(t.get("exclude_files") or [])

    def ok(rel: str) -> bool:
        rel = rel.strip("/")
        if ".." in rel.split("/") or rel in excl or any(rel.startswith(f) for f in FORBIDDEN_PREFIXES) or rel.endswith(".tmp"):
            return False
        return rel in files or any(rel.startswith(p) for p in prefixes)

    return ok


def char_files(char_root: Path, ok: Callable[[str], bool]) -> dict[str, Path]:
    out = {}
    for p in sorted(char_root.rglob("*")) if char_root.is_dir() else []:
        if p.is_file():
            rel = p.relative_to(char_root).as_posix()
            if ok(rel):
                out[rel] = p
    return out


def group_files(rooms_dir: Path, room_id: str) -> dict[str, Path]:
    name = room_id.replace(":", "__").replace("/", "_")
    return {"room.json": rooms_dir / f"{room_id}.json", "history.jsonl": rooms_dir / "history" / f"{name}.jsonl"}


# ---------------------------------------------------------------- 合わせ方

def _text(b: Optional[bytes]) -> str:
    return b.decode("utf-8", errors="replace") if b is not None else ""


def _norm(s: str) -> str:
    return memmerge.normalize_newlines(s).strip()


def merge_file(rel: str, local: str, remote: str) -> tuple[str, bool]:
    """両方にあって違うファイルを合わせる。(合わせた中身, 決められたか)。決められない時は手元のまま。"""
    name = rel.rsplit("/", 1)[-1].lower()
    if "diary_log" in name and name.endswith(".md"):
        merged, _ = memmerge.merge_markdown_diary(remote, local)
        return merged, True
    if name.endswith(".jsonl"):
        return memmerge.merge_jsonl(local, remote), True
    if name.endswith(".json"):
        try:
            lo, ro = json.loads(local or "{}"), json.loads(remote or "{}")
        except json.JSONDecodeError:
            return local, False
        if not (isinstance(lo, dict) and isinstance(ro, dict)):
            return local, False
        if rel.endswith("state.json"):
            merged_obj, _ = memmerge.merge_state_json(lo, ro)
        else:
            merged_obj = {**ro, **lo}  # キーの和集合、ぶつかったら手元
        if merged_obj == lo:
            return local, True
        if merged_obj == ro:  # 書き方の違いで行ったり来たりしないように、同じ中身なら向こうの文字のまま
            return remote, True
        return json.dumps(merged_obj, ensure_ascii=False, indent=2) + "\n", True
    if len(_norm(remote)) > len(_norm(local)):
        return remote, True
    if len(_norm(local)) > len(_norm(remote)):
        return local, True
    return local, False


def text_hash(text: str) -> str:
    """前回そろえた版の印。改行の違い・前後の空白では変わらない。"""
    return hashlib.sha1(_norm(text).encode("utf-8")).hexdigest()


def sync_files(local: dict[str, Path], store: Any, *, ok: Callable[[str], bool], backup: Path,
               message: str, who: str = "-", place: Optional[Callable[[str], Path]] = None,
               base: Optional[dict[str, str]] = None) -> dict[str, Any]:
    """手元のファイル（rel → Path）と送り先を合わせる。消さない。

    place：向こうにしか無いファイルを手元のどこに置くか（無ければ local に載っている物だけ）。
    base ：前回そろえた時の中身の印（rel → text_hash）。片方だけ変わっていればその側を採る。
           両方変わっていた（か、前回の印が無くて違う）時だけ merge_file で合わせて conflicts に載せる。
    戻り値の base は今回そろえた印（呼ぶ側が保存する）。
    """
    stamp = time.strftime("%Y%m%d-%H%M%S")
    old = dict(base or {})
    out: dict[str, Any] = {}
    for attempt in range(2):
        pulled: list[str] = []
        pushed: list[str] = []
        kept: list[str] = []
        conflicts: list[dict[str, Any]] = []
        new_base = dict(old)
        remote = {k: v for k, v in store.list().items() if ok(k)}
        for rel in sorted(set(local) | set(remote)):
            lp = local.get(rel) or (place(rel) if place else None)
            lb = lp.read_bytes() if lp is not None and lp.is_file() else None
            rsha = remote.get(rel)
            if lb is None and rsha is None:
                continue
            if lb is not None and rsha is not None and blob_sha(lb) == rsha:
                new_base[rel] = text_hash(_text(lb))
                continue
            rb = store.read(rel) if rsha is not None else None
            lt, rt = _text(lb), _text(rb)
            if lb is not None and rb is not None and _norm(lt) == _norm(rt):
                new_base[rel] = text_hash(lt)
                continue
            if lb is None:
                merged = rt
            elif rb is None:
                merged = lt
            else:
                b = old.get(rel)
                if b is not None and b == text_hash(rt):
                    merged = lt  # 向こうは前回のまま → 手元で変えた分を送る
                elif b is not None and b == text_hash(lt):
                    merged = rt  # 手元は前回のまま → 向こうで変わった分を取り込む
                else:
                    merged, decided = merge_file(rel, lt, rt)
                    if not decided:  # 決められない：手元を残して送る。向こうの版はぶつかりに残る
                        kept.append(rel)
                        errors.minor("M232", "memtargets", "merge", who, f"kept_local:{rel}")
                    conflicts.append({"path": rel, "ours": lt, "theirs": rt, "merged": merged,
                                      "how": _how(rel), "first": b is None})
            if (lb is None or _norm(merged) != _norm(lt)) and lp is not None:
                if lb is not None:
                    bk = backup / stamp / rel
                    bk.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(lp, bk)
                lp.parent.mkdir(parents=True, exist_ok=True)
                lp.write_text(merged, encoding="utf-8", newline="")
                pulled.append(rel)
            if rb is None or _norm(merged) != _norm(rt):
                store.write(rel, merged)
                pushed.append(rel)
            new_base[rel] = text_hash(merged)
        try:
            store.flush(message)
        except Retry:
            if attempt:
                raise _sync_fail("push", "remote_moved")
            continue
        out = {"pulled": pulled, "pushed": pushed, "kept": kept, "conflicts": conflicts, "base": new_base}
        break
    return out


def _how(rel: str) -> str:
    name = rel.rsplit("/", 1)[-1].lower()
    if "diary_log" in name and name.endswith(".md"):
        return "union"
    if name.endswith(".jsonl"):
        return "union"
    if name.endswith(".json"):
        return "json"
    return "longer"


# ---------------------------------------------------------------- 前回そろえた版の印（端末ごと、runtime/）

BASE_NAME = "memory_sync_base.json"


def _base_file(runtime: Path) -> Path:
    return runtime / BASE_NAME


def load_base(runtime: Path, scope: str, key: str, t: dict[str, Any]) -> dict[str, str]:
    """その送り先と前回そろえた印。送り先が変わっていたら使わない（空から）。"""
    try:
        d = json.loads(_base_file(runtime).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    row = d.get(f"{scope}:{key}") if isinstance(d, dict) else None
    if not isinstance(row, dict) or row.get("target") != _target_id(t) or not isinstance(row.get("files"), dict):
        return {}
    return {str(k): str(v) for k, v in row["files"].items()}


def save_base(runtime: Path, scope: str, key: str, t: Optional[dict[str, Any]], files: Optional[dict[str, str]]) -> None:
    f = _base_file(runtime)
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
        d = d if isinstance(d, dict) else {}
    except (OSError, json.JSONDecodeError):
        d = {}
    k = f"{scope}:{key}"
    if t is None or files is None:
        d.pop(k, None)
    else:
        d[k] = {"target": _target_id(t), "files": files}
    runtime.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, f)


def _target_id(t: dict[str, Any]) -> str:
    return f"{t.get('provider')}|{label(t)}|{t.get('dir') or ''}"


# ---------------------------------------------------------------- 1件ずつ

def _note_external_once(target_key: str, provider: str) -> None:
    k = (target_key, provider)
    if k not in _EXTERNAL_NOTED:
        _EXTERNAL_NOTED.add(k)
        errors.minor("M232", "memtargets", "sync", target_key, f"external:{provider}")


def sync_character(user_data: Path, char_root: Path, *, api: GhRunner = gh_api,
                   target: Optional[dict[str, Any]] = None, message: Optional[str] = None,
                   runtime: Optional[Path] = None, gdrive_client: Optional[Any] = None) -> dict[str, Any]:
    cid = char_root.name
    t = target or get_target(user_data, "character", cid)
    if not t:
        return {"result": "local"}
    if t.get("provider") == "gdrive":
        from . import gdrive_native

        if gdrive_client is not None or gdrive_native.can_sync_native(t):
            return gdrive_native.sync_gdrive_target(char_root, t, client=gdrive_client, who=cid)
        _note_external_once(cid, "gdrive")
        return {"result": "external"}
    if t.get("provider") in EXTERNAL:
        _note_external_once(cid, str(t.get("provider")))
        return {"result": "external"}
    default_dir = "" if t.get("provider") == "github" else cid
    store = make_store(t, default_dir, api=api, who=cid)
    store.check()
    ok = char_scope(t)
    rt = runtime if runtime is not None else Path(user_data) / "runtime"
    res = sync_files(char_files(char_root, ok), store, ok=ok, backup=char_root / ".sync_backups",
                     message=message or f"memory(ttl): {cid}", who=cid, place=lambda rel: char_root / rel,
                     base=load_base(rt, "character", cid, t))
    save_base(rt, "character", cid, t, res.pop("base"))
    _keep_conflicts(char_root, res)
    return _done(res)


def _keep_conflicts(char_root: Path, res: dict[str, Any]) -> None:
    """両方で変わっていたファイルを、ぶつかり画面（memgit の記録）へ。中身は画面で見るだけで、送るのは合流の版。"""
    from . import memgit

    items = res.get("conflicts") or []
    res["conflicts"] = [x["path"] for x in items]
    if items:
        try:
            memgit.add_conflicts(char_root, items)
        except OSError as exc:
            errors.minor("M000", "memtargets", "conflicts", char_root.name, repr(exc)[:120])


def sync_group(user_data: Path, rooms_dir: Path, room_id: str, *, api: GhRunner = gh_api,
               target: Optional[dict[str, Any]] = None, message: Optional[str] = None,
               runtime: Optional[Path] = None) -> dict[str, Any]:
    t = target or get_target(user_data, "group", room_id)
    if not t:
        return {"result": "local"}
    if t.get("provider") in EXTERNAL:
        _note_external_once(room_id, str(t.get("provider")))
        return {"result": "external"}
    store = make_store(t, f"{GROUP_DIR}/{room_id}", api=api, who=room_id)
    store.check()
    files = group_files(rooms_dir, room_id)
    rt = runtime if runtime is not None else Path(user_data) / "runtime"
    res = sync_files(files, store, ok=lambda rel: rel in files,
                     backup=rooms_dir / ".sync_backups" / room_id,
                     message=message or f"memory(ttl): room {room_id}", who=room_id,
                     base=load_base(rt, "group", room_id, t))
    save_base(rt, "group", room_id, t, res.pop("base"))
    res["conflicts"] = [x["path"] for x in res.get("conflicts") or []]  # グループは画面で直さない（会話は和集合）
    return _done(res)


def _done(res: dict[str, Any]) -> dict[str, Any]:
    res["result"] = "pushed" if res["pushed"] else ("pulled" if res["pulled"] else "up_to_date")
    if res["pushed"] and res["pulled"]:
        res["result"] = "merged"
    return res


def record(runtime: Path, scope: str, key: str, res: Optional[dict[str, Any]], err: Optional[str] = None) -> None:
    row: dict[str, Any] = {"ts": round(time.time(), 1)}
    if err:
        row["error"] = err
    elif res:
        row.update({"result": res.get("result"), "pulled": len(res.get("pulled") or []),
                    "pushed": len(res.get("pushed") or []), "kept": len(res.get("kept") or []),
                    "conflicts": len(res.get("conflicts") or [])})
    _save_state(runtime, scope, key, row)


def status(user_data: Path, runtime: Path, chars: list[str], groups: list[dict[str, Any]],
           legacy_remote: Optional[str] = None) -> dict[str, Any]:
    """ネットにはつながない。設定と、最後に同期した結果だけ。"""
    data = load_config(user_data)
    st = load_state(runtime)

    def row(scope: str, key: str) -> dict[str, Any]:
        t = data[_section(scope)].get(key)
        t = t if isinstance(t, dict) and t.get("enabled", True) is not False else None
        return {"target": t, "label": label(t), "last": st.get(f"{scope}:{key}")}

    return {
        "gh": bool(shutil.which("gh")),
        "config": str(config_path(user_data)),
        "known": known(user_data, legacy_remote),
        "legacy_remote": legacy_remote,
        "chars": [{"character_id": c, **row("character", c)} for c in chars],
        "groups": [{"room_id": g["room_id"], "display_name": g.get("display_name"), **row("group", g["room_id"])}
                   for g in groups],
    }
