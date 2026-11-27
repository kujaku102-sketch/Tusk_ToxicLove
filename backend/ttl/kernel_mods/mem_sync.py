"""カーネルのモジュール：記憶の裏の git（memgit.py）と同期先（memtargets.py、キャラ・グループごと）。"""

from __future__ import annotations

import asyncio
import json
import re
from typing import TYPE_CHECKING, Any, Optional

from .. import errors
from ..characters import Character

if TYPE_CHECKING:
    from ..kernel import Kernel


def res_is_target(kernel: "Kernel", scope: str, key: str) -> bool:
    try:
        return kernel.memory_target(scope, key) is not None
    except errors.TTLError:
        return False


class MemorySyncOps:
    """記憶の commit・ぶつかり・同期先との合わせ。self は Kernel。"""

    # ------------------------------------------------------------------ 記憶の裏の git（memgit.py）

    def memory_git_on(self, char: Character) -> bool:
        """そのキャラの裏の git を回すか。character.json の memory_git（既定 ON）と、git が入っているか。"""
        from .. import memgit

        if not memgit.is_on(char.meta):
            return False
        if not memgit.available():
            if not self._git_missing_noted:
                self._git_missing_noted = True
                errors.minor("M229", "memgit", "check", char.character_id, "git_not_installed")
            return False
        return True

    async def memory_commit(self, char: Character, message: str, *, skip_state_only: bool = False) -> bool:
        if not self.memory_git_on(char):
            return False
        from .. import memgit

        def run() -> bool:
            memgit.ensure_repo(char.root)
            return memgit.commit(char.root, message, skip_state_only=skip_state_only)

        return await asyncio.to_thread(run)

    def memory_conflicts(self) -> list[dict[str, Any]]:
        """別の端末と両方で変わっていた記憶（画面で直せる、memgit.conflicts）。キャラごとに並べる。"""
        from .. import memgit, memsync

        out = []
        for root in memsync.char_roots(self.paths.characters, include_off=True):
            if memgit.is_repo(root):
                out += [{"character_id": root.name, **x} for x in memgit.conflicts(root)]
        return out

    def emit_memory_conflicts(self) -> None:
        self.emit("memory.conflicts", {"count": len(self.memory_conflicts())})

    # ------------------------------------------------------------------ 記憶の同期先（memtargets.py、キャラ・グループごと）

    def memory_sync_status(self) -> dict[str, Any]:
        from .. import memtargets

        chars = sorted(p.name for p in self.paths.characters.iterdir()
                       if (p / "character.json").is_file()) if self.paths.characters.is_dir() else []
        groups = [{"room_id": r.room_id, "display_name": r.display_name, "members": r.members}
                  for r in self.rooms.list() if r.kind == "group"]
        st = memtargets.status(self.paths.user_data, self.paths.runtime, chars, groups,
                               legacy_remote=self.settings.get("memory.remote"))
        from .. import memgit

        for row in st["chars"]:  # 裏の git（手元の履歴）の ON/OFF も並べる
            try:
                meta = json.loads((self.paths.characters / row["character_id"] / "character.json")
                                  .read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = {}
            row["on"] = memgit.is_on(meta)
        st["git"] = memgit.available()
        return st

    def memory_target(self, scope: str, key: str) -> Optional[dict[str, Any]]:
        from .. import memtargets

        return memtargets.get_target(self.paths.user_data, scope, key)

    async def memory_target_sync(self, scope: str, key: str, message: Optional[str] = None) -> dict[str, Any]:
        """1件（キャラかグループ）を、その送り先と合わせる。送り先が無ければ {"result": "local"}。"""
        from .. import memtargets

        if self._memsync_lock is None:
            self._memsync_lock = asyncio.Lock()
        async with self._memsync_lock:
            try:
                if scope == "character":
                    root = self.paths.characters / key
                    if not re.match(r"^[A-Za-z0-9_-]+$", key) or not (root / "character.json").is_file():
                        raise ValueError(f"not_found:{key}")
                    res = await asyncio.to_thread(memtargets.sync_character, self.paths.user_data, root,
                                                  message=message)
                    if res.get("pulled"):
                        self.drop_pipes(key)  # しおりの索引などを数え直す
                        char = self.registry.get(key)
                        if char is not None:
                            await self.memory_commit(char, "memory(sync): 同期先から取り込んだ")
                else:
                    room = self.rooms.get(key)
                    if room is None or room.kind != "group":
                        raise ValueError(f"room_not_found:{key}")
                    res = await asyncio.to_thread(memtargets.sync_group, self.paths.user_data, self.paths.rooms,
                                                  key, message=message)
                    if res.get("pulled"):
                        self.rooms._history.pop(key, None)  # 会話を読み直させる
                        self.rooms._dropped.pop(key, None)
                        if "room.json" in res["pulled"]:
                            self.rooms.load(list(self.registry))
                        room = self.rooms.get(key)
                        if room is not None:
                            self.emit("room.updated", room.to_json())
            except errors.TTLError as exc:
                exc.record()
                if res_is_target(self, scope, key):
                    memtargets.record(self.paths.runtime, scope, key, None, exc.reason)
                raise
            if res.get("result") != "local":
                memtargets.record(self.paths.runtime, scope, key, res)
            return res

    async def memory_sync_all(self) -> dict[str, Any]:
        """送り先のあるキャラとグループを全部。1件こけても残りは続けて、最後に F222。"""
        from .. import memtargets

        data = memtargets.load_config(self.paths.user_data)
        out: dict[str, Any] = {"characters": {}, "groups": {}}
        failed: list[str] = []
        jobs = [("character", k) for k in data["characters"]] + \
               [("group", k) for k in data["groups"] if getattr(self.rooms.get(k), "kind", None) == "group"]
        for scope, key in jobs:
            try:
                out["characters" if scope == "character" else "groups"][key] = \
                    await self.memory_target_sync(scope, key, "memory(manual): 同期")
            except (errors.TTLError, ValueError) as exc:
                failed.append(f"{key}:{getattr(exc, 'reason', exc)}")
        if failed:
            raise errors.TTLError("F222", "memtargets", "sync", ";".join(failed)[:300])
        return out

    async def memory_git_tick(self) -> list[str]:
        """見回り：話し中でなければ、変わった記憶を commit する（state.json だけの変化は待つ）。"""
        if self.runs:
            return []
        out = []
        for char in list(self.registry):
            try:
                if await self.memory_commit(char, "memory(auto): 見回り", skip_state_only=True):
                    out.append(char.character_id)
            except errors.TTLError as exc:
                exc.record()
        return out
