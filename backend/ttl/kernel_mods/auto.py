"""カーネルのモジュール：自分から動くもの（Heartbeat・リマインダー・蒸留・トークンの上限）。"""

from __future__ import annotations

import asyncio
import importlib
import json
import random
import re
import time
from pathlib import Path
from typing import Any, Optional

from .. import errors, memory
from ..characters import Character


class AutoOps:
    """時計（kernel.Kernel._clock_loop）から呼ばれる見回りと、蒸留の入口。self は Kernel。"""

    def heartbeat_rule(self, char: Character, hb: Any = None, forced: Optional[set[str]] = None) -> dict[str, Any]:
        """そのキャラの Heartbeat のルール（既定値 → preset → character.json、無ければ配布テンプレート）。"""
        hb = hb or importlib.import_module("ttl.heartbeat")
        if forced is None:
            forced = set(self.settings.get("heartbeat.characters", []) or [])
        # heartbeat は毎回 character.json から読み直す（ttl heartbeat で切り替えたのが、動いているカーネルにもすぐ効く）
        meta = char.meta
        try:
            fresh = json.loads((char.root / "character.json").read_text(encoding="utf-8"))
            meta = {**char.meta, "heartbeat": fresh.get("heartbeat")} if fresh.get("heartbeat") is not None \
                else {k: v for k, v in char.meta.items() if k != "heartbeat"}
        except (OSError, ValueError):  # 読めなければ手元の値で続ける
            pass
        return hb.rule_for(meta, char.character_id in forced, self._template_meta(char.character_id),
                           self.settings.get("heartbeat.limits") or {})

    def _heartbeat_brief(self, char: Character) -> dict[str, Any]:
        return self._brief(self.heartbeat_rule(char))

    @staticmethod
    def _brief(rule: dict[str, Any]) -> dict[str, Any]:
        from ..heartbeat import LIMIT_KEYS

        return {"enabled": bool(rule.get("enabled")), "preset": rule.get("preset"),
                **{k: rule.get(k) for k in LIMIT_KEYS}}

    def set_heartbeat(self, char_id: str, *, enabled: Optional[bool] = None, preset: Optional[str] = None,
                      values: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """キャラごとの Heartbeat の ON/OFF と性格（character.json の heartbeat）を変える。"""
        hb = importlib.import_module("ttl.heartbeat")
        root = self.paths.characters / char_id
        if not re.match(r"^[A-Za-z0-9_-]+$", char_id) or not (root / "character.json").is_file():
            raise ValueError(f"not_found:{char_id}")
        tmpl = self._template_meta(char_id)
        meta = hb.write_setting(root, tmpl, enabled=enabled, preset=preset, values=values)
        live = self.registry.get(char_id)
        if live is not None:
            live.meta["heartbeat"] = meta["heartbeat"]
        rule = hb.rule_for(meta, char_id in set(self.settings.get("heartbeat.characters", []) or []), tmpl,
                           self.settings.get("heartbeat.limits") or {})
        brief = self._brief(rule)
        self.emit("character.updated", {"character_id": char_id, "heartbeat": brief})
        return brief

    async def heartbeat_tick(self, now: Optional[float] = None, dt: Optional[float] = None,
                             rng: Optional[random.Random] = None) -> list[str]:
        """有効なキャラの state を進めて、鳴るキャラがいたら個チャで1回話してもらう（API を叩くのはその時だけ）。

        割り込み禁止：どこかの部屋が話し中、またはユーザーが直近 recent_input_guard_sec 以内に打っていたら鳴らさない。
        同時発火防止：1 Tick で鳴るのは1人だけ。誰かが鳴ったら global_cooldown_sec は誰も鳴らさない。
        """
        if not self.modules.is_enabled("autonomy") or not self.settings.get("heartbeat.enabled", True) or self.auto_over_limit("heartbeat"):
            return []
        hb = importlib.import_module("ttl.heartbeat")  # 呼ばれた時だけ読み込む
        now = now or time.time()
        dt = float(dt if dt is not None else self.settings.get("heartbeat.tick_sec", 60))
        rng = rng or random.Random()
        held = bool(self.runs) or now - self.last_user_input < float(
            self.settings.get("heartbeat.recent_input_guard_sec", 180))
        cooling = now - self._last_ping_at < float(self.settings.get("heartbeat.global_cooldown_sec", 300))
        forced = set(self.settings.get("heartbeat.characters", []) or [])

        chars = list(self.registry)
        rng.shuffle(chars)  # 毎回同じキャラが先に鳴らないように
        fired: list[str] = []
        for char in chars:
            rule = self.heartbeat_rule(char, hb, forced)
            room = self.rooms.get(f"dm:{char.character_id}")
            if not rule.get("enabled") or room is None:
                continue
            state = memory.load_state(char)
            v = hb.evaluate(rule, state, now, dt, rng, target=str(state.get("active_target_person") or ""))
            if v.fire and (held or cooling or fired):
                v.fire = False  # 保留。boredom はそのまま高いので、ガードが外れた次の Tick で鳴りやすい
            hb.apply_mode(state, v.mode, char.emotion_modes)  # 不安が高い時は、鳴かなくてもモードは寄せる（たすこと同じ）
            recall = None
            if v.fire:
                hb.mark_fired(state, v, now)
                # 中立ハブのシード（サバスちゃんが拾ってきた最近のネタ）を先に。無ければ自分の思い出
                recall = (
                    self.hub_seed_for(char, state, rng=rng, mode=v.mode, exclude_recent_room=room.room_id)
                    if self.modules.is_enabled("neutral_hub")
                    else None
                ) or hb.pick_recall_snippet(
                    char.root,
                    state,
                    rule=rule,
                    mode=v.mode,
                    rng=rng,
                    private_unlocked=bool(state.get("private_mode_unlocked")),
                    target=str(state.get("active_target_person") or ""),
                )
            memory.save_state(char, state)
            if not v.fire:
                continue
            self._last_ping_at = now
            self.emit("heartbeat.fired", {"character_id": char.character_id, "room_id": room.room_id,
                                          "ping": v.ping, "prob": round(v.prob, 4), "dice": v.dice,
                                          "mode": v.mode, "recall": recall["id"] if recall else None})
            await self.post(room.room_id, hb.ping_text(v, recall=recall), kind="heartbeat", target=char.character_id,
                            name="heartbeat")
            fired.append(char.character_id)
        return fired

    async def fire_due_reminders(self, now: Optional[float] = None) -> list[str]:
        """時刻が来たリマインダーを、そのキャラに話してもらう。話し中のルームは次の見回りで。"""
        if getattr(self, "reminders", None) is None:
            return []
        now = now or time.time()
        fired = []
        for r in self.reminders.pop_due(now, busy=set(self.runs)):
            char = self.registry.get(r.character_id)
            room = self.rooms.get(r.room_id)
            if char is None or room is None or char.character_id not in room.members:
                errors.minor("M040", "kernel", "reminder", r.reminder_id, "character_or_room_gone")
                self.notifier.unschedule(r.reminder_id)
                continue
            late = now - r.at > max(120.0, 3 * float(self.settings.get("reminders.check_interval_sec", 20)))
            # OS の通知：予約がもう出していればそのまま、まだならここで出す（TTL が動いている時も画面の外で気づけるように）
            os_shown = await asyncio.to_thread(self.notifier.fired, r, now)
            note = f"（リマインダーの時間：{r.text}）"
            if late:
                errors.minor("M320", "kernel", "reminder", r.reminder_id, f"late_sec={int(now - r.at)}")
                note = (f"（リマインダー：{r.text}。{r.at_text()} の予定だったけど、TTL が止まっていて遅れた"
                        + ("。時刻には OS の通知で知らせてある）" if os_shown else "）"))
            self.emit("reminder.fired", {"reminder_id": r.reminder_id, "room_id": r.room_id,
                                         "character_id": r.character_id, "text": r.text, "late": late,
                                         "os_notified": os_shown})
            await self.post(r.room_id, note, kind="reminder", target=char.character_id, name="リマインダー")
            fired.append(r.reminder_id)
        return fired

    # ------------------------------------------------------------------ 蒸留

    async def run_distill(self, char: Character, room_id: Optional[str] = None, *, reason: str = "manual",
                          archive_on_fail: bool = False) -> bool:
        """archive_on_fail：蒸留できなかったら手元メモの未蒸留分を sessions/archive/ へ退避して空に戻す。
        全メモが閾値を超えた時に使う（キーが無い・落ちている間に手元メモが膨らみ続けて、毎ターン蒸留し直すのを止める）。"""
        distill = importlib.import_module("ttl.distill")  # 呼ばれた時だけ読み込む
        rooms = [room_id] if room_id else memory.all_room_ids_with_buffer(char)
        done = False
        async with self._distill_lock:
            for rid in rooms:
                self.emit("distill.start", {"character_id": char.character_id, "room_id": rid, "reason": reason})
                try:
                    path = await distill.distill(self, char, rid, reason=reason)
                except Exception as exc:
                    if not isinstance(exc, errors.TTLError):  # 想定外も蒸留の失敗として同じ扱いに
                        exc = errors.TTLError("F221", "distill", "run", f"{type(exc).__name__}:{str(exc)[:160]}")
                    exc.record()
                    self.notice(exc.marker)
                    archived = self._archive_scratchpad(char, rid) if archive_on_fail else None
                    self.emit("distill.end", {"character_id": char.character_id, "room_id": rid, "ok": False,
                                              "archived": str(archived) if archived else None})
                    continue
                done = done or path is not None
                if path is not None:
                    self.work_sticky.pop(rid, None)  # auto 部屋の作業モデル引き継ぎは蒸留で戻す
                self.emit("distill.end", {"character_id": char.character_id, "room_id": rid, "ok": True,
                                          "diary": str(path) if path else None})
        return done

    def _archive_scratchpad(self, char: Character, room_id: str) -> Optional[Path]:
        try:
            path = memory.archive_scratchpad(char, room_id)
        except OSError as exc:
            errors.minor("M227", "memory", "archive", f"{char.character_id}@{room_id}", str(exc))
            return None
        if path is not None:
            errors.minor("M226", "memory", "archive", f"{char.character_id}@{room_id}",
                         path.relative_to(char.root).as_posix())
            self.drop_pipes(char.character_id)  # turn 番号を数え直させる
        return path

    def auto_over_limit(self, what: str) -> bool:
        """今日のトークンが limits.auto_daily_tokens を超えていたら、自分から動くもの（Heartbeat・放置の蒸留）を止める。"""
        from .. import usage_log

        cap = int(self.settings.get("limits.auto_daily_tokens", 0) or 0)
        used = usage_log.today_tokens()
        if not cap or used < cap:
            return False
        day = time.strftime("%Y-%m-%d")
        if self._limit_noted != day:
            self._limit_noted = day
            errors.minor("M206", "kernel", what, "-", f"today={used} cap={cap}")
            self.notice(f"今日のトークンが自動の上限（{cap:,}）を超えたので、Heartbeat と放置の蒸留を明日まで止める")
        return True

    def check_daily_limit(self) -> None:
        """limits.daily_tokens（0 で無し）を超えていたら発言を受けない（F204）。"""
        from .. import usage_log

        cap = int(self.settings.get("limits.daily_tokens", 0) or 0)
        used = usage_log.today_tokens()
        if cap and used >= cap:
            raise errors.TTLError("F204", "router", "post", f"today={used} cap={cap}")

    async def check_idle_distill(self, now: Optional[float] = None) -> list[str]:
        if self.auto_over_limit("distill_timer"):
            return []
        now = now or time.time()
        hours = float(self.settings.get("distill.idle_hours", 24))
        out = []
        for char in list(self.registry):
            state = memory.load_state(char)
            last = float(state.get("last_distill_time") or 0)
            if not last:
                # まだ一度も蒸留していない時は、手元メモが作られた時点から数える
                rooms = memory.all_room_ids_with_buffer(char)
                if not rooms:
                    continue
                files = [memory.scratchpad_path(char, r) for r in rooms]
                files += [a for r in rooms for a in memory.pending_archives(char, r)]
                mtimes = []
                for f in files:
                    try:
                        mtimes.append(f.stat().st_mtime)
                    except OSError:  # 見ている間に消えた（蒸留・退避が先に片付けた）
                        continue
                if not mtimes:
                    continue
                last = min(mtimes)
            if now - last < hours * 3600 or not memory.all_room_ids_with_buffer(char):
                continue
            if any(rid in self.runs for rid in memory.all_room_ids_with_buffer(char)):
                continue
            errors.minor("M220", "distill", "schedule", char.character_id, f"idle_hours={hours}")
            if await self.run_distill(char, reason="idle"):
                out.append(char.character_id)
        return out
