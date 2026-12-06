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
  *.json → キーの和集合（ぶつかったキーは手元）/ ほか → 長い方（同じ長さで中身が違えば手元を送る、M632）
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
_EXTERNAL_NOTED: set[tuple[str, str]] = set()  # 外部委譲の M632 は1プロセスにつき1回だけ記録してノイズを防ぐ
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
    return errors.TTLError("F623", "memtargets", step, reason)


def _sync_fail(step: str, reason: str) -> errors.TTLError:
    return errors.TTLError("F622", "memtargets", step, reason)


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


def _target_raw(user_data: Path, scope: str, key: str) -> Optional[dict[str, Any]]:
    t = load_config(user_data)[_section(scope)].get(key)
    return t if isinstance(t, dict) and t.get("enabled", True) is not False and t.get("provider") else None


def distribution_repo(t: Optional[dict[str, Any]]) -> Optional[str]:
    """送り先が配布物のリポ（Tusk_ToxicLove）なら "owner/repo"。記憶を送ってはいけない。"""
    if not t or str(t.get("provider") or "").lower() != "github":
        return None
    parsed = parse_repo(str(t.get("repo") or t.get("url") or ""))
    if parsed and parsed[1].lower() in DISTRIBUTION_REPOS:
        return f"{parsed[0]}/{parsed[1]}"
    return None


def _reject_distribution(t: Optional[dict[str, Any]]) -> None:
    """使う時にも配布リポを弾く（memory_sync.json を手で書いた時は normalize を通らないので）。"""
    repo = distribution_repo(t)
    if repo:
        raise _fail("target", f"distribution_repo:{repo}")


def get_target(user_data: Path, scope: str, key: str) -> Optional[dict[str, Any]]:
    """記憶の送り先。配布リポを指していたら F623 を記録して「送り先なし」として扱う（記憶を送らない）。"""
    t = _target_raw(user_data, scope, key)
    if distribution_repo(t):
        try:
            _reject_distribution(t)
        except errors.TTLError as exc:
            exc.record()
        return None
    return t


def parse_repo(text: str) -> Optional[tuple[str, str]]:
    """owner/repo、https://github.com/o/r(.git)、git@github.com:o/r(.git) → (o, r)。"""
    s = (text or "").strip()
    m = re.match(r"^(?:https?://(?:[^@/]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)?"
                 r"([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$", s)
    return (m.group(1), m.group(2)) if m else None


_GH_URL = re.compile(r"^https?://(?:www\.)?github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?"
                     r"(?:/tree/([^?#]+?))?/?(?:[?#].*)?$")
_DRIVE_URL = re.compile(r"^https?://drive\.google\.com/(?:drive/(?:u/\d+/)?(?:mobile/)?folders/([A-Za-z0-9_-]{10,})"
                        r"|open\?(?:.*&)?id=([A-Za-z0-9_-]{10,}))")


def parse_url(text: str) -> dict[str, Any]:
    """貼られた URL（かフォルダのパス）から送り先を作る。保存の前に normalize を通す。

      https://github.com/o/r[.git][/tree/<branch>]   → github
      https://drive.google.com/drive/folders/<id>     → gdrive（フォルダ。Drive の API で直に読み書き）
      G:\\マイドライブ\\TTL ・ /path ・ ~/path        → drive（Drive パソコン版の同期フォルダ）
    """
    s = (text or "").strip().strip('"').strip("<>")
    if not s:
        raise _fail("target", "no_url")
    m = _GH_URL.match(s)
    if m:
        out: dict[str, Any] = {"provider": "github", "repo": f"{m.group(1)}/{m.group(2)}"}
        if m.group(3):
            out["branch"] = m.group(3).strip("/")
        return out
    m = _DRIVE_URL.match(s)
    if m:
        return {"provider": "gdrive", "folder_id": m.group(1) or m.group(2)}
    if re.match(r"^(?:[A-Za-z]:[\\/]|\\\\|/|~[\\/])", s):
        return {"provider": "drive", "path": s}
    if not re.match(r"^[a-z]+://", s, re.I) and parse_repo(s):
        return {"provider": "github", "repo": "/".join(parse_repo(s))}  # type: ignore[arg-type]
    raise _fail("target", "bad_url")


def is_folder_gdrive(t: Optional[dict[str, Any]]) -> bool:
    """URL で指定した Drive フォルダ（mappings で Docs と対応づける古い形ではない）。"""
    return bool(t) and t.get("provider") == "gdrive" and bool(t.get("folder_id")) and not t.get("mappings")  # type: ignore[union-attr]


def default_dir(t: dict[str, Any], scope: str, key: str) -> str:
    """送り先の中の置き場。キャラの GitHub はリポ直下（キャラの家）、ほかは <キャラID>/、グループは ttl_rooms/<部屋>/。"""
    if scope == "group":
        return f"{GROUP_DIR}/{key}"
    return "" if t.get("provider") == "github" else key


def normalize(target: dict[str, Any], user_data: Optional[Path] = None) -> dict[str, Any]:
    """画面・CUI から来た送り先を、保存する形にそろえる。おかしければ F623。"""
    if not (target.get("provider") or target.get("kind")) and target.get("url"):
        target = {**parse_url(str(target["url"])), **{k: v for k, v in target.items() if k != "url"}}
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
    if kind == "gdrive" and target.get("folder_id") and not target.get("mappings"):
        fid = str(target["folder_id"]).strip()
        if not re.match(r"^[A-Za-z0-9_-]{10,}$", fid):
            raise _fail("target", "bad_url")
        out = {"provider": "gdrive", "folder_id": fid}
        for k in ("name", "token_path"):
            if target.get(k):
                out[k] = str(target[k])
        return {**out, **keep}
    if kind in EXTERNAL:
        return dict(target)
    raise _fail("target", f"unknown_provider:{kind or '-'}")


def set_target(user_data: Path, scope: str, key: str, target: Optional[dict[str, Any]]) -> Optional[dict[str, Any]]:
    """送り先を書く（None で外す＝手元だけ）。外部ツールの項目（mappings など）や persona_sync は残す。"""
    data = load_config(user_data)
    sec = data[_section(scope)]
    old = sec.get(key) if isinstance(sec.get(key), dict) else {}
    ps = old.get("persona_sync")
    if target is None:
        if ps:
            sec[key] = {"persona_sync": ps}
        else:
            sec.pop(key, None)
        save_config(user_data, data)
        return None
    t = new = normalize(target, user_data)
    if old.get("provider") == t["provider"]:
        t = {**{k: v for k, v in old.items() if k not in ("enabled",)}, **t}
        if t["provider"] == "gdrive" and "folder_id" in new and not new.get("mappings"):
            t.pop("mappings", None)  # Docs 対応づけの古い形から URL のフォルダへ付け替えた
        if t["provider"] == "gdrive" and new.get("mappings") and "folder_id" not in new:
            t.pop("folder_id", None)
            t.pop("name", None)
    if ps and "persona_sync" not in t:
        t["persona_sync"] = ps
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
    if is_folder_gdrive(t):
        return str(t.get("name") or t.get("folder_id"))
    return str(t.get("folder_id") or t.get("provider"))


def url_of(t: Optional[dict[str, Any]]) -> str:
    """送り先を開く URL（画面の確認・チップ用）。フォルダのパスはそのまま。"""
    if not t:
        return ""
    if t.get("provider") == "github":
        b = t.get("branch") or "main"
        return f"https://github.com/{t.get('repo')}" + ("" if b == "main" else f"/tree/{b}")
    if is_folder_gdrive(t):
        return f"https://drive.google.com/drive/folders/{t.get('folder_id')}"
    return str(t.get("path") or "")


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
        if p not in ("github", "drive") and not is_folder_gdrive(t):
            continue
        k = (str(p), url_of(t))
        if k in seen:
            continue
        seen.add(k)
        row = {"provider": p, "url": k[1], "label": label(t)}
        row.update({x: t[x] for x in ("repo", "path", "folder_id") if t.get(x)})
        out.append(row)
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
    f = _state_file(runtime)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, f)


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


class GDriveFolderStore:
    """URL で指定した Google ドライブのフォルダ。Drive の API で直に読み書きする（パソコン版は要らない）。
    中の並びは GitHub・フォルダと同じ（rel パス）。下のフォルダは書く時に作る。消さない。"""

    def __init__(self, t: dict[str, Any], dir: str = "", *, client: Optional[Any] = None):
        self.t, self.folder_id = t, str(t["folder_id"])
        self.parts = [p for p in dir.replace("\\", "/").split("/") if p]
        self._client = client
        self.files: dict[str, str] = {}  # rel → file id
        self.folders: dict[str, str] = {}  # 下のフォルダ（"" は dir の所）→ folder id
        self.pending: dict[str, str] = {}
        self.name = ""

    @property
    def client(self) -> Any:
        if self._client is None:
            from . import gdrive_native

            tok = gdrive_native.folder_token_path(self.t)
            if not tok.is_file():
                raise _fail("check", "gdrive_token_not_found")
            try:
                self._client = gdrive_native.GDriveRestClient(tok)
            except Exception as exc:
                raise _fail("check", f"gdrive_auth:{exc}") from exc
        return self._client

    def _err(self, step: str, exc: Exception) -> errors.TTLError:
        msg = str(exc)
        if "gdrive_http_404" in msg:
            return _fail(step, f"drive_folder_not_found:{self.folder_id}")
        if "gdrive_http_401" in msg or "gdrive_http_403" in msg or "gdrive_oauth" in msg:
            return _sync_fail(step, f"gdrive_auth:{msg[:120]}")
        return _sync_fail(step, f"gdrive:{msg[:160]}")

    def check(self) -> None:
        try:
            meta = self.client.get_meta(self.folder_id)
        except errors.TTLError:
            raise
        except Exception as exc:
            raise self._err("check", exc) from exc
        from . import gdrive_native

        if meta.get("mimeType") != gdrive_native.FOLDER_MIME:
            raise _fail("check", "not_a_folder")
        self.name = str(meta.get("name") or "")

    def _child(self, parent: str, name: str) -> Optional[dict[str, Any]]:
        from . import gdrive_native

        for f in self.client.list_children(parent):
            if f.get("name") == name and f.get("mimeType") == gdrive_native.FOLDER_MIME:
                return f
        return None

    def list(self) -> dict[str, str]:
        from . import gdrive_native

        self.files, self.folders = {}, {}
        try:
            cur = self.folder_id
            for part in self.parts:
                f = self._child(cur, part)
                if f is None:
                    return {}
                cur = str(f["id"])
            self.folders[""] = cur
            out: dict[str, str] = {}
            todo = [("", cur)]
            while todo:
                rel_dir, fid = todo.pop()
                for f in self.client.list_children(fid):
                    name = str(f.get("name") or "")
                    rel = f"{rel_dir}{name}"
                    if f.get("mimeType") == gdrive_native.FOLDER_MIME:
                        self.folders[rel] = str(f["id"])
                        todo.append((rel + "/", str(f["id"])))
                    elif f.get("md5Checksum") and not name.endswith(".tmp") and rel not in self.files:
                        self.files[rel] = str(f["id"])
                        out[rel] = "md5:" + str(f["md5Checksum"])
            return out
        except errors.TTLError:
            raise
        except Exception as exc:
            raise self._err("list", exc) from exc

    def read(self, rel: str) -> bytes:
        try:
            return self.client.read_bytes(self.files[rel])
        except Exception as exc:
            raise self._err("read", exc) from exc

    def write(self, rel: str, text: str) -> None:
        self.pending[rel] = text

    def _folder(self, rel_dir: str) -> str:
        if rel_dir in self.folders:
            return self.folders[rel_dir]
        if rel_dir == "":
            cur = self.folder_id
            for part in self.parts:
                f = self._child(cur, part)
                cur = str(f["id"]) if f else self.client.create(part, cur, folder=True)
        else:
            parent, _, name = rel_dir.rpartition("/")
            cur = self.client.create(name, self._folder(parent), folder=True)
        self.folders[rel_dir] = cur
        return cur

    def flush(self, message: str) -> None:
        try:
            for rel, text in sorted(self.pending.items()):
                if rel in self.files:
                    self.client.write_text(self.files[rel], "text/plain", text)
                else:
                    parent, _, name = rel.rpartition("/")
                    self.files[rel] = self.client.create(name, self._folder(parent), text=text)
        except errors.TTLError:
            raise
        except Exception as exc:
            raise self._err("push", exc) from exc
        self.pending = {}


def make_store(t: dict[str, Any], dir: str, *, api: GhRunner = gh_api, who: str = "-",
               gdrive_client: Optional[Any] = None) -> Any:
    p = t.get("provider")
    d = str(t.get("dir") if t.get("dir") is not None else dir)
    if p == "github":
        return GitHubStore(str(t["repo"]), str(t.get("branch") or "main"), d,
                           allow_public=bool(t.get("allow_public")), api=api, who=who)
    if p == "drive":
        return FolderStore(Path(str(t["path"])), d)
    if is_folder_gdrive(t):
        return GDriveFolderStore(t, d, client=gdrive_client)
    raise _fail("target", f"unknown_provider:{p}")


def preview(user_data: Path, scope: str, key: str, target: dict[str, Any], *, api: GhRunner = gh_api,
            gdrive_client: Optional[Any] = None) -> dict[str, Any]:
    """紐づける前の確認用。URL を読み、届くか確かめ、向こうに今ある記憶の数を返す。保存はしない。"""
    _section(scope)
    t = normalize(dict(target), user_data)
    if t["provider"] not in ("github", "drive") and not is_folder_gdrive(t):
        return {"target": t, "label": label(t), "url": url_of(t), "files": None}
    store = make_store(t, default_dir(t, scope, key), api=api, who=key, gdrive_client=gdrive_client)
    store.check()
    if is_folder_gdrive(t) and getattr(store, "name", ""):
        t["name"] = store.name
    if scope == "character":
        ok = char_scope(t)
    else:
        ok = lambda rel: rel in ("room.json", "history.jsonl")  # noqa: E731
    try:
        n = len([k for k in store.list() if ok(k)])
    except errors.TTLError:
        n = None
    old = _target_raw(user_data, scope, key)
    return {"target": t, "label": label(t), "url": url_of(t), "files": n,
            "replaces": label(old) if old and _target_id(old) != _target_id(t) else ""}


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
    # 文字のファイルは「長い方を採る」と手元にしかない行が落ちるので、行単位で両方を残す（gdrive も同じ）
    return memmerge.merge_text(local, remote), True


def _same(data: bytes, sig: str) -> bool:
    """送り先の印（GitHub は blob の sha、Drive は md5:…）と手元の中身が同じか。"""
    if sig.startswith("md5:"):
        return hashlib.md5(data).hexdigest() == sig[4:]
    return blob_sha(data) == sig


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
            if lb is not None and rsha is not None and _same(lb, rsha):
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
                        errors.minor("M632", "memtargets", "merge", who, f"kept_local:{rel}")
                    conflicts.append({"path": rel, "ours": lt, "theirs": rt, "merged": merged,
                                      "how": _how(rel), "first": b is None})
            if (lb is None or _norm(merged) != _norm(lt)) and lp is not None:
                if lb is not None:
                    bk = backup / stamp / rel
                    bk.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(lp, bk)
                lp.parent.mkdir(parents=True, exist_ok=True)
                tmp = lp.with_name(lp.name + ".tmp")  # 途中で落ちても手元の記憶を半端にしない
                tmp.write_text(merged, encoding="utf-8", newline="")
                os.replace(tmp, lp)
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
    return "lines"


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
    # Drive フォルダは名前（向こうで変えられる）でなく ID で見る。名前を変えただけで前回の印を捨てないように
    where = str(t.get("folder_id")) if is_folder_gdrive(t) else label(t)
    return f"{t.get('provider')}|{where}|{t.get('dir') or ''}"


# ---------------------------------------------------------------- 1件ずつ

def _note_external_once(target_key: str, provider: str) -> None:
    k = (target_key, provider)
    if k not in _EXTERNAL_NOTED:
        _EXTERNAL_NOTED.add(k)
        errors.minor("M632", "memtargets", "sync", target_key, f"external:{provider}")


def sync_character(user_data: Path, char_root: Path, *, api: GhRunner = gh_api,
                   target: Optional[dict[str, Any]] = None, message: Optional[str] = None,
                   runtime: Optional[Path] = None, gdrive_client: Optional[Any] = None) -> dict[str, Any]:
    cid = char_root.name
    t = target or _target_raw(user_data, "character", cid)
    if not t:
        return {"result": "local"}
    _reject_distribution(t)  # F623：配布リポへは記憶を送らない（手書きの設定・直接渡された target も）
    if t.get("provider") == "gdrive" and not is_folder_gdrive(t):
        from . import gdrive_native

        if gdrive_client is not None or gdrive_native.can_sync_native(t):
            return gdrive_native.sync_gdrive_target(char_root, t, client=gdrive_client, who=cid)
        _note_external_once(cid, "gdrive")
        return {"result": "external"}
    if t.get("provider") in EXTERNAL and not is_folder_gdrive(t):
        _note_external_once(cid, str(t.get("provider")))
        return {"result": "external"}
    store = make_store(t, default_dir(t, "character", cid), api=api, who=cid, gdrive_client=gdrive_client)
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
               runtime: Optional[Path] = None, gdrive_client: Optional[Any] = None) -> dict[str, Any]:
    t = target or _target_raw(user_data, "group", room_id)
    if not t:
        return {"result": "local"}
    _reject_distribution(t)
    if t.get("provider") in EXTERNAL and not is_folder_gdrive(t):
        _note_external_once(room_id, str(t.get("provider")))
        return {"result": "external"}
    store = make_store(t, default_dir(t, "group", room_id), api=api, who=room_id, gdrive_client=gdrive_client)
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
        raw = data[_section(scope)].get(key)
        t = raw if isinstance(raw, dict) and raw.get("enabled", True) is not False and raw.get("provider") else None
        out: dict[str, Any] = {"target": t, "label": label(t), "last": st.get(f"{scope}:{key}")}
        if scope == "character":
            out["persona_sync"] = get_persona_sync_config(user_data, key)
            out["persona_last"] = st.get(f"persona:{key}")
        return out

    return {
        "gh": bool(shutil.which("gh")),
        "config": str(config_path(user_data)),
        "known": known(user_data, legacy_remote),
        "legacy_remote": legacy_remote,
        "chars": [{"character_id": c, **row("character", c)} for c in chars],
        "groups": [{"room_id": g["room_id"], "display_name": g.get("display_name"), **row("group", g["room_id"])}
                   for g in groups],
    }


# ---------------------------------------------------------------- ペルソナ同期（記憶同期と独立）

PERSONA_SYNC_MODES = ("off", "pull", "bidirectional")


def get_persona_sync_config(user_data: Path, cid: str) -> dict[str, Any]:
    raw = load_config(user_data)["characters"].get(cid)
    ps = raw.get("persona_sync") if isinstance(raw, dict) and isinstance(raw.get("persona_sync"), dict) else {}
    mode = str(ps.get("mode") or "off").lower()
    if mode not in PERSONA_SYNC_MODES:
        mode = "off"
    out: dict[str, Any] = {
        "mode": mode,
        "include_character_json": bool(ps.get("include_character_json", True)),
        "provider": ps.get("provider") or None,
        "repo": ps.get("repo") or None,
        "branch": ps.get("branch") or "main",
        "path": ps.get("path") or None,
        "dir": ps.get("dir") if ps.get("dir") is not None else None,
        "allow_public": bool(ps.get("allow_public", False)),
    }
    return out


def normalize_persona_sync(cfg: dict[str, Any], cid: str, user_data: Optional[Path] = None) -> dict[str, Any]:
    mode = str(cfg.get("mode") or "off").lower().strip()
    if mode not in PERSONA_SYNC_MODES:
        raise _fail("persona_sync", f"bad_mode:{mode}")
    out: dict[str, Any] = {
        "mode": mode,
        "include_character_json": bool(cfg.get("include_character_json", True)),
    }
    prov = str(cfg.get("provider") or "").lower().strip()
    if prov:
        if prov == "github":
            parsed = parse_repo(str(cfg.get("repo") or cfg.get("url") or ""))
            if not parsed:
                raise _fail("persona_sync", "bad_repo")
            is_dist = parsed[1].lower() in DISTRIBUTION_REPOS
            if is_dist and mode == "bidirectional":
                raise _fail("persona_sync", f"distribution_repo_pull_only:{parsed[0]}/{parsed[1]}")
            out["provider"] = "github"
            out["repo"] = f"{parsed[0]}/{parsed[1]}"
            out["branch"] = str(cfg.get("branch") or "main").strip() or "main"
            if cfg.get("dir") is not None and str(cfg.get("dir")).strip():
                out["dir"] = str(cfg["dir"]).strip().strip("/")
            elif is_dist:
                out["dir"] = f"characters/{cid}"
            if cfg.get("allow_public") or is_dist:
                out["allow_public"] = True
        elif prov == "drive":
            raw_path = str(cfg.get("path") or "").strip().strip('"')
            if not raw_path:
                raise _fail("persona_sync", "no_path")
            if user_data is not None:
                try:
                    Path(raw_path).resolve().relative_to(Path(user_data).resolve())
                    raise _fail("persona_sync", "inside_user_data")
                except ValueError:
                    pass
            out["provider"] = "drive"
            out["path"] = raw_path
            if cfg.get("dir") is not None and str(cfg.get("dir")).strip():
                out["dir"] = str(cfg["dir"]).strip().strip("/")
        else:
            raise _fail("persona_sync", f"unsupported_provider:{prov}")
    return out


def set_persona_sync_config(user_data: Path, cid: str, cfg: dict[str, Any]) -> dict[str, Any]:
    data = load_config(user_data)
    sec = data["characters"]
    norm = normalize_persona_sync(cfg, cid, user_data)
    cur = dict(sec.get(cid)) if isinstance(sec.get(cid), dict) else {}
    if norm["mode"] == "off" and not norm.get("provider"):
        cur.pop("persona_sync", None)
        if cur:
            sec[cid] = cur
        else:
            sec.pop(cid, None)
    else:
        cur["persona_sync"] = norm
        sec[cid] = cur
    save_config(user_data, data)
    return get_persona_sync_config(user_data, cid)


def _persona_effective_target(user_data: Path, cid: str, cfg: dict[str, Any]) -> tuple[Optional[dict[str, Any]], bool]:
    """ペルソナ同期の実効接続先と is_distribution_repo フラグを返す。"""
    if cfg.get("provider"):
        t = dict(cfg)
    else:
        mem_t = _target_raw(user_data, "character", cid)  # ペルソナは配布リポからの pull だけ許す（下で is_dist）
        if not mem_t or (mem_t.get("provider") not in ("github", "drive") and not is_folder_gdrive(mem_t)):
            return None, False
        t = dict(mem_t)
    is_dist = False
    if t.get("provider") == "github":
        parsed = parse_repo(str(t.get("repo") or ""))
        if parsed and parsed[1].lower() in DISTRIBUTION_REPOS:
            is_dist = True
            t.setdefault("dir", f"characters/{cid}")
            t["allow_public"] = True
    return t, is_dist


def _local_meta(text: str, rel: str) -> dict[str, Any]:
    """手元の character.json を読む。壊れていたらトレースバックではなく F622 で止める（手元は書き換えない）。"""
    try:
        obj = json.loads(text)
    except ValueError:
        raise _sync_fail("pull", f"invalid_local_json:{rel}")
    if not isinstance(obj, dict):
        raise _sync_fail("pull", f"invalid_local_json:{rel}")
    return obj


def _persona_meta_hash(raw_text: str) -> str:
    """character.json の人格定義部分だけの正規化ハッシュ（端末固有の provider/workspace 変更で誤発火しない）。"""
    from . import persona_ops

    try:
        obj = json.loads(raw_text)
        if isinstance(obj, dict):
            canon = json.dumps(persona_ops.extract_persona_meta(obj), ensure_ascii=False, sort_keys=True)
            return text_hash(canon)
    except ValueError:
        pass
    return text_hash(raw_text)


def sync_persona(
    user_data: Path,
    char_root: Path,
    *,
    api: GhRunner = gh_api,
    runtime: Optional[Path] = None,
    mode_override: Optional[str] = None,
    message: Optional[str] = None,
) -> dict[str, Any]:
    """キャラのペルソナ定義（00_AGENT / 10_SOURCE / 20_INTERPRETATION / ルール / character.json 人格部分）を安全同期する。

    * mode=pull: 外部の変更だけをローカルへ取り込む（配布リポ Tusk_ToxicLove からの読み取りも可）。
    * mode=bidirectional: 双方向同期（配布リポへの書き込みは F623 で絶対拒否）。
    * 衝突時：記憶同期の「長い方優先」は使わず、手元を保護しつつぶつかり画面（memgit）へ登録する。
    """
    from . import persona_ops

    cid = char_root.name
    cfg = get_persona_sync_config(user_data, cid)
    mode = str(mode_override or cfg.get("mode") or "off").lower().strip()
    if mode not in PERSONA_SYNC_MODES:
        raise _fail("persona_sync", f"bad_mode:{mode}")
    if mode == "off":
        return {"result": "off", "mode": "off", "pulled": [], "pushed": [], "conflicts": [], "backup_id": None}

    t, is_dist = _persona_effective_target(user_data, cid, cfg)
    if t is None:
        raise _fail("persona_sync", "no_sync_target")
    if is_dist and mode == "bidirectional":
        raise _fail("persona_sync", f"distribution_repo_pull_only:{t.get('repo')}")

    include_cj = bool(cfg.get("include_character_json", True))

    def ok(rel: str) -> bool:
        if rel == "character.json" and not include_cj:
            return False
        return persona_ops.is_persona_rel(rel)

    default_dir = "" if t.get("provider") == "github" else cid
    if t.get("provider") == "drive" and (Path(str(t["path"])) / "character.json").is_file():
        default_dir = ""  # キャラフォルダ直指定（例: D:\Download\...\characters\nanakiba_iroha）に対応
    store = make_store(t, default_dir, api=api, who=cid)
    store.check()

    rt = runtime if runtime is not None else Path(user_data) / "runtime"
    old_base = load_base(rt, "persona", cid, t)
    local_map = char_files(char_root, ok)

    pulled: list[str] = []
    pushed: list[str] = []
    conflicts: list[dict[str, Any]] = []
    backup_targets: list[str] = []
    pending_local_writes: list[tuple[str, Path, str]] = []
    new_base = dict(old_base)

    for attempt in range(2):
        pulled, pushed, conflicts = [], [], []
        backup_targets, pending_local_writes = [], []
        new_base = dict(old_base)
        remote = {k: v for k, v in store.list().items() if ok(k)}
        for rel in sorted(set(local_map) | set(remote)):
            lp = local_map.get(rel) or (char_root / rel)
            lb = lp.read_bytes() if lp.is_file() else None
            rsha = remote.get(rel)
            if lb is None and rsha is None:
                continue
            if lb is not None and rsha is not None and blob_sha(lb) == rsha:
                new_base[rel] = _persona_meta_hash(_text(lb)) if rel == "character.json" else text_hash(_text(lb))
                continue
            rb = store.read(rel) if rsha is not None else None
            lt, rt_text = _text(lb), _text(rb)

            if rel == "character.json":
                lh = _persona_meta_hash(lt) if lb is not None else None
                rh = _persona_meta_hash(rt_text) if rb is not None else None
                if lh is not None and rh is not None and lh == rh:
                    new_base[rel] = lh
                    continue
                b = old_base.get(rel)
                if lb is None and rb is not None:
                    continue  # character.json は既存キャラの枠を守る
                if rb is None:
                    if mode == "bidirectional" and lb is not None:
                        lobj = _local_meta(lt, rel)
                        out_remote = json.dumps(persona_ops.extract_persona_meta(lobj), ensure_ascii=False, indent=2) + "\n"
                        store.write(rel, out_remote)
                        pushed.append(rel)
                        new_base[rel] = lh or ""
                    continue
                # 両方あり、人格定義部分に差分がある
                lobj = _local_meta(lt, rel)
                try:
                    robj = json.loads(rt_text)
                    if not isinstance(robj, dict):
                        raise ValueError("not_object")
                except ValueError:
                    raise _sync_fail("pull", f"invalid_remote_json:{rel}")
                if (b is not None and b == lh) or (mode == "pull" and b is None):
                    # リモートから安全部分マージして取り込む（ローカル固有キーは絶対に壊さない）
                    merged_obj = persona_ops.merge_persona_meta(lobj, robj)
                    persona_ops.validate_character_meta(merged_obj, expected_id=cid)
                    merged_txt = json.dumps(merged_obj, ensure_ascii=False, indent=2) + "\n"
                    if _norm(merged_txt) != _norm(lt):
                        backup_targets.append(rel)
                        pending_local_writes.append((rel, lp, merged_txt))
                        pulled.append(rel)
                    new_base[rel] = _persona_meta_hash(merged_txt)
                elif b is not None and b == rh:
                    # 手元だけ変更 → bidirectional ならリモートへ人格部分だけ書き戻す（pull 時は手元編集を守る）
                    if mode == "bidirectional":
                        merged_remote = persona_ops.merge_persona_meta(robj, persona_ops.extract_persona_meta(lobj))
                        out_remote = json.dumps(merged_remote, ensure_ascii=False, indent=2) + "\n"
                        store.write(rel, out_remote)
                        pushed.append(rel)
                        new_base[rel] = lh or ""
                else:
                    conflicts.append({"path": rel, "ours": lt, "theirs": rt_text, "merged": lt, "how": "persona", "first": b is None})
                    errors.minor("M632", "memtargets", "persona_conflict", cid, rel)
                continue

            # 通常ペルソナテキストファイル（.md / .txt / .json）
            if lb is not None and rb is not None and _norm(lt) == _norm(rt_text):
                new_base[rel] = text_hash(lt)
                continue
            b = old_base.get(rel)
            if lb is None and rb is not None:
                pending_local_writes.append((rel, lp, rt_text))
                pulled.append(rel)
                new_base[rel] = text_hash(rt_text)
            elif rb is None and lb is not None:
                if mode == "bidirectional":
                    store.write(rel, lt)
                    pushed.append(rel)
                    new_base[rel] = text_hash(lt)
            else:
                lh, rh = text_hash(lt), text_hash(rt_text)
                if b is not None and b == lh:
                    backup_targets.append(rel)
                    pending_local_writes.append((rel, lp, rt_text))
                    pulled.append(rel)
                    new_base[rel] = rh
                elif b is not None and b == rh:
                    if mode == "bidirectional":
                        store.write(rel, lt)
                        pushed.append(rel)
                        new_base[rel] = lh
                elif mode == "pull" and b is None:
                    # 初回の明示 pull：バックアップを取った上でリモートを取り込む
                    backup_targets.append(rel)
                    pending_local_writes.append((rel, lp, rt_text))
                    pulled.append(rel)
                    new_base[rel] = rh
                else:
                    # 両側同時変更（または bidirectional 初回不一致）：長い方優先にせず手元保護＋ぶつかり画面へ
                    conflicts.append({
                        "path": rel, "ours": lt, "theirs": rt_text, "merged": lt,
                        "how": "persona", "first": b is None,
                    })
                    errors.minor("M632", "memtargets", "persona_conflict", cid, rel)

        try:
            if pushed:
                store.flush(message or f"persona(ttl): {cid}")
        except Retry:
            if attempt:
                raise _sync_fail("push", "remote_moved")
            continue
        break

    backup_id = persona_ops.backup_files(user_data, char_root, backup_targets, reason="persona_sync") if backup_targets else None
    for rel, lp, text in pending_local_writes:
        lp.parent.mkdir(parents=True, exist_ok=True)
        tmp = lp.with_name(lp.name + ".tmp")
        tmp.write_text(text, encoding="utf-8", newline="")
        os.replace(tmp, lp)

    save_base(rt, "persona", cid, t, new_base)
    res: dict[str, Any] = {
        "mode": mode,
        "pulled": pulled,
        "pushed": pushed,
        "kept": [c["path"] for c in conflicts],
        "conflicts": conflicts,
        "backup_id": backup_id,
    }
    _keep_conflicts(char_root, res)
    if res["conflicts"] and not res["pulled"] and not res["pushed"]:
        res["result"] = "conflict"
    else:
        _done(res)
    record(rt, "persona", cid, res)
    return res
