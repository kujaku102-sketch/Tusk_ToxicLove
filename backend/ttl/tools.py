"""Tools（極小コアのツール実行基盤＋記憶・呼び方ツール）。

機能モジュール固有のツール（IDE ファイル操作・run_cmd・Web・画像生成・内蔵ブラウザ・リマインダー・サバスちゃん・MCP）は
`backend/ttl/modules/` に分離され、`ModuleHost` 経由で動的登録される（Tusk_core 原則）。
単体テストで `Kernel` 無しに `Toolbox(ToolContext(...))` を直接組む場合のみ、既定モジュール群へフォールバックする。
"""

from __future__ import annotations

import asyncio
import fnmatch
import re
import shlex
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from . import errors, memory, secret_guard
from .adapters import ToolCall, ToolResult, ToolSpec
from .characters import Character

MAX_READ_CHARS = 60_000
MAX_OUTPUT_CHARS = 20_000
MAX_SEARCH_HITS = 100
MAX_IMAGE_BYTES = 5_000_000
IMAGE_TYPES = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".gif": "image/gif", ".webp": "image/webp",
}
CHAT_TOOLS = {
    "read_artifact", "list_files", "search_files", "open_in_artifact", "remember",
    "read_memory", "distill", "view_image", "set_reminder",
}
WEB_TOOLS = {"web_search", "web_fetch"}
BROWSER_TOOLS = {"browser_open", "browser_read", "browser_scroll", "browser_click", "browser_type"}
WRITE_TOOLS = {"write_artifact", "edit_artifact", "delete_artifact", "move_artifact", "run_cmd"}

READ_ONLY_COMMANDS = {
    "ls", "dir", "cat", "type", "head", "tail", "wc", "pwd", "tree", "grep",
    "findstr", "where", "which",
}
READ_ONLY_GIT = {"status", "diff", "log", "show"}
SHELL_META = set(";&|<>`$()\n\r^")

_IMAGE_ASK = re.compile(
    r"(絵|イラスト|画像|アイコン|壁紙|ロゴ|立ち絵|ポスター|サムネ)[^。\n]{0,20}?(描いて|かいて|作って|つくって|生成|出して)"
    r"|(描いて|画像生成|画像を?生成|イラスト(に|化)して)"
)


def looks_like_image_request(text: str) -> bool:
    return bool(_IMAGE_ASK.search(text or ""))


# 極小コアに常駐する記憶・蒸留ツール
CORE_SPECS: list[ToolSpec] = [
    ToolSpec(
        "distill",
        "今のルームの手元メモを長期記憶へ蒸留する。話の区切りや「おやすみ」の時に使う。",
        {"type": "object", "properties": {}},
    ),
    ToolSpec(
        "remember",
        "絶対に忘れたくない約束・好み・決めたこと（「これ覚えて」など）を、クリップボードにピン留めする。"
        "1〜2文で。次の蒸留で長期記憶へ移る。",
        {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "覚えておくこと（1〜2文、250文字まで）"},
                "tag": {"type": "string", "description": "promise / preference / project / emotion / general"},
                "priority": {"type": "string", "enum": ["normal", "high"]},
            },
            "required": ["text"],
        },
    ),
    ToolSpec(
        "read_memory",
        "自分の記憶ファイル（long_term_memory / 20_INTERPRETATION / 10_SOURCE / 手元メモ / クリップボード）の"
        "指定した行を読む。読むだけ。発言の前に付く「記憶のしおり候補」の場所をそのまま渡せる。1回80行まで。",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "キャラフォルダからの相対パス（例: long_term_memory/projects/x.md）"},
                "start_line": {"type": "integer"},
                "end_line": {"type": "integer"},
            },
            "required": ["path"],
        },
    ),
]

# 個チャで、まだ呼び方が決まっていない（Stage A の）キャラにだけ出す [F5]
NICKNAME_SPECS: list[ToolSpec] = [
    ToolSpec(
        "propose_nickname",
        "ユーザーが自分の呼び方を指定した時（「〇〇って呼んで」「名前は〇〇だよ」など）にだけ呼ぶ。"
        "呼んだら、その呼び方でいいかユーザーに1回だけ確認する。まだ呼び方は変えない。",
        {"type": "object", "properties": {"nickname": {"type": "string", "description": "指定された呼び方"}},
         "required": ["nickname"]},
    ),
    ToolSpec(
        "confirm_nickname",
        "propose_nickname で確認した呼び方に、ユーザーが答えた時に呼ぶ。いいと言ったら accepted=true、"
        "違う・やめてと言ったら accepted=false。",
        {"type": "object", "properties": {"accepted": {"type": "boolean"}}, "required": ["accepted"]},
    ),
]

# 外のパスを聞く時の、ツールごとのパス引数と「何をするか」
PATH_ARGS: dict[str, tuple[str, ...]] = {
    "read_artifact": ("path",), "view_image": ("path",), "open_in_artifact": ("path",),
    "write_artifact": ("path",), "edit_artifact": ("path",), "delete_artifact": ("path",),
    "move_artifact": ("path", "new_path"), "generate_image": ("source", "path"), "run_cmd": ("cwd",),
}
ARG_OPS = {("generate_image", "source"): "read"}
PATH_OPS = {
    "read_artifact": "read", "view_image": "read", "open_in_artifact": "read", "generate_image": "write",
    "write_artifact": "write", "edit_artifact": "write", "delete_artifact": "delete",
    "move_artifact": "move", "run_cmd": "run",
}


class ToolError(Exception):
    pass


def resolve_path(workspace: Path, rel: str) -> Path:
    root = workspace.resolve()
    p = Path(str(rel)).expanduser()
    return (p if p.is_absolute() else root / p).resolve()


def safe_path(workspace: Path, rel: str, extra_roots: Any = (), anywhere: bool = False) -> Path:
    """ワークスペースの外に出るパスは F042。extra_roots（許可した外のフォルダ）の中と、anywhere（開発者モード）は通す。"""
    root = workspace.resolve()
    target = resolve_path(workspace, rel)
    if target != root and root not in target.parents and not anywhere:
        from .permissions import inside

        if inside(target, extra_roots) is None:
            errors.minor("M040", "tools", "path", rel, "outside_workspace")
            raise ToolError(f"F042 path_safety_failure: ワークスペースの外は触れない（{rel}）")
    return target


_WIN_ABS = re.compile(r"^(?:[A-Za-z]:|\\\\|//)")
_WIN_FLAG = re.compile(r"^/[A-Za-z?](?::.*)?$")


# 短いオプションにくっついた値（-o/path、-f/etc/shadow、-oC:\x、-f../x）の始まり
_ATTACHED_PATH = re.compile(r"[/\\~]|[A-Za-z]:[/\\]|\.\.")
_GLOB_CHARS = set("*?[")


def _has_link(workspace: Path, norm: str) -> bool:
    """相対パスの途中にシンボリックリンクやジャンクションがあるか（あれば先を resolve して確かめる）。"""
    root = workspace.resolve()
    cur = root
    for part in [p for p in norm.split("/") if p not in ("", ".")]:
        if part == ".." or ":" in part or any(ch in _GLOB_CHARS for ch in part):
            return False
        cur = cur / part
        try:
            if cur.is_symlink() or (hasattr(cur, "is_junction") and cur.is_junction()):
                return True
            if not cur.exists():
                return False
        except (OSError, ValueError):
            return False
    return False


def _arg_inside(workspace: Path, arg: str, roots: Any = ()) -> bool:
    """コマンドの引数（--opt=値 の値も）がワークスペース（と roots）の外を指していないか。"""
    if _WIN_FLAG.match(arg):
        # /F:値 /G:値 /D:a;b の値も同じに見る（findstr /F:C:\x.txt で外が読めた）
        val = arg.split(":", 1)[1] if ":" in arg else ""
        return all(_arg_inside(workspace, v, roots) for v in val.split(";") if v)
    if arg.startswith("-") and not arg.startswith("--") and "=" not in arg and len(arg) > 2:
        m = _ATTACHED_PATH.search(arg, 2)
        if m:
            return _arg_inside(workspace, arg[m.start():], roots)
        return True
    val = arg.split("=", 1)[1] if arg.startswith("-") and "=" in arg else arg
    if arg.startswith("-") and "=" not in arg:
        return True
    if not val:
        return True
    if val.startswith("~") or _WIN_ABS.match(val) or val.startswith("/") or val.startswith("\\"):
        if roots and not val.startswith("~"):
            from .permissions import inside

            try:
                return inside(Path(val), roots) is not None
            except (OSError, ValueError):
                return False
        return False
    norm = val.replace("\\", "/")
    if ".." in norm.split("/") or _has_link(workspace, norm):
        try:
            tool_path(workspace, norm, roots)
        except ToolError:
            return False
    return True


def args_inside(command: str, workspace: Path, roots: Any = ()) -> bool:
    """コマンドの引数が全部ワークスペース（と roots）の中か。割れないコマンドは外扱い。"""
    try:
        raw = [t.strip("\"'") for t in shlex.split(command, posix=False)[1:]]
    except ValueError:
        return False
    return all(_arg_inside(workspace, t, roots) for t in raw)


def tool_path(workspace: Path, rel: str, extra_roots: Any = (), anywhere: bool = False) -> Path:
    """AI のツールが触るパス。ワークスペース（と許可した外のフォルダ）の外は F042、中でも秘密の場所は F700。"""
    target = safe_path(workspace, rel, extra_roots, anywhere)
    root = workspace.resolve()
    guarded = secret_guard.protected_hit(target)
    if guarded:
        errors.minor("M703", "tools", "path", rel, "ttl_user_data")
        raise ToolError(f"F700 secret_path_denied: TTL の設定と記憶の置き場は触らない（{rel}）")
    if target == root or root in target.parents:
        hit = secret_guard.denied_reason(target.relative_to(root)) if target != root else None
    else:
        from .permissions import outside_denied

        hit = outside_denied(target) or (
            secret_guard.denied_reason(Path(*target.parts[1:])) if len(target.parts) > 1 else None
        )
    if hit:
        errors.minor("M703", "tools", "path", rel, f"secret:{hit}")
        raise ToolError(f"F700 secret_path_denied: 秘密の場所（{hit}）は読み書きしない（{rel}）")
    return target


def _listable(root: Path, p: Path) -> bool:
    try:
        rel = p.resolve().relative_to(root)
    except ValueError:
        return False
    return p.is_file() and secret_guard.denied_reason(rel) is None


def _rel(workspace: Path, p: Path) -> str:
    try:
        return p.resolve().relative_to(workspace.resolve()).as_posix()
    except ValueError:
        return str(p.resolve())


def _truncate(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f"\n…（{len(text) - limit} 文字省略）"


def _is_text(p: Path) -> bool:
    try:
        with p.open("rb") as fh:
            return b"\0" not in fh.read(2048)
    except OSError:
        return False


def _kill_tree(proc: subprocess.Popen) -> None:
    from .console import kill_tree

    kill_tree(proc)


@dataclass
class ToolContext:
    character: Character
    room_id: str
    workspace: Path
    run_cmd_policy: str = "ask"
    run_cmd_allowlist: list[str] = field(default_factory=list)
    run_cmd_read_only_auto: bool = True
    run_cmd_timeout: int = 120
    run_cmd_pass_env: list[str] = field(default_factory=list)
    request_distill: Optional[Callable[[], None]] = None
    open_artifact: Optional[Callable[[dict[str, Any]], Awaitable[None] | None]] = None
    request_approval: Optional[Callable[[dict[str, Any]], Awaitable[bool]]] = None
    nickname_tools: bool = False
    on_unlock: Optional[Callable[[str], None]] = None
    web_enabled: bool = True
    web_search_backend: str = "auto"
    web_search_model: Optional[str] = None
    image_enabled: bool = True
    image_model: str = "gemini-3.1-flash-image"
    web_fetch_max_chars: int = 20_000
    reminders: Any = None
    pipes: Any = None
    on_console: Optional[Callable[[str, dict[str, Any]], None]] = None
    origins: Any = None
    browser: Any = None
    browser_write_policy: str = "ask"
    write_policy: str = "auto"
    browser_allow_sites: list[str] = field(default_factory=list)
    allow_dirs: list[str] = field(default_factory=list)
    developer_mode: bool = False
    core_port: int = 0
    hub_sticky: Optional[Callable[..., str]] = None
    hub_research: Optional[Callable[..., Awaitable[dict[str, Any]]]] = None
    mcp: Any = None
    mcp_allow_servers: list[str] = field(default_factory=list)
    module_host: Any = None  # ModuleHost（設定されていれば有効モジュールのツールだけを公開・実行する）
    extra_providers: list[Any] = field(default_factory=list)


def _recursive_grep(arg: str) -> bool:
    """grep の引数が下のフォルダまで読むオプションか（-r / -R / -rn / --recursive / -d recurse など）。"""
    if arg.startswith("--"):
        return arg.startswith(("--recursive", "--dereference-recursive")) or arg in ("--directories=recurse",)
    if arg.startswith("-") and len(arg) > 1:
        flags = arg[1:]
        # -e PATTERN / -f FILE のように値を取る文字より前だけを見る
        for i, ch in enumerate(flags):
            if ch in "rR":
                return True
            if ch == "d" and flags[i + 1:].startswith("recurse"):
                return True
            if ch in "efABCmd":
                return False
    return arg == "recurse"


_GIT_RISKY = ("--output", "--ext-diff", "--textconv")


def _git_risky_opt(arg: str) -> bool:
    """git の書き出し・外部 diff のオプションか。git は長いオプションの頭だけ（--outp・--ext）も受け付ける。"""
    if not arg.startswith("--") or len(arg) <= 2:
        return False
    name = arg.split("=", 1)[0]
    return any(arg.startswith(r) or r.startswith(name) for r in _GIT_RISKY)


_FALLBACK_MODS: Optional[list[Any]] = None


def _fallback_modules() -> list[Any]:
    """Kernel 無しで Toolbox を直接生成する単体テスト用の既定モジュール群（遅延ロード）。"""
    global _FALLBACK_MODS
    if _FALLBACK_MODS is None:
        from .modules import autonomy, browser_agent, ide_workspace, mcp_bridge, media_web, neutral_hub

        _FALLBACK_MODS = [
            ide_workspace.create_module(),
            media_web.create_module(),
            autonomy.create_module(),
            browser_agent.create_module(),
            neutral_hub.create_module(),
            mcp_bridge.create_module(),
        ]
    return _FALLBACK_MODS


class Toolbox:
    def __init__(self, ctx: ToolContext):
        self.ctx = ctx
        self.used_write_tool = False
        self.changes: Any = None
        self.granted_dirs: list[Path] = []

    def _roots(self) -> list[Any]:
        return list(self.ctx.allow_dirs) + list(self.granted_dirs)

    def _p(self, rel: str) -> Path:
        return tool_path(self.ctx.workspace, rel, self._roots(), self.ctx.developer_mode)

    def _ask_payload(self, tool: str, **extra: Any) -> dict[str, Any]:
        return {
            "tool": tool, "character_id": self.ctx.character.character_id,
            "speaker_name": self.ctx.character.display_name, "room_id": self.ctx.room_id, **extra,
        }

    async def _check_outside(self, call: ToolCall) -> None:
        from .permissions import folder_of, inside

        if self.ctx.developer_mode:
            return
        root = self.ctx.workspace.resolve()
        for key in PATH_ARGS.get(call.name, ()):
            val = call.args.get(key)
            if not val:
                continue
            target = resolve_path(root, str(val))
            if target == root or root in target.parents or inside(target, self._roots()) is not None:
                continue
            tool_path(root, str(val), anywhere=True)
            folder = target if key == "cwd" else folder_of(target)
            if self.ctx.request_approval is None:
                errors.minor("M040", "tools", call.name, str(val)[:120], "outside_workspace")
                raise ToolError(f"F042 path_safety_failure: ワークスペースの外は触れない（{val}）")
            op = ARG_OPS.get((call.name, key)) or PATH_OPS.get(call.name, "read")
            payload = self._ask_payload(
                "outside_path", op=op, via=call.name, path=str(target), command=str(target),
                url=None, always={"kind": "folder", "value": str(folder)},
            )
            if not await self.ctx.request_approval(payload):
                errors.minor("M040", "tools", call.name, str(val)[:120], "outside_declined")
                raise ToolError(f"F042 path_safety_failure: ワークスペースの外はユーザーが止めた（{val}）")
            self.granted_dirs.append(folder)

    def _in_allowlist(self, command: str) -> bool:
        if any(ch in SHELL_META or ch == "%" for ch in command):
            return False
        from .permissions import normalize_program

        try:
            head = shlex.split(command, posix=False)[0].strip("\"'")
        except (ValueError, IndexError):
            return False
        name = normalize_program(head)
        return any(
            fnmatch.fnmatch(head, pat) or fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(command, pat)
            for pat in self.ctx.run_cmd_allowlist
        )

    @staticmethod
    def is_read_only(command: str, workspace: Optional[Path] = None, roots: Any = ()) -> bool:
        if not command.strip() or any(ch in SHELL_META or ch == "%" for ch in command):
            return False
        if secret_guard.command_mentions_secret(command):
            return False
        try:
            parts = shlex.split(command)
        except ValueError:
            return False
        if workspace is not None and not args_inside(command, workspace, roots):
            return False
        head = parts[0].lower()
        if head.endswith(".exe"):
            head = head[:-4]
        if head in ("grep", "egrep", "fgrep") and any(_recursive_grep(a) for a in parts[1:]):
            return False  # grep -r は .env など秘密のファイルの中身まで読む
        if head == "findstr" and any(
            a.startswith("/") and (a[1:2].lower() == "f" and a[2:3] == ":" or (":" not in a and "s" in a[1:].lower()))
            for a in parts[1:]
        ):
            return False  # /S は下のフォルダ全部、/F: はファイルの一覧（中身は見ない）を読む
        if head == "git":
            return (
                len(parts) >= 2 and parts[1] in READ_ONLY_GIT
                and not any(_git_risky_opt(a) for a in parts[2:])
            )
        return head in READ_ONLY_COMMANDS

    def _git_auto_ok(self, command: str, cwd: str) -> bool:
        """読むだけの git を聞かずに走らせていいか。AI が書ける場所に bare リポジトリ（HEAD・config・objects・refs）を
        作ると、git status がその config の core.fsmonitor を実行する。だから自動で通すのは、ワークスペース自身の
        .git（AI は .git に書けない）を使う時だけ。cwd からワークスペースまでの間に HEAD があれば聞く。"""
        try:
            head = shlex.split(command)[0].lower()
        except (ValueError, IndexError):
            return False
        if head.endswith(".exe"):
            head = head[:-4]
        if head != "git":
            return True
        root = self.ctx.workspace.resolve()
        try:
            wd = resolve_path(root, cwd or ".")
            if not (root / ".git").exists() or (wd != root and root not in wd.parents):
                return False
            d = wd
            while d != root:
                if (d / "HEAD").exists():
                    return False
                d = d.parent
            # ワークスペースそのものも bare に見えないこと（.git があれば git はそちらを先に使うが念のため）
            return not ((root / "HEAD").exists() and (root / "objects").exists())
        except (OSError, ValueError):
            return False

    async def _cmd_allowed(self, command: str, cwd: str) -> bool:
        from .permissions import program_of

        policy = self.ctx.run_cmd_policy
        secret = secret_guard.command_mentions_secret(command)
        inside_ws = args_inside(command, self.ctx.workspace, self._roots())
        if secret:
            errors.minor("M703", "tools", "run_cmd", command[:120], f"secret:{secret}")
        elif self.ctx.developer_mode or policy == "allow_all":
            return True
        elif self._in_allowlist(command) and inside_ws:
            return True
        elif policy == "ask" and self.ctx.run_cmd_read_only_auto and self.is_read_only(
            command, self.ctx.workspace, self._roots()
        ) and self._git_auto_ok(command, cwd):
            return True
        if (policy == "ask" or secret or not inside_ws) and self.ctx.request_approval is not None:
            payload = self._ask_payload("run_cmd", command=command, cwd=cwd)
            if secret:
                payload["secret"] = secret
            else:
                prog = program_of(command)
                if prog and inside_ws:
                    payload["always"] = {"kind": "program", "value": prog}
            return await self.ctx.request_approval(payload)
        return False

    @property
    def specs(self) -> list[ToolSpec]:
        return list(__getattr__("SPECS"))

    def specs_for(self, kind: str, *, auto: bool = False) -> list[ToolSpec]:
        """コアツール＋有効な機能モジュールが提供するツール一覧を組み立てる。"""
        specs = list(CORE_SPECS)
        if self.ctx.nickname_tools:
            specs.extend(NICKNAME_SPECS)
        host = self.ctx.module_host
        if host is not None:
            specs.extend(host.tool_specs(self))
        else:
            for mod in _fallback_modules():
                specs.extend(mod.tool_specs(self))
        for prov in self.ctx.extra_providers or []:
            if hasattr(prov, "tool_specs"):
                specs.extend(prov.tool_specs())
        return specs

    def _tracked(self, name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
        rec = self.changes
        if rec is None:
            return fn

        async def file_tool(**kw: Any) -> Any:
            tracked_paths = []
            for key in ("path", "new_path"):
                if kw.get(key):
                    try:
                        tracked_paths.append(rec.before_file(safe_path(self.ctx.workspace, str(kw[key]))))
                    except (ToolError, ValueError):
                        pass
            result = fn(**kw)
            if asyncio.iscoroutine(result):
                result = await result
            for pending in tracked_paths:
                if pending is not None:
                    rec.after_file(pending, name)
            return result

        async def cmd_tool(**kw: Any) -> Any:
            base = {"snap": await asyncio.to_thread(rec.before_cmd)}
            ask = self.ctx.request_approval

            async def approve(payload: dict[str, Any]) -> bool:
                ok = await ask(payload)
                if ok:
                    base["snap"] = await asyncio.to_thread(rec.before_cmd)
                return ok

            if ask is not None:
                self.ctx.request_approval = approve
            try:
                result = fn(**kw)
                if asyncio.iscoroutine(result):
                    result = await result
                return result
            finally:
                self.ctx.request_approval = ask
                await asyncio.to_thread(rec.after_cmd, base["snap"])

        return cmd_tool if name == "run_cmd" else file_tool

    async def _run_mcp(self, call: ToolCall) -> ToolResult:
        hit = self.ctx.mcp.resolve_tool(call.name)
        if hit is None:
            return ToolResult(call.call_id, call.name, f"MCP ツールが見つからない: {call.name}", True)
        client, remote = hit
        allowed = {str(x).lower() for x in (self.ctx.mcp_allow_servers or [])}
        if not self.ctx.developer_mode and client.name.lower() not in allowed:
            if self.ctx.request_approval is None:
                return ToolResult(call.call_id, call.name, f"F042 MCP 実行の確認ができない（{client.name}:{remote}）", True)
            import json as _json

            preview = _json.dumps(call.args or {}, ensure_ascii=False)[:600]
            payload = self._ask_payload(
                "mcp_tool", server=client.name, remote_tool=remote,
                command=f"{client.name}/{remote}\n{preview}",
                always={"kind": "mcp", "value": client.name},
            )
            if not await self.ctx.request_approval(payload):
                return ToolResult(call.call_id, call.name, f"ユーザーが MCP 実行を止めた（{client.name}:{remote}）", True)
        try:
            out = await self.ctx.mcp.call_tool(call.name, call.args or {})
            return ToolResult(call.call_id, call.name, self._redact(call.name, _truncate(str(out), MAX_OUTPUT_CHARS)))
        except Exception as exc:
            return ToolResult(call.call_id, call.name, self._redact(call.name, f"MCP 失敗: {exc}"), True)

    def _resolve_handler(self, name: str) -> Optional[Callable[..., Any]]:
        fn = getattr(self, f"_t_{name}", None)
        if fn is not None:
            return fn
        host = self.ctx.module_host
        if host is not None:
            fn = host.tool_handler(self, name)
            if fn is not None:
                return fn
        else:
            for mod in _fallback_modules():
                fn = mod.tool_handler(self, name)
                if fn is not None:
                    return fn
        for prov in self.ctx.extra_providers or []:
            if hasattr(prov, "tool_handler"):
                fn = prov.tool_handler(self, name)
                if fn is not None:
                    return fn
        return None

    async def run(self, call: ToolCall) -> ToolResult:
        host = self.ctx.module_host
        if call.name.startswith("mcp__") and self.ctx.mcp is not None:
            if host is None or host.is_enabled("mcp_bridge"):
                return await self._run_mcp(call)
        fn = self._resolve_handler(call.name)
        if fn is None:
            return ToolResult(call.call_id, call.name, f"そんなツールはない: {call.name}", True)
        if call.name in WRITE_TOOLS:
            self.used_write_tool = True
            fn = self._tracked(call.name, fn)
        try:
            await self._check_outside(call)
            pre = self._origin_before(call)
            result = fn(**call.args)
            if asyncio.iscoroutine(result):
                result = await result
            self._origin_after(call, pre)
            if isinstance(result, tuple):
                text, images = result
                return ToolResult(call.call_id, call.name, self._redact(call.name, str(text)), images=list(images))
            return ToolResult(call.call_id, call.name, self._redact(call.name, str(result)))
        except ToolError as exc:
            return ToolResult(call.call_id, call.name, self._redact(call.name, str(exc)), True)
        except TypeError as exc:
            return ToolResult(call.call_id, call.name, f"引数が違う: {exc}", True)
        except OSError as exc:
            return ToolResult(call.call_id, call.name, f"ファイル操作に失敗: {exc}", True)

    def _origin_rel(self, rel: Any) -> Optional[str]:
        try:
            return _rel(self.ctx.workspace, safe_path(self.ctx.workspace, str(rel)))
        except (ToolError, ValueError):
            return None

    def _origin_before(self, call: ToolCall) -> Optional[dict[str, Any]]:
        if self.ctx.origins is None or call.name not in (
            "write_artifact", "move_artifact", "delete_artifact", "generate_image"
        ):
            return None
        rel = self._origin_rel(call.args.get("path")) if call.args.get("path") else None
        if not rel:
            return None
        return {
            "rel": rel,
            "existed": (self.ctx.workspace / rel).exists(),
            "new": self._origin_rel(call.args.get("new_path")) if call.args.get("new_path") else None,
        }

    def _origin_after(self, call: ToolCall, pre: Optional[dict[str, Any]]) -> None:
        if not pre:
            return
        store, ws, me = self.ctx.origins, self.ctx.workspace, self.ctx.character.character_id
        try:
            if call.name == "delete_artifact":
                store.drop(ws, pre["rel"])
            elif call.name == "move_artifact" and pre["new"]:
                store.move(ws, pre["rel"], pre["new"])
                store.mark(ws, pre["new"], self.ctx.room_id, me)
            elif not pre["existed"] and (ws / pre["rel"]).exists():
                store.mark(ws, pre["rel"], self.ctx.room_id, me)
        except OSError:
            pass

    @staticmethod
    def _redact(tool: str, text: str) -> str:
        text, n = secret_guard.redact(text)
        if n:
            errors.minor("M704", "tools", tool, "result", f"redacted:{n}")
        return text

    # ---- 極小コアの記憶・呼び方ツール

    def _t_distill(self) -> str:
        if self.ctx.request_distill is None:
            raise ToolError("今は蒸留できない")
        self.ctx.request_distill()
        return "このターンが終わったら蒸留する"

    def _t_propose_nickname(self, nickname: str) -> str:
        if not self.ctx.nickname_tools:
            raise ToolError("今は呼び方を変えられない")
        try:
            name = memory.propose_nickname(self.ctx.character, nickname)
        except ValueError as exc:
            raise ToolError(str(exc))
        return f"候補を覚えた。まだ呼び方は変えていない。「{name}って呼んでいい？」とユーザーに1回だけ確認して。"

    def _t_confirm_nickname(self, accepted: bool) -> str:
        if not self.ctx.nickname_tools:
            raise ToolError("今は呼び方を変えられない")
        try:
            state = memory.confirm_nickname(self.ctx.character, bool(accepted))
        except ValueError as exc:
            raise ToolError(str(exc))
        if not accepted:
            return "取り消した。呼び方はそのまま。"
        if self.ctx.on_unlock:
            self.ctx.on_unlock(state["nickname"])
        return f"解禁した。これからユーザーを「{state['nickname']}」と呼ぶ（個チャのプライベートモード）。"

    def _t_remember(self, text: str, tag: str = "general", priority: str = "normal") -> str:
        res = self.ctx.pipes.clip_remember(note=text, tag=tag, priority=priority)
        if not res.get("ok"):
            code = res.get("code")
            if code:
                errors.minor(code, "tools", "remember", self.ctx.character.character_id, str(res.get("message", "")))
            raise ToolError(f"{code or ''} {res.get('message', '覚えられなかった')}".strip())
        return "覚えた（クリップボードにピン留めした）" + ("。長かったので後ろを切った" if res.get("truncated") else "")

    def _t_read_memory(self, path: str, start_line: int = 1, end_line: int = 40) -> str:
        res = self.ctx.pipes.read_memory(path, start_line=start_line, end_line=end_line)
        if not res.get("ok"):
            code = str(res.get("code") or "")
            if code == "F042":
                errors.minor("M040", "tools", "read_memory", path, "outside_memory")
            elif code:
                errors.minor(code, "tools", "read_memory", path, "not_found")
            raise ToolError(f"{code} {res.get('message', '')}".strip())
        head = f"{res['path']}（L{res['start_line']}-L{res['end_line']} / 全{res['total_lines']}行）"
        try:
            first = next(
                (ln.strip().lstrip("#").strip() for ln in str(res.get("content") or "").splitlines()
                 if ln.strip().lstrip("#").strip()),
                "",
            )
            memory.record_hot_index(
                self.ctx.character, self.ctx.room_id,
                f"{res['path']}#L{res['start_line']}-L{res['end_line']}", first[:60],
            )
        except OSError:
            pass
        tail = f"\n…続きは start_line={res['next_start_line']}" if res.get("has_more") else ""
        return f"{head}\n{res['content']}{tail}"


def __getattr__(name: str) -> Any:
    """後方互換エクスポート（SPECS / BROWSER_SPECS / SABBATH_SPECS / SPEC_BY_NAME）を遅延提供する。"""
    if name == "BROWSER_SPECS":
        from .modules.browser_agent import BROWSER_SPECS

        return BROWSER_SPECS
    if name == "SABBATH_SPECS":
        from .modules.neutral_hub import SABBATH_SPECS

        return SABBATH_SPECS
    if name in ("SPECS", "SPEC_BY_NAME"):
        from .modules.autonomy import AUTONOMY_SPECS
        from .modules.browser_agent import BROWSER_SPECS
        from .modules.ide_workspace import IDE_SPECS
        from .modules.media_web import IMAGE_SPEC, WEB_SPECS
        from .modules.neutral_hub import SABBATH_SPECS

        specs = list(CORE_SPECS) + list(IDE_SPECS) + list(WEB_SPECS) + [IMAGE_SPEC] + list(AUTONOMY_SPECS)
        if name == "SPECS":
            return specs
        return {s.name: s for s in specs + list(NICKNAME_SPECS) + list(BROWSER_SPECS) + list(SABBATH_SPECS)}
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
