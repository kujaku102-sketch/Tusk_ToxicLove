"""機能モジュール：IDE ワークスペース（ファイル操作・全文検索・コンソール・AI変更履歴・Git差分）。"""

from __future__ import annotations

import asyncio
import difflib
import fnmatch
import json
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from .. import errors, secret_guard
from ..adapters import ToolSpec
from ..tools import (
    IMAGE_TYPES,
    MAX_IMAGE_BYTES,
    MAX_OUTPUT_CHARS,
    MAX_READ_CHARS,
    MAX_SEARCH_HITS,
    READ_ONLY_COMMANDS,
    READ_ONLY_GIT,
    SHELL_META,
    ToolError,
    _is_text,
    _listable,
    _rel,
    _truncate,
    args_inside,
    safe_path,
    tool_path,
)

WORKSPACE_LIST_MAX = 2000
WORKSPACE_READ_MAX = 2_000_000
IMAGE_PREVIEW_MAX = 8_000_000
TRASH_KEEP = 50
PREVIEW_IMAGES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
    ".webp": "image/webp", ".svg": "image/svg+xml", ".bmp": "image/bmp",
}

IDE_SPECS: list[ToolSpec] = [
    ToolSpec(
        "read_artifact",
        "ワークスペース内のファイルを読む。行番号つきで返す。",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "ワークスペースからの相対パス"},
                "start_line": {"type": "integer", "description": "開始行（1始まり、省略可）"},
                "end_line": {"type": "integer", "description": "終了行（省略可）"},
            },
            "required": ["path"],
        },
    ),
    ToolSpec(
        "write_artifact",
        "ワークスペース内にファイルを新規作成または上書きする。",
        {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
    ),
    ToolSpec(
        "edit_artifact",
        "ワークスペース内のファイルの指定箇所（old）を new に置き換える。old は1箇所だけに一致すること。",
        {
            "type": "object",
            "properties": {"path": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}},
            "required": ["path", "old", "new"],
        },
    ),
    ToolSpec(
        "delete_artifact",
        "ワークスペース内のファイルを1件削除する（変更控えに記録され巻き戻し可能。ディレクトリや秘密領域は削除不可）。",
        {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "ワークスペースからの相対パス"}},
            "required": ["path"],
        },
    ),
    ToolSpec(
        "move_artifact",
        "ワークスペース内のファイルを移動またはリネームする（変更控えに記録され巻き戻し可能）。",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "移動元の相対パス"},
                "new_path": {"type": "string", "description": "移動先の相対パス"},
            },
            "required": ["path", "new_path"],
        },
    ),
    ToolSpec(
        "run_cmd",
        "コマンドを実行する。cwd はワークスペース内。標準出力と標準エラーと終了コードを返す。",
        {
            "type": "object",
            "properties": {
                "command": {"type": "string"},
                "cwd": {"type": "string", "description": "ワークスペースからの相対パス"},
                "timeout_sec": {"type": "integer"},
            },
            "required": ["command"],
        },
    ),
    ToolSpec(
        "git_commit",
        "ワークスペースが git 管理下の時だけ、変更をコミットする。",
        {
            "type": "object",
            "properties": {
                "message": {"type": "string"},
                "paths": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["message"],
        },
    ),
    ToolSpec(
        "list_files",
        "ワークスペース内のファイルを glob で一覧する（例: **/*.md）。",
        {"type": "object", "properties": {"glob": {"type": "string"}}, "required": ["glob"]},
    ),
    ToolSpec(
        "search_files",
        "ワークスペース内のテキストファイルを全文検索する。ヒットした行をパスと行番号つきで返す。",
        {
            "type": "object",
            "properties": {"query": {"type": "string"}, "glob": {"type": "string"}},
            "required": ["query"],
        },
    ),
    ToolSpec(
        "open_in_artifact",
        "ユーザーの画面（アーティファクト画面）にファイルを開いて見せる。",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "start_line": {"type": "integer"},
                "end_line": {"type": "integer"},
            },
            "required": ["path"],
        },
    ),
    ToolSpec(
        "view_image",
        "ワークスペース内の画像ファイルを見て中身を確かめる（png / jpg / webp / gif、5MB まで）。",
        {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    ),
]


# ---------------------------------------------------------------- ワークスペース操作（RPC ヘルパ）

def _ws_root(kernel: Any, args: dict[str, Any]):
    if args.get("workspace"):
        if args["workspace"] not in kernel.workspace_roots():
            raise ValueError(f"unknown_workspace:{args['workspace']}")
        return kernel.workspace_for(name=args["workspace"])
    room = kernel.rooms.get(args["room_id"]) if args.get("room_id") else None
    return kernel.workspace_for(room)


def _ws_path(root, rel: str):
    try:
        return safe_path(root, rel)
    except ToolError as exc:
        raise ValueError(str(exc)) from None


def _ws_list(root) -> dict[str, Any]:
    from ..changes import SKIP_DIRS

    root = root.resolve()
    files, dirs, truncated = [], [], False
    if root.is_dir():
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for d in dirnames:
                dirs.append(Path(dirpath, d).relative_to(root).as_posix())
            for name in sorted(filenames):
                p = Path(dirpath, name)
                try:
                    size = p.stat().st_size
                except OSError:
                    continue
                files.append({"path": p.relative_to(root).as_posix(), "size": size})
                if len(files) >= WORKSPACE_LIST_MAX:
                    truncated = True
                    break
            if truncated:
                break
    return {"root": str(root), "files": files, "dirs": dirs, "truncated": truncated}


def _ws_changed(kernel: Any, args: dict[str, Any]) -> None:
    kernel.emit("workspace.changed", {"room_id": args.get("room_id"), "workspace": args.get("workspace")})


def _ws_origins(kernel: Any, root, files: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    if getattr(kernel, "origins", None) is None:
        return {}
    known = kernel.origins.all(root)
    return {f["path"]: known[f["path"]] for f in files if f["path"] in known}


def _ws_read(root, rel: str) -> dict[str, Any]:
    p = _ws_path(root, rel)
    if not p.is_file():
        raise ValueError(f"not_found:{rel}")
    size = p.stat().st_size
    out: dict[str, Any] = {"path": p.relative_to(root.resolve()).as_posix(), "size": size}
    mime = PREVIEW_IMAGES.get(p.suffix.lower())
    if mime:
        if size > IMAGE_PREVIEW_MAX:
            return {**out, "text": None, "reason": "too_large"}
        import base64

        data = base64.b64encode(p.read_bytes()).decode("ascii")
        return {**out, "text": None, "reason": "image", "data_url": f"data:{mime};base64,{data}"}
    if size > WORKSPACE_READ_MAX:
        return {**out, "text": None, "reason": "too_large"}
    if not _is_text(p):
        return {**out, "text": None, "reason": "binary"}
    return {**out, "text": p.read_bytes().decode("utf-8", errors="replace")}


def _ws_write(root, rel: str, text: str) -> dict[str, Any]:
    p = _ws_path(root, rel)
    existed = p.exists()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="")
    return {"path": p.relative_to(root.resolve()).as_posix(), "size": p.stat().st_size, "created": not existed}


def _ws_create(root, rel: str, text: str = "") -> dict[str, Any]:
    p = _ws_path(root, rel)
    if p.exists():
        raise ValueError(f"already_exists:{rel}")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="")
    return {"path": p.relative_to(root.resolve()).as_posix(), "size": p.stat().st_size, "created": True}


def _ws_mkdir(root, rel: str) -> dict[str, Any]:
    p = _ws_path(root, rel)
    if p.is_file():
        raise ValueError(f"already_exists_file:{rel}")
    p.mkdir(parents=True, exist_ok=True)
    return {"path": p.relative_to(root.resolve()).as_posix(), "created": True}


def _ws_rename(root, old_rel: str, new_rel: str) -> dict[str, Any]:
    base = root.resolve()
    src = _ws_path(base, old_rel)
    dst = _ws_path(base, new_rel)
    if src == base:
        raise ValueError("cannot_rename_root")
    if not src.exists():
        raise ValueError(f"not_found:{old_rel}")
    if dst.exists():
        raise ValueError(f"already_exists:{new_rel}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dst)
    return {"old_path": src.relative_to(base).as_posix(), "new_path": dst.relative_to(base).as_posix()}


def _ws_delete(root, rel: str) -> dict[str, Any]:
    base = root.resolve()
    target = _ws_path(base, rel)
    if target == base:
        raise ValueError("cannot_delete_root")
    if not target.exists():
        raise ValueError(f"not_found:{rel}")
    rel_out = target.relative_to(base).as_posix()
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()
    return {"path": rel_out, "deleted": True}


def _ws_trash(kernel: Any, root, rel: str) -> dict[str, Any]:
    import uuid

    base = root.resolve()
    target = _ws_path(base, rel)
    if target == base:
        raise ValueError("cannot_delete_root")
    if not target.exists():
        raise ValueError(f"not_found:{rel}")
    rel_out = target.relative_to(base).as_posix()
    trash = kernel.paths.runtime / "trash"
    tid = f"{int(time.time() * 1000)}-{uuid.uuid4().hex[:6]}"
    box = trash / tid
    box.mkdir(parents=True)
    shutil.move(str(target), str(box / target.name))
    origins = {}
    if getattr(kernel, "origins", None) is not None:
        origins = {k: v for k, v in kernel.origins.all(base).items() if k == rel_out or k.startswith(rel_out + "/")}
        kernel.origins.drop(base, rel_out)
    (box / "meta.json").write_text(
        json.dumps(
            {"workspace": str(base), "path": rel_out, "name": target.name,
             "dir": box.joinpath(target.name).is_dir(), "origins": origins, "ts": time.time()},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    boxes = sorted(p for p in trash.iterdir() if p.is_dir())
    for old in boxes[:-TRASH_KEEP]:
        shutil.rmtree(old, ignore_errors=True)
    return {"path": rel_out, "deleted": True, "trash_id": tid}


def _ws_restore(kernel: Any, tid: str) -> dict[str, Any]:
    if not tid or "/" in tid or "\\" in tid or tid.startswith("."):
        raise ValueError(f"not_found:{tid}")
    box = kernel.paths.runtime / "trash" / tid
    try:
        meta = json.loads((box / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ValueError(f"not_found:{tid}") from None
    base = Path(meta["workspace"])
    dst = _ws_path(base, meta["path"])
    if dst.exists():
        raise ValueError(f"already_exists:{meta['path']}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(box / meta["name"]), str(dst))
    if getattr(kernel, "origins", None) is not None:
        for rel, o in (meta.get("origins") or {}).items():
            kernel.origins.mark(base, rel, o.get("room_id"), o.get("speaker") or "user")
    shutil.rmtree(box, ignore_errors=True)
    return {"path": meta["path"], "restored": True}


_SEARCH_GEN: dict[str, int] = {}
_SEARCH_LOCK = threading.Lock()


def _search_begin(base: Path) -> Callable[[], bool]:
    key = str(base)
    with _SEARCH_LOCK:
        gen = _SEARCH_GEN.get(key, 0) + 1
        _SEARCH_GEN[key] = gen
    return lambda: _SEARCH_GEN.get(key) != gen


def _search_ok(rel: str) -> bool:
    from ..changes import SKIP_DIRS

    parts = rel.split("/")
    return not any(p in SKIP_DIRS for p in parts[:-1]) and secret_guard.denied_reason(rel) is None


def _search_rg(exe: str, base: Path, q: str, cap: int, stale) -> Optional[tuple[list[dict[str, Any]], bool]]:
    import base64
    from ..changes import SKIP_DIRS

    args = [exe, "--json", "--fixed-strings", "--ignore-case", "--no-ignore", "--hidden", "--no-messages",
            "--sort", "path", "--max-filesize", str(WORKSPACE_READ_MAX)]
    for d in sorted(SKIP_DIRS | set(secret_guard.DENIED_SEGMENTS)):
        args += ["--iglob", f"!{d}"]
    args += ["--", q, "."]
    kw: dict[str, Any] = {}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.Popen(args, cwd=str(base), stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                stdin=subprocess.DEVNULL, **kw)
    except OSError:
        return None
    srv = sys.modules.get("ttl.server")
    ok_fn = getattr(srv, "_search_ok", _search_ok) if srv is not None else _search_ok
    hits: list[dict[str, Any]] = []
    truncated = False
    try:
        for raw in proc.stdout:
            if stale():
                break
            try:
                ev = json.loads(raw)
            except ValueError:
                continue
            if ev.get("type") != "match":
                continue
            d = ev.get("data") or {}
            path = (d.get("path") or {}).get("text")
            if not path:
                continue
            rel = path.replace("\\", "/")
            while rel.startswith("./"):
                rel = rel[2:]
            if not ok_fn(rel):
                continue
            lines = d.get("lines") or {}
            text = lines.get("text")
            if text is None:
                text = base64.b64decode(lines.get("bytes") or "").decode("utf-8", errors="replace")
            hits.append({"path": rel, "line": int(d.get("line_number") or 0), "text": text.strip()[:200]})
            if len(hits) >= cap:
                truncated = True
                break
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.stdout.close()
        proc.wait()
    if not hits and not truncated and proc.returncode not in (0, 1) and not stale():
        return None
    return hits, truncated


def _search_walk(base: Path, q: str, cap: int, stale) -> tuple[list[dict[str, Any]], bool]:
    from ..changes import SKIP_DIRS

    srv = sys.modules.get("ttl.server")
    text_fn = getattr(srv, "_is_text", _is_text) if srv is not None else _is_text
    q_low = q.lower()
    hits: list[dict[str, Any]] = []
    for dirpath, dirnames, filenames in os.walk(base):
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in SKIP_DIRS and secret_guard.denied_reason(Path(dirpath, d).relative_to(base)) is None
        )
        for name in sorted(filenames):
            if stale():
                return hits, False
            p = Path(dirpath, name)
            rel = p.relative_to(base)
            if secret_guard.denied_reason(rel) is not None:
                continue
            try:
                if p.stat().st_size > WORKSPACE_READ_MAX or not text_fn(p):
                    continue
                lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
            except OSError:
                continue
            for idx, line in enumerate(lines, 1):
                if q_low in line.lower():
                    hits.append({"path": rel.as_posix(), "line": idx, "text": line.strip()[:200]})
                    if len(hits) >= cap:
                        return hits, True
    return hits, False


def _ws_search(root, query: str, limit: int = 100, *, rg: Optional[str] = "auto") -> dict[str, Any]:
    base = root.resolve()
    stale = _search_begin(base)
    q = (query or "").strip()
    if not q:
        return {"query": "", "hits": [], "truncated": False}
    cap = max(1, min(int(limit or 100), 300))
    res = None
    if base.is_dir():
        exe = shutil.which("rg") if rg == "auto" else rg
        if exe:
            res = _search_rg(exe, base, q, cap, stale)
        if res is None:
            res = _search_walk(base, q, cap, stale)
    hits, truncated = res or ([], False)
    if stale():
        return {"query": q, "hits": [], "truncated": False, "cancelled": True}
    return {"query": q, "hits": hits, "truncated": truncated}


def _ws_git_status(root) -> dict[str, Any]:
    base = root.resolve()
    if not (base / ".git").exists():
        return {"is_repo": False, "branch": "", "entries": []}
    r = subprocess.run(
        ["git", "-c", "core.quotepath=false", "status", "--porcelain", "-b", "--untracked-files=all"],
        cwd=str(base), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10,
    )
    if r.returncode != 0:
        return {"is_repo": True, "branch": "", "entries": [], "error": (r.stderr or r.stdout).strip()[:200]}
    branch = ""
    entries: list[dict[str, str]] = []
    for ln in r.stdout.splitlines():
        if ln.startswith("## "):
            branch = ln[3:].strip()
            continue
        if len(ln) >= 4:
            status = ln[:2].strip() or "?"
            path = ln[3:].strip().strip('"')
            if " -> " in path:
                path = path.split(" -> ", 1)[1].strip('"')
            entries.append({"status": status, "path": path})
    return {"is_repo": True, "branch": branch, "entries": entries}


def _ws_git_diff(root, rel: str) -> dict[str, Any]:
    base = root.resolve()
    p = _ws_path(base, rel)
    rel = p.relative_to(base).as_posix()
    r = subprocess.run(["git", "-c", "core.quotepath=false", "show", f"HEAD:{rel}"], cwd=str(base),
                       capture_output=True, timeout=10)
    before = r.stdout if r.returncode == 0 else b""
    after = p.read_bytes() if p.is_file() else b""
    if max(len(before), len(after)) > WORKSPACE_READ_MAX:
        return {"path": rel, "skipped": True}
    if b"\0" in before[:8192] or b"\0" in after[:8192]:
        return {"path": rel, "binary": True}
    # Git for Windows の既定（core.autocrlf=true）だと HEAD は LF・手元は CRLF。そのまま並べると全行が変わって見える
    if (b"\r\n" in before) != (b"\r\n" in after):
        before, after = before.replace(b"\r\n", b"\n"), after.replace(b"\r\n", b"\n")
    return {
        "path": rel,
        "before": before.decode("utf-8", errors="replace"),
        "after": after.decode("utf-8", errors="replace"),
        "created": r.returncode != 0,
        "deleted": not p.exists(),
    }


async def _ws_exec(
    kernel: Any,
    root,
    command: str,
    *,
    cwd: Optional[str] = None,
    timeout_sec: int = 0,
    room_id: Optional[str] = None,
    exec_id: Optional[str] = None,
) -> dict[str, Any]:
    from .. import console

    cmd = (command or "").strip()
    if not cmd:
        raise ValueError("empty_command")
    base = root.resolve()
    wd = _ws_path(base, cwd) if cwd and cwd != "." else base
    if not wd.is_dir():
        raise ValueError(f"not_a_directory:{cwd}")
    timeout = max(1, min(int(timeout_sec), 3600)) if timeout_sec else None
    pass_env = list(kernel.settings.get("tools.run_cmd.pass_env") or [])
    eid = str(exec_id or console.new_id())[:40]
    rel_cwd = "." if wd == base else wd.relative_to(base).as_posix()
    head = {"id": eid, "room_id": room_id, "source": "user", "command": cmd, "cwd": rel_cwd}
    env = secret_guard.child_env(pass_env)
    env.setdefault("PYTHONUNBUFFERED", "1")
    proc = console.popen(cmd, str(wd), env, stdin=True)
    kernel.emit("console.start", {**head, "stdin": True, "ts": time.time()})
    stdout, stderr, timed_out, stopped = await console.run(
        proc, exec_id=eid, timeout=timeout,
        on_chunk=lambda stream, text: kernel.emit("console.chunk", {"id": eid, "stream": stream, "text": text}),
    )
    stdout, _ = secret_guard.redact(stdout)
    stderr, _ = secret_guard.redact(stderr)
    payload = {
        **head,
        "exit_code": -1 if timed_out or stopped else int(proc.returncode or 0),
        "timed_out": timed_out, "stopped": stopped,
        "stdout": console.tail(stdout), "stderr": console.tail(stderr),
        "ts": time.time(),
    }
    kernel.emit("console.output", payload)
    kernel.emit("workspace.changed", {"room_id": room_id})
    return payload


# ---------------------------------------------------------------- ツール実装群

async def _approve_write(tb: Any, tool_name: str, rel: str, before: str, after: str) -> None:
    if tb.ctx.developer_mode or str(tb.ctx.write_policy or "auto").lower() != "ask":
        return
    if tb.ctx.request_approval is None:
        raise ToolError(f"承認できる画面がつながっていないため {tool_name} を止めた（{rel}）")
    diff_lines = list(difflib.unified_diff(
        before.splitlines(), after.splitlines(),
        fromfile=f"a/{rel}", tofile=f"b/{rel}", lineterm="", n=2,
    ))
    preview = "\n".join(diff_lines) if diff_lines else f"({tool_name}: {rel})"
    if len(preview) > 2400:
        preview = preview[:2400] + "\n…（差分の一部を省略）"
    ok = await tb.ctx.request_approval({
        "room_id": tb.ctx.room_id, "character_id": tb.ctx.character.character_id,
        "tool": tool_name, "path": rel, "diff": preview, "command": f"{tool_name} {rel}",
    })
    if not ok:
        raise ToolError(f"ユーザーがファイル変更を却下した: {rel}")


def _t_read_artifact(tb: Any, path: str, start_line: int | None = None, end_line: int | None = None) -> str:
    p = tb._p(path)
    if not p.is_file():
        raise ToolError(f"ファイルがない: {path}")
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    s = max(1, int(start_line or 1))
    e = min(len(lines), int(end_line or len(lines)))
    body = "\n".join(f"{i:>5}\t{lines[i - 1]}" for i in range(s, e + 1))
    return _truncate(f"{_rel(tb.ctx.workspace, p)} (L{s}-L{e} / {len(lines)}行)\n{body}", MAX_READ_CHARS)


async def _t_write_artifact(tb: Any, path: str, content: str) -> str:
    p = tb._p(path)
    rel = _rel(tb.ctx.workspace, p)
    existed = p.exists()
    before = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
    await _approve_write(tb, "write_artifact", rel, before, content)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")
    return f"{'上書き' if existed else '作成'}した: {rel}（{len(content)} 文字）"


async def _t_edit_artifact(tb: Any, path: str, old: str, new: str) -> str:
    p = tb._p(path)
    if not p.is_file():
        raise ToolError(f"ファイルがない: {path}")
    text = p.read_text(encoding="utf-8")
    n = text.count(old)
    if n == 0:
        raise ToolError("old がファイルに見つからない")
    if n > 1:
        raise ToolError(f"old が {n} 回出てくる。1回だけになるよう前後を足して")
    updated = text.replace(old, new, 1)
    rel = _rel(tb.ctx.workspace, p)
    await _approve_write(tb, "edit_artifact", rel, text, updated)
    p.write_text(updated, encoding="utf-8")
    return f"置き換えた: {rel}"


async def _t_delete_artifact(tb: Any, path: str) -> str:
    p = tb._p(path)
    if not p.exists():
        raise ToolError(f"ファイルがない: {path}")
    if p.is_dir():
        raise ToolError(f"ディレクトリは削除できない: {path}")
    rel = _rel(tb.ctx.workspace, p)
    before = p.read_text(encoding="utf-8", errors="replace") if _is_text(p) else "(binary)"
    await _approve_write(tb, "delete_artifact", rel, before, "")
    p.unlink()
    return f"削除した: {rel}"


async def _t_move_artifact(tb: Any, path: str, new_path: str) -> str:
    src = tb._p(path)
    dst = tb._p(new_path)
    if not src.exists():
        raise ToolError(f"移動元がない: {path}")
    if src.is_dir():
        raise ToolError(f"ディレクトリは移動できない: {path}")
    if dst.exists():
        raise ToolError(f"移動先がすでにある: {new_path}")
    rel_src, rel_dst = _rel(tb.ctx.workspace, src), _rel(tb.ctx.workspace, dst)
    await _approve_write(tb, "move_artifact", f"{rel_src} -> {rel_dst}", rel_src, rel_dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    src.rename(dst)
    return f"移動した: {rel_src} -> {rel_dst}"


def _t_list_files(tb: Any, glob: str = "**/*") -> str:
    root = tb.ctx.workspace.resolve()
    hits = [p for p in sorted(root.glob(glob)) if _listable(root, p)]
    if not hits:
        return "（該当なし）"
    lines = [_rel(root, p) for p in hits[:500]]
    more = f"\n…ほか {len(hits) - 500} 件" if len(hits) > 500 else ""
    return "\n".join(lines) + more


def _t_search_files(tb: Any, query: str, glob: str = "**/*") -> str:
    root = tb.ctx.workspace.resolve()
    hits: list[str] = []
    for p in sorted(root.glob(glob)):
        if not _listable(root, p) or not _is_text(p):
            continue
        try:
            for i, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
                if query in line:
                    hits.append(f"{_rel(root, p)}:{i}: {line.strip()[:200]}")
                    if len(hits) >= MAX_SEARCH_HITS:
                        return "\n".join(hits) + "\n…（多すぎるので打ち切り）"
        except OSError:
            continue
    return "\n".join(hits) if hits else "（該当なし）"


async def _t_open_in_artifact(tb: Any, path: str, start_line: int | None = None, end_line: int | None = None) -> str:
    p = tb._p(path)
    if not p.exists():
        raise ToolError(f"ファイルがない: {path}")
    root = tb.ctx.workspace.resolve()
    if p.resolve() != root and root not in p.resolve().parents:
        raise ToolError("右の画面に開けるのはワークスペースの中だけ。外のファイルは read_artifact で読む")
    payload: dict[str, Any] = {"path": _rel(tb.ctx.workspace, p)}
    if start_line:
        payload["range"] = {"start_line": int(start_line), "end_line": int(end_line or start_line)}
    if tb.ctx.open_artifact:
        r = tb.ctx.open_artifact(payload)
        if asyncio.iscoroutine(r):
            await r
    return f"画面に開いた: {payload['path']}"


def _t_view_image(tb: Any, path: str):
    p = tb._p(path)
    if not p.is_file():
        raise ToolError(f"ファイルがない: {path}")
    mime = IMAGE_TYPES.get(p.suffix.lower())
    if not mime:
        raise ToolError(f"見られる画像は {' / '.join(sorted(IMAGE_TYPES))} だけ: {path}")
    size = p.stat().st_size
    if size > MAX_IMAGE_BYTES:
        raise ToolError(f"画像が大きすぎる（{size // 1000} KB、{MAX_IMAGE_BYTES // 1_000_000} MB まで）")
    return f"画像: {_rel(tb.ctx.workspace, p)}（{size // 1000} KB）", [(mime, p.read_bytes())]


async def _t_run_cmd(tb: Any, command: str, cwd: str | None = None, timeout_sec: int | None = None) -> str:
    wd = tb._p(cwd or ".")
    if not await tb._cmd_allowed(command, _rel(tb.ctx.workspace, wd) or "."):
        if tb.ctx.run_cmd_policy == "ask" or secret_guard.command_mentions_secret(command):
            raise ToolError(f"ユーザーが実行を断った（または返事がなかった）: {command}")
        raise ToolError(f"run_cmd は今の設定（{tb.ctx.run_cmd_policy}）では実行できない: {command}")
    timeout = int(timeout_sec or tb.ctx.run_cmd_timeout)
    from .. import console

    exec_id = console.new_id()
    emit = tb.ctx.on_console
    rel_cwd = _rel(tb.ctx.workspace, wd) or "."
    head = {"id": exec_id, "room_id": tb.ctx.room_id, "source": "agent",
            "speaker": tb.ctx.character.character_id, "speaker_name": tb.ctx.character.display_name,
            "command": command, "cwd": rel_cwd}
    proc = console.popen(command, str(wd), secret_guard.child_env(tb.ctx.run_cmd_pass_env))
    if emit:
        emit("console.start", {**head, "ts": time.time()})
    on_chunk = (lambda stream, text: emit("console.chunk", {"id": exec_id, "stream": stream, "text": text})) \
        if emit else None
    try:
        stdout, stderr, timed_out, stopped = await console.run(proc, exec_id=exec_id, timeout=timeout, on_chunk=on_chunk)
    except asyncio.CancelledError:
        if emit:
            emit("console.output", {**head, "exit_code": -1, "stopped": True, "ts": time.time()})
        raise
    if emit:
        clean_out, _ = secret_guard.redact(stdout)
        clean_err, _ = secret_guard.redact(stderr)
        emit("console.output", {
            **head,
            "exit_code": -1 if timed_out or stopped else int(proc.returncode or 0),
            "timed_out": timed_out, "stopped": stopped,
            "stdout": console.tail(clean_out), "stderr": console.tail(clean_err), "ts": time.time(),
        })
    if timed_out:
        raise ToolError(f"{timeout} 秒で止めた: {command}")
    if stopped:
        raise ToolError(f"ユーザーが ■ で止めた: {command}")
    out = f"exit={proc.returncode}\n--- stdout ---\n{stdout}\n--- stderr ---\n{stderr}"
    return _truncate(out, MAX_OUTPUT_CHARS)


async def _t_git_commit(tb: Any, message: str, paths: list[str] | None = None) -> str:
    root = tb.ctx.workspace.resolve()
    if not (root / ".git").exists():
        raise ToolError("ワークスペースが git 管理下じゃない")
    targets = [_rel(root, tool_path(root, p)) for p in (paths or [])] or ["-A"]

    def _git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True,
                              encoding="utf-8", errors="replace")

    add = await asyncio.to_thread(_git, "add", *targets)
    if add.returncode != 0:
        raise ToolError(f"git add 失敗: {add.stderr.strip()}")
    commit = await asyncio.to_thread(_git, "commit", "-m", message)
    if commit.returncode != 0:
        raise ToolError(f"git commit 失敗: {(commit.stdout + commit.stderr).strip()}")
    return commit.stdout.strip().splitlines()[0] if commit.stdout.strip() else "コミットした"


_TOOL_HANDLERS: dict[str, Callable[..., Any]] = {
    "read_artifact": _t_read_artifact,
    "write_artifact": _t_write_artifact,
    "edit_artifact": _t_edit_artifact,
    "delete_artifact": _t_delete_artifact,
    "move_artifact": _t_move_artifact,
    "list_files": _t_list_files,
    "search_files": _t_search_files,
    "open_in_artifact": _t_open_in_artifact,
    "view_image": _t_view_image,
    "run_cmd": _t_run_cmd,
    "git_commit": _t_git_commit,
}


class IdeWorkspaceModule:
    module_id = "ide_workspace"

    def attach(self, kernel: Any) -> None:
        from ..changes import ChangeStore
        from ..origins import OriginStore

        if getattr(kernel, "changes", None) is None:
            kernel.changes = ChangeStore(
                kernel.paths.runtime / "changes",
                keep_turns=int(kernel.settings.get("changes.keep_turns", 300)),
                max_file_bytes=int(kernel.settings.get("changes.max_file_kb", 2048)) * 1024,
            )
        if getattr(kernel, "origins", None) is None:
            kernel.origins = OriginStore(kernel.paths.runtime / "origins.json")

    def detach(self, kernel: Any) -> None:
        kernel.changes = None
        kernel.origins = None

    def commands(self) -> dict[str, Callable[..., Any]]:
        async def ws_list(k, a):
            root = _ws_root(k, a)
            res = _ws_list(root)
            res["origins"] = _ws_origins(k, root, res["files"])
            return res

        async def ws_write(k, a):
            root = _ws_root(k, a)
            res = _ws_write(root, a["path"], a.get("text", ""))
            if res.get("created"):
                if getattr(k, "origins", None) is not None:
                    k.origins.mark(root, res["path"], a.get("room_id"), "user")
                _ws_changed(k, a)
            return res

        async def ws_create(k, a):
            root = _ws_root(k, a)
            res = _ws_create(root, a["path"], a.get("text", ""))
            if getattr(k, "origins", None) is not None:
                k.origins.mark(root, res["path"], a.get("room_id"), "user")
            _ws_changed(k, a)
            return res

        async def ws_mkdir(k, a):
            res = _ws_mkdir(_ws_root(k, a), a["path"])
            _ws_changed(k, a)
            return res

        async def ws_rename(k, a):
            root = _ws_root(k, a)
            res = _ws_rename(root, a["old_path"], a["new_path"])
            if getattr(k, "origins", None) is not None:
                k.origins.move(root, res["old_path"], res["new_path"])
            _ws_changed(k, a)
            return res

        async def ws_delete(k, a):
            res = _ws_trash(k, _ws_root(k, a), a["path"])
            _ws_changed(k, a)
            return res

        async def ws_restore(k, a):
            res = _ws_restore(k, str(a["trash_id"]))
            _ws_changed(k, a)
            return res

        async def ws_exec_stop(_k, a):
            from .. import console

            return {"stopped": console.stop(str(a["id"]))}

        async def ws_exec_input(_k, a):
            from .. import console

            text = str(a.get("text") or "")[:100_000]
            return {"ok": await asyncio.to_thread(console.write_input, str(a["id"]), text, bool(a.get("eof")))}

        async def chg_list(k, a):
            ids = a.get("turn_ids")
            return await asyncio.to_thread(k.changes.list, a.get("room_id"), list(ids) if ids else None)

        async def chg_revert(k, a):
            res = await asyncio.to_thread(
                k.changes.revert, a["turn_id"], a.get("paths"),
                force=bool(a.get("force")), undo=bool(a.get("undo")),
            )
            if res["done"]:
                rec = k.changes.load(a["turn_id"]) or {}
                k.emit("changes.reverted", {**res, "room_id": rec.get("room_id")})
            return res

        return {
            "workspace.list": ws_list,
            "workspace.read": lambda k, a: _ws_read(_ws_root(k, a), a["path"]),
            "workspace.write": ws_write,
            "workspace.create": ws_create,
            "workspace.mkdir": ws_mkdir,
            "workspace.rename": ws_rename,
            "workspace.delete": ws_delete,
            "workspace.restore": ws_restore,
            "workspace.search": lambda k, a: asyncio.to_thread(
                _ws_search, _ws_root(k, a), str(a.get("query") or ""), int(a.get("limit") or 100)
            ),
            "workspace.git_status": lambda k, a: asyncio.to_thread(_ws_git_status, _ws_root(k, a)),
            "workspace.git_diff": lambda k, a: asyncio.to_thread(_ws_git_diff, _ws_root(k, a), str(a["path"])),
            "workspace.exec": lambda k, a: _ws_exec(
                k, _ws_root(k, a), str(a.get("command") or ""),
                cwd=a.get("cwd"), timeout_sec=int(a.get("timeout_sec") or 0),
                room_id=a.get("room_id"), exec_id=a.get("id"),
            ),
            "workspace.exec_stop": ws_exec_stop,
            "workspace.exec_input": ws_exec_input,
            "workspace.roots": lambda k, _a: {n: str(v) for n, v in k.workspace_roots().items()},
            "workspace.add": lambda k, a: k.add_workspace(a["name"], a["path"]),
            "workspace.remove": lambda k, a: k.remove_workspace(a["name"]),
            "changes.list": chg_list,
            "changes.show": lambda k, a: asyncio.to_thread(k.changes.show, a["turn_id"], a["path"]),
            "changes.revert": chg_revert,
            "artifact.open": lambda k, a: (k.emit("artifact.open", {"path": a["path"], "range": a.get("range"), **({"workspace": a["workspace"]} if a.get("workspace") else {})}) or {"ok": True}),
        }

    def tool_specs(self, _tb: Any) -> list[ToolSpec]:
        return list(IDE_SPECS)

    def tool_handler(self, tb: Any, name: str) -> Optional[Callable[..., Any]]:
        fn = _TOOL_HANDLERS.get(name)
        if fn is None:
            return None
        return lambda **kw: fn(tb, **kw)


def create_module() -> IdeWorkspaceModule:
    return IdeWorkspaceModule()
