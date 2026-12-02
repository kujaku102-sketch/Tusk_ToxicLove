"""コア RPC：ペルソナ編集・診断・バックアップ復元・テンプレート差分更新（Persona Studio）。"""

from __future__ import annotations

import asyncio
from typing import Any, Callable

from .. import characters as chars_mod
from .. import persona_eval, persona_ops


def commands() -> dict[str, Callable[..., Any]]:
    def p_files(k, a):
        root = persona_ops.char_root(k.paths, a["character_id"])
        return {
            "character_id": root.name,
            "files": persona_ops.list_files(root),
            "template": persona_ops.template_diff(k.paths.templates, root),
        }

    def p_read(k, a):
        root = persona_ops.char_root(k.paths, a["character_id"])
        return persona_ops.read_file(root, a["path"])

    async def p_write(k, a):
        root = persona_ops.char_root(k.paths, a["character_id"])
        res = await asyncio.to_thread(
            persona_ops.write_file, k.paths.user_data, root, a["path"], str(a.get("text") or ""), reason="gui_edit"
        )
        after = await persona_ops.apply_after_edit(k, root.name, f"persona(edit): {res['path']}")
        return {**res, **after}

    async def p_delete(k, a):
        root = persona_ops.char_root(k.paths, a["character_id"])
        res = await asyncio.to_thread(persona_ops.delete_file, k.paths.user_data, root, a["path"])
        after = await persona_ops.apply_after_edit(k, root.name, f"persona(delete): {res['path']}")
        return {**res, **after}

    def p_meta_get(k, a):
        root = persona_ops.char_root(k.paths, a["character_id"])
        return persona_ops.meta_get(root)

    async def p_meta_patch(k, a):
        root = persona_ops.char_root(k.paths, a["character_id"])
        res = await asyncio.to_thread(
            persona_ops.meta_patch, k.paths.user_data, root, dict(a.get("patch") or {})
        )
        after = await persona_ops.apply_after_edit(k, root.name, "persona(meta): character.json")
        return {**res, **after}

    async def p_eval(k, a):
        root = persona_ops.char_root(k.paths, a["character_id"])
        char = k.registry.get(root.name) or chars_mod.load_character(root)
        if char is None:
            raise ValueError(f"not_found:{root.name}")
        return await asyncio.to_thread(
            persona_eval.evaluate_offline, k.paths, char, settings=k.settings, model_kind=str(a.get("kind") or "chat")
        )

    def p_backups(k, a):
        root = persona_ops.char_root(k.paths, a["character_id"])
        return persona_ops.list_backups(k.paths.user_data, root.name)

    async def p_restore(k, a):
        root = persona_ops.char_root(k.paths, a["character_id"])
        res = await asyncio.to_thread(persona_ops.restore_backup, k.paths.user_data, root, str(a["backup_id"]))
        after = await persona_ops.apply_after_edit(k, root.name, f"persona(restore): {res['backup_id']}")
        return {**res, **after}

    def p_template_diff(k, a):
        root = persona_ops.char_root(k.paths, a["character_id"])
        return persona_ops.template_diff(k.paths.templates, root)

    async def p_refresh(k, a):
        root = persona_ops.char_root(k.paths, a["character_id"])
        td = persona_ops.template_diff(k.paths.templates, root)
        p_backup = None
        if td.get("changed"):
            p_backup = await asyncio.to_thread(
                persona_ops.backup_files, k.paths.user_data, root, list(td["changed"]), "template_refresh"
            )
        res = await asyncio.to_thread(
            chars_mod.refresh_from_template,
            k.paths.templates,
            k.paths.characters,
            root.name,
            reset_affection=bool(a.get("reset_affection", False)),
        )
        after = await persona_ops.apply_after_edit(k, root.name, "persona(refresh): template")
        return {**res, "persona_backup_id": p_backup, **after}

    return {
        "persona.files": p_files,
        "persona.read": p_read,
        "persona.write": p_write,
        "persona.delete": p_delete,
        "persona.meta_get": p_meta_get,
        "persona.meta_patch": p_meta_patch,
        "persona.eval": p_eval,
        "persona.backups": p_backups,
        "persona.restore": p_restore,
        "persona.template_diff": p_template_diff,
        "persona.refresh": p_refresh,
    }
