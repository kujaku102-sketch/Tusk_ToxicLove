"""機能モジュール：自律行動（Heartbeat・リマインダー・OS 通知）。"""

from __future__ import annotations

import asyncio
import time
from dataclasses import asdict
from typing import Any, Callable, Optional

from .. import errors
from ..adapters import ToolSpec
from ..tools import ToolError

AUTONOMY_SPECS: list[ToolSpec] = [
    ToolSpec(
        "set_reminder",
        "指定した時刻に自分からユーザーへ話しかける約束を予約する。"
        "「5分後に教えて」「明日の朝9時に起こして」など、ユーザーに頼まれた時に使う。",
        {
            "type": "object",
            "properties": {
                "at": {"type": "string", "description": "いつ話すか（例: 2026-11-20 09:00 / 09:00 / +30m / +2h）"},
                "text": {"type": "string", "description": "その時刻に伝える用件（短く）"},
            },
            "required": ["at", "text"],
        },
    ),
]


def _t_set_reminder(tb: Any, at: str, text: str) -> str:
    from ..reminders import parse_when

    if tb.ctx.reminders is None:
        raise ToolError("リマインダーは設定で切ってある")
    try:
        when = parse_when(at)
        r = tb.ctx.reminders.add(tb.ctx.character.character_id, tb.ctx.room_id, when, text)
    except ValueError as exc:
        raise ToolError(str(exc))
    if r.os_scheduled:
        return f"{r.at_text()} に話しかける（id={r.reminder_id}）。TTL を閉じていても OS の通知で届く。"
    return f"{r.at_text()} に話しかける（id={r.reminder_id}）。TTL が動いている間だけ届く。"


class AutonomyModule:
    module_id = "autonomy"

    def __init__(self) -> None:
        self._task: Optional[asyncio.Task] = None

    def attach(self, kernel: Any) -> None:
        from ..os_notify import Notifier
        from ..reminders import ReminderStore

        if getattr(kernel, "notifier", None) is None:
            kernel.notifier = Notifier(
                kernel.paths.user_data, kernel.paths.workspace, kernel.paths.templates,
                enabled=lambda: bool(kernel.settings.get("reminders.os_notify", True)),
            )
        if getattr(kernel, "reminders", None) is None:
            kernel.reminders = ReminderStore(kernel.paths.user_data / "reminders.json", kernel.notifier)

    def detach(self, kernel: Any) -> None:
        kernel.reminders = None
        kernel.notifier = None

    async def start(self, kernel: Any) -> None:
        if kernel.settings.get("reminders.enabled", True) and getattr(kernel, "reminders", None) is not None:
            try:
                await asyncio.to_thread(kernel.reminders.schedule_missing)
            except Exception as exc:
                errors.minor("M321", "kernel", "reminder_sync", "-", repr(exc))
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop(kernel))

    async def stop(self, _kernel: Any) -> None:
        if self._task is not None:
            self._task.cancel()
            self._task = None

    async def _loop(self, kernel: Any) -> None:
        last_hb = time.time()
        while True:
            step = max(5.0, float(kernel.settings.get("reminders.check_interval_sec", 20) or 20))
            await asyncio.sleep(step)
            now = time.time()
            if kernel.settings.get("reminders.enabled", True):
                try:
                    await kernel.fire_due_reminders()
                except Exception as exc:
                    errors.minor("M000", "autonomy", "reminder_timer", "-", repr(exc))
            if now - last_hb >= float(kernel.settings.get("heartbeat.tick_sec", 60)):
                dt, last_hb = now - last_hb, now
                try:
                    await kernel.heartbeat_tick(dt=dt)
                except Exception as exc:
                    errors.minor("M000", "autonomy", "heartbeat", "-", repr(exc))

    def commands(self) -> dict[str, Callable[..., Any]]:
        def set_hb(k, a):
            from ..heartbeat import LIMIT_KEYS

            on = a.get("enabled")
            values = {key: a[key] for key in LIMIT_KEYS if key in a}
            return k.set_heartbeat(
                a["character_id"],
                enabled=None if on is None else bool(on),
                preset=a.get("preset"),
                values=values or None,
            )

        return {
            "reminder.list": lambda k, a: [asdict(r) for r in k.reminders.list(a.get("character_id"))],
            "reminder.cancel": lambda k, a: {"cancelled": k.reminders.cancel(a["reminder_id"])},
            "character.heartbeat": set_hb,
        }

    def tool_specs(self, tb: Any) -> list[ToolSpec]:
        return list(AUTONOMY_SPECS) if tb.ctx.reminders is not None else []

    def tool_handler(self, tb: Any, name: str) -> Optional[Callable[..., Any]]:
        if name == "set_reminder":
            return lambda **kw: _t_set_reminder(tb, **kw)
        return None


def create_module() -> AutonomyModule:
    return AutonomyModule()
