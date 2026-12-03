"""カーネルのモジュール：中立ハブとサバスちゃん v2（neutral_hub.py、docs/spec/13_neutral_hub.md）。self は Kernel。

* 専用クロック（kernel._sabbath_loop）から neutral_hub.interval_min ごとに hub_crawl を呼ぶ。
* 収集ソース：chat / inbox / trend(RSS) / browser（内蔵ブラウザ流し読み）/ github（認証済みリポ流し見）。
* 性能解放モード（powerup）：キャラ用ツール（sabbath_sticky / sabbath_research）や
  サバスちゃん命令ハブ（hub.command）の実行中だけ本物の powerup 演出＋実況を発火する。
* シード注入：Heartbeat に加え、久々の会話（コールドスタート）でも未消費シードを1枚添える。
"""

from __future__ import annotations

import asyncio
import random
import time
from pathlib import Path
from typing import Any, Optional

from .. import errors


class HubOps:
    _hub_lock: Optional[asyncio.Lock] = None
    _hub_last: dict[str, Any] = {}
    _hub_log: Optional[list[dict[str, Any]]] = None

    @property
    def hub(self) -> Any:
        store = getattr(self, "_hub_store", None)
        if store is None:
            from ..neutral_hub import HubStore

            store = self._hub_store = HubStore(self.paths.user_data / "neutral_hub")
            store.ensure()
        return store

    def _log_list(self) -> list[dict[str, Any]]:
        if self._hub_log is None:
            self._hub_log = []
        return self._hub_log

    def _push_hub_log(self, user_text: str, reply: str, action: str) -> None:
        rows = self._log_list()
        rows.append({"ts": int(time.time()), "action": action, "input": user_text[:120], "reply": reply[:400]})
        if len(rows) > 12:
            del rows[:-12]

    def hub_enabled(self) -> bool:
        return self.modules.is_enabled("neutral_hub") and bool(self.settings.get("neutral_hub.enabled", True))

    def _sabbath(self, state: str, text: str = "", **extra: Any) -> None:
        from ..neutral_hub import LINES

        self._hub_last = {"state": state, "text": text or LINES.get(state, ""), "at": int(time.time()), **extra}
        self.emit("sabbath.status", dict(self._hub_last))

    def _github_repos(self) -> list[str]:
        """設定の github_repos ＋（ON なら）memory_sync.json に登録済みの GitHub リポ。"""
        from .. import memtargets

        repos: list[str] = []
        for raw in (self.settings.get("neutral_hub.github_repos") or []):
            p = memtargets.parse_repo(str(raw))
            if p:
                slug = f"{p[0]}/{p[1]}"
                if slug not in repos:
                    repos.append(slug)
        if self.settings.get("neutral_hub.github_from_memory_sync", True):
            try:
                cfg = memtargets.load_config(self.paths.user_data)
                for sec in ("characters", "groups"):
                    for t in (cfg.get(sec) or {}).values():
                        if isinstance(t, dict) and t.get("provider") == "github" and t.get("enabled", True) is not False:
                            p = memtargets.parse_repo(str(t.get("repo") or ""))
                            if p:
                                slug = f"{p[0]}/{p[1]}"
                                if slug not in repos:
                                    repos.append(slug)
            except Exception:
                pass
        return repos

    def _hub_candidates(self) -> tuple[str, list[str]]:
        from ..neutral_hub import pick_adapters

        setting = str(self.settings.get("neutral_hub.adapter", "auto") or "auto")
        dead: set[str] = getattr(self, "_hub_dead_adapters", set())
        raw = [a for a in pick_adapters(setting) if a in self.adapters]
        if setting == "auto" and dead:
            alive = [a for a in raw if a not in dead]
            if alive:
                raw = alive
        return setting, raw

    def _mark_hub_dead(self, adapter_id: str) -> None:
        dead: set[str] = getattr(self, "_hub_dead_adapters", None)
        if dead is None:
            dead = set()
            self._hub_dead_adapters = dead
        dead.add(adapter_id)

    def hub_status(self) -> dict[str, Any]:
        seeds = self.hub.seeds()
        stickies = self.hub.stickies()
        st = self.hub.state()
        _, cands = self._hub_candidates()
        adapter = cands[0] if cands else None
        last = dict(self._hub_last) or {"state": "sleep" if not self.hub_enabled() else "idle", "text": ""}
        if not self.hub_enabled():
            last = {"state": "sleep", "text": ""}
        return {
            "enabled": self.hub_enabled(),
            "adapter": adapter,
            "model": self._hub_model(adapter),
            "count": len(seeds),
            "last_crawl": st.get("last_crawl"),
            "sabbath": last,
            "inbox": str(self.hub.inbox),
            "feeds": list(self.settings.get("neutral_hub.feeds", []) or []),
            "browser_urls": list(self.settings.get("neutral_hub.browser_urls", []) or []),
            "github_repos": list(self.settings.get("neutral_hub.github_repos", []) or []),
            "effective_github_repos": self._github_repos(),
            "screen_windows": list(self.settings.get("neutral_hub.screen_windows", []) or []),
            "seeds": list(reversed(seeds[-20:])),
            "stickies": list(reversed(stickies[-20:])),
            "log": list(self._log_list()[-10:]),
        }

    def _hub_model(self, adapter: Optional[str]) -> Optional[str]:
        from ..neutral_hub import DEFAULT_MODELS

        if not adapter:
            return None
        return self.settings.get("neutral_hub.model") or DEFAULT_MODELS.get(adapter, "mock")

    async def hub_tick(self, now: Optional[float] = None) -> int:
        """サバスちゃん専用クロックから：neutral_hub.interval_min ごとに巡回。"""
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

    async def hub_crawl(
        self,
        *,
        reason: str = "manual",
        now: Optional[float] = None,
        github_api: Optional[Any] = None,
    ) -> dict[str, Any]:
        """材料（chat / inbox / trend / browser / github）を集めて、新着があれば軽量モデルに1回だけ頼んでシード化する。"""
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
            chat_origin: Optional[str] = None
            next_chat = float(st.get("chat_since") or 0)
            if not next_chat:
                next_chat = now - 24 * 3600  # 初めては直近1日だけ
            if sources.get("chat", True):
                body, next_chat, chat_origin = nh.gather_chat_with_origin(self.rooms, next_chat, now=now)
                if body:
                    blocks.append(("chat", nh.mask(body)))
            inbox_files = []
            if sources.get("inbox", True):
                for p, body in await asyncio.to_thread(nh.gather_inbox, self.hub):
                    inbox_files.append(p)
                    if body:
                        blocks.append(("inbox", nh.mask(body)))
            seen_feeds = dict(st.get("feeds_seen") or {})
            feeds = [str(u) for u in (self.settings.get("neutral_hub.feeds") or []) if str(u).strip()]
            if sources.get("trend", True) and feeds:
                body, seen_feeds = await asyncio.to_thread(nh.gather_trend, feeds, seen_feeds)
                if body:
                    blocks.append(("trend", nh.mask(body)))

            seen_gh = dict(st.get("github_seen") or {})
            gh_repos = self._github_repos()
            if sources.get("github", True) and gh_repos:
                body, seen_gh = await asyncio.to_thread(nh.gather_github, gh_repos, seen_gh, api=github_api)
                if body:
                    blocks.append(("github", nh.mask(body)))

            seen_br = dict(st.get("browser_seen") or {})
            br_urls = list(self.settings.get("neutral_hub.browser_urls") or [])
            if sources.get("browser", True) and br_urls and getattr(self, "browser", None) is not None:
                pub_b, priv_b, seen_br = await nh.gather_browser(self.browser, br_urls, seen_br)
                if pub_b:
                    blocks.append(("browser", nh.mask(pub_b)))
                if priv_b:
                    blocks.append(("browser_private", nh.mask(priv_b)))

            seen_scr = dict(st.get("screen_seen") or {})
            scr_entries = nh.screen_entries_from_settings(self.settings.get("neutral_hub.screen_windows") or [])
            screen_cards: list[dict[str, Any]] = []
            screen_opens: list[dict[str, str]] = []
            if sources.get("screen", True) and scr_entries:
                ws_root = self.workspace_for(name="default")
                ge_cfg = dict(self.settings.get("neutral_hub.gamerseye") or {})
                for entry in scr_entries[:4]:
                    try:
                        res = await asyncio.to_thread(
                            nh.capture_window,
                            ws_root,
                            entry["title"],
                            mode="still",
                            pid=entry.get("pid"),
                            gamerseye_cfg=ge_cfg,
                            now=now,
                        )
                    except Exception as exc:
                        errors.minor("M371", "neutral_hub", "screen", entry["title"][:40], repr(exc)[:140])
                        continue
                    h = str(res.get("hash") or "")
                    if h and seen_scr.get(entry["title"]) == h:
                        try:
                            Path(res["abs_path"]).unlink(missing_ok=True)
                        except OSError:
                            pass
                        continue
                    if h:
                        seen_scr[entry["title"]] = h
                    hhmm = time.strftime("%H:%M", time.localtime(now))
                    wtitle = str(res.get("title") or entry["title"]).strip()
                    screen_cards.append({
                        "source": "screen",
                        "topic": f"画面「{wtitle[:18]}」{hhmm}",
                        "summary": f"ウィンドウ「{wtitle}」({res['width']}x{res['height']}) の画面を更新保存した。パス: {res['path']}",
                        "tags": ["画面", "GamersEYE"],
                        "artifact_path": res["path"],
                        "workspace": "default",
                        "window": wtitle,
                    })
                    # 自動巡回では既定で右の画面を奪わない（ユーザーの編集中に切り替わるため）
                    if self.settings.get("neutral_hub.screen_open_artifact", False):
                        screen_opens.append({"path": res["path"], "workspace": "default"})

            def advance() -> None:
                st.update({
                    "last_crawl": int(now),
                    "chat_since": next_chat,
                    "feeds_seen": seen_feeds,
                    "github_seen": seen_gh,
                    "browser_seen": seen_br,
                    "screen_seen": seen_scr,
                })
                self.hub.save_state(st)
                done = self.hub.inbox / "done"
                for p in inbox_files:
                    try:
                        done.mkdir(parents=True, exist_ok=True)
                        p.replace(done / p.name)
                    except OSError as exc:
                        errors.minor("M371", "neutral_hub", "inbox", p.name, repr(exc)[:120])

            if not blocks and not screen_cards:
                advance()
                self._sabbath("idle")
                return {"added": [], "skipped": "nothing_new"}

            if not blocks and screen_cards:
                added = self.hub.add(screen_cards, max_seeds=int(self.settings.get("neutral_hub.max_seeds", 500)), now=now)
                advance()
                for op in screen_opens:
                    self.emit("artifact.open", op)
                if added:
                    self._sabbath("sparkle", nh.LINES["screen"], added=len(added))
                    self.emit("hub.seeds", {"added": [s["id"] for s in added]})
                else:
                    self._sabbath("idle")
                return {"added": added, "report": nh.LINES["screen"] if added else ""}

            setting_adapter, candidates = self._hub_candidates()
            if not candidates:
                errors.minor("M370", "neutral_hub", "crawl", reason, "no_key")
                self._sabbath("sleep", nh.LINES["nokey"])
                return {"added": [], "skipped": "no_key"}
            limit = max(1, int(self.settings.get("neutral_hub.max_per_crawl", 5)))
            cards = None
            report = ""
            for idx, adapter_id in enumerate(candidates):
                try:
                    adapter = self.adapters.get(adapter_id)
                    spec = SessionSpec(model=self._hub_model(adapter_id) or "", model_kind="work",
                                       system_context=nh.CRAWL_SYSTEM.format(max_seeds=limit),
                                       cache_key="neutral_hub")
                    raw = await one_shot(adapter, spec, nh.build_prompt(blocks))
                    cards, report = nh.parse_cards(raw, {s for s, _ in blocks}, limit)
                    if chat_origin:
                        for c in cards:
                            if c.get("source") == "chat":
                                c["origin_room"] = chat_origin
                    break
                except errors.TTLError as exc:
                    if exc.code == "F200":
                        self._mark_hub_dead(adapter_id)
                    has_next = setting_adapter == "auto" and idx + 1 < len(candidates)
                    suffix = ":fallback" if has_next else ""
                    errors.minor("M370", "neutral_hub", "crawl", adapter_id, f"{exc.code}:{exc.reason}{suffix}"[:200])
                    if has_next and exc.code in ("F200", "F202"):
                        continue
                    self._sabbath("sleep", nh.LINES["fail"])
                    return {"added": [], "skipped": "model_unavailable"}
                except Exception as exc:  # 返事が JSON じゃない・通信が落ちた：材料は読み直せるよう、読んだ位置は進めない
                    errors.minor("M371", "neutral_hub", "crawl", adapter_id, f"{type(exc).__name__}:{str(exc)[:160]}")
                    self._sabbath("idle", nh.LINES["fail"])
                    return {"added": [], "skipped": "failed"}
            if cards is None:
                self._sabbath("sleep", nh.LINES["fail"])
                return {"added": [], "skipped": "model_unavailable"}
            added = self.hub.add(cards + screen_cards, max_seeds=int(self.settings.get("neutral_hub.max_seeds", 500)), now=now)
            advance()
            for op in screen_opens:
                self.emit("artifact.open", op)
            if added:
                self._sabbath("sparkle", report or nh.LINES["sparkle"], added=len(added))
                self.emit("hub.seeds", {"added": [s["id"] for s in added]})
            else:
                self._sabbath("idle", report or nh.LINES["idle"])
            return {"added": added, "report": report}

    # ------------------------------------------------------------------ 性能解放モード（タスク付箋・下調べ・命令ハブ）

    def hub_sticky_add(self, text: str, *, owner: str = "user") -> dict[str, Any]:
        from ..neutral_hub import LINES

        self._sabbath("powerup", LINES["sticky"])
        item = self.hub.add_sticky(text, owner=owner)
        self.emit("hub.stickies", {"stickies": list(reversed(self.hub.stickies()[-20:]))})
        self._sabbath("happy", LINES["sticky"])
        return item

    def hub_sticky_done(self, target: str) -> Optional[dict[str, Any]]:
        from ..neutral_hub import LINES

        hit = self.hub.complete_sticky(target)
        if hit is not None:
            self.emit("hub.stickies", {"stickies": list(reversed(self.hub.stickies()[-20:]))})
            self._sabbath("happy", LINES["done"])
        return hit

    def hub_sticky_remove(self, sticky_id: str) -> bool:
        ok = self.hub.remove_sticky(sticky_id)
        if ok:
            self.emit("hub.stickies", {"stickies": list(reversed(self.hub.stickies()[-20:]))})
        return ok

    def hub_sticky_tool(self, action: str, *, text: str = "", target: str = "", owner: str = "char") -> str:
        act = str(action or "list").strip().lower()
        if act == "add":
            item = self.hub_sticky_add(text, owner=owner)
            return f"タスク付箋を貼った: [{item['id']}] {item['text']}"
        if act in ("done", "complete", "remove"):
            hit = self.hub_sticky_done(target or text)
            if hit is None:
                return f"該当する未完了の付箋が見つからなかった: {target or text}"
            return f"付箋を完了にした: [{hit['id']}] {hit['text']}"
        rows = self.hub.stickies()
        if not rows:
            return "いま貼ってあるタスク付箋はないよ。"
        return "\n".join(f"- [{x['id']}] {x['text']} (by {x.get('owner', 'user')})" for x in rows)

    async def hub_research(
        self,
        query: str,
        *,
        url: str = "",
        save_seed: bool = False,
        owner: str = "user",
    ) -> dict[str, Any]:
        """性能解放モード：サバスちゃんが内蔵ブラウザまたは Web 検索／取得で下調べし、要点レポートを返す。"""
        from .. import neutral_hub as nh
        from .. import web as web_mod
        from ..adapters import SessionSpec, one_shot

        q = " ".join(str(query or "").split()).strip()
        u = str(url or "").strip()
        if not q and not u:
            raise ValueError("調べる内容か URL を指定して")

        self._sabbath("powerup", nh.LINES["research"])
        gathered: list[str] = []
        source_url = u
        via_browser = False  # 内蔵ブラウザ（ログイン中のページかもしれない）で読んだか

        # 1) URL 指定がある時：内蔵ブラウザが使えればブラウザ、無ければ web_fetch
        if u.startswith(("http://", "https://")):
            if getattr(self, "browser", None) is not None and self.browser.available:
                try:
                    await self.browser.call("open", {"url": u}, who=nh.SABBATH_WHO, timeout=25.0)
                    page = await self.browser.call("read", {"scope": "view"}, who=nh.SABBATH_WHO, timeout=20.0)
                    gathered.append(f"URL: {page.get('url', u)}\nタイトル: {page.get('title', '')}\n{str(page.get('text') or '')[:3500]}")
                    via_browser = True
                except Exception:
                    pass
            if not gathered:
                try:
                    fetched = await asyncio.to_thread(web_mod.fetch, u, max_chars=4000)
                    gathered.append(f"URL: {u}\n{fetched}")
                except Exception as exc:
                    gathered.append(f"URL 取得失敗 ({u}): {exc}")

        # 2) クエリ検索（Web が有効な時）
        if q and not gathered and self.settings.get("tools.web.enabled", True):
            try:
                backend = str(self.settings.get("tools.web.search", "auto"))
                model = self.settings.get("tools.web.search_model")
                text = await web_mod.search(q, backend=backend, model=model)
                gathered.append(f"検索結果:\n{text[:3500]}".strip())
            except Exception as exc:
                gathered.append(f"Web 検索できず: {exc}")

        material = nh.mask("\n\n".join(gathered)) if gathered else f"質問: {q}"
        setting_adapter, candidates = self._hub_candidates()
        summary = material[:600]
        for idx, adapter_id in enumerate(candidates):
            try:
                adapter = self.adapters.get(adapter_id)
                spec = SessionSpec(
                    model=self._hub_model(adapter_id) or "",
                    model_kind="work",
                    system_context=nh.RESEARCH_SYSTEM,
                    cache_key="neutral_hub_research",
                )
                prompt = f"依頼: {q or u}\n\n収集データ:\n{material[:6000]}"
                summary = (await one_shot(adapter, spec, prompt)).strip() or summary
                break
            except errors.TTLError as exc:
                if exc.code == "F200":
                    self._mark_hub_dead(adapter_id)
                if setting_adapter == "auto" and idx + 1 < len(candidates) and exc.code in ("F200", "F202"):
                    continue
                errors.minor("M371", "neutral_hub", "research", adapter_id, repr(exc)[:160])
                break
            except Exception as exc:
                errors.minor("M371", "neutral_hub", "research", adapter_id, repr(exc)[:160])
                break

        seed = None
        if save_seed and summary:
            # 内蔵ブラウザで読んだページはユーザーのログインが乗っているかもしれないので PRIVATE_CORE（browser_private）
            src = "browser_private" if via_browser else ("browser" if u else "trend")
            added = self.hub.add([{
                "source": src,
                "topic": (q or u)[:40],
                "summary": nh.mask(summary)[:380],
                "tags": ["下調べ", owner],
            }])
            if added:
                seed = added[0]
                self.emit("hub.seeds", {"added": [seed["id"]]})

        self._sabbath("happy", nh.LINES["done"])
        return {"query": q, "url": source_url, "summary": summary, "seed": seed}

    async def hub_watch(
        self,
        title: str = "",
        *,
        mode: str = "still",
        fps: int = 5,
        duration: float = 1.0,
        pid: Optional[int] = None,
        workspace_name: str = "default",
        open_artifact: bool = True,
        save_seed: bool = False,
        owner: str = "user",
    ) -> dict[str, Any]:
        """API 0円でサバスちゃんがウィンドウを撮影し、アーティファクトへ届ける。"""
        from .. import neutral_hub as nh

        t = str(title or "").strip()
        if not t and pid is None:
            entries = nh.screen_entries_from_settings(self.settings.get("neutral_hub.screen_windows") or [])
            if entries:
                t = entries[0]["title"]
                pid = entries[0].get("pid")
        if not t and pid is None:
            raise ValueError("ウィンドウ名を指定するか、設定の『見守りウィンドウ』に登録してね")

        ws_name = str(workspace_name or "default")
        if ws_name not in self.workspace_roots():
            ws_name = "default"  # workspace_for も default に落とすので、artifact.open と seed の名前もそろえる
        ws_root = self.workspace_for(name=ws_name)
        ge_cfg = dict(self.settings.get("neutral_hub.gamerseye") or {})
        self._sabbath("powerup", nh.LINES["watch"])
        try:
            res = await asyncio.to_thread(
                nh.capture_window,
                ws_root,
                t,
                mode=mode,
                fps=fps,
                duration=duration,
                pid=pid,
                gamerseye_cfg=ge_cfg,
            )
        except Exception:
            self._sabbath("idle", nh.LINES["fail"])
            raise

        if open_artifact:
            self.emit("artifact.open", {"path": res["path"], "workspace": ws_name})

        seed = None
        if save_seed:
            wtitle = str(res.get("title") or t)
            hhmm = time.strftime("%H:%M")
            added = self.hub.add([{
                "source": "screen",
                "topic": f"画面「{wtitle[:18]}」{hhmm}",
                "summary": f"ウィンドウ「{wtitle}」({res['width']}x{res['height']}) を撮影({res['mode']})。パス: {res['path']}",
                "tags": ["画面", owner],
                "artifact_path": res["path"],
                "workspace": ws_name,
                "window": wtitle,
            }])
            if added:
                seed = added[0]
                self.emit("hub.seeds", {"added": [seed["id"]]})

        self._sabbath("happy", nh.LINES["screen"])
        return {**res, "workspace": ws_name, "seed": seed}

    async def hub_command(self, text: str) -> dict[str, Any]:
        """サバスちゃん命令ハブ UI からの直接命令を解釈・実行する。"""
        from .. import memtargets
        from .. import neutral_hub as nh
        from ..adapters import SessionSpec, one_shot

        raw_in = str(text or "").strip()
        if not raw_in:
            return {"ok": False, "action": "reply", "reply": "命令を入力してね！"}

        cmd = nh.parse_command_fast(raw_in)
        if cmd is None:
            setting_adapter, candidates = self._hub_candidates()
            if not candidates:
                cmd = {"action": "reply", "reply": "API キーが無いから自由文は読めないよ。定型コマンド（巡回 / 付箋: ... / 調べて ...）を使ってね。"}
            else:
                self._sabbath("powerup", nh.LINES["powerup"])
                for idx, adapter_id in enumerate(candidates):
                    try:
                        adapter = self.adapters.get(adapter_id)
                        spec = SessionSpec(model=self._hub_model(adapter_id) or "", model_kind="work",
                                           system_context=nh.COMMAND_SYSTEM, cache_key="neutral_hub_cmd")
                        out = await one_shot(adapter, spec, raw_in)
                        cmd = nh.parse_command_json(out)
                        break
                    except errors.TTLError as exc:
                        if exc.code == "F200":
                            self._mark_hub_dead(adapter_id)
                        if setting_adapter == "auto" and idx + 1 < len(candidates) and exc.code in ("F200", "F202"):
                            continue
                        errors.minor("M371", "neutral_hub", "command", adapter_id, repr(exc)[:160])
                        cmd = {"action": "reply", "reply": f"うまく解釈できなかった: {exc}"}
                        break
                    except Exception as exc:
                        errors.minor("M371", "neutral_hub", "command", adapter_id, repr(exc)[:160])
                        cmd = {"action": "reply", "reply": f"うまく解釈できなかった: {exc}"}
                        break

        action = str(cmd.get("action") or "reply").strip().lower()
        reply = ""
        extra: dict[str, Any] = {}

        if action == "crawl":
            res = await self.hub_crawl(reason="command")
            n = len(res.get("added") or [])
            reply = f"巡回したよ！新しいシード {n} 枚。" if n else f"巡回したけど新着はなかったよ（{res.get('skipped') or 'up_to_date'}）。"
            extra["crawl"] = res
        elif action == "sticky_add":
            body = str(cmd.get("text") or raw_in).strip()
            item = self.hub_sticky_add(body, owner="user")
            reply = f"付箋を貼ったよ: {item['text']}"
            extra["sticky"] = item
        elif action == "sticky_done":
            target = str(cmd.get("target") or cmd.get("text") or "").strip()
            hit = self.hub_sticky_done(target)
            reply = f"付箋を完了にしたよ: {hit['text']}" if hit else f"一致する付箋が見つからなかったよ: {target}"
            extra["sticky"] = hit
        elif action == "add_repo":
            parsed = memtargets.parse_repo(str(cmd.get("repo") or ""))
            if not parsed:
                reply = "リポ名の形式は owner/repo にしてね。"
            else:
                slug = f"{parsed[0]}/{parsed[1]}"
                repos = list(self.settings.get("neutral_hub.github_repos") or [])
                if slug not in repos:
                    repos.append(slug)
                    self.settings.set("neutral_hub.github_repos", repos)
                self._sabbath("happy", nh.LINES["done"])
                reply = f"GitHub 流し見対象に {slug} を追加したよ。"
        elif action == "add_url":
            u = str(cmd.get("url") or "").strip()
            if not u.startswith(("http://", "https://")):
                reply = "URL は http:// か https:// で始めてね。"
            else:
                urls = list(self.settings.get("neutral_hub.browser_urls") or [])
                entry: Any = {"url": u, "private": True} if cmd.get("private") else u
                urls.append(entry)
                self.settings.set("neutral_hub.browser_urls", urls)
                self._sabbath("happy", nh.LINES["done"])
                reply = f"ブラウザ巡回リストに追加したよ: {u}"
        elif action == "research":
            res = await self.hub_research(str(cmd.get("query") or raw_in), url=str(cmd.get("url") or ""), save_seed=True, owner="user")
            reply = res["summary"]
            extra["research"] = res
        elif action == "screen_watch":
            wtitle = str(cmd.get("title") or "").strip()
            wmode = str(cmd.get("mode") or "still").strip().lower()
            try:
                res = await self.hub_watch(wtitle, mode=wmode, open_artifact=True, save_seed=True, owner="user")
                kind_label = "5FPSアニメWebP" if res["mode"] == "burst" else "静止画PNG"
                reply = f"「{res['title']}」を{kind_label}で撮って右の画面に送ったよ！（{res['path']}）"
                extra["watch"] = res
            except Exception as exc:
                reply = f"画面を撮れなかったよ: {exc}"
        elif action == "add_screen":
            wtitle = str(cmd.get("title") or "").strip()
            if not wtitle:
                reply = "監視したいウィンドウ名を指定してね。"
            else:
                wins = list(self.settings.get("neutral_hub.screen_windows") or [])
                if wtitle not in wins:
                    wins.append(wtitle)
                    self.settings.set("neutral_hub.screen_windows", wins)
                self._sabbath("happy", nh.LINES["done"])
                reply = f"画面見守りリストに「{wtitle}」を追加したよ。"
        else:
            reply = str(cmd.get("reply") or "了解！").strip()
            self._sabbath("happy", str(cmd.get("report") or nh.LINES["done"])[:20])

        self._push_hub_log(raw_in, reply, action)
        return {"ok": True, "action": action, "reply": reply, **extra}

    # ------------------------------------------------------------------ シード供給（Heartbeat ＋ 久々の会話）

    def hub_seed_for(self, char: Any, state: dict[str, Any], rng: Optional[random.Random] = None,
                     mode: Optional[str] = None, *, exclude_recent_room: Optional[str] = None) -> Optional[dict[str, str]]:
        """Heartbeat が鳴る時：まだ使っていないシードを inject_prob の確率で1枚。使ったら consumed_by に書く。"""
        if not self.hub_enabled() or mode == "panic_cling":
            return None
        rng = rng or random.Random()
        prob = float(self.settings.get("neutral_hub.inject_prob", 0.6))
        if prob <= 0:
            return None
        seed = self.hub.pick(
            char.character_id,
            private_ok=bool(state.get("private_mode_unlocked")),
            rng=rng,
            exclude_recent_room=exclude_recent_room,
        )
        if seed is None or rng.random() > prob:
            return None
        self.hub.consume(seed["id"], char.character_id)
        self._sabbath("happy", char=char.character_id)
        return {"id": seed["id"], "kind": "seed", "title": seed.get("topic", ""),
                "excerpt": seed.get("summary", ""), "source": seed.get("source", ""),
                "artifact_path": seed.get("artifact_path", ""), "workspace": seed.get("workspace", "")}

    def hub_seed_for_chat(
        self,
        char: Any,
        room: Any,
        state: dict[str, Any],
        elapsed_min: float,
    ) -> Optional[dict[str, str]]:
        """久々の会話（コールドスタート）で Heartbeat OFF のキャラにも未消費シードを1枚だけ裏から添える。"""
        if not self.hub_enabled() or not self.settings.get("neutral_hub.inject_on_chat", True):
            return None
        idle_min = float(self.settings.get("neutral_hub.chat_idle_min", 30))
        if elapsed_min < idle_min:
            return None
        private_ok = getattr(room, "kind", "") == "private" and bool(state.get("private_mode_unlocked"))
        seed = self.hub.pick(
            char.character_id,
            private_ok=private_ok,
            exclude_recent_room=getattr(room, "room_id", None),
        )
        if seed is None:
            return None
        self.hub.consume(seed["id"], char.character_id)
        self._sabbath("happy", char=char.character_id)
        return {"id": seed["id"], "kind": "seed", "title": seed.get("topic", ""),
                "excerpt": seed.get("summary", ""), "source": seed.get("source", ""),
                "artifact_path": seed.get("artifact_path", ""), "workspace": seed.get("workspace", "")}
