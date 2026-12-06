"""Tusk_core 準拠モジュールホスト（極小コア＋着脱可能機能モジュール）。

* settings.json の `modules.enabled` に載っている機能モジュールだけを読み込み・起動する。
* 既定では 7 モジュールすべて有効（既存ユーザーとの後方互換を 100% 維持）。
* `modules.enabled = []` にすれば、一切の機能モジュールを読み込まず極小コア（対話＋3層記憶＋表面ログ＋認証）だけで動く。
* 無効モジュールの RPC コマンドが呼ばれた場合は F795 (`module_disabled:<id>`) を明示返却する。
"""

from __future__ import annotations

import asyncio
import importlib
from typing import Any, Callable, Optional

from . import errors

DEFAULT_MODULES: tuple[str, ...] = (
    "ide_workspace",
    "neutral_hub",
    "autonomy",
    "browser_agent",
    "memory_sync",
    "mcp_bridge",
    "media_web",
)

MODULE_META: dict[str, dict[str, str]] = {
    "ide_workspace": {
        "title": "IDE ワークスペース",
        "description": "ファイル編集・全文検索・コンソール・AI変更履歴・Git差分",
    },
    "neutral_hub": {
        "title": "サバスちゃん（中立ハブ）",
        "description": "話題シード巡回・タスク付箋・下調べサブエージェント・直接命令ハブ",
    },
    "autonomy": {
        "title": "自律行動（Heartbeat・リマインダー）",
        "description": "放置時の自発話しかけ・リマインダー・OS通知",
    },
    "browser_agent": {
        "title": "内蔵ブラウザ操作",
        "description": "内蔵ブラウザの閲覧・スクロール・クリック・入力ツール",
    },
    "memory_sync": {
        "title": "記憶同期（GitHub / Drive）",
        "description": "キャラ・グループ記憶の外部同期・マージ解決・裏 Git",
    },
    "mcp_bridge": {
        "title": "MCP クライアント",
        "description": "mcp.json に定義した外部 MCP サーバーツールの動的接続",
    },
    "media_web": {
        "title": "Web 検索・画像生成・音声",
        "description": "web_search / web_fetch / generate_image / 音声文字起こし",
    },
}

# 無効化されたモジュールの RPC を明示エラーにするためのコマンド所有表
COMMAND_OWNER: dict[str, str] = {
    # ide_workspace
    **{
        c: "ide_workspace"
        for c in (
            "workspace.list", "workspace.read", "workspace.write", "workspace.create",
            "workspace.mkdir", "workspace.rename", "workspace.delete", "workspace.restore",
            "workspace.search", "workspace.git_status", "workspace.git_diff",
            "workspace.exec", "workspace.exec_stop", "workspace.exec_input",
            "workspace.roots", "workspace.add", "workspace.remove",
            "changes.list", "changes.show", "changes.revert", "artifact.open",
        )
    },
    # neutral_hub
    **{
        c: "neutral_hub"
        for c in (
            "hub.status", "hub.crawl", "hub.remove", "hub.command",
            "hub.sticky_add", "hub.sticky_done", "hub.sticky_rm",
        )
    },
    # autonomy
    **{c: "autonomy" for c in ("reminder.list", "reminder.cancel", "character.heartbeat")},
    # browser_agent
    "browser.respond": "browser_agent",
    # memory_sync
    **{
        c: "memory_sync"
        for c in (
            "memory.status", "memory.target", "memory.target_check", "memory.sync",
            "memory.conflicts", "memory.conflict", "memory.resolve",
            "character.memory_git", "persona.sync_config", "persona.sync",
        )
    },
    # mcp_bridge
    "mcp.status": "mcp_bridge",
    "mcp.reload": "mcp_bridge",
    # media_web
    "voice.transcribe": "media_web",
}


class ModuleHost:
    """Kernel が持つ着脱可能モジュールのライフサイクル・RPC・ツール統合ホスト。"""

    def __init__(self, kernel: Any):
        self.kernel = kernel
        self.loaded: dict[str, Any] = {}
        self.commands: dict[str, tuple[str, Callable[..., Any]]] = {}
        self.problems: dict[str, str] = {}
        self._started = False

    def enabled_ids(self) -> list[str]:
        raw = self.kernel.settings.get("modules.enabled", None)
        if raw is None:
            return list(DEFAULT_MODULES)
        return [str(m) for m in raw if str(m) in MODULE_META]

    def is_enabled(self, module_id: str) -> bool:
        return module_id in self.loaded

    def get(self, module_id: str) -> Optional[Any]:
        return self.loaded.get(module_id)

    def reload(self) -> None:
        """settings.modules.enabled に従って有効モジュールだけを読み込み・attach する。"""
        want = self.enabled_ids()
        self.problems.clear()
        # 無効になったモジュールを外す
        for mid in list(self.loaded):
            if mid not in want:
                mod = self.loaded.pop(mid)
                if hasattr(mod, "detach"):
                    try:
                        mod.detach(self.kernel)
                    except Exception:
                        pass
        # 有効になったモジュールを読み込む
        for mid in want:
            if mid in self.loaded:
                continue
            try:
                py_mod = importlib.import_module(f".modules.{mid}", package=__package__)
                inst = py_mod.create_module()
                if hasattr(inst, "attach"):
                    inst.attach(self.kernel)
                self.loaded[mid] = inst
            except Exception as exc:
                self.problems[mid] = f"{type(exc).__name__}: {exc}"[:180]
                errors.minor("M794", "modules", "load", mid, self.problems[mid])
        self._rebuild_commands()

    def _rebuild_commands(self) -> None:
        self.commands.clear()
        for mid, inst in self.loaded.items():
            if hasattr(inst, "commands"):
                for name, fn in (inst.commands() or {}).items():
                    self.commands[str(name)] = (mid, fn)

    async def start(self) -> None:
        self._started = True
        for mid, inst in list(self.loaded.items()):
            if hasattr(inst, "start"):
                try:
                    r = inst.start(self.kernel)
                    if asyncio.iscoroutine(r):
                        await r
                except Exception as exc:
                    self.problems[mid] = f"start: {exc}"[:180]
                    errors.minor("M794", "modules", "start", mid, self.problems[mid])

    async def stop(self) -> None:
        self._started = False
        for mid, inst in list(self.loaded.items()):
            if hasattr(inst, "stop"):
                try:
                    r = inst.stop(self.kernel)
                    if asyncio.iscoroutine(r):
                        await r
                except Exception as exc:
                    errors.minor("M794", "modules", "stop", mid, repr(exc)[:160])

    async def set_enabled(self, module_id: str, enabled: bool) -> list[dict[str, Any]]:
        if module_id not in MODULE_META:
            raise ValueError(f"unknown_module:{module_id}")
        cur = self.enabled_ids()
        if enabled and module_id not in cur:
            cur.append(module_id)
        elif not enabled and module_id in cur:
            cur = [m for m in cur if m != module_id]
        # 停止が必要なモジュールは先に止める
        if not enabled and module_id in self.loaded and self._started:
            old = self.loaded[module_id]
            if hasattr(old, "stop"):
                r = old.stop(self.kernel)
                if asyncio.iscoroutine(r):
                    await r
        self.kernel.settings.set("modules.enabled", cur)
        self.reload()
        if enabled and module_id in self.loaded and self._started:
            inst = self.loaded[module_id]
            if hasattr(inst, "start"):
                r = inst.start(self.kernel)
                if asyncio.iscoroutine(r):
                    await r
        self.kernel.emit("modules.changed", {"modules": self.list_status()})
        return self.list_status()

    def list_status(self) -> list[dict[str, Any]]:
        en = set(self.enabled_ids())
        out = []
        for mid in DEFAULT_MODULES:
            meta = MODULE_META[mid]
            out.append({
                "module_id": mid,
                "title": meta["title"],
                "description": meta["description"],
                "enabled": mid in en,
                "loaded": mid in self.loaded,
                "error": self.problems.get(mid),
            })
        return out

    async def dispatch_command(self, cmd: str, args: dict[str, Any]) -> tuple[bool, Any]:
        hit = self.commands.get(cmd)
        if hit is not None:
            _mid, fn = hit
            res = fn(self.kernel, args)
            return True, (await res if asyncio.iscoroutine(res) else res)
        owner = COMMAND_OWNER.get(cmd)
        if owner is not None and owner not in self.loaded:
            raise errors.TTLError("F795", "modules", cmd, f"module_disabled:{owner}")
        return False, None

    def tool_specs(self, toolbox: Any) -> list[Any]:
        specs: list[Any] = []
        for inst in self.loaded.values():
            if hasattr(inst, "tool_specs"):
                specs.extend(inst.tool_specs(toolbox))
        return specs

    def tool_handler(self, toolbox: Any, name: str) -> Optional[Callable[..., Any]]:
        for inst in self.loaded.values():
            if hasattr(inst, "tool_handler"):
                fn = inst.tool_handler(toolbox, name)
                if fn is not None:
                    return fn
        return None
