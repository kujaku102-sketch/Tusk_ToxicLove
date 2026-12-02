"""コア RPC：ルーム・会話・蒸留・承認・しぐさコマンド。"""

from __future__ import annotations

import asyncio
from typing import Any, Callable


def commands() -> dict[str, Callable[..., Any]]:
    async def room_post(k, a):
        await k.post(a["room_id"], a.get("text", ""), mentions=a.get("mentions"), attachments=a.get("attachments"))
        return {"accepted": True}

    async def room_create(k, a):
        room = k.create_group(
            a["room_id"], a.get("display_name") or a["room_id"],
            list(a.get("members", [])), a.get("purpose", "chat"),
            a.get("model", "chat"), a.get("workspace"),
        )
        return room.to_json()

    async def room_update(k, a):
        changes = {key: v for key, v in a.items() if key != "room_id"}
        return (await k.update_room(a["room_id"], changes)).to_json()

    async def distill_run(k, a):
        char = k.registry.resolve(a["character_id"])
        if char is None:
            raise ValueError(f"character_not_found:{a['character_id']}")
        return {"distilled": await k.run_distill(char, a.get("room_id"))}

    def command_list(_k, _a):
        from .. import actions

        return actions.listing()

    return {
        "room.list": lambda k, _a: k.room_list(),
        "room.post": room_post,
        "room.history": lambda k, a: k.rooms.page(a["room_id"], a.get("before"), int(a.get("limit", 50))),
        "room.search": lambda k, a: asyncio.to_thread(
            k.rooms.search, a["room_id"], str(a.get("query") or ""), int(a.get("limit") or 40)
        ),
        "room.rewind": lambda k, a: k.rewind_room(a["room_id"], regenerate=bool(a.get("regenerate"))),
        "room.cancel": lambda k, a: _wrap_bool(k.cancel(a["room_id"]), "cancelled"),
        "room.create": room_create,
        "room.update": room_update,
        "room.delete": lambda k, a: _wrap_bool(k.delete_room(a["room_id"]), "deleted"),
        "room.focus": lambda k, a: (k.focus_room(a["room_id"]) and {"ok": True}) or {"ok": True},
        "distill.run": distill_run,
        "command.list": command_list,
        "approval.respond": lambda k, a: {
            "accepted": k.resolve_approval(a["request_id"], bool(a.get("approved")), bool(a.get("always")))
        },
    }


async def _wrap_bool(coro, key: str) -> dict[str, Any]:
    return {key: await coro}
