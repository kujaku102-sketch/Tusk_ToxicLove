"""コア RPC：トーク画面・アイコン・UI アイコン・バンドル取込／雛形書き出し。"""

from __future__ import annotations

import asyncio
import base64
import re
from pathlib import Path
from typing import Any, Callable

from ..paths import Paths

TALK_SCREEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
TALK_SCREEN_MAX = 64_000


def talk_screen_name(value: str | None) -> str:
    name = (value or "vanilla").replace("\\", "/").rsplit("/", 1)[-1]
    if name.endswith(".css"):
        name = name[:-4]
    return name or "vanilla"


def talk_screen_file(paths: Paths, value: str):
    name = talk_screen_name(value)
    if not name.replace("_", "").replace("-", "").isalnum() or not name.isascii():
        return None
    for d in (paths.talk_screens, paths.talk_screen_templates):
        p = d / f"{name}.css"
        if p.is_file():
            return p
    return None


def _talk_screen_list(paths: Paths) -> list[dict[str, Any]]:
    names: dict[str, dict[str, Any]] = {}
    for d, edited in ((paths.talk_screen_templates, False), (paths.talk_screens, True)):
        for p in sorted(d.glob("*.css")) if d.is_dir() else []:
            if TALK_SCREEN_RE.match(p.stem):
                names[p.stem] = {"name": p.stem, "edited": edited or names.get(p.stem, {}).get("edited", False)}
    return sorted(names.values(), key=lambda x: (x["name"] != "vanilla", x["name"]))


def _talk_screen_save(kernel: Any, name: str, css: str) -> dict[str, Any]:
    if not TALK_SCREEN_RE.match(name or ""):
        raise ValueError(f"トーク画面の名前は英数字・_・- だけ: {name}")
    if len(css) > TALK_SCREEN_MAX:
        raise ValueError("大きすぎる")
    if re.search(r"</|@import|url\(\s*['\"]?\s*(javascript|https?):", css, re.IGNORECASE):
        raise ValueError("@import と外部の url() は使えない")
    kernel.paths.talk_screens.mkdir(parents=True, exist_ok=True)
    p = kernel.paths.talk_screens / f"{name}.css"
    existed = p.exists()
    p.write_text(css, encoding="utf-8")
    kernel.emit("talk_screen.saved", {"name": name})
    return {"name": name, "created": not existed}


def _icon_set(kernel: Any, args: dict[str, Any]) -> dict[str, Any]:
    from .. import bundles
    from ..characters import load_character

    data = args.get("data") or None
    if args.get("character_id"):
        cid = args["character_id"]
        char = load_character(kernel.paths.characters / cid) if re.match(r"^[A-Za-z0-9_-]+$", cid) else None
        if char is None:
            raise ValueError(f"not_found:{cid}")
        name = bundles.set_char_icon(char.root, data)
        live = kernel.registry.get(cid)
        if live is not None:
            live.meta["icon"] = name
        room = kernel.rooms.get(f"dm:{cid}")
        if room is not None:
            room.icon = name
        kernel.emit("icon.updated", {"character_id": cid})
        return {"icon": name}
    room = kernel.rooms.get(args.get("room_id") or "")
    if room is None:
        raise ValueError(f"not_found:{args.get('room_id')}")
    if room.kind == "private":
        return _icon_set(kernel, {"character_id": room.members[0], "data": data})
    name = bundles.set_room_icon(kernel.paths.rooms, room.room_id, data)
    kernel.rooms.update(room.room_id, {"icon": name}, known=None)
    kernel.emit("icon.updated", {"room_id": room.room_id})
    return {"icon": name}


async def _bundle_import(kernel: Any, args: dict[str, Any]) -> dict[str, Any]:
    from .. import bundles

    enable = args.get("enable", True)
    try:
        if args.get("files"):
            added = await asyncio.to_thread(bundles.import_upload, kernel, args["files"], enable)
        else:
            added = await asyncio.to_thread(bundles.import_folder, kernel, Path(args["path"]).expanduser(), enable)
    except bundles.ImportCheckError as exc:
        return {"added": [], "check": exc.check}
    if any(a["kind"] == "character" for a in added):
        kernel.emit("characters.changed", {"added": [a["id"] for a in added if a["kind"] == "character"]})
    return {"added": added}


def commands() -> dict[str, Callable[..., Any]]:
    def ts_read(k, a):
        p = talk_screen_file(k.paths, a["name"])
        if p is None:
            raise ValueError(f"not_found:{a['name']}")
        return {
            "name": talk_screen_name(a["name"]),
            "css": p.read_text(encoding="utf-8"),
            "edited": p.parent == k.paths.talk_screens,
        }

    def ui_icons_list(k, _a):
        from .. import bundles

        return bundles.ui_icons(k.paths.ui_icons)

    def ui_icons_save(k, a):
        from .. import bundles

        bundles.save_ui_icon(k.paths.ui_icons, a["name"], a.get("svg"))
        k.emit("ui_icons.changed", {"names": [a["name"]]})
        return {"ok": True}

    async def bundle_kit(k, a):
        from .. import bundles

        name, data = await asyncio.to_thread(bundles.build_kit, k, a["kind"], a.get("icons"))
        return {"name": name, "data": base64.b64encode(data).decode("ascii")}

    return {
        "talk_screen.list": lambda k, _a: _talk_screen_list(k.paths),
        "talk_screen.read": ts_read,
        "talk_screen.save": lambda k, a: _talk_screen_save(k, a["name"], a.get("css", "")),
        "icon.set": _icon_set,
        "ui_icons.list": ui_icons_list,
        "ui_icons.save": ui_icons_save,
        "bundle.import": _bundle_import,
        "bundle.kit": bundle_kit,
    }
