"""機能モジュール：サバスちゃん（中立ハブ・専用クロック・付箋・下調べ・命令ハブ）。"""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Optional

from .. import errors
from ..adapters import ToolSpec
from ..tools import ToolError, _truncate

SABBATH_SPECS: list[ToolSpec] = [
    ToolSpec(
        "sabbath_sticky",
        "使い魔「サバスちゃん」の性能解放モードで画面にタスク付箋を貼る・一覧・完了する。",
        {
            "type": "object",
            "properties": {
                "action": {"type": "string", "enum": ["add", "list", "done"], "description": "add=貼る / list=一覧 / done=完了"},
                "text": {"type": "string", "description": "付箋の内容（add 時）"},
                "target": {"type": "string", "description": "完了にする付箋 ID またはキーワード（done 時）"},
            },
            "required": ["action"],
        },
    ),
    ToolSpec(
        "sabbath_research",
        "使い魔「サバスちゃん」の性能解放モードで、話題や URL を下調べして要点レポートを返す。",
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


def _t_sabbath_sticky(tb: Any, action: str = "list", text: str = "", target: str = "") -> str:
    if tb.ctx.hub_sticky is None:
        raise ToolError("サバスちゃん（中立ハブ）が OFF になってるよ")
    try:
        return tb.ctx.hub_sticky(action, text=text, target=target, owner=tb.ctx.character.character_id)
    except ValueError as exc:
        raise ToolError(str(exc))


async def _t_sabbath_research(tb: Any, query: str, url: str = "", save_seed: bool = False) -> str:
    if tb.ctx.hub_research is None:
        raise ToolError("サバスちゃん（中立ハブ）が OFF になってるよ")
    try:
        res = await tb.ctx.hub_research(
            query, url=url, save_seed=bool(save_seed), owner=tb.ctx.character.character_id
        )
    except ValueError as exc:
        raise ToolError(str(exc))
    out = str(res.get("summary") or "調べたけど情報が取れなかった")
    if res.get("url"):
        out += f"\nソース: {res['url']}"
    return _truncate(out, 4000)


class NeutralHubModule:
    module_id = "neutral_hub"

    def __init__(self) -> None:
        self._task: Optional[asyncio.Task] = None

    async def start(self, kernel: Any) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(kernel))
            kernel._sabbath_clock = self._task

    async def stop(self, kernel: Any) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None
        kernel._sabbath_clock = None

    async def _loop(self, kernel: Any) -> None:
        while True:
            step = max(10.0, float(kernel.settings.get("neutral_hub.clock_sec", 60) or 60))
            await asyncio.sleep(step)
            try:
                await kernel.hub_tick()
            except Exception as exc:
                errors.minor("M371", "neutral_hub", "clock", "-", repr(exc)[:160])

    def commands(self) -> dict[str, Callable[..., Any]]:
        async def crawl(k, _a):
            res = await k.hub_crawl(reason="manual")
            return {"added": len(res.get("added") or []), "skipped": res.get("skipped"), "report": res.get("report")}

        async def sticky_done(k, a):
            hit = k.hub_sticky_done(str(a.get("sticky_id") or a.get("target") or ""))
            return {"done": hit is not None, "sticky": hit}

        async def remove_seed(k, a):
            return {"removed": await asyncio.to_thread(k.hub.remove, a["seed_id"])}

        return {
            "hub.status": lambda k, _a: asyncio.to_thread(k.hub_status),
            "hub.crawl": crawl,
            "hub.remove": remove_seed,
            "hub.command": lambda k, a: k.hub_command(str(a.get("text") or "")),
            "hub.sticky_add": lambda k, a: k.hub_sticky_add(str(a.get("text") or ""), owner=str(a.get("owner") or "user")),
            "hub.sticky_done": sticky_done,
            "hub.sticky_rm": lambda k, a: {"removed": k.hub_sticky_remove(str(a.get("sticky_id") or ""))},
        }

    def tool_specs(self, tb: Any) -> list[ToolSpec]:
        if tb.ctx.hub_sticky is None and tb.ctx.hub_research is None:
            return []
        return list(SABBATH_SPECS)

    def tool_handler(self, tb: Any, name: str) -> Optional[Callable[..., Any]]:
        if name == "sabbath_sticky":
            return lambda **kw: _t_sabbath_sticky(tb, **kw)
        if name == "sabbath_research":
            return lambda **kw: _t_sabbath_research(tb, **kw)
        return None


def create_module() -> NeutralHubModule:
    return NeutralHubModule()
