"""カーネルのモジュール：キャラの一覧と設定（モデル・既定の場所・好感度）。"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

from .. import characters as chars_mod
from .. import affection, bundles, errors, memory, split_reply
from ..rooms import Room


class CharOps:
    """キャラの一覧と、character.json に書く設定（モデル・既定の場所・好感度の ON/OFF と裏コード）。self は Kernel。"""

    def character_list(self) -> list[dict[str, Any]]:
        enabled = set(self.settings.get("characters.enabled", []))
        out = []
        base = self.paths.characters
        for p in sorted(base.iterdir()) if base.is_dir() else []:
            if p.is_dir():
                c = chars_mod.load_character(p)
                if c:
                    out.append({"character_id": c.character_id, "display_name": c.display_name,
                                "adapter": c.adapter_id, "enabled": c.character_id in enabled,
                                "adapter_chat": c.adapter_for("chat"), "adapter_work": c.adapter_for("work"),
                                "model_chat": c.model_for("chat"), "model_work": c.model_for("work"),
                                "aliases": c.aliases, "user_name": memory.target_person(c), "talk_screen": c.meta.get("talk_screen"),
                                "icon": c.meta.get("icon"), "memory_git": c.meta.get("memory_git", True),
                                "workspace": c.meta.get("workspace") or "default",
                                "heartbeat": self._heartbeat_brief(c),
                                "affection": affection.enabled(c.meta, self._template_meta(c.character_id)),
                                "split_reply": c.character_id not in set(
                                    split_reply.config(self.settings).get("off_characters") or []),
                                "icon_v": bundles.icon_version(bundles.char_icon_file(c.root, c.meta))})
        return out

    def set_char_workspace(self, char_id: str, name: Optional[str]) -> dict[str, Any]:
        """キャラの既定の場所（character.json の workspace）。そのキャラの個チャと、新しく作る部屋の初期値になる。

        None / "default" で外す。個チャの部屋の設定で変えてあった場所は消して、キャラのに揃える。
        グループは部屋の設定のまま（作る時の初期値に使うだけ）。
        """
        root = self.paths.characters / char_id
        if not re.match(r"^[A-Za-z0-9_-]+$", char_id) or not (root / "character.json").is_file():
            raise ValueError(f"not_found:{char_id}")
        name = str(name or "default")
        if name != "default" and name not in self.workspace_roots():
            raise ValueError(f"知らないワークスペース: {name}")
        f = root / "character.json"
        meta = json.loads(f.read_text(encoding="utf-8"))
        if name == "default":
            meta.pop("workspace", None)
        else:
            meta["workspace"] = name
        f.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        self.rooms.clear_private(char_id, "workspace")  # 個チャで変えてあった分を外す
        live = self.registry.get(char_id)
        if live is not None:
            if name == "default":
                live.meta.pop("workspace", None)
            else:
                live.meta["workspace"] = name
            self.rooms.load(list(self.registry))
            dm = self.rooms.get(f"dm:{char_id}")
            if dm is not None:
                self.emit("room.updated", dm.to_json())
        self.emit("character.updated", {"character_id": char_id, "workspace": name})
        return {"workspace": name}

    def set_split_reply(self, char_id: str, on: bool) -> dict[str, Any]:
        """キャラごとの「短く連投」（TTL の settings の chat.split_reply.off_characters。character.json には書かない）。"""
        if not re.match(r"^[A-Za-z0-9_-]+$", char_id) or not (self.paths.characters / char_id / "character.json").is_file():
            raise ValueError(f"not_found:{char_id}")
        split_reply.set_character(self.settings, char_id, bool(on))
        self.emit("character.updated", {"character_id": char_id, "split_reply": bool(on)})
        return {"split_reply": bool(on)}

    def _affection_cheat(self, room: Room, text: str) -> Any:
        """裏コード。裏コードでなければ False、裏コードなら結果（失敗は None、issues.log に M040）。

        * 合言葉：character.json の affection_cheats（例：「いろはだけのせんせー」→ 0.75）。その部屋のキャラのもの。
        * /affection [キャラ] <値>（「/好感度」でも可）。個チャならキャラは省略できる。
        """
        said = (text or "").strip()
        for cid in room.members:
            char = self.registry.get(cid)
            if char is None:
                continue
            value = affection.cheats(char.meta, self._template_meta(cid)).get(said)
            if value is not None:
                return self._try_set_affection(room, cid, str(value))
        args = affection.parse_cheat(said)
        if args is None:
            return False
        if len(args) == 1 and room.kind == "private" and room.members:
            return self._try_set_affection(room, room.members[0], args[0])
        if len(args) == 2:
            char = self.registry.resolve(args[0])
            if char is not None and char.character_id in room.members:
                return self._try_set_affection(room, char.character_id, args[1])
        errors.minor("M040", "router", "affection_cheat", room.room_id, "usage:/affection [キャラ] <値>")
        return None

    def _try_set_affection(self, room: Room, char_id: str, raw: str) -> Optional[dict[str, Any]]:
        try:
            return self.set_affection(char_id, raw)
        except ValueError as exc:
            errors.minor("M040", "router", "affection_cheat", room.room_id, str(exc))
            return None

    def set_affection(self, char_id: str, raw: str) -> dict[str, Any]:
        """好感度を直接書き換える（裏コード）。段階の無いキャラは ValueError。"""
        char = self.registry.get(char_id)
        if char is None:
            raise ValueError(f"not_found:{char_id}")
        lvls = affection.levels(char.meta, self._template_meta(char_id))
        if not lvls:
            raise ValueError(f"no_affection_levels:{char_id}")
        state = memory.load_state(char)
        res = affection.set_affection(state, lvls, raw)
        memory.save_state(char, state)
        self.emit("character.affection", {"character_id": char_id, **res})
        return res

    def set_affection_enabled(self, char_id: str, on: bool) -> dict[str, Any]:
        """キャラごとの好感度の段階の ON/OFF（character.json の affection.enabled）。数値や段階は消さない。

        初めて ON にしたキャラ（段階を書いていない Claude など）は、affection を affection.initial から始める。
        """
        root = self.paths.characters / char_id
        if not re.match(r"^[A-Za-z0-9_-]+$", char_id) or not (root / "character.json").is_file():
            raise ValueError(f"not_found:{char_id}")
        tmpl = self._template_meta(char_id)
        meta = affection.write_enabled(root, tmpl, on)
        live = self.registry.get(char_id)
        if live is not None:
            live.meta["affection"] = meta["affection"]
        if on and live is not None:
            state = memory.load_state(live)
            if "affection_since" not in state:  # 有効化していないキャラは、最初に話しかけた時に始まる
                affection.start(state, meta, tmpl)
                memory.save_state(live, state)
        self.emit("character.updated", {"character_id": char_id, "affection": bool(on)})
        return {"affection": bool(on)}

    async def set_char_models(self, char_id: str, chat: dict[str, Any],
                              work: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """キャラの Chat / Work のモデル（と API）を変える。work が None なら Work も Chat と同じ。

        character.json の provider に書く：adapter / model_chat（Chat）と、違う時だけ adapter_work / model_work。
        今あるセッションは閉じて、次の発言から新しいモデルで作り直す（画面の会話は続く）。
        """
        root = self.paths.characters / char_id
        if not re.match(r"^[A-Za-z0-9_-]+$", char_id) or not (root / "character.json").is_file():
            raise ValueError(f"not_found:{char_id}")
        enabled = list(self.settings.get("adapters.enabled", []))

        def check(slot: dict[str, Any], name: str) -> tuple[str, str]:
            a, m = str(slot.get("adapter") or ""), str(slot.get("model") or "").strip()
            if a not in enabled:
                raise ValueError(f"{name}: 使えない API: {a}")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}", m):
                raise ValueError(f"{name}: モデルIDがおかしい: {m}")
            return a, m

        ca, cm = check(chat or {}, "chat")
        wa, wm = check(work, "work") if work else (ca, cm)
        f = root / "character.json"
        meta = json.loads(f.read_text(encoding="utf-8"))
        prov = dict(meta.get("provider") or {})
        prov.pop("adapter_chat", None)
        prov["adapter"], prov["model_chat"] = ca, cm
        if (wa, wm) == (ca, cm):
            prov.pop("model_work", None)
            prov.pop("adapter_work", None)
        else:
            prov["model_work"] = wm
            if wa == ca:
                prov.pop("adapter_work", None)
            else:
                prov["adapter_work"] = wa
        meta["provider"] = prov
        f.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        live = self.registry.get(char_id)
        if live is not None:
            live.meta["provider"] = prov
            await self.drop_sessions(char_id)
        res = {"adapter_chat": ca, "model_chat": cm, "adapter_work": wa, "model_work": wm}
        self.emit("character.updated", {"character_id": char_id, **res})
        return res
