"""極小コア RPC 登録（server.COMMANDS へドメイン別に登録する）。"""

from __future__ import annotations

from typing import Any, Callable


def register_core_commands(register: Callable[[str, Callable[..., Any]], None]) -> None:
    from . import core_assets, core_chars, core_persona, core_rooms, core_system

    for mod in (core_rooms, core_chars, core_persona, core_system, core_assets):
        for name, fn in mod.commands().items():
            register(name, fn)
