"""コア RPC：キャラクター管理・モデル一覧・絆スナップショット・立ち絵。"""

from __future__ import annotations

import asyncio
import base64
import re
from pathlib import Path
from typing import Any, Callable


def _char_root(kernel: Any, cid: str) -> Path:
    root = kernel.paths.characters / cid
    if not re.match(r"^[A-Za-z0-9_-]+$", cid) or not (root / "character.json").is_file():
        raise ValueError(f"not_found:{cid}")
    return root


def _enable(kernel: Any, char_id: str) -> list[str]:
    enabled = list(kernel.settings.get("characters.enabled", []))
    if char_id not in enabled:
        enabled.append(char_id)
        kernel.settings.set("characters.enabled", enabled)
        kernel.reload()
    return enabled


async def _disable(kernel: Any, char_id: str) -> list[str]:
    enabled = [c for c in kernel.settings.get("characters.enabled", []) if c != char_id]
    if len(enabled) != len(kernel.settings.get("characters.enabled", [])):
        for rid in [r.room_id for r in kernel.rooms.list() if char_id in r.members]:
            await kernel.cancel(rid)
        await kernel.drop_sessions(char_id)
        kernel.settings.set("characters.enabled", enabled)
        kernel.reload()
    return enabled


def commands() -> dict[str, Callable[..., Any]]:
    def char_create(k, a):
        from ..characters import scaffold

        root = scaffold(
            k.paths.characters, a["character_id"], a.get("display_name") or a["character_id"],
            a.get("adapter", "gemini"), aliases=list(a.get("aliases") or []),
            model_chat=a.get("model_chat"), model_work=a.get("model_work"),
            first_person=a.get("first_person"), call_user=a.get("call_user"),
        )
        if a.get("enable", True):
            _enable(k, root.name)
        return {"path": str(root), "character_id": root.name}

    def char_import(k, a):
        from ..characters import import_character

        root = import_character(Path(a["path"]), k.paths.characters, a.get("character_id"))
        if a.get("enable", True):
            _enable(k, root.name)
        return {"path": str(root), "character_id": root.name}

    async def char_export(k, a):
        from .. import bundles

        root = _char_root(k, str(a["character_id"]))
        name, data = await asyncio.to_thread(
            bundles.export_character, root, include_memory=bool(a.get("include_memory", False))
        )
        return {"name": name, "data": base64.b64encode(data).decode("ascii")}

    async def char_disable(k, a):
        return {"enabled": await _disable(k, a["character_id"])}

    async def models_list(k, a):
        from .. import models

        adapters = [ad for ad in k.settings.get("adapters.enabled", []) if ad in models.FETCHERS]
        return await asyncio.to_thread(
            models.list_models,
            adapters,
            refresh=bool(a.get("refresh")),
            openai_options=k.settings.get("adapters.openai_compat"),
            deepseek_options=k.settings.get("adapters.deepseek"),
        )

    async def bond_snap(k, a):
        from .. import bond
        from ..characters import load_character

        cid = str(a.get("character_id") or "")
        char = k.registry.get(cid) or load_character(_char_root(k, cid))
        if char is None:
            raise ValueError(f"not_found:{cid}")
        return await asyncio.to_thread(bond.bond_snapshot, char, template_meta=k._template_meta(cid))

    async def portraits(k, a):
        from .. import bond
        from ..characters import load_character

        cid = str(a.get("character_id") or "")
        char = k.registry.get(cid) or load_character(_char_root(k, cid))
        if char is None:
            raise ValueError(f"not_found:{cid}")
        return await asyncio.to_thread(bond.portraits_catalog, char)

    return {
        "character.list": lambda k, _a: k.character_list(),
        "character.enable": lambda k, a: {"enabled": _enable(k, a["character_id"])},
        "character.disable": char_disable,
        "character.create": char_create,
        "character.import": char_import,
        "character.export": char_export,
        "character.affection": lambda k, a: k.set_affection_enabled(a["character_id"], bool(a.get("on"))),
        "character.split_reply": lambda k, a: k.set_split_reply(a["character_id"], bool(a.get("on"))),
        "character.workspace": lambda k, a: k.set_char_workspace(a["character_id"], a.get("workspace")),
        "character.models": lambda k, a: k.set_char_models(a["character_id"], a.get("chat") or {}, a.get("work")),
        "character.bond_snapshot": bond_snap,
        "character.portraits": portraits,
        "models.list": models_list,
    }
