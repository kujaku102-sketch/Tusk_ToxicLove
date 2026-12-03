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
                errors.minor("M629", "memgit", "check", char.character_id, "git_not_installed")
            return False
        return True

    async def memory_commit(self, char: Character, message: str, *, skip_state_only: bool = False) -> bool:
        if not self.modules.is_enabled("memory_sync") or not self.memory_git_on(char):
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
        if not self.modules.is_enabled("memory_sync"):
            return None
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
                                                  message=message, runtime=self.paths.runtime)
                    if res.get("pulled"):
                        self.drop_pipes(key)  # しおりの索引などを数え直す
                        char = self.registry.get(key)
                        if char is not None:
                            await self.memory_commit(char, "memory(sync): 同期先から取り込んだ")
                    if res.get("conflicts"):
                        self.emit_memory_conflicts()
                else:
                    room = self.rooms.get(key)
                    if room is None or room.kind != "group":
                        raise ValueError(f"room_not_found:{key}")
                    res = await asyncio.to_thread(memtargets.sync_group, self.paths.user_data, self.paths.rooms,
                                                  key, message=message, runtime=self.paths.runtime)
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
        """送り先のあるキャラとグループを全部。1件こけても残りは続けて、最後に F622。"""
        from .. import memtargets

        data = memtargets.load_config(self.paths.user_data)
        out: dict[str, Any] = {"characters": {}, "groups": {}}
        failed: list[str] = []
        jobs = [("character", k) for k, v in data["characters"].items() if isinstance(v, dict) and v.get("provider")] + \
               [("group", k) for k, v in data["groups"].items()
                if isinstance(v, dict) and v.get("provider") and getattr(self.rooms.get(k), "kind", None) == "group"]
        for scope, key in jobs:
            try:
                out["characters" if scope == "character" else "groups"][key] = \
                    await self.memory_target_sync(scope, key, "memory(manual): 同期")
            except (errors.TTLError, ValueError) as exc:
                failed.append(f"{key}:{getattr(exc, 'reason', exc)}")
        if failed:
            raise errors.TTLError("F622", "memtargets", "sync", ";".join(failed)[:300])
        return out

    # ------------------------------------------------------------------ 取り込み（起動時・文脈を組む前・見回り）

    def _pull_due(self, cid: str, now: float) -> bool:
        gap = float(self.settings.get("memory.pull_interval_sec", 600))
        return gap > 0 and now - self._mem_pulled.get(cid, 0.0) >= gap

    async def memory_pull(self, char_id: str, *, wait: Optional[float] = None, force: bool = False) -> Optional[dict[str, Any]]:
        """そのキャラに同期先があれば、別の端末で育った分を取り込む（手元の変更も一緒に送る）。

        memory.pull_interval_sec（既定 600 秒）に1回まで。wait 秒で返事が無ければ待たずに戻る（同期は裏で続く）。
        送れない・繋がらない時は記録して、会話は止めない。
        """
        import time as _time

        now = _time.time()
        if not force and not self._pull_due(char_id, now):
            return None
        if not res_is_target(self, "character", char_id):
            return None
        self._mem_pulled[char_id] = now
        task = self._mem_pull_tasks.get(char_id)
        if task is None or task.done():
            task = asyncio.ensure_future(self._memory_pull_one(char_id))
            self._mem_pull_tasks[char_id] = task
        if wait is None:
            return await task
        try:
            return await asyncio.wait_for(asyncio.shield(task), timeout=wait)
        except asyncio.TimeoutError:
            errors.minor("M633", "memtargets", "pull", char_id, f"slow>{wait}s")
            return None

    async def _memory_pull_one(self, char_id: str) -> Optional[dict[str, Any]]:
        try:
            res = await self.memory_target_sync("character", char_id, "memory(pull): 取り込み")
        except errors.TTLError as exc:
            if not self._mem_pull_noted.get(char_id):
                self._mem_pull_noted[char_id] = True  # 繋がらない間、話すたびに出さない
                self.notice(exc.marker)
            return None
        except ValueError:
            return None
        self._mem_pull_noted.pop(char_id, None)
        if res.get("pulled"):  # 取り込んだ記憶で文脈を組み直す（今動いている部屋の分は触らない）
            for rid in {k[0] for k in self.sessions if k[1] == char_id} - set(self.runs):
                await self.drop_sessions(char_id, rid)
        return res

    async def memory_pull_startup(self) -> None:
        """起動時：同期先のあるキャラとグループを全部取り込む。会話が始まるより先に。"""
        from .. import memtargets

        try:
            data = memtargets.load_config(self.paths.user_data)
        except errors.TTLError as exc:
            exc.record()
            self.notice(exc.marker)
            return
        for cid, entry in list(data["characters"].items()):
            if self.registry.get(cid) is None:
                continue
            if isinstance(entry, dict) and entry.get("provider"):
                await self.memory_pull(cid, force=True)
            ps = entry.get("persona_sync") if isinstance(entry, dict) else None
            if isinstance(ps, dict) and str(ps.get("mode") or "off") in ("pull", "bidirectional"):
                try:
                    await self.persona_sync_run(cid, mode_override="pull")
                except errors.TTLError as exc:
                    self.notice(exc.marker)
                except ValueError:
                    pass
        for rid in list(data["groups"]):
            if getattr(self.rooms.get(rid), "kind", None) != "group" or not res_is_target(self, "group", rid):
                continue
            try:
                await self.memory_target_sync("group", rid, "memory(pull): 起動時の取り込み")
            except errors.TTLError as exc:
                self.notice(exc.marker)
            except ValueError:
                pass

    # ------------------------------------------------------------------ ペルソナ同期（記憶同期と独立）

    def persona_sync_config(self, char_id: str) -> dict[str, Any]:
        from .. import memtargets

        return memtargets.get_persona_sync_config(self.paths.user_data, char_id)

    def set_persona_sync_config(self, char_id: str, cfg: dict[str, Any]) -> dict[str, Any]:
        from .. import memtargets, persona_ops

        persona_ops.char_root(self.paths, char_id)
        out = memtargets.set_persona_sync_config(self.paths.user_data, char_id, cfg)
        self.emit("memory.targets", {"scope": "persona", "id": char_id})
        return out

    async def persona_sync_run(self, char_id: str, *, mode_override: Optional[str] = None) -> dict[str, Any]:
        from .. import memtargets, persona_ops

        root = persona_ops.char_root(self.paths, char_id)
        if self._memsync_lock is None:
            self._memsync_lock = asyncio.Lock()
        async with self._memsync_lock:
            try:
                res = await asyncio.to_thread(
                    memtargets.sync_persona,
                    self.paths.user_data,
                    root,
                    runtime=self.paths.runtime,
                    mode_override=mode_override,
                )
            except errors.TTLError as exc:
                exc.record()
                memtargets.record(self.paths.runtime, "persona", char_id, None, exc.reason)
                raise
            if res.get("pulled"):
                after = await persona_ops.apply_after_edit(self, char_id, "persona(sync): 取り込み")
                res["eval"] = after.get("eval")
            if res.get("conflicts"):
                self.emit_memory_conflicts()
            return res

    async def memory_pull_tick(self) -> list[str]:
        """見回り：話し中でなければ、間隔の過ぎたキャラを取り込む。"""
        if self.runs:
            return []
        out = []
        for char in list(self.registry):
            if await self.memory_pull(char.character_id):
                out.append(char.character_id)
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
