"""機能モジュール：内蔵ブラウザ操作（browser.py の 5 ツール＋browser.respond）。"""

from __future__ import annotations

import urllib.parse
from typing import Any, Callable, Optional

from .. import errors
from ..adapters import ToolSpec
from ..tools import MAX_OUTPUT_CHARS, ToolError, _truncate

BROWSER_SPECS: list[ToolSpec] = [
    ToolSpec(
        "browser_open",
        "TTL の内蔵ブラウザで URL を開く（ユーザーが画面で一緒に見ているブラウザ。戻る・進む・再読込は back / forward / reload）。",
        {"type": "object", "properties": {"url": {"type": "string", "description": "開く URL、または back / forward / reload"}},
         "required": ["url"]},
    ),
    ToolSpec(
        "browser_read",
        "内蔵ブラウザでいま開いているページの本文と、押せる要素・入力欄の一覧（[1] などの番号つき）を読む。",
        {"type": "object", "properties": {"scope": {"type": "string", "enum": ["view", "all"],
                                                    "description": "view は見えている範囲、all はページ全体（既定 view）"}}},
    ),
    ToolSpec(
        "browser_scroll",
        "内蔵ブラウザをスクロールする。正の数で下へ、負の数で上へ（既定 1 画面ぶん）。",
        {"type": "object", "properties": {"pages": {"type": "number", "description": "何画面ぶん動かすか（例: 1, -0.5）"}}},
    ),
    ToolSpec(
        "browser_click",
        "browser_read で見つけた [n] 番のリンクやボタンを押す。普通のリンク以外は押す前にユーザーの確認が出る。",
        {"type": "object", "properties": {"n": {"type": "integer", "description": "browser_read の [n] の番号"}},
         "required": ["n"]},
    ),
    ToolSpec(
        "browser_type",
        "browser_read で見つけた [n] 番の入力欄に文字を入れる。入れる前にユーザーの確認が出る。",
        {"type": "object", "properties": {"n": {"type": "integer", "description": "browser_read の [n] の番号"},
                                          "text": {"type": "string", "description": "入れる文字"},
                                          "enter": {"type": "boolean", "description": "入れたあと Enter を押すか"}},
         "required": ["n", "text"]},
    ),
]


async def _browser(tb: Any, op: str, **args: Any) -> dict[str, Any]:
    from ..browser import BrowserError

    hub = tb.ctx.browser
    if hub is None or not hub.available:
        raise ToolError("ブラウザが使えない（TTL のアプリで開いた画面が要る）")
    who = {"character_id": tb.ctx.character.character_id, "name": tb.ctx.character.display_name}
    try:
        return await hub.call(op, args, who=who)
    except BrowserError as exc:
        raise ToolError(str(exc))


async def _browser_ask(tb: Any, tool: str, info: dict[str, Any], text: Optional[str] = None) -> None:
    from ..permissions import site_allowed, site_of

    if tb.ctx.developer_mode:
        return
    if tb.ctx.browser_write_policy != "deny" and site_allowed(info.get("url"), tb.ctx.browser_allow_sites):
        return
    if tb.ctx.browser_write_policy == "deny" or tb.ctx.request_approval is None:
        errors.minor("M762", "tools", tool, str(info.get("url", "-"))[:120], "write_denied_by_policy")
        raise ToolError("ブラウザで押す・入れるのは設定で止めてある（読むだけ）")
    payload: dict[str, Any] = {
        "tool": tool, "target": str(info.get("label") or "")[:200], "kind": info.get("kind"),
        "url": info.get("url"), "command": f"{info.get('label') or ''}"[:200],
        "character_id": tb.ctx.character.character_id,
        "speaker_name": tb.ctx.character.display_name, "room_id": tb.ctx.room_id,
    }
    if text is not None:
        payload["text"] = text
        payload["command"] = text[:200]
    site = site_of(info.get("url"))
    if site:
        payload["always"] = {"kind": "site", "value": site}
    if not await tb.ctx.request_approval(payload):
        errors.minor("M762", "tools", tool, str(info.get("url", "-"))[:120], "user_declined")
        raise ToolError("ユーザーが止めた（押していない・入れていない）")


def _dev_url(tb: Any, url: str) -> str:
    from .. import web

    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port or (443 if parts.scheme == "https" else 80)
    except ValueError:
        raise web.WebError(f"URL が読めない: {url}")
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise web.WebError("http:// か https:// の URL だけ開ける")
    host = parts.hostname.lower()
    loopback = host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")
    if not loopback:
        return web.check_url(url)
    if tb.ctx.core_port and port == tb.ctx.core_port:
        raise web.WebError("TTL 自身の口は開かない")
    return url


async def _t_browser_open(tb: Any, url: str) -> str:
    from .. import web

    u = (url or "").strip()
    if u in ("back", "forward", "reload"):
        r = await _browser(tb, u)
    else:
        if "://" not in u:
            u = "https://" + u
        try:
            u = _dev_url(tb, u) if tb.ctx.developer_mode else web.check_url(u)
        except web.WebError as exc:
            raise ToolError(str(exc))
        r = await _browser(tb, "open", url=u)
    return f"開いた: {r.get('title') or ''}\nURL: {r.get('url') or u}"


async def _t_browser_read(tb: Any, scope: str = "view") -> str:
    from ..browser import format_page

    r = await _browser(tb, "read", scope="all" if scope == "all" else "view")
    return _truncate(format_page(r), MAX_OUTPUT_CHARS)


async def _t_browser_scroll(tb: Any, pages: float = 1) -> str:
    r = await _browser(tb, "scroll", pages=max(-10.0, min(10.0, float(pages or 1))))
    return f"スクロールした: {r.get('scroll_y')}/{r.get('max_y')}"


async def _t_browser_click(tb: Any, n: int) -> str:
    from ..browser import is_plain_link

    info = await _browser(tb, "inspect", n=int(n))
    if not is_plain_link(info):
        await _browser_ask(tb, "browser_click", info)
    r = await _browser(tb, "click", n=int(n), label=info.get("label"))
    where = f"\nURL: {r['url']}" if r.get("url") else ""
    return f"押した: 「{info.get('label') or ''}」{where}\n（中身は browser_read で読む）"


async def _t_browser_type(tb: Any, n: int, text: str, enter: bool = False) -> str:
    info = await _browser(tb, "inspect", n=int(n))
    if info.get("kind") != "input":
        raise ToolError(f"[{n}] は入力欄じゃない（{info.get('kind')}「{info.get('label') or ''}」）")
    await _browser_ask(tb, "browser_type", info, text=str(text))
    await _browser(tb, "type", n=int(n), text=str(text), enter=bool(enter), label=info.get("label"))
    return f"入れた: 「{info.get('label') or ''}」" + ("（Enter も押した）" if enter else "")


_HANDLERS: dict[str, Callable[..., Any]] = {
    "browser_open": _t_browser_open,
    "browser_read": _t_browser_read,
    "browser_scroll": _t_browser_scroll,
    "browser_click": _t_browser_click,
    "browser_type": _t_browser_type,
}


class BrowserAgentModule:
    module_id = "browser_agent"

    def attach(self, kernel: Any) -> None:
        from ..browser import BrowserHub

        if getattr(kernel, "browser", None) is None:
            kernel.browser = BrowserHub()

    def detach(self, kernel: Any) -> None:
        kernel.browser = None

    def commands(self) -> dict[str, Callable[..., Any]]:
        return {
            "browser.respond": lambda k, a: {
                "accepted": k.browser.resolve(a["request_id"], bool(a.get("ok")), a.get("result"), a.get("error"))
            },
        }

    def tool_specs(self, tb: Any) -> list[ToolSpec]:
        if tb.ctx.browser is not None and tb.ctx.browser.available:
            return list(BROWSER_SPECS)
        return []

    def tool_handler(self, tb: Any, name: str) -> Optional[Callable[..., Any]]:
        fn = _HANDLERS.get(name)
        if fn is None:
            return None
        return lambda **kw: fn(tb, **kw)


def create_module() -> BrowserAgentModule:
    return BrowserAgentModule()
