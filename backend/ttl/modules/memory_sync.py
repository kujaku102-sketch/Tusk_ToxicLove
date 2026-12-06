"""機能モジュール：記憶同期（GitHub / Google Drive 同期・マージ解決・裏 Git・定期クロック）。"""

from __future__ import annotations

import asyncio
import re
from typing import Any, Callable, Optional

from .. import errors


def _char_root(kernel: Any, cid: str):
    root = kernel.paths.characters / cid
    if not re.match(r"^[A-Za-z0-9_-]+$", cid) or not (root / "character.json").is_file():
        raise ValueError(f"not_found:{cid}")
    return root


async def _memory_git(kernel: Any, cid: str, on: bool) -> dict[str, Any]:
    from .. import memgit

    root = _char_root(kernel, cid)
    meta = memgit.set_on(root, on)
    live = kernel.registry.get(cid)
    if live is not None:
        live.meta["memory_git"] = meta["memory_git"]
    ready = False
    if on and memgit.available():
        await asyncio.to_thread(memgit.ensure_repo, root)
        ready = True
    kernel.emit("character.updated", {"character_id": cid, "memory_git": on})
    return {"memory_git": on, "ready": ready or memgit.is_repo(root)}


def _scope_key(kernel: Any, args: dict[str, Any]) -> tuple[str, str]:
    scope, key = str(args.get("scope") or ""), str(args.get("id") or "")
    if scope == "character":
        _char_root(kernel, key)
    elif scope == "group":
        room = kernel.rooms.get(key)
        if room is None or room.kind != "group":
            raise ValueError(f"room_not_found:{key}")
    else:
        raise ValueError(f"scope は character / group: {scope}")
    return scope, key


async def _memory_target_check(kernel: Any, args: dict[str, Any]) -> dict[str, Any]:
    """URL を貼った時：紐づける前の確認（届くか・向こうに何件あるか）。保存しない。"""
    from .. import memtargets

    scope, key = _scope_key(kernel, args)
    target = args.get("target") or {"url": str(args.get("url") or "")}
    try:
        return await asyncio.to_thread(memtargets.preview, kernel.paths.user_data, scope, key, dict(target))
    except errors.TTLError as exc:
        exc.record()
        return {"error": exc.reason}


async def _memory_target(kernel: Any, args: dict[str, Any]) -> dict[str, Any]:
    from .. import memtargets

    scope, key = _scope_key(kernel, args)
    target = args.get("target")
    if not target:
        await asyncio.to_thread(memtargets.set_target, kernel.paths.user_data, scope, key, None)
        memtargets.forget_state(kernel.paths.runtime, scope, key)
        memtargets.save_base(kernel.paths.runtime, scope, key, None, None)
        kernel.emit("memory.targets", {"scope": scope, "id": key})
        return {"target": None, "result": "local"}
    t = memtargets.normalize(dict(target), kernel.paths.user_data)
    if t["provider"] in ("github", "drive") or memtargets.is_folder_gdrive(t):
        await asyncio.to_thread(memtargets.make_store(t, memtargets.default_dir(t, scope, key), who=key).check)
    t = await asyncio.to_thread(memtargets.set_target, kernel.paths.user_data, scope, key, t)
    kernel.emit("memory.targets", {"scope": scope, "id": key})
    out: dict[str, Any] = {"target": t, "label": memtargets.label(t)}
    try:
        out["result"] = await kernel.memory_target_sync(scope, key, "memory(ttl): 同期先を決めた")
    except errors.TTLError as exc:
        out["error"] = exc.reason
    return out


async def _memory_resolve(kernel: Any, args: dict[str, Any]) -> dict[str, Any]:
    from .. import memgit

    cid = args["character_id"]
    root = _char_root(kernel, cid)
    text = args.get("text")
    out = await asyncio.to_thread(
        memgit.resolve, root, args["path"], pick=args.get("pick"),
        text=text if isinstance(text, str) else None,
    )
    out["synced"] = None
    if out["committed"] and kernel.memory_target("character", cid):
        try:
            r = await kernel.memory_target_sync("character", cid, "memory(fix): ぶつかりを直した")
            out["synced"] = r["result"]
        except errors.TTLError as exc:
            out["synced"] = exc.marker
    if out["committed"]:
        from .. import persona_ops

        kernel.drop_pipes(cid)
        if persona_ops.is_persona_rel(str(args.get("path") or "")):
            kernel.reload()
            await kernel.drop_sessions(cid)
            kernel.emit("character.updated", {"character_id": cid, "persona": True})
    kernel.emit_memory_conflicts()
    return out


class MemorySyncModule:
    module_id = "memory_sync"

    def __init__(self) -> None:
        self._startup_task: Optional[asyncio.Task] = None
        self._clock_task: Optional[asyncio.Task] = None

    async def start(self, kernel: Any) -> None:
        if self._startup_task is None or self._startup_task.done():
            self._startup_task = asyncio.create_task(kernel.memory_pull_startup())
            kernel._startup_pull = self._startup_task
        if self._clock_task is None or self._clock_task.done():
            self._clock_task = asyncio.create_task(self._loop(kernel))

    async def stop(self, kernel: Any) -> None:
        for t in (self._startup_task, self._clock_task):
            if t is not None and not t.done():
                t.cancel()
        self._startup_task = None
        self._clock_task = None
        kernel._startup_pull = None

    async def _loop(self, kernel: Any) -> None:
        while True:
            step = max(30.0, float(kernel.settings.get("memory.git_interval_sec", 600) or 600))
            await asyncio.sleep(step)
            for name, job in (("memory_git", kernel.memory_git_tick), ("memory_pull", kernel.memory_pull_tick)):
                try:
                    await job()
                except Exception as exc:
                    errors.minor("M000", "memory_sync", name, "-", repr(exc))

    def commands(self) -> dict[str, Callable[..., Any]]:
        async def mem_sync(k, a):
            try:
                if a.get("scope"):
                    return {"result": await k.memory_target_sync(a["scope"], str(a["id"]), "memory(manual): 同期")}
                return {"result": await k.memory_sync_all()}
            finally:
                k.emit_memory_conflicts()

        async def mem_conflict(k, a):
            from .. import memgit

            return await asyncio.to_thread(memgit.conflict, _char_root(k, a["character_id"]), a["path"])

        async def persona_sync_cfg(k, a):
            cid = str(a["character_id"])
            if "config" in a and a["config"] is not None:
                return await asyncio.to_thread(k.set_persona_sync_config, cid, dict(a["config"]))
            return await asyncio.to_thread(k.persona_sync_config, cid)

        async def persona_sync(k, a):
            return await k.persona_sync_run(str(a["character_id"]), mode_override=a.get("mode"))

        return {
            "memory.status": lambda k, _a: asyncio.to_thread(k.memory_sync_status),
            "memory.target": _memory_target,
            "memory.target_check": _memory_target_check,
            "memory.sync": mem_sync,
            "memory.conflicts": lambda k, _a: asyncio.to_thread(k.memory_conflicts),
            "memory.conflict": mem_conflict,
            "memory.resolve": _memory_resolve,
            "character.memory_git": lambda k, a: _memory_git(k, a["character_id"], bool(a.get("on"))),
            "persona.sync_config": persona_sync_cfg,
            "persona.sync": persona_sync,
        }


def create_module() -> MemorySyncModule:
    return MemorySyncModule()
