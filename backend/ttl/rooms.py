"""ルームの定義と会話履歴（docs/spec/03 §1）。

* 個チャ `dm:<char_id>` はキャラを有効化した時に自動で作る。ファイルは作らず既定値で動く。
* グループは rooms/<room_id>.json。
* 表示用の会話履歴は rooms/history/<room>.jsonl。セッションとは別に持つので、
  セッションを作り直しても画面の会話は途切れない [C3]。
"""

from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from . import errors

ROOM_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$")
PURPOSES = ("chat", "work", "custom")
HISTORY_KEEP = 500


@dataclass
class Room:
    room_id: str
    kind: str  # private / group
    display_name: str
    members: list[str]
    purpose: str = "chat"
    model: str = "chat"  # custom の時だけ chat / work / auto
    order: Optional[str] = None
    a2a: dict[str, Any] = field(default_factory=dict)
    talk_screen: Optional[str] = None
    workspace: str = "default"
    icon: Optional[str] = None

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "room_id": self.room_id,
            "kind": self.kind,
            "display_name": self.display_name,
            "icon": self.icon,
            "members": self.members,
            "purpose": self.purpose,
            **({"model": self.model} if self.purpose == "custom" else {}),
            **({"order": self.order} if self.order else {}),
            **({"a2a": self.a2a} if self.a2a else {}),
            "talk_screen": self.talk_screen or "vanilla",
            "workspace": self.workspace,
        }


def _history_name(room_id: str) -> str:
    return room_id.replace(":", "__").replace("/", "_")


class RoomStore:
    def __init__(self, base: Path):
        self.base = base
        self.history_dir = base / "history"
        self.history_dir.mkdir(parents=True, exist_ok=True)
        self.rooms: dict[str, Room] = {}
        self._history: dict[str, list[dict[str, Any]]] = {}

    # ---- 定義

    def load(self, characters: list[Any]) -> None:
        self.rooms = {}
        for char in characters:
            rid = f"dm:{char.character_id}"
            self.rooms[rid] = Room(
                room_id=rid,
                kind="private",
                display_name=char.display_name,
                members=[char.character_id],
                talk_screen=char.meta.get("talk_screen"),
                icon=char.meta.get("icon"),
            )
        known = {c.character_id for c in characters}
        for p in sorted(self.base.glob("*.json")):
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                room = Room(
                    room_id=data["room_id"],
                    kind="group",
                    display_name=data.get("display_name") or data["room_id"],
                    members=[m for m in data.get("members", []) if m in known],
                    purpose=data.get("purpose", "chat"),
                    model=data.get("model", "chat"),
                    order=data.get("order"),
                    a2a=data.get("a2a") or {},
                    talk_screen=data.get("talk_screen", "vanilla"),
                    workspace=data.get("workspace", "default"),
                    icon=data.get("icon"),
                )
                if room.purpose not in PURPOSES:
                    raise ValueError(f"purpose={room.purpose}")
            except (OSError, KeyError, ValueError, json.JSONDecodeError) as exc:
                errors.TTLError("F280", "rooms", "load", f"{p.name}:{exc}").record()
                continue
            missing = [m for m in data.get("members", []) if m not in known]
            if missing:
                errors.minor("M040", "rooms", "load", room.room_id, "members_not_enabled=" + ",".join(missing))
            self.rooms[room.room_id] = room

    def create_group(self, room_id: str, display_name: str, members: list[str], purpose: str = "chat",
                     model: str = "chat") -> Room:
        if not ROOM_ID_RE.match(room_id):
            raise ValueError(f"ルームIDは英数字・_・- だけ: {room_id}")
        if purpose not in PURPOSES:
            raise ValueError(f"部屋の種類は chat / work / custom: {purpose}")
        path = self.base / f"{room_id}.json"
        if path.exists():
            raise FileExistsError(str(path))
        room = Room(room_id=room_id, kind="group", display_name=display_name, members=members,
                    purpose=purpose, model=model, talk_screen="vanilla")
        path.write_text(json.dumps(room.to_json(), ensure_ascii=False, indent=2), encoding="utf-8")
        self.rooms[room_id] = room
        return room

    def get(self, room_id: str) -> Optional[Room]:
        return self.rooms.get(room_id)

    def list(self) -> list[Room]:
        return list(self.rooms.values())

    # ---- 履歴

    def _path(self, room_id: str) -> Path:
        return self.history_dir / f"{_history_name(room_id)}.jsonl"

    def history(self, room_id: str) -> list[dict[str, Any]]:
        if room_id not in self._history:
            items: list[dict[str, Any]] = []
            p = self._path(room_id)
            if p.exists():
                for line in p.read_text(encoding="utf-8").splitlines():
                    try:
                        items.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
            self._history[room_id] = items[-HISTORY_KEEP:]
        return self._history[room_id]

    def append(self, room_id: str, *, speaker: str, name: str, text: str, kind: str,
               interrupted: bool = False, extra: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        msg = {
            "id": uuid.uuid4().hex[:12],
            "ts": round(time.time(), 3),
            "speaker": speaker,
            "name": name,
            "kind": kind,  # user / char / action
            "text": text,
        }
        if interrupted:
            msg["interrupted"] = True
        if extra:
            msg.update(extra)
        hist = self.history(room_id)
        hist.append(msg)
        if len(hist) > HISTORY_KEEP:
            del hist[: len(hist) - HISTORY_KEEP]
        with self._path(room_id).open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(msg, ensure_ascii=False) + "\n")
        return msg

    def page(self, room_id: str, before: Optional[str] = None, limit: int = 50) -> list[dict[str, Any]]:
        hist = self.history(room_id)
        end = len(hist)
        if before:
            for i, m in enumerate(hist):
                if m["id"] == before:
                    end = i
                    break
        return hist[max(0, end - limit) : end]
