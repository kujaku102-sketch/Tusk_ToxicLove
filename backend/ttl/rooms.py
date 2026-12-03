"""ルームの定義と会話履歴（docs/spec/03 §1）。

* 個チャ `dm:<char_id>` はキャラを有効化した時に自動で作る。ファイルは作らず既定値で動く。
  ワークスペースの既定値はキャラの character.json の `workspace`（無ければ default）。
* グループは rooms/<room_id>.json。
* 個チャをあとから変えた分（部屋の種類・トーク画面など）は rooms/private/<char_id>.json に、変えた所だけ持つ。
* 表示用の会話履歴は rooms/history/<room>.jsonl。セッションとは別に持つので、
  セッションを作り直しても画面の会話は途切れない [C3]。
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from . import errors, turn_meta
from .toxic_pipes.auto_log import is_reserved_group_id

ROOM_ID_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$")
PURPOSES = ("chat", "work", "custom")
MODELS = ("chat", "work", "auto")
ORDERS = ("member_order", "random", "mentioned_first")
# room.update で変えられる項目。個チャは名前とメンバーを変えない（キャラの個室なので）
GROUP_FIELDS = ("display_name", "members", "purpose", "model", "order", "a2a", "talk_screen", "workspace", "icon",
                "split_reply")
PRIVATE_FIELDS = ("purpose", "model", "order", "talk_screen", "workspace", "split_reply")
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
    split_reply: Optional[bool] = None  # 返事を吹き出しに分けるか（グループだけ。None はキャラ・全体の設定のまま）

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
            **({"split_reply": self.split_reply} if self.split_reply is not None else {}),
        }


def _apply(room: Room, changes: dict[str, Any], known: Optional[set[str]]) -> None:
    """値を確かめながら Room に書き込む。おかしな値は ValueError。"""
    for k, v in changes.items():
        if k == "display_name":
            v = str(v or "").strip()
            if not v:
                raise ValueError("名前が空")
        elif k == "members":
            v = [str(m) for m in (v or [])]
            if known is not None:
                missing = [m for m in v if m not in known]
                if missing:
                    raise ValueError("有効になっていないキャラ: " + ",".join(missing))
            v = list(dict.fromkeys(v))
        elif k == "purpose":
            if v not in PURPOSES:
                raise ValueError(f"部屋の種類は chat / work / custom: {v}")
        elif k == "model":
            if v not in MODELS:
                raise ValueError(f"モデルは chat / work / auto: {v}")
        elif k == "order":
            if v is not None and v not in ORDERS:
                raise ValueError(f"順番は member_order / random / mentioned_first: {v}")
        elif k == "a2a":
            v = dict(v or {})
            if "max_hops" in v:
                v["max_hops"] = _max_hops(v["max_hops"])
            if "enabled" in v:
                v["enabled"] = bool(v["enabled"])
        elif k == "talk_screen":
            v = str(v) if v else None
        elif k == "workspace":
            v = str(v or "default")
        elif k == "split_reply":
            v = None if v is None else bool(v)
        setattr(room, k, v)
    if room.purpose != "custom":
        room.model = "chat"


def _write_json(path: Path, data: Any) -> None:
    """JSON を tmp に書いてから置き換える（書きかけで落ちても元のファイルを壊さない）。"""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _max_hops(v: Any) -> int:
    """a2a.max_hops を 0 以上の整数にする。数にならない値（None・"abc"・True など）は ValueError。"""
    if isinstance(v, bool) or v is None:
        raise ValueError(f"max_hops は 0 以上の整数: {v!r}")
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise ValueError(f"max_hops は 0 以上の整数: {v!r}") from None
    return max(0, n)


def _history_name(room_id: str) -> str:
    return room_id.replace(":", "__").replace("/", "_")


class RoomStore:
    def __init__(self, base: Path):
        self.base = base
        self.history_dir = base / "history"
        self.history_dir.mkdir(parents=True, exist_ok=True)
        self.private_dir = base / "private"
        self.rooms: dict[str, Room] = {}
        self._history: dict[str, list[dict[str, Any]]] = {}
        # 手元に持つ履歴は直近 HISTORY_KEEP 件の窓。窓より前に捨てた件数を覚えて、
        # 「何件目まで読んだか」を窓がずれても変わらない通し番号（count / since / before）で数える
        self._dropped: dict[str, int] = {}

    # ---- 定義

    def load(self, characters: list[Any]) -> None:
        self.rooms = {}
        for char in characters:
            rid = f"dm:{char.character_id}"
            room = Room(
                room_id=rid,
                kind="private",
                display_name=char.display_name,
                members=[char.character_id],
                talk_screen=char.meta.get("talk_screen"),
                workspace=str(char.meta.get("workspace") or "default"),
                icon=char.meta.get("icon"),
            )
            over = self._private_overrides(char.character_id)
            try:
                _apply(room, {k: v for k, v in over.items() if k in PRIVATE_FIELDS}, known=None)
            except ValueError as exc:
                errors.TTLError("F280", "rooms", "load", f"private/{char.character_id}.json:{exc}").record()
            self.rooms[rid] = room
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
                    split_reply=None if data.get("split_reply") is None else bool(data.get("split_reply")),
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
                     model: str = "chat", workspace: str = "default") -> Room:
        if not ROOM_ID_RE.match(room_id):
            raise ValueError(f"ルームIDは英数字・_・- だけ: {room_id}")
        if is_reserved_group_id(room_id):
            # dm / dm_* は個チャの手元メモ、room_* は別グループの手元メモと同じファイル名になる
            raise ValueError(f"ルームIDに dm・dm_〜・room_〜 は使えない: {room_id}")
        if purpose not in PURPOSES:
            raise ValueError(f"部屋の種類は chat / work / custom: {purpose}")
        path = self.base / f"{room_id}.json"
        if path.exists():
            raise FileExistsError(str(path))
        room = Room(room_id=room_id, kind="group", display_name=display_name, members=members,
                    purpose=purpose, model=model, talk_screen="vanilla", workspace=workspace or "default")
        _write_json(path, room.to_json())
        self.rooms[room_id] = room
        return room

    def _private_file(self, char_id: str) -> Path:
        return self.private_dir / f"{_history_name(char_id)}.json"

    def _private_overrides(self, char_id: str) -> dict[str, Any]:
        p = self._private_file(char_id)
        if not p.is_file():
            return {}
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            errors.TTLError("F280", "rooms", "load", f"private/{p.name}").record()
            return {}

    def clear_private(self, char_id: str, key: str) -> None:
        """個チャで変えてあった項目を1つ外して、キャラの初期値に戻す（読み直しは呼ぶ側で）。"""
        over = self._private_overrides(char_id)
        if key in over:
            over.pop(key)
            _write_json(self._private_file(char_id), over)

    def update(self, room_id: str, changes: dict[str, Any], known: Optional[set[str]] = None) -> Room:
        """作った後で部屋の設定を変える（docs/spec/03 §1）。変えていい項目だけ受け付ける。"""
        room = self.rooms.get(room_id)
        if room is None:
            raise KeyError(f"room_not_found:{room_id}")
        allowed = PRIVATE_FIELDS if room.kind == "private" else GROUP_FIELDS
        bad = [k for k in changes if k not in allowed]
        if bad:
            raise ValueError(f"変えられない項目: {','.join(bad)}")
        trial = Room(**{**room.__dict__, "members": list(room.members), "a2a": dict(room.a2a)})
        _apply(trial, changes, known=known)
        if room.kind == "group":
            if not trial.members:
                raise ValueError("メンバーが空")
            path = self.base / f"{room_id}.json"
            _write_json(path, trial.to_json())
        else:
            char_id = room.members[0]
            over = self._private_overrides(char_id)
            for k, v in changes.items():
                if v is None:
                    over.pop(k, None)  # None はキャラの初期値に戻す
                else:
                    over[k] = v
            if over.get("purpose") != "custom":
                over.pop("model", None)
            self.private_dir.mkdir(parents=True, exist_ok=True)
            _write_json(self._private_file(char_id), over)
        room.__dict__.update(trial.__dict__)
        return room

    def delete(self, room_id: str) -> bool:
        """グループを消す。会話履歴のファイルは残す（同じIDで作り直せば戻る）。"""
        room = self.rooms.get(room_id)
        if room is None or room.kind != "group":
            return False
        p = self.base / f"{room_id}.json"
        if p.exists():
            p.unlink()
        self.rooms.pop(room_id, None)
        self._history.pop(room_id, None)
        self._dropped.pop(room_id, None)
        return True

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
                # 途中で切れた UTF-8（落ちた時の書きかけ）があっても部屋は開く。壊れた行は読み飛ばす
                for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                    try:
                        msg = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if not isinstance(msg, dict):
                        continue
                    if isinstance(msg, dict) and msg.get("kind") == "char" and isinstance(msg.get("text"), str):
                        # 前の版で剥がし損ねた <turn_meta>（[turn_meta> など崩れた形）を、画面にも文脈にも戻さない
                        msg["text"] = turn_meta.scrub(msg["text"])
                    items.append(msg)
            self._dropped[room_id] = max(0, len(items) - HISTORY_KEEP)
            self._history[room_id] = items[-HISTORY_KEEP:]
        return self._history[room_id]

    def count(self, room_id: str) -> int:
        """そのルームの通し件数（窓から捨てた分も数える）。既読位置はこの番号で持つ。"""
        hist = self.history(room_id)  # 先に読み込んで、捨てた件数を確定させる
        return self._dropped.get(room_id, 0) + len(hist)

    def since(self, room_id: str, pos: int) -> list[dict[str, Any]]:
        """通し番号 pos 以降の発言。pos が窓より前なら窓の頭から。"""
        hist = self.history(room_id)
        return list(hist[max(0, pos - self._dropped.get(room_id, 0)):])

    def before(self, room_id: str, pos: int) -> list[dict[str, Any]]:
        """通し番号 pos より前の発言（窓に残っている分）。"""
        hist = self.history(room_id)
        return list(hist[: max(0, pos - self._dropped.get(room_id, 0))])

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
            over = len(hist) - HISTORY_KEEP
            del hist[:over]
            self._dropped[room_id] = self._dropped.get(room_id, 0) + over
        p = self._path(room_id)
        # 最後の行が改行で終わっていない（書きかけで落ちた）なら、改行を足してから書く。前の行とくっつけない
        head = ""
        try:
            if p.stat().st_size > 0:
                with p.open("rb") as fb:
                    fb.seek(-1, os.SEEK_END)
                    if fb.read(1) != b"\n":
                        head = "\n"
        except OSError:
            pass
        with p.open("a", encoding="utf-8") as fh:
            fh.write(head + json.dumps(msg, ensure_ascii=False) + "\n")
        return msg

    def _read_all_file(self, room_id: str) -> list[dict[str, Any]]:
        """ファイル上の全履歴を読む（過去ログ遡り・全文検索用）。"""
        p = self._path(room_id)
        if not p.exists():
            return []
        items: list[dict[str, Any]] = []
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(msg, dict) and msg.get("kind") == "char" and isinstance(msg.get("text"), str):
                msg["text"] = turn_meta.scrub(msg["text"])
            if isinstance(msg, dict):
                items.append(msg)
        return items

    def page(self, room_id: str, before: Optional[str] = None, limit: int = 50) -> list[dict[str, Any]]:
        limit = max(1, min(int(limit or 50), 200))
        hist = self.history(room_id)
        if not before:
            return hist[max(0, len(hist) - limit) : len(hist)]
        for i, m in enumerate(hist):
            if m.get("id") == before:
                if i >= limit or self._dropped.get(room_id, 0) == 0:
                    return hist[max(0, i - limit) : i]
                break
        # メモリ窓より古い履歴を要求された時は JSONL 全体から遡る
        full = self._read_all_file(room_id)
        end = len(full)
        for i, m in enumerate(full):
            if m.get("id") == before:
                end = i
                break
        return full[max(0, end - limit) : end]

    def search(self, room_id: str, query: str, limit: int = 40) -> list[dict[str, Any]]:
        """ルームの全履歴（JSONL）からキーワード一致を新しい順で返す。"""
        q = str(query or "").strip().lower()
        if not q:
            return []
        limit = max(1, min(int(limit or 40), 100))
        full = self._read_all_file(room_id)
        hits: list[dict[str, Any]] = []
        for m in reversed(full):
            if m.get("kind") == "heartbeat":
                continue
            text = str(m.get("text") or "")
            idx = text.lower().find(q)
            if idx < 0:
                continue
            start = max(0, idx - 36)
            end = min(len(text), idx + len(q) + 64)
            snip = ("…" if start > 0 else "") + " ".join(text[start:end].split()) + ("…" if end < len(text) else "")
            hits.append({
                "id": m.get("id"),
                "ts": m.get("ts"),
                "speaker": m.get("speaker"),
                "name": m.get("name"),
                "kind": m.get("kind"),
                "snippet": snip,
            })
            if len(hits) >= limit:
                break
        return hits

    def rewind_last_turn(self, room_id: str, *, pop_user: bool = False) -> dict[str, Any]:
        """末尾のキャラ応答群を巻き戻す（pop_user=True なら直前のユーザー発言も一緒に抜いて返す）。"""
        full = self._read_all_file(room_id)
        if not full:
            return {"removed": [], "last_user": None}
        cut = len(full)
        # 末尾にある char / heartbeat 発言をまとめて抜く
        while cut > 0 and full[cut - 1].get("kind") in ("char", "heartbeat"):
            cut -= 1
        last_user = full[cut - 1] if (cut > 0 and full[cut - 1].get("kind") == "user") else None
        if pop_user and last_user is not None:
            cut -= 1
        elif cut == len(full) and last_user is not None:
            # キャラ返答が無い状態で取り消しを呼んだ場合は末尾のユーザー発言を1件抜く
            cut -= 1
        removed = full[cut:]
        if not removed:
            return {"removed": [], "last_user": last_user}
        kept = full[:cut]
        p = self._path(room_id)
        tmp = p.with_suffix(".jsonl.tmp")
        tmp.write_text("".join(json.dumps(m, ensure_ascii=False) + "\n" for m in kept), encoding="utf-8")
        os.replace(tmp, p)
        self._dropped[room_id] = max(0, len(kept) - HISTORY_KEEP)
        self._history[room_id] = kept[-HISTORY_KEEP:]
        return {"removed": removed, "last_user": last_user}
