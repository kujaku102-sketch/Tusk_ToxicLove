"""コア RPC：設定・キー・使用量・拡張機能・組み込みモジュール・GUI 制御。"""

from __future__ import annotations

import asyncio
import os
from typing import Any, Callable


def _gui_config(kernel: Any) -> dict[str, Any]:
    monaco_local = (kernel.paths.monaco / "vs" / "loader.js").is_file()
    return {
        "monaco_base": "/vendor/monaco/vs" if monaco_local else None,
        "workspace": str(kernel.workspace_for()),
        "workspaces": {k: str(v) for k, v in kernel.workspace_roots().items()},
    }


def commands() -> dict[str, Callable[..., Any]]:
    def settings_get(k, a):
        k.settings.refresh()
        return k.settings.get(a["key"]) if a.get("key") else k.settings.data

    def settings_set(k, a):
        key = str(a["key"])
        k.settings.set(key, a["value"])
        if key.startswith(("neutral_hub", "adapters")) and hasattr(k, "reset_hub_dead"):
            k.reset_hub_dead()
        if key == "adapters.enabled":
            k.adapters = type(k.adapters)(k.settings.get("adapters.enabled", []))
        return {"ok": True}

    def kernel_reload(k, _a):
        k.settings.refresh()
        k.reload()
        k.emit("characters.changed", {"added": []})
        k.emit("rooms.changed", {})
        return {"ok": True}

    def keys_status(_k, _a):
        from .. import keys

        return [
            {"name": n, "label": label, "set": bool(os.environ.get(n)), "hint": keys.mask(os.environ.get(n))}
            for n, label in keys.KEYS
        ]

    async def keys_set(k, a):
        from .. import keys

        await asyncio.to_thread(keys.save, a["name"], a.get("value"), k.paths.user_data)
        k.adapters = type(k.adapters)(k.settings.get("adapters.enabled", []))
        if hasattr(k, "reset_hub_dead"):
            k.reset_hub_dead()
        return {"ok": True, "set": bool(os.environ.get(a["name"]))}

    async def usage_summary(k, a):
        from .. import usage_log

        return await asyncio.to_thread(
            usage_log.summary_json,
            k.paths.cache_log,
            days=int(a.get("days") or 7),
            limits=dict(k.settings.get("limits") or {}),
        )

    def gui_open(k, a):
        view = {"view": str(a.get("view") or "settings"), "tab": str(a.get("tab") or "keys")}
        k.emit("gui.open", view)
        return k.gui_clients

    def extension_set(k, a):
        enabled = [e for e in k.settings.get("extensions.enabled", []) if e != a["extension_id"]]
        if a.get("enabled"):
            enabled.append(a["extension_id"])
        k.settings.set("extensions.enabled", enabled)
        k.ext = type(k.ext).load(k.paths.extensions, enabled)
        return k.ext.list()

    return {
        "settings.get": settings_get,
        "settings.set": settings_set,
        "kernel.reload": kernel_reload,
        "keys.status": keys_status,
        "keys.set": keys_set,
        "usage.summary": usage_summary,
        "gui.config": lambda k, _a: _gui_config(k),
        "gui.open": gui_open,
        "extension.list": lambda k, _a: k.ext.list(),
        "extension.set": extension_set,
        "modules.list": lambda k, _a: k.modules.list_status(),
        "modules.set": lambda k, a: k.modules.set_enabled(str(a["module_id"]), bool(a.get("enabled"))),
    }
