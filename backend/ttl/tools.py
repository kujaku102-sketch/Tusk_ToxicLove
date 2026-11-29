"""Tools（docs/spec/02 §5、C5 確定分）。

確定：read_artifact / write_artifact / edit_artifact / run_cmd / distill / git_commit
追加採用：list_files / search_files / open_in_artifact / remember
v1.1：web_search / web_fetch / view_image / set_reminder
ToxicPipes：read_memory（記憶を読むだけ）、remember はクリップボードへのピン留め（docs/TOXICPIPES_SPEC.md）

ファイル操作はワークスペースの中だけ。外へ出るパスは毎回聞き（「このフォルダを常に許可」で白リストへ）、
聞けない・断られたら F042 で止める。開発者モードは聞かずに通す（permissions.py）。
中でも .env・.git・secrets などの秘密の場所は F300 で止める（secret_guard.py、Tusk_core の denied_segments と同じ並び）。
run_cmd の子プロセスにはキーらしい環境変数を渡さず、ツールの結果に混ざったキーは伏せ字にする。
キャラ自身の記憶フォルダは read_memory（読むだけ）と remember（clipboard.md に足すだけ）からしか触らせない。
長期記憶を書き換えるのは蒸留だけ。Diff は出さない [C8]。
"""

from __future__ import annotations

import asyncio
import fnmatch
import os
import re
import shlex
import subprocess
import time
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
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
               ".webp": "image/webp"}
# 雑談と作業の違いはモデルの強さ（model_chat / model_work）だけ。ツールも許可（承認・白リスト・開発者モード）も
# どちらにも同じものを渡す（2026-11-19・2026-11-28 文豪：Work はコーディングの時のパワーアップ）
# 前は対話モデルを CHAT_TOOLS に絞っていた。名前は互換のために残す
CHAT_TOOLS = {"read_artifact", "list_files", "search_files", "open_in_artifact", "remember", "read_memory",
              "distill", "view_image", "set_reminder"}
WEB_TOOLS = {"web_search", "web_fetch"}
# policy=ask の時に聞かずに通す「読むだけ」のコマンド（read_only_auto）。つなぎ・リダイレクトが入ったら通さない
READ_ONLY_COMMANDS = {"ls", "dir", "cat", "type", "head", "tail", "wc", "pwd", "tree", "grep", "findstr",
                      "where", "which"}
READ_ONLY_GIT = {"status", "diff", "log", "show"}
SHELL_META = set(";&|<>`$()\n\r^")
# 「〜描いて」「画像生成して」のような頼み。対話モデルが口だけで断らないよう、当たったら generate_image を必ず呼ばせる
_IMAGE_ASK = re.compile(r"(絵|イラスト|画像|アイコン|壁紙|ロゴ|立ち絵|ポスター|サムネ)[^。\n]{0,20}?(描いて|かいて|作って|つくって|生成|出して)"
                        r"|(描いて|画像生成|画像を?生成|イラスト(に|化)して)")


def looks_like_image_request(text: str) -> bool:
    return bool(_IMAGE_ASK.search(text or ""))


WRITE_TOOLS = {"write_artifact", "edit_artifact", "delete_artifact", "move_artifact", "run_cmd"}  # auto 部屋で作業モデルへ切り替えるきっかけ

SPECS: list[ToolSpec] = [
    ToolSpec(
        "read_artifact",
        "ワークスペース内のファイルを読む。行番号つきで返す。",
        {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "ワークスペースからの相対パス"},
                "start_line": {"type": "integer"},
                "end_line": {"type": "integer"},
            },
            "required": ["path"],
        },
    ),
    ToolSpec(
        "write_artifact",
        "ワークスペース内にファイルを新規作成する、または全体を上書きする。",
        {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path", "content"],
        },
    ),
    ToolSpec(
        "edit_artifact",
        "ワークスペース内のファイルの一部を置き換える。old はファイル内で1回だけ出てくる文字列にする。",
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
        "distill",
        "今のルームの手元メモを長期記憶へ蒸留する。話の区切りや「おやすみ」の時に使う。",
        {"type": "object", "properties": {}},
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
    ToolSpec(
        "web_search",
        "ウェブで調べる。最新の情報や知らないことを聞かれた時に使う。まとめと出典 URL を返す。",
        {"type": "object", "properties": {"query": {"type": "string", "description": "調べること"}},
         "required": ["query"]},
    ),
    ToolSpec(
        "generate_image",
        "絵を描く（画像生成）。ワークスペースに PNG で保存して、右の画面に開く。描いた画像はそのまま見られる。"
        "source に画像を渡すと、それを元に描き直す。",
        {"type": "object", "properties": {
            "prompt": {"type": "string", "description": "何を描くか（構図・雰囲気・色など、具体的に）"},
            "path": {"type": "string", "description": "保存先（省略すると images/<日時>.png）"},
            "aspect_ratio": {"type": "string", "description": "1:1 / 3:4 / 4:3 / 9:16 / 16:9 など（省略可）"},
            "source": {"type": "string", "description": "元にする画像のパス（ワークスペース内、省略可）"},
        }, "required": ["prompt"]},
    ),
    ToolSpec(
        "web_fetch",
        "http(s) の URL のページを読んで本文のテキストを返す。",
        {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]},
    ),
    ToolSpec(
        "view_image",
        "ワークスペース内の画像（png / jpg / gif / webp）を見る。",
        {"type": "object", "properties": {"path": {"type": "string", "description": "ワークスペースからの相対パス"}},
         "required": ["path"]},
    ),
    ToolSpec(
        "set_reminder",
        "決めた時間に、このルームでユーザーに話しかける。「〇時に起こして」「30分後に言って」などと頼まれたら必ず呼ぶ（呼ばないと届かない）。"
        "at は「30分後」「+2h」「21:00」「明日 8:00」「2026-11-20 09:30」のどれかの形（ユーザーの PC の時刻）。",
        {"type": "object", "properties": {"at": {"type": "string"}, "text": {"type": "string", "description": "その時に話すこと"}},
         "required": ["at", "text"]},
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
# 内蔵ブラウザ（browser.py）。ブラウザを持っている画面がつながっている時だけ出す。
# 開く・読む・スクロール・普通のリンクを押すのは聞かずにやる。それ以外を押す・文字を入れるのは毎回ユーザーに聞く
BROWSER_SPECS: list[ToolSpec] = [
    ToolSpec(
        "browser_open",
        "TTL の内蔵ブラウザでページを開く（ユーザーにも同じ画面が見える）。url に back / forward / reload を渡すと戻る・進む・読み直し。"
        "開いたら browser_read で中身を読む。",
        {"type": "object", "properties": {"url": {"type": "string", "description": "https:// で始まる URL、または back / forward / reload"}},
         "required": ["url"]},
    ),
    ToolSpec(
        "browser_read",
        "内蔵ブラウザで今開いているページの、見えている文と、押せる・入力できるものの番号つき一覧を返す。"
        "番号は browser_click / browser_type に渡す。ページが変わったら読み直す。",
        {"type": "object", "properties": {"scope": {"type": "string", "enum": ["view", "all"],
                                                    "description": "view（既定）：見えている辺り / all：ページ全体"}}},
    ),
    ToolSpec(
        "browser_scroll",
        "内蔵ブラウザのページをスクロールする。pages は画面何枚分か（下へ +、上へ -、既定 1）。",
        {"type": "object", "properties": {"pages": {"type": "number"}}},
    ),
    ToolSpec(
        "browser_click",
        "内蔵ブラウザで、browser_read の番号のものを押す。普通のリンク以外（送信・いいね・フォローなどのボタン）は"
        "ユーザーの許可が出てから押す。",
        {"type": "object", "properties": {"n": {"type": "integer", "description": "browser_read の番号"}},
         "required": ["n"]},
    ),
    ToolSpec(
        "browser_type",
        "内蔵ブラウザの入力欄（browser_read の番号）に文字を入れる。毎回ユーザーの許可が出てから入れる。"
        "enter=true で入れたあと Enter を押す（検索欄など）。投稿の送信は browser_click で送信ボタンを押す。",
        {"type": "object", "properties": {"n": {"type": "integer"}, "text": {"type": "string"},
                                          "enter": {"type": "boolean"}},
         "required": ["n", "text"]},
    ),
]
BROWSER_TOOLS = {s.name for s in BROWSER_SPECS}
SABBATH_SPECS: list[ToolSpec] = [
    ToolSpec(
        "sabbath_sticky",
        "使い魔サブエージェント「サバスちゃん」を性能解放して、画面上のタスク付箋を貼る・完了にする・一覧する。"
        "「これが終わるまで画面に出しといて」と頼まれた時に使う。",
        {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["add", "done", "list"]},
                "text": {"type": "string", "description": "add の時の付箋の内容（短く具体的に）"},
                "target": {"type": "string", "description": "done の時の付箋 ID またはキーワード"},
            },
            "required": ["action"],
        },
    ),
    ToolSpec(
        "sabbath_research",
        "使い魔サブエージェント「サバスちゃん」を性能解放して、指定した話題や URL を内蔵ブラウザ／Web で下調べさせ、要点レポートを受け取る。",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "調べる内容やキーワード"},
                "url": {"type": "string", "description": "直接見に行かせたい URL（任意）"},
                "save_seed": {"type": "boolean", "description": "結果を中立ハブのシードにも残すか（既定 false）"},
            },
            "required": ["query"],
        },
    ),
]
SPEC_BY_NAME = {s.name: s for s in SPECS + NICKNAME_SPECS + BROWSER_SPECS + SABBATH_SPECS}


@dataclass
class ToolContext:
    character: Character
    room_id: str
    workspace: Path
    run_cmd_policy: str = "ask"
    run_cmd_allowlist: list[str] = field(default_factory=list)
    run_cmd_read_only_auto: bool = True
    run_cmd_timeout: int = 120
    run_cmd_pass_env: list[str] = field(default_factory=list)  # 秘密らしい名前でも子プロセスに渡す環境変数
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
    reminders: Any = None  # reminders.ReminderStore（無ければ set_reminder は出さない）
    pipes: Any = None  # toxic_pipes.ToxicPipes（remember / read_memory）
    # 右画面のコンソールへ（"console.start" / "console.chunk" / "console.output", 中身）
    on_console: Optional[Callable[[str, dict[str, Any]], None]] = None
    origins: Any = None  # origins.OriginStore（作ったファイルに、作った会話窓を控える）
    browser: Any = None  # browser.BrowserHub（無い・ブラウザを持つ画面が無ければ browser_* は出さない）
    browser_write_policy: str = "ask"  # ask（押す・入れる前に聞く）/ deny（読むだけ）
    write_policy: str = "auto"  # auto（既定：すぐ書いて changes.py で戻せる）/ ask（書く前に差分を見せて聞く）
    browser_allow_sites: list[str] = field(default_factory=list)  # 押す・入れる前に聞かないサイト
    allow_dirs: list[str] = field(default_factory=list)  # 聞かずに触っていいワークスペースの外のフォルダ
    developer_mode: bool = False  # 聞かずに全部通す（秘密の場所だけは守る）
    core_port: int = 0  # 開発者モードでも browser_open で開かない ttl-core 自身のポート
    hub_sticky: Optional[Callable[..., str]] = None  # サバスちゃんタスク付箋ツール
    hub_research: Optional[Callable[..., Awaitable[dict[str, Any]]]] = None  # サバスちゃん下調べサブエージェント
    mcp: Any = None  # mcp_client.MCPHost（mcp.json に定義された外部 MCP ツール）
    mcp_allow_servers: list[str] = field(default_factory=list)  # 承認を省く MCP サーバー名
    extra_providers: list[Any] = field(default_factory=list)  # 将来の動的ツールプロバイダ差し込み口


# 外のパスを聞く時の、ツールごとのパス引数と「何をするか」
PATH_ARGS: dict[str, tuple[str, ...]] = {
    "read_artifact": ("path",), "view_image": ("path",), "open_in_artifact": ("path",),
    "write_artifact": ("path",), "edit_artifact": ("path",), "delete_artifact": ("path",),
    "move_artifact": ("path", "new_path"), "generate_image": ("source", "path"), "run_cmd": ("cwd",),
}
# 引数ごとに読む・書くが違うもの（generate_image の source は読むだけ）
ARG_OPS = {("generate_image", "source"): "read"}
PATH_OPS = {"read_artifact": "read", "view_image": "read", "open_in_artifact": "read", "generate_image": "write",
            "write_artifact": "write", "edit_artifact": "write", "delete_artifact": "delete",
            "move_artifact": "move", "run_cmd": "run"}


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


def _arg_inside(workspace: Path, arg: str, roots: Any = ()) -> bool:
    """コマンドの引数（--opt=値 の値も）がワークスペース（と roots）の外を指していないか。パスでない語はそのまま通す。"""
    if _WIN_FLAG.match(arg):  # dir /s、findstr /i /c:"…" などの Windows の切り替え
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
    if ".." in norm.split("/"):
        try:
            tool_path(workspace, norm, roots)
        except ToolError:
            return False
    return True


def args_inside(command: str, workspace: Path, roots: Any = ()) -> bool:
    """コマンドの引数が全部ワークスペース（と roots）の中か。割れないコマンドは外扱い。"""
    try:  # 円記号を消さないように、パスの確かめは posix=False で割る
        raw = [t.strip("\"'") for t in shlex.split(command, posix=False)[1:]]
    except ValueError:
        return False
    return all(_arg_inside(workspace, t, roots) for t in raw)


def tool_path(workspace: Path, rel: str, extra_roots: Any = (), anywhere: bool = False) -> Path:
    """AI のツールが触るパス。ワークスペース（と許可した外のフォルダ）の外は F042、中でも秘密の場所は F300。"""
    target = safe_path(workspace, rel, extra_roots, anywhere)
    root = workspace.resolve()
    guarded = secret_guard.protected_hit(target)
    if guarded:
        errors.minor("M303", "tools", "path", rel, "ttl_user_data")
        raise ToolError(f"F300 secret_path_denied: TTL の設定と記憶の置き場は触らない（{rel}）")
    if target == root or root in target.parents:
        hit = secret_guard.denied_reason(target.relative_to(root)) if target != root else None
    else:  # 外は、フォルダの名前も含めて全部見る（~/.ssh/… など）
        from .permissions import outside_denied

        hit = outside_denied(target) or (
            secret_guard.denied_reason(Path(*target.parts[1:])) if len(target.parts) > 1 else None)
    if hit:
        errors.minor("M303", "tools", "path", rel, f"secret:{hit}")
        raise ToolError(f"F300 secret_path_denied: 秘密の場所（{hit}）は読み書きしない（{rel}）")
    return target


def _listable(root: Path, p: Path) -> bool:
    """list_files / search_files に出していいファイルか（外に出るものと秘密の場所は出さない）。"""
    try:
        rel = p.resolve().relative_to(root)
    except ValueError:
        return False
    return p.is_file() and secret_guard.denied_reason(rel) is None


def _rel(workspace: Path, p: Path) -> str:
    """ワークスペースからの相対パス。外（許可したフォルダ）は絶対パスのまま。"""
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


class Toolbox:
    def __init__(self, ctx: ToolContext):
        self.ctx = ctx
        self.used_write_tool = False
        self.changes: Any = None  # changes.TurnChanges（発言ごとの書き換えの控え。無ければ控えない）
        self.granted_dirs: list[Path] = []  # この発言の間だけ「今回だけ」で許した外のフォルダ

    def _roots(self) -> list[Any]:
        return list(self.ctx.allow_dirs) + list(self.granted_dirs)

    def _p(self, rel: str) -> Path:
        """ツールが触るパス。ワークスペースと、許可した外のフォルダの中だけ（開発者モードはどこでも）。"""
        return tool_path(self.ctx.workspace, rel, self._roots(), self.ctx.developer_mode)

    def _ask_payload(self, tool: str, **extra: Any) -> dict[str, Any]:
        return {"tool": tool, "character_id": self.ctx.character.character_id,
                "speaker_name": self.ctx.character.display_name, "room_id": self.ctx.room_id, **extra}

    async def _check_outside(self, call: ToolCall) -> None:
        """ワークスペースの外を指すパスは、触る前に聞く。「このフォルダを常に許可」なら白リストへ（kernel が足す）。

        開発者モード・許可したフォルダの中は聞かない。聞けない（CUI で答える人がいない）・断られたら F042。
        秘密の場所は聞く前に止める（聞いても通さない）。
        """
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
            tool_path(root, str(val), anywhere=True)  # 秘密の場所・TTL の置き場なら F300 で止める
            folder = target if key == "cwd" else folder_of(target)
            if self.ctx.request_approval is None:
                errors.minor("M040", "tools", call.name, str(val)[:120], "outside_workspace")
                raise ToolError(f"F042 path_safety_failure: ワークスペースの外は触れない（{val}）")
            op = ARG_OPS.get((call.name, key)) or PATH_OPS.get(call.name, "read")
            payload = self._ask_payload("outside_path", op=op, via=call.name,
                                        path=str(target), command=str(target), url=None,
                                        always={"kind": "folder", "value": str(folder)})
            if not await self.ctx.request_approval(payload):
                errors.minor("M040", "tools", call.name, str(val)[:120], "outside_declined")
                raise ToolError(f"F042 path_safety_failure: ワークスペースの外はユーザーが止めた（{val}）")
            self.granted_dirs.append(folder)

    @property
    def specs(self) -> list[ToolSpec]:
        return SPECS

    def specs_for(self, kind: str, *, auto: bool = False) -> list[ToolSpec]:
        """対話モデルにも作業モデルにも同じツールを渡す（違いはモデルの強さだけ）。kind / auto は互換のために受け取る。"""
        specs = list(SPECS)
        if not self.ctx.web_enabled:
            specs = [s for s in specs if s.name not in WEB_TOOLS]
        if not self.ctx.image_enabled:
            specs = [s for s in specs if s.name != "generate_image"]
        if self.ctx.reminders is None:
            specs = [s for s in specs if s.name != "set_reminder"]
        if self.ctx.nickname_tools:
            specs = specs + NICKNAME_SPECS
        if self.ctx.browser is not None and self.ctx.browser.available:
            specs = specs + BROWSER_SPECS
        if self.ctx.hub_sticky is not None or self.ctx.hub_research is not None:
            specs = specs + SABBATH_SPECS
        if self.ctx.mcp is not None:
            specs = specs + list(self.ctx.mcp.tool_specs())
        for prov in self.ctx.extra_providers or []:
            if hasattr(prov, "tool_specs"):
                specs = specs + list(prov.tool_specs())
        return specs

    def _tracked(self, name: str, fn: Callable[..., Any]) -> Callable[..., Any]:
        """書き換えるツールの前後で中身を控える（changes.py）。失敗したツールの分は控えない。

        run_cmd は走らせる前後でワークスペースを見比べる。ask で待っている間にユーザーが触った分を
        拾わないよう、許可が出た時に見比べの起点を取り直す。
        """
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
                await asyncio.to_thread(rec.after_cmd, base["snap"])  # 止めた・時間切れでも、書いた分は拾う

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
                "mcp_tool",
                server=client.name,
                remote_tool=remote,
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

    async def run(self, call: ToolCall) -> ToolResult:
        if call.name.startswith("mcp__") and self.ctx.mcp is not None:
            return await self._run_mcp(call)
        fn = getattr(self, f"_t_{call.name}", None)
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
            if isinstance(result, tuple):  # (文, 画像) を返すツール
                text, images = result
                return ToolResult(call.call_id, call.name, self._redact(call.name, str(text)), images=list(images))
            return ToolResult(call.call_id, call.name, self._redact(call.name, str(result)))
        except ToolError as exc:
            return ToolResult(call.call_id, call.name, self._redact(call.name, str(exc)), True)
        except TypeError as exc:
            return ToolResult(call.call_id, call.name, f"引数が違う: {exc}", True)
        except OSError as exc:
            return ToolResult(call.call_id, call.name, f"ファイル操作に失敗: {exc}", True)

    # ---- 作った会話窓の控え（origins.py）。失敗したツールの分は付けない

    def _origin_rel(self, rel: Any) -> Optional[str]:
        try:
            return _rel(self.ctx.workspace, safe_path(self.ctx.workspace, str(rel)))
        except (ToolError, ValueError):
            return None

    def _origin_before(self, call: ToolCall) -> Optional[dict[str, Any]]:
        if self.ctx.origins is None or call.name not in ("write_artifact", "move_artifact", "delete_artifact",
                                                         "generate_image"):
            return None
        rel = self._origin_rel(call.args.get("path")) if call.args.get("path") else None
        if not rel:
            return None
        return {"rel": rel, "existed": (self.ctx.workspace / rel).exists(),
                "new": self._origin_rel(call.args.get("new_path")) if call.args.get("new_path") else None}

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
        """結果にキーの値が混ざっていたら伏せ字にして M304 を残す（値そのものは記録しない）。"""
        text, n = secret_guard.redact(text)
        if n:
            errors.minor("M304", "tools", tool, "result", f"redacted:{n}")
        return text

    # ---- ファイル

    def _t_read_artifact(self, path: str, start_line: int | None = None, end_line: int | None = None) -> str:
        p = self._p(path)
        if not p.is_file():
            raise ToolError(f"ファイルがない: {path}")
        lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
        s = max(1, int(start_line or 1))
        e = min(len(lines), int(end_line or len(lines)))
        body = "\n".join(f"{i:>5}\t{lines[i - 1]}" for i in range(s, e + 1))
        return _truncate(f"{_rel(self.ctx.workspace, p)} (L{s}-L{e} / {len(lines)}行)\n{body}", MAX_READ_CHARS)

    async def _approve_write(self, tool_name: str, rel: str, before: str, after: str) -> None:
        """tools.write.policy == 'ask' の時、書き込み前に unified diff プレビューでユーザー承認を取る（開発者モード時は通す）。"""
        if self.ctx.developer_mode or str(self.ctx.write_policy or "auto").lower() != "ask":
            return
        if self.ctx.request_approval is None:
            raise ToolError(f"承認できる画面がつながっていないため {tool_name} を止めた（{rel}）")
        import difflib

        diff_lines = list(difflib.unified_diff(
            before.splitlines(),
            after.splitlines(),
            fromfile=f"a/{rel}",
            tofile=f"b/{rel}",
            lineterm="",
            n=2,
        ))
        preview = "\n".join(diff_lines) if diff_lines else f"({tool_name}: {rel})"
        if len(preview) > 2400:
            preview = preview[:2400] + "\n…（差分の一部を省略）"
        ok = await self.ctx.request_approval({
            "room_id": self.ctx.room_id,
            "character_id": self.ctx.character.character_id,
            "tool": tool_name,
            "path": rel,
            "diff": preview,
            "command": f"{tool_name} {rel}",
        })
        if not ok:
            raise ToolError(f"ユーザーがファイル変更を却下した: {rel}")

    async def _t_write_artifact(self, path: str, content: str) -> str:
        p = self._p(path)
        rel = _rel(self.ctx.workspace, p)
        existed = p.exists()
        before = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
        await self._approve_write("write_artifact", rel, before, content)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return f"{'上書き' if existed else '作成'}した: {rel}（{len(content)} 文字）"

    async def _t_edit_artifact(self, path: str, old: str, new: str) -> str:
        p = self._p(path)
        if not p.is_file():
            raise ToolError(f"ファイルがない: {path}")
        text = p.read_text(encoding="utf-8")
        n = text.count(old)
        if n == 0:
            raise ToolError("old がファイルに見つからない")
        if n > 1:
            raise ToolError(f"old が {n} 回出てくる。1回だけになるよう前後を足して")
        updated = text.replace(old, new, 1)
        rel = _rel(self.ctx.workspace, p)
        await self._approve_write("edit_artifact", rel, text, updated)
        p.write_text(updated, encoding="utf-8")
        return f"置き換えた: {rel}"

    async def _t_delete_artifact(self, path: str) -> str:
        p = self._p(path)
        if not p.exists():
            raise ToolError(f"ファイルがない: {path}")
        if p.is_dir():
            raise ToolError(f"ディレクトリは削除できない: {path}")
        rel = _rel(self.ctx.workspace, p)
        before = p.read_text(encoding="utf-8", errors="replace") if _is_text(p) else "(binary)"
        await self._approve_write("delete_artifact", rel, before, "")
        p.unlink()
        return f"削除した: {rel}"

    async def _t_move_artifact(self, path: str, new_path: str) -> str:
        src = self._p(path)
        dst = self._p(new_path)
        if not src.exists():
            raise ToolError(f"移動元がない: {path}")
        if src.is_dir():
            raise ToolError(f"ディレクトリは移動できない: {path}")
        if dst.exists():
            raise ToolError(f"移動先がすでにある: {new_path}")
        rel_src, rel_dst = _rel(self.ctx.workspace, src), _rel(self.ctx.workspace, dst)
        await self._approve_write("move_artifact", f"{rel_src} -> {rel_dst}", rel_src, rel_dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        src.rename(dst)
        return f"移動した: {rel_src} -> {rel_dst}"

    def _t_list_files(self, glob: str = "**/*") -> str:
        root = self.ctx.workspace.resolve()
        hits = [p for p in sorted(root.glob(glob)) if _listable(root, p)]
        if not hits:
            return "（該当なし）"
        lines = [_rel(root, p) for p in hits[:500]]
        more = f"\n…ほか {len(hits) - 500} 件" if len(hits) > 500 else ""
        return "\n".join(lines) + more

    def _t_search_files(self, query: str, glob: str = "**/*") -> str:
        root = self.ctx.workspace.resolve()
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

    async def _t_open_in_artifact(self, path: str, start_line: int | None = None, end_line: int | None = None) -> str:
        p = self._p(path)
        if not p.exists():
            raise ToolError(f"ファイルがない: {path}")
        root = self.ctx.workspace.resolve()
        if p.resolve() != root and root not in p.resolve().parents:
            raise ToolError("右の画面に開けるのはワークスペースの中だけ。外のファイルは read_artifact で読む")
        payload: dict[str, Any] = {"path": _rel(self.ctx.workspace, p)}
        if start_line:
            payload["range"] = {"start_line": int(start_line), "end_line": int(end_line or start_line)}
        if self.ctx.open_artifact:
            r = self.ctx.open_artifact(payload)
            if asyncio.iscoroutine(r):
                await r
        return f"画面に開いた: {payload['path']}"

    def _t_view_image(self, path: str):
        p = self._p(path)
        if not p.is_file():
            raise ToolError(f"ファイルがない: {path}")
        mime = IMAGE_TYPES.get(p.suffix.lower())
        if not mime:
            raise ToolError(f"見られる画像は {' / '.join(sorted(IMAGE_TYPES))} だけ: {path}")
        size = p.stat().st_size
        if size > MAX_IMAGE_BYTES:
            raise ToolError(f"画像が大きすぎる（{size // 1000} KB、{MAX_IMAGE_BYTES // 1_000_000} MB まで）")
        return f"画像: {_rel(self.ctx.workspace, p)}（{size // 1000} KB）", [(mime, p.read_bytes())]

    # ---- 画像生成

    async def _t_generate_image(self, prompt: str, path: str | None = None, aspect_ratio: str | None = None,
                                source: str | None = None):
        """Gemini の画像モデルで描いて、ワークスペースに保存して右の画面に開く。描いた画像はキャラにも返す。"""
        if not self.ctx.image_enabled:
            raise ToolError("画像生成は設定で切ってある")
        key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not key:
            errors.minor("M302", "tools", "generate_image", self.ctx.image_model, "no_gemini_key")
            raise ToolError("画像生成には GEMINI_API_KEY が要る（ttl setup で入れられる）")
        import time as _time

        from google import genai
        from google.genai import types

        out = self._p(path or f"images/{_time.strftime('%Y%m%d-%H%M%S')}.png")
        if out.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp"):
            out = out.with_suffix(".png")
        contents: list[Any] = [prompt]
        if source:
            sp = self._p(source)
            mime = IMAGE_TYPES.get(sp.suffix.lower())
            if not sp.is_file() or not mime:
                raise ToolError(f"元にする画像が読めない: {source}")
            contents.append(types.Part.from_bytes(data=sp.read_bytes(), mime_type=mime))
        cfg: dict[str, Any] = {"response_modalities": ["IMAGE", "TEXT"]}
        if aspect_ratio:
            cfg["image_config"] = types.ImageConfig(aspect_ratio=aspect_ratio)
        try:
            client = genai.Client(api_key=key)
            resp = await client.aio.models.generate_content(
                model=self.ctx.image_model, contents=contents, config=types.GenerateContentConfig(**cfg))
        except Exception as exc:  # SDK の例外はまとめて「描けなかった」にする
            errors.minor("M302", "tools", "generate_image", self.ctx.image_model, repr(exc)[:200])
            raise ToolError(f"描けなかった（{self.ctx.image_model}）: {type(exc).__name__}")
        data, mime, note = None, "image/png", []
        for cand in resp.candidates or []:
            for part in (cand.content.parts if cand.content and cand.content.parts else []):
                inline = getattr(part, "inline_data", None)
                if inline is not None and inline.data and data is None:
                    data, mime = inline.data, inline.mime_type or "image/png"
                elif getattr(part, "text", None):
                    note.append(part.text.strip())
        if not data:
            errors.minor("M302", "tools", "generate_image", self.ctx.image_model, "no_image_in_response")
            raise ToolError("画像が返ってこなかった" + (f"：{' '.join(note)[:200]}" if note else ""))
        ext = {"image/jpeg": ".jpg", "image/webp": ".webp"}.get(mime, ".png")
        if out.suffix.lower() != ext and not path:
            out = out.with_suffix(ext)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        rel = _rel(self.ctx.workspace, out)
        if self.ctx.open_artifact:
            r = self.ctx.open_artifact({"path": rel})
            if asyncio.iscoroutine(r):
                await r
        return f"描いて保存した: {rel}（{len(data) // 1000} KB、右の画面に開いた）", [(mime, data)]

    # ---- ウェブ

    async def _t_web_search(self, query: str) -> str:
        from . import web

        if not self.ctx.web_enabled:
            raise ToolError("ウェブは設定で切ってある")
        try:
            return _truncate(await web.search(query, backend=self.ctx.web_search_backend,
                                              model=self.ctx.web_search_model), MAX_OUTPUT_CHARS)
        except web.WebError as exc:
            raise ToolError(str(exc))

    async def _t_web_fetch(self, url: str) -> str:
        from . import web

        if not self.ctx.web_enabled:
            raise ToolError("ウェブは設定で切ってある")
        try:
            return await asyncio.to_thread(web.fetch, url, max_chars=self.ctx.web_fetch_max_chars)
        except web.WebError as exc:
            raise ToolError(str(exc))

    # ---- 内蔵ブラウザ（browser.py）

    async def _browser(self, op: str, **args: Any) -> dict[str, Any]:
        from .browser import BrowserError

        hub = self.ctx.browser
        if hub is None or not hub.available:
            raise ToolError("ブラウザが使えない（TTL のアプリで開いた画面が要る）")
        who = {"character_id": self.ctx.character.character_id, "name": self.ctx.character.display_name}
        try:
            return await hub.call(op, args, who=who)
        except BrowserError as exc:
            raise ToolError(str(exc))

    async def _browser_ask(self, tool: str, info: dict[str, Any], text: Optional[str] = None) -> None:
        """押す・入れる前に毎回聞く。deny・聞けない（CUI）・断られた・時間切れは止める。"""
        from .permissions import site_allowed, site_of

        if self.ctx.developer_mode:
            return
        if self.ctx.browser_write_policy != "deny" and site_allowed(info.get("url"), self.ctx.browser_allow_sites):
            return
        if self.ctx.browser_write_policy == "deny" or self.ctx.request_approval is None:
            errors.minor("M362", "tools", tool, str(info.get("url", "-"))[:120], "write_denied_by_policy")
            raise ToolError("ブラウザで押す・入れるのは設定で止めてある（読むだけ）")
        payload = {
            "tool": tool, "target": str(info.get("label") or "")[:200], "kind": info.get("kind"),
            "url": info.get("url"), "command": f"{info.get('label') or ''}"[:200],
            "character_id": self.ctx.character.character_id,
            "speaker_name": self.ctx.character.display_name, "room_id": self.ctx.room_id,
        }
        if text is not None:
            payload["text"] = text
            payload["command"] = text[:200]
        site = site_of(info.get("url"))
        if site:
            payload["always"] = {"kind": "site", "value": site}
        if not await self.ctx.request_approval(payload):
            errors.minor("M362", "tools", tool, str(info.get("url", "-"))[:120], "user_declined")
            raise ToolError("ユーザーが止めた（押していない・入れていない）")

    async def _t_browser_open(self, url: str) -> str:
        from . import web

        u = (url or "").strip()
        if u in ("back", "forward", "reload"):
            r = await self._browser(u)
        else:
            if "://" not in u:
                u = "https://" + u
            try:
                u = self._dev_url(u) if self.ctx.developer_mode else web.check_url(u)
            except web.WebError as exc:
                raise ToolError(str(exc))
            r = await self._browser("open", url=u)
        return f"開いた: {r.get('title') or ''}\nURL: {r.get('url') or u}"

    def _dev_url(self, url: str) -> str:
        """開発者モードの browser_open：localhost（手元の開発サーバー）も開ける。ttl-core 自身のポートだけは開かない。"""
        import urllib.parse

        from . import web

        try:
            parts = urllib.parse.urlsplit(url)
            port = parts.port or (443 if parts.scheme == "https" else 80)
        except ValueError:
            raise web.WebError(f"URL が読めない: {url}")
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise web.WebError("http:// か https:// の URL だけ開ける")
        host = parts.hostname.lower()
        loopback = host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")
        if not loopback:  # 手元の開発サーバーだけ。LAN・社内のアドレスはいつも通り止める
            return web.check_url(url)
        if self.ctx.core_port and port == self.ctx.core_port:
            raise web.WebError("TTL 自身の口は開かない")
        return url

    async def _t_browser_read(self, scope: str = "view") -> str:
        from .browser import format_page

        r = await self._browser("read", scope="all" if scope == "all" else "view")
        return _truncate(format_page(r), MAX_OUTPUT_CHARS)

    async def _t_browser_scroll(self, pages: float = 1) -> str:
        r = await self._browser("scroll", pages=max(-10.0, min(10.0, float(pages or 1))))
        return f"スクロールした: {r.get('scroll_y')}/{r.get('max_y')}"

    async def _t_browser_click(self, n: int) -> str:
        from .browser import is_plain_link

        info = await self._browser("inspect", n=int(n))
        if not is_plain_link(info):
            await self._browser_ask("browser_click", info)
        r = await self._browser("click", n=int(n), label=info.get("label"))
        where = f"\nURL: {r['url']}" if r.get("url") else ""
        return f"押した: 「{info.get('label') or ''}」{where}\n（中身は browser_read で読む）"

    async def _t_browser_type(self, n: int, text: str, enter: bool = False) -> str:
        info = await self._browser("inspect", n=int(n))
        if info.get("kind") != "input":
            raise ToolError(f"[{n}] は入力欄じゃない（{info.get('kind')}「{info.get('label') or ''}」）")
        await self._browser_ask("browser_type", info, text=str(text))
        await self._browser("type", n=int(n), text=str(text), enter=bool(enter), label=info.get("label"))
        return f"入れた: 「{info.get('label') or ''}」" + ("（Enter も押した）" if enter else "")

    # ---- リマインダー

    def _t_set_reminder(self, at: str, text: str) -> str:
        from .reminders import parse_when

        if self.ctx.reminders is None:
            raise ToolError("リマインダーは設定で切ってある")
        try:
            when = parse_when(at)
            r = self.ctx.reminders.add(self.ctx.character.character_id, self.ctx.room_id, when, text)
        except ValueError as exc:
            raise ToolError(str(exc))
        if r.os_scheduled:
            return f"{r.at_text()} に話しかける（id={r.reminder_id}）。TTL を閉じていても OS の通知で届く。"
        return f"{r.at_text()} に話しかける（id={r.reminder_id}）。TTL が動いている間だけ届く。"

    # ---- コマンド

    def _in_allowlist(self, command: str) -> bool:
        """一覧の名前で始まるコマンド。つなぎ（; && |）・リダイレクト・展開が入っていたら一覧扱いにしない（聞く）。"""
        if any(ch in SHELL_META or ch == "%" for ch in command):
            return False
        from .permissions import normalize_program

        try:
            head = shlex.split(command, posix=False)[0].strip("\"'")
        except (ValueError, IndexError):
            return False
        name = normalize_program(head)
        return any(fnmatch.fnmatch(head, pat) or fnmatch.fnmatch(name, pat) or fnmatch.fnmatch(command, pat)
                   for pat in self.ctx.run_cmd_allowlist)

    @staticmethod
    def is_read_only(command: str, workspace: Optional[Path] = None, roots: Any = ()) -> bool:
        """読むだけのコマンドか。つなぎ（; && |）・リダイレクト・展開が1文字でもあれば違う扱い。

        workspace を渡すと、引数のパスがワークスペースの外（絶対パス・..・~・%VAR%）を指すものも違う扱い（聞く）。
        """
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
        if head == "git":
            return (len(parts) >= 2 and parts[1] in READ_ONLY_GIT
                    and not any(a.startswith(("--output", "--ext-diff", "--textconv")) for a in parts[2:]))
        return head in READ_ONLY_COMMANDS

    async def _cmd_allowed(self, command: str, cwd: str) -> bool:
        """開発者モード・allow_all：全部通す / allowlist：一覧だけ / ask：一覧にあれば通し、ほかはユーザーに聞く。

        一覧（白リスト）のプログラムでも、引数がワークスペース（と許可したフォルダ）の外を指していたら聞く。
        秘密の場所（.env・.git など）が出てくるコマンドは、どの設定でも聞く（聞けない CUI では断る）。
        聞く時は「（プログラム名）を常に許可」も出す（シェル・インタプリタ・つなぎの入ったコマンドは出さない）。
        """
        from .permissions import program_of

        policy = self.ctx.run_cmd_policy
        secret = secret_guard.command_mentions_secret(command)
        inside_ws = args_inside(command, self.ctx.workspace, self._roots())
        if secret:
            errors.minor("M303", "tools", "run_cmd", command[:120], f"secret:{secret}")
        elif self.ctx.developer_mode or policy == "allow_all":
            return True
        elif self._in_allowlist(command) and inside_ws:
            return True
        elif policy == "ask" and self.ctx.run_cmd_read_only_auto and self.is_read_only(
                command, self.ctx.workspace, self._roots()):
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

    async def _t_run_cmd(self, command: str, cwd: str | None = None, timeout_sec: int | None = None) -> str:
        wd = self._p(cwd or ".")
        if not await self._cmd_allowed(command, _rel(self.ctx.workspace, wd) or "."):
            if self.ctx.run_cmd_policy == "ask" or secret_guard.command_mentions_secret(command):
                raise ToolError(f"ユーザーが実行を断った（または返事がなかった）: {command}")
            raise ToolError(f"run_cmd は今の設定（{self.ctx.run_cmd_policy}）では実行できない: {command}")
        timeout = int(timeout_sec or self.ctx.run_cmd_timeout)
        from . import console

        exec_id = console.new_id()
        emit = self.ctx.on_console
        rel_cwd = _rel(self.ctx.workspace, wd) or "."
        head = {"id": exec_id, "room_id": self.ctx.room_id, "source": "agent",
                "speaker": self.ctx.character.character_id, "speaker_name": self.ctx.character.display_name,
                "command": command, "cwd": rel_cwd}
        proc = console.popen(command, str(wd), secret_guard.child_env(self.ctx.run_cmd_pass_env))
        if emit:
            emit("console.start", {**head, "ts": time.time()})
        on_chunk = (lambda stream, text: emit("console.chunk", {"id": exec_id, "stream": stream, "text": text})) \
            if emit else None
        try:
            stdout, stderr, timed_out, stopped = await console.run(proc, exec_id=exec_id, timeout=timeout,
                                                                   on_chunk=on_chunk)
        except asyncio.CancelledError:
            if emit:
                emit("console.output", {**head, "exit_code": -1, "stopped": True, "ts": time.time()})
            raise
        if emit:
            clean_out, _ = secret_guard.redact(stdout)
            clean_err, _ = secret_guard.redact(stderr)
            emit("console.output", {**head, "exit_code": -1 if timed_out or stopped else int(proc.returncode or 0),
                                    "timed_out": timed_out, "stopped": stopped,
                                    "stdout": console.tail(clean_out), "stderr": console.tail(clean_err),
                                    "ts": time.time()})
        if timed_out:
            raise ToolError(f"{timeout} 秒で止めた: {command}")
        if stopped:
            raise ToolError(f"ユーザーが ■ で止めた: {command}")
        out = f"exit={proc.returncode}\n--- stdout ---\n{stdout}\n--- stderr ---\n{stderr}"
        return _truncate(out, MAX_OUTPUT_CHARS)

    async def _t_git_commit(self, message: str, paths: list[str] | None = None) -> str:
        root = self.ctx.workspace.resolve()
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

    # ---- 記憶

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
        # 手元メモ v2.0：読んだ場所を①ホット索引の一番上へ（蒸留しても残る）
        try:
            first = next((ln.strip().lstrip("#").strip() for ln in str(res.get("content") or "").splitlines()
                          if ln.strip().lstrip("#").strip()), "")
            memory.record_hot_index(self.ctx.character, self.ctx.room_id,
                                    f"{res['path']}#L{res['start_line']}-L{res['end_line']}", first[:60])
        except OSError:
            pass
        tail = f"\n…続きは start_line={res['next_start_line']}" if res.get("has_more") else ""
        return f"{head}\n{res['content']}{tail}"

    # ---- サバスちゃん（性能解放モードのサブエージェント）

    def _t_sabbath_sticky(self, action: str, text: str = "", target: str = "") -> str:
        if self.ctx.hub_sticky is None:
            raise ToolError("サバスちゃん（中立ハブ）が OFF になってるよ")
        try:
            return self.ctx.hub_sticky(action, text=text, target=target, owner=self.ctx.character.character_id)
        except ValueError as exc:
            raise ToolError(str(exc))

    async def _t_sabbath_research(self, query: str, url: str = "", save_seed: bool = False) -> str:
        if self.ctx.hub_research is None:
            raise ToolError("サバスちゃん（中立ハブ）が OFF になってるよ")
        try:
            res = await self.ctx.hub_research(
                query, url=url, save_seed=bool(save_seed), owner=self.ctx.character.character_id
            )
        except ValueError as exc:
            raise ToolError(str(exc))
        out = str(res.get("summary") or "調べたけど情報が取れなかった")
        if res.get("url"):
            out += f"\nソース: {res['url']}"
        return _truncate(out, 4000)


def _kill_tree(proc: subprocess.Popen) -> None:
    """run_cmd のプロセスを、子・孫ごと止める（console.kill_tree と同じ）。"""
    from .console import kill_tree

    kill_tree(proc)
