"""カーネルのモジュール：中立ハブとサバスちゃん（neutral_hub.py、docs/spec/13_neutral_hub.md）。self は Kernel。

時計（kernel._clock_loop）から neutral_hub.interval_min ごとに hub_crawl を呼ぶ。Heartbeat が鳴る時は
hub_seed_for でまだ使っていないシードを1枚もらう。画面には sabbath.status（絵の種類と20字の吹き出し）を送る。
"""

from __future__ import annotations

import asyncio
import random
import time
from typing import Any, Optional

from .. import errors


class HubOps:
    _hub_lock: Optional[asyncio.Lock] = None
    _hub_last: dict[str, Any] = {}

    @property
    def hub(self) -> Any:
        store = getattr(self, "_hub_store", None)
        if store is None:
            from ..neutral_hub import HubStore

            store = self._hub_store = HubStore(self.paths.user_data / "neutral_hub")
            store.ensure()
        return store

    def hub_enabled(self) -> bool:
        return bool(self.settings.get("neutral_hub.enabled", True))

    def _sabbath(self, state: str, text: str = "", **extra: Any) -> None:
        from ..neutral_hub import LINES

        self._hub_last = {"state": state, "text": text or LINES.get(state, ""), "at": int(time.time()), **extra}
        self.emit("sabbath.status", dict(self._hub_last))

    def hub_status(self) -> dict[str, Any]:
        from ..neutral_hub import pick_adapter

        seeds = self.hub.seeds()
        st = self.hub.state()
        adapter = pick_adapter(str(self.settings.get("neutral_hub.adapter", "auto") or "auto"))
        last = dict(self._hub_last) or {"state": "sleep" if not self.hub_enabled() else "idle", "text": ""}
        if not self.hub_enabled():
            last = {"state": "sleep", "text": ""}
        return {"enabled": self.hub_enabled(), "adapter": adapter, "model": self._hub_model(adapter),
                "count": len(seeds), "last_crawl": st.get("last_crawl"), "sabbath": last,
                "inbox": str(self.hub.inbox), "feeds": list(self.settings.get("neutral_hub.feeds", []) or []),
                "seeds": list(reversed(seeds[-20:]))}

    def _hub_model(self, adapter: Optional[str]) -> Optional[str]:
        from ..neutral_hub import DEFAULT_MODELS

        if not adapter:
            return None
        return self.settings.get("neutral_hub.model") or DEFAULT_MODELS.get(adapter, "mock")

    async def hub_tick(self, now: Optional[float] = None) -> int:
        """時計から：neutral_hub.interval_min ごとに巡回。止まっている時・自動の上限を超えた時はしない。"""
        if not self.hub_enabled() or self.auto_over_limit("neutral_hub"):
            return 0
        now = now or time.time()
        last = float(self.hub.state().get("last_crawl") or 0)
        if now - last < float(self.settings.get("neutral_hub.interval_min", 60)) * 60:
            return 0
        if self.runs:  # 誰かが話している間は回らない（次の Tick で）
            return 0
        res = await self.hub_crawl(reason="timer", now=now)
        return len(res.get("added") or [])

    async def hub_crawl(self, *, reason: str = "manual", now: Optional[float] = None) -> dict[str, Any]:
        """材料を集めて、新しい物があればモデルに1回だけ頼んでシードにする。"""
        from .. import neutral_hub as nh
        from ..adapters import SessionSpec, one_shot

        if self._hub_lock is None:
            self._hub_lock = asyncio.Lock()
        if self._hub_lock.locked():
            return {"added": [], "skipped": "busy"}
        async with self._hub_lock:
            now = now or time.time()
            st = self.hub.state()
            sources = {k: bool(v) for k, v in (self.settings.get("neutral_hub.sources") or {}).items()}
            self._sabbath("peek")
            blocks: list[tuple[str, str]] = []
            next_chat = float(st.get("chat_since") or 0)
            if not next_chat:
                next_chat = now - 24 * 3600  # 初めては直近1日だけ
            if sources.get("chat", True):
                body, next_chat = nh.gather_chat(self.rooms, next_chat, now=now)
                if body:
                    blocks.append(("chat", nh.mask(body)))
            inbox_files = []
            if sources.get("inbox", True):
                for p, body in await asyncio.to_thread(nh.gather_inbox, self.hub):
                    inbox_files.append(p)
                    if body:
                        blocks.append(("inbox", nh.mask(body)))
            seen = dict(st.get("feeds_seen") or {})
            feeds = [str(u) for u in (self.settings.get("neutral_hub.feeds") or []) if str(u).strip()]
            if sources.get("trend", True) and feeds:
                body, seen = await asyncio.to_thread(nh.gather_trend, feeds, seen)
                if body:
                    blocks.append(("trend", nh.mask(body)))

            def advance() -> None:
                st.update({"last_crawl": int(now), "chat_since": next_chat, "feeds_seen": seen})
                self.hub.save_state(st)
                done = self.hub.inbox / "done"
                for p in inbox_files:
                    try:
                        done.mkdir(parents=True, exist_ok=True)
                        p.replace(done / p.name)
                    except OSError as exc:
                        errors.minor("M371", "neutral_hub", "inbox", p.name, repr(exc)[:120])

            if not blocks:
                advance()
                self._sabbath("idle")
                return {"added": [], "skipped": "nothing_new"}

            adapter_id = nh.pick_adapter(str(self.settings.get("neutral_hub.adapter", "auto") or "auto"))
            if adapter_id is None:
                errors.minor("M370", "neutral_hub", "crawl", reason, "no_key")
                self._sabbath("sleep", nh.LINES["nokey"])
                return {"added": [], "skipped": "no_key"}
            limit = max(1, int(self.settings.get("neutral_hub.max_per_crawl", 5)))
            try:
                adapter = self.adapters.get(adapter_id)
                spec = SessionSpec(model=self._hub_model(adapter_id) or "", model_kind="work",
                                   system_context=nh.CRAWL_SYSTEM.format(max_seeds=limit),
                                   cache_key="neutral_hub")
                raw = await one_shot(adapter, spec, nh.build_prompt(blocks))
                cards, report = nh.parse_cards(raw, {s for s, _ in blocks}, limit)
            except errors.TTLError as exc:
                errors.minor("M370", "neutral_hub", "crawl", adapter_id, f"{exc.code}:{exc.reason}"[:200])
                self._sabbath("sleep", nh.LINES["fail"])
                return {"added": [], "skipped": "model_unavailable"}
            except Exception as exc:  # 返事が JSON じゃない・通信が落ちた：材料は読み直せるよう、読んだ位置は進めない
                errors.minor("M371", "neutral_hub", "crawl", adapter_id, f"{type(exc).__name__}:{str(exc)[:160]}")
                self._sabbath("idle", nh.LINES["fail"])
                return {"added": [], "skipped": "failed"}
            added = self.hub.add(cards, max_seeds=int(self.settings.get("neutral_hub.max_seeds", 500)), now=now)
            advance()
            if added:
                self._sabbath("sparkle", report or nh.LINES["sparkle"], added=len(added))
                self.emit("hub.seeds", {"added": [s["id"] for s in added]})
            else:
                self._sabbath("idle", report or nh.LINES["idle"])
            return {"added": added, "report": report}

    def hub_seed_for(self, char: Any, state: dict[str, Any], rng: Optional[random.Random] = None,
                     mode: Optional[str] = None) -> Optional[dict[str, str]]:
        """Heartbeat が鳴る時：まだ使っていないシードを inject_prob の確率で1枚。使ったら consumed_by に書く。"""
        if not self.hub_enabled() or mode == "panic_cling":
            return None
        rng = rng or random.Random()
        prob = float(self.settings.get("neutral_hub.inject_prob", 0.6))
        if prob <= 0:
            return None
        # シードが無い時は乱数を使わない（思い出を選ぶ側の出目をずらさない）
        seed = self.hub.pick(char.character_id, private_ok=bool(state.get("private_mode_unlocked")), rng=rng)
        if seed is None or rng.random() > prob:
            return None
        self.hub.consume(seed["id"], char.character_id)
        self._sabbath("happy", char=char.character_id)
        return {"id": seed["id"], "kind": "seed", "title": seed.get("topic", ""),
                "excerpt": seed.get("summary", ""), "source": seed.get("source", "")}
