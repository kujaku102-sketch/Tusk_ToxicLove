"""set_reminder の置き場と時刻の読み取り（docs/spec/02 §5）。

リマインダーはユーザーデータの reminders.json に貯める。カーネルが動いている間、
時刻が来たらそのキャラがそのルームで話しかける。止まっていた間に過ぎた分は、
次に起動した時に「遅れて」話しかける（M720）。

notifier（os_notify.Notifier）があれば、足した時に OS のスケジューラへ予約するので、
TTL を閉じていても時刻に OS の通知が出る。取り消した時は予約も外す。
"""

from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional

MAX_AHEAD_DAYS = 366
MAX_PENDING = 50

_UNITS = {
    "s": 1, "sec": 1, "秒": 1,
    "m": 60, "min": 60, "分": 60,
    "h": 3600, "hour": 3600, "時間": 3600,
    "d": 86400, "day": 86400, "日": 86400,
}


def parse_when(text: str, now: Optional[datetime] = None) -> datetime:
    """「+30m」「30分後」「1時間半後」「21:00」「明日 8:00」「2026-11-20 09:30」を読む。ローカル時刻。"""
    now = now or datetime.now()
    s = text.strip().replace("　", " ")
    s = s.translate(str.maketrans("０１２３４５６７８９：", "0123456789:"))
    if not s:
        raise ValueError("時刻が空")

    # 相対：+30m / 30分後 / 1時間半後 / 2h30m
    rel = s.lstrip("+").removesuffix("後").removesuffix("あと").strip()
    if rel.startswith("あと"):
        rel = rel[2:].strip()
    rel = rel.replace("時間半", "時間30分")
    parts = re.findall(r"(\d+(?:\.\d+)?)\s*(秒|分|時間|日|sec|min|hour|day|[smhd])", rel)
    if parts and re.fullmatch(r"(?:\s*\d+(?:\.\d+)?\s*(?:秒|分|時間|日|sec|min|hour|day|[smhd]))+\s*", rel):
        sec = sum(float(n) * _UNITS[u] for n, u in parts)
        if sec <= 0:
            raise ValueError("0 より後の時間にして")
        return now + timedelta(seconds=sec)

    # 絶対：ISO / YYYY-MM-DD HH:MM / (今日|明日|明後日) HH:MM / HH:MM
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    day = 0
    for word, d in (("明後日", 2), ("あさって", 2), ("明日", 1), ("あした", 1), ("今日", 0), ("きょう", 0)):
        if s.startswith(word):
            day, s = d, s[len(word):].strip()
            break
    m = re.fullmatch(r"(午前|午後)?\s*(\d{1,2})(?::(\d{2})|時(?:(\d{1,2})分?|半)?)", s)
    if m:
        hour = int(m.group(2))
        minute = int(m.group(3) or m.group(4) or (30 if s.endswith("半") else 0))
        if m.group(1) == "午後" and hour < 12:
            hour += 12
        if hour > 23 or minute > 59:
            raise ValueError(f"時刻が変: {text}")
        at = (now + timedelta(days=day)).replace(hour=hour, minute=minute, second=0, microsecond=0)
        if day == 0 and at <= now:
            at += timedelta(days=1)  # 「21:00」で今が22時なら明日の21時
        return at
    raise ValueError(f"時刻が読めない: {text}（例：30分後 / 21:00 / 明日 8:00 / 2026-11-20 09:30）")


# 「30分後に言って」「8時に起こして」のような頼みごとを見つける（対話モデルが set_reminder を
# 呼ばずに「言ってあげる」とだけ返すのを防ぐため、kernel がそのメッセージで set_reminder を必ず呼ばせる）
_ASK_WHEN = re.compile(
    r"[\d０-９一二三四五六七八九十半]+\s*(?:秒|分|時間|日)\s*(?:後|ご|経った|たった)"
    r"|[\d０-９]{1,2}\s*(?:時|[:：][\d０-９]{2})"
    r"|\+\s*\d+\s*[smhd]\b"
    r"|明日の?朝|あしたの?朝"
)
_ASK_VERB = re.compile(
    r"(?:言って|いって|起こして|おこして|教えて|知らせて|リマインドして|通知して|声かけて|呼んで|思い出させて)"
    r"(?:ね|よ|な|ほしい|欲しい|くれ|ください|下さい|ちょうだい|[!！。♡〜ー~]|\s|$)"
    r"|リマインド(?:よろしく|お願い|頼む)?\s*[!！。]?\s*$"
)


def looks_like_reminder_request(text: str) -> bool:
    return bool(_ASK_WHEN.search(text) and _ASK_VERB.search(text))


@dataclass
class Reminder:
    reminder_id: str
    character_id: str
    room_id: str
    at: float  # UNIX 秒
    text: str
    created: float
    os_scheduled: bool = False  # OS のスケジューラに予約できたか（TTL を閉じていても通知が出る）

    def at_text(self) -> str:
        return datetime.fromtimestamp(self.at).strftime("%Y-%m-%d %H:%M")


class ReminderStore:
    def __init__(self, path: Path, notifier: Any = None):
        self.path = path
        self.notifier = notifier

    def _load(self) -> list[Reminder]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        out = []
        for d in data.get("reminders", []):
            try:
                out.append(Reminder(**d))
            except TypeError:
                continue
        return out

    def _save(self, items: list[Reminder]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"schema_version": 1, "reminders": [asdict(r) for r in items]},
                                  ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def list(self, character_id: Optional[str] = None) -> list[Reminder]:
        items = sorted(self._load(), key=lambda r: r.at)
        return [r for r in items if character_id is None or r.character_id == character_id]

    def add(self, character_id: str, room_id: str, at: datetime, text: str, now: Optional[float] = None) -> Reminder:
        now = now or time.time()
        ts = at.timestamp()
        if ts <= now:
            raise ValueError("もう過ぎた時刻")
        if ts - now > MAX_AHEAD_DAYS * 86400:
            raise ValueError("1年より先は覚えておけない")
        text = text.strip()
        if not text:
            raise ValueError("何のリマインダーか書いて")
        items = self._load()
        if len(items) >= MAX_PENDING:
            raise ValueError(f"リマインダーが多すぎる（{MAX_PENDING} 件まで）")
        r = Reminder(uuid.uuid4().hex[:8], character_id, room_id, ts, text[:500], now)
        if self.notifier is not None:
            r.os_scheduled = self.notifier.schedule(r)
        items.append(r)
        self._save(items)
        return r

    def schedule_missing(self, now: Optional[float] = None) -> int:
        """まだ OS に予約していない分（この機能の前に頼んだ分・前は予約に失敗した分）を予約し直す。"""
        if self.notifier is None or not self.notifier.can_schedule:
            return 0
        now = now or time.time()
        items = self._load()
        n = 0
        for r in items:
            if not r.os_scheduled and r.at > now:
                r.os_scheduled = self.notifier.schedule(r)
                n += r.os_scheduled
        if n:
            self._save(items)
        return n

    def cancel(self, reminder_id: str) -> bool:
        items = self._load()
        keep = [r for r in items if r.reminder_id != reminder_id]
        if len(keep) == len(items):
            return False
        self._save(keep)
        if self.notifier is not None:
            self.notifier.unschedule(reminder_id)
        return True

    def pop_due(self, now: Optional[float] = None, busy: Optional[set[str]] = None) -> list[Reminder]:
        """時刻が来たものを取り出す。話している最中のルームの分は次の見回りに回す。"""
        now = now or time.time()
        busy = busy or set()
        items = self._load()
        due = [r for r in items if r.at <= now and r.room_id not in busy]
        if due:
            ids = {r.reminder_id for r in due}
            self._save([r for r in items if r.reminder_id not in ids])
        return sorted(due, key=lambda r: r.at)
