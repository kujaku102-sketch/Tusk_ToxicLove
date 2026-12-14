"""ttl-core の常駐カーネル（docs/spec/01 §1）。

常駐するのはルーター・セッション管理・表面ログ書き出し・モジュール呼び出しの4つだけ。
蒸留・Tools・アダプタは呼ばれた時に読み込む。GUI も CUI もここを叩く1クライアント。

このファイルは常駐する芯だけ。役割ごとの仕事は kernel_mods/ に分けてある：
  rooms.py     ルームの設定・ワークスペース
  chars.py     キャラの一覧と設定（モデル・既定の場所・好感度）
  attach.py    発言の添付（画像・声・ファイルなど）
  speak.py     キャラ1人の1回の発言（文脈 → 送信 → ツール → 書き残し）
  mem_sync.py  記憶の裏の git と同期先
  auto.py      自分から動くもの（Heartbeat・リマインダー・蒸留・上限）
  hub.py       中立ハブとサバスちゃん（話のタネ集め）
"""

from __future__ import annotations

import asyncio
import random
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from . import characters as chars_mod
from . import actions, context, corpus_log, errors, memory, split_reply, turn_meta
from .extensions import ExtensionHost
from .module_host import ModuleHost
from .adapters import AdapterRegistry, ProviderSession, SessionSpec
from .characters import Character, CharacterRegistry
from .paths import Paths
from .rooms import Room, RoomStore
from .settings import Settings
from .surface import SurfaceLog
from .toxic_pipes import SemanticIndex, ToxicPipes, make_embedder
from .kernel_mods.attach import AttachOps, _format_attachment  # noqa: F401（tests が kernel から読む）
from .kernel_mods.auto import AutoOps
from .kernel_mods.chars import CharOps
from .kernel_mods.hub import HubOps
from .kernel_mods.mem_sync import MemorySyncOps, res_is_target  # noqa: F401
from .kernel_mods.rooms import RoomOps
from .kernel_mods.speak import MAX_TOOL_ROUNDS, SpeakOps, _force_tool, looks_like_recall_question  # noqa: F401

Listener = Callable[[str, dict[str, Any]], Any]


@dataclass
class LiveSession:
    session: ProviderSession
    kind: str
    last_seen: int  # ルーム履歴のどこまでを受け取ったか


@dataclass
class RoomRun:
    task: asyncio.Task
    speaking: Optional[LiveSession] = None


@dataclass
class Turn:
    """1回の room.post の処理状態。"""
    room: Room
    start_index: int
    work_sticky: bool = False
    distill_requests: set[str] = field(default_factory=set)
    full_logs: set[str] = field(default_factory=set)  # 全メモが閾値を超えたキャラ（蒸留できなければ退避する）
    unlocked: set[str] = field(default_factory=set)
    images: list[tuple[str, bytes]] = field(default_factory=list)  # ユーザーが発言に添えた画像
    audio: list[tuple[str, bytes]] = field(default_factory=list)  # ユーザーの声（🎤）。聞けるモデルにはそのまま渡す
    heard_text: Optional[str] = None  # 声を聞けないアダプタ用に文字にしたもの（1ターンに1回だけ起こす）
    user_msg_id: str = ""
    # ユーザーの入力で退屈・待ちを戻す前の実効ステート（経過時間を反映。turn_meta の時計レイヤー）
    pre_states: dict[str, dict[str, Any]] = field(default_factory=dict)


class Kernel(RoomOps, CharOps, AttachOps, SpeakOps, MemorySyncOps, AutoOps, HubOps):
    """常駐する部分（起動・イベント・ルーター・入口・セッション・記憶パイプ・承認・時計）。

    それ以外の仕事は kernel_mods/ のモジュールに分けてあり、ここに混ぜて1つの Kernel として呼ぶ。
    """

    def __init__(self, paths: Optional[Paths] = None, settings: Optional[Settings] = None):
        self.paths = paths or Paths.resolve()
        self.paths.ensure()
        from . import secret_guard

        secret_guard.protect(self.paths.user_data)  # 設定・記憶・拡張の置き場は AI のツールから触らせない
        errors.configure(self.paths.issue_log)
        from . import usage_log

        usage_log.configure(self.paths.cache_log)
        from . import keys

        keys.load_into_env(self.paths.user_data)  # ttl setup で入れたキー（環境変数が優先）
        self.settings = settings or Settings(self.paths.settings_file)
        if not self.paths.settings_file.exists():
            self.settings.save()
        self.listeners: list[Listener] = []
        self.gui_clients = 0  # つながっている画面の数（server.py が数える。ttl setup が見る）
        self.surface = SurfaceLog(self.paths.surface_log, on_record=self._on_surface)
        self.adapters = AdapterRegistry(self.settings.get("adapters.enabled", []))
        self.registry = CharacterRegistry()
        self.rooms = RoomStore(self.paths.rooms)
        self.sessions: dict[tuple[str, str, str], LiveSession] = {}
        self.runs: dict[str, RoomRun] = {}
        # ルームごとの受付の鍵。止める→作る の間に同じルームの post が割り込んで生成が2本走らないように
        self._post_locks: dict[str, asyncio.Lock] = {}
        self.work_sticky: dict[str, bool] = {}
        self.pipes: dict[tuple[str, str], ToxicPipes] = {}  # (character_id, room_id) -> 記憶パイプ
        # しおりの意味検索（キャラごと。ルームをまたいで同じ索引を使う）。設定が変わったら作り直す
        self._semantic: dict[str, SemanticIndex] = {}
        self._semantic_cfg: Any = object()
        self._embedder: Any = None
        self._clock: Optional[asyncio.Task] = None
        self._sabbath_clock: Optional[asyncio.Task] = None
        self._startup_pull: Optional[asyncio.Task] = None
        self.last_user_input = 0.0  # どこかの部屋でユーザーが最後に打った時刻（Heartbeat の割り込み禁止に使う）
        self._last_ping_at = 0.0    # どのキャラでも、最後に Heartbeat が鳴った時刻
        self._git_missing_noted = False
        self._memsync_lock: Optional[asyncio.Lock] = None
        self._mem_pulled: dict[str, float] = {}  # キャラごとに最後に取り込みを始めた時刻
        self._mem_pull_tasks: dict[str, asyncio.Future] = {}
        self._mem_pull_noted: dict[str, bool] = {}
        self._limit_noted = ""  # 自動の上限に当たったことを知らせた日
        self._distill_lock = asyncio.Lock()
        self.approvals: dict[str, asyncio.Future] = {}
        self.approval_payloads: dict[str, dict[str, Any]] = {}  # 「常に許可」で白リストに足す中身（payload の always）
        # 着脱可能モジュールが attach() で差し込むハンドル（無効時は None のまま）
        self.notifier: Any = None
        self.reminders: Any = None
        self.browser: Any = None
        self.changes: Any = None
        self.origins: Any = None
        self.mcp: Any = None
        self._mcp_start: Optional[asyncio.Task] = None
        self.ext = ExtensionHost(self.paths.extensions, [])
        self.modules = ModuleHost(self)
        self.session_stores: dict[tuple[str, str], context.SessionStore] = {}
        self.last_assembled: dict[tuple[str, str], context.AssembledContext] = {}
        # ルーム履歴のどこまで受け取ったか（ルーム×キャラで1本。雑談⇄作業のセッションをまたいでも同じ位置）
        self.seen: dict[tuple[str, str], int] = {}
        self.reload()

    # ------------------------------------------------------------------ 起動・設定

    def reload(self) -> None:
        enabled = list(self.settings.get("characters.enabled", []))
        chars_mod.install_templates(self.paths.templates, self.paths.characters, enabled)
        self.registry = CharacterRegistry.load(self.paths.characters, enabled)
        self.rooms.load(list(self.registry))
        self.adapters = AdapterRegistry(self.settings.get("adapters.enabled", []))
        self.ext = ExtensionHost.load(self.paths.extensions, list(self.settings.get("extensions.enabled", [])))
        self.modules.reload()

    async def start(self) -> None:
        if self._clock is None:
            self._clock = asyncio.create_task(self._clock_loop())
            await self.modules.start()

    async def stop(self) -> None:
        if self._clock:
            self._clock.cancel()
            self._clock = None
        await self.modules.stop()
        for rid in list(self.runs):
            await self.cancel(rid)
        for live in list(self.sessions.values()):
            await live.session.close()
        self.sessions.clear()

    # ------------------------------------------------------------------ イベント

    def subscribe(self, fn: Listener) -> Callable[[], None]:
        self.listeners.append(fn)
        return lambda: self.listeners.remove(fn) if fn in self.listeners else None

    def emit(self, event: str, data: dict[str, Any]) -> None:
        for fn in list(self.listeners):
            try:
                r = fn(event, data)
                if asyncio.iscoroutine(r):
                    asyncio.ensure_future(r)
            except Exception as exc:  # クライアント側の不具合で発言を止めない
                errors.minor("M660", "kernel", "emit", event, repr(exc))

    def notice(self, line: str, room_id: Optional[str] = None) -> None:
        """画面と CLI へのお知らせ。発言の失敗はどのルームのものか room_id を付ける（CLI がよそのルームの停止を数えない）。"""
        data: dict[str, Any] = {"line": line}
        if room_id is not None:
            data["room_id"] = room_id
        self.emit("notice", data)

    def _on_surface(self, rec: dict[str, Any]) -> None:
        mapping = {"speech": "speech.chunk", "turn_start": "turn.start", "turn_end": "turn.end"}
        self.emit(mapping.get(rec["type"], "surface." + rec["type"]), rec)

    # ------------------------------------------------------------------ 参照

    def room_list(self) -> list[dict[str, Any]]:
        out = []
        for r in self.rooms.list():
            d = r.to_json()
            d["busy"] = r.room_id in self.runs
            d["icon_v"] = self.room_icon_version(r)
            out.append(d)
        return out

    def find_room(self, name: str) -> Optional[Room]:
        """ルームID か、キャラ名（→ そのキャラの個チャ）で引く。"""
        room = self.rooms.get(name) or self.rooms.get(f"dm:{name}")
        if room:
            return room
        char = self.registry.resolve(name)
        return self.rooms.get(f"dm:{char.character_id}") if char else None

    # ------------------------------------------------------------------ ルーター

    def _mentions(self, text: str, members: list[str], exclude: str = "") -> list[str]:
        """@名前 を本文中の出現順で返す。"""
        hits: list[tuple[int, str]] = []
        for cid in members:
            if cid == exclude:
                continue
            char = self.registry.get(cid)
            if not char:
                continue
            for alias in char.aliases:
                tail = r"(?![A-Za-z0-9_])" if alias.isascii() else ""
                # 英数字の名前は左にも境目がいる（x@tasko.com のメールアドレスはメンションにしない）
                head = r"(?<![A-Za-z0-9_.+-])" if alias.isascii() else ""
                m = re.search(head + r"[@＠]" + re.escape(alias) + tail, text, re.IGNORECASE)
                if m:
                    hits.append((m.start(), cid))
                    break
        hits.sort()
        return [cid for _, cid in hits]

    def responders(self, room: Room, text: str, mentions: Optional[list[str]] = None) -> list[str]:
        if room.kind == "private":
            return list(room.members)
        named = [m for m in (mentions or []) if m in room.members]
        named += [m for m in self._mentions(text, room.members) if m not in named]
        order = room.order or self.settings.get("router.order", "member_order")
        if not named:
            out = list(room.members)
            if order == "random":
                random.shuffle(out)
            return out
        if order == "mentioned_first":
            return named
        if order == "random":
            random.shuffle(named)
            return named
        return [m for m in room.members if m in named]

    def _a2a(self, room: Room) -> tuple[bool, int]:
        base = self.settings.get("router.a2a")
        cfg = {**(base if isinstance(base, dict) else {}), **(room.a2a if isinstance(room.a2a, dict) else {})}
        raw = cfg.get("max_hops", 4)
        try:
            if isinstance(raw, bool) or raw is None:
                raise ValueError(raw)
            hops = max(0, int(raw))
        except (TypeError, ValueError):
            # 手で書いた設定の max_hops が数でない（None・"abc" など）。落とさず既定の 4 で続ける
            errors.minor("M680", "router", "a2a", room.room_id, f"bad_max_hops={raw!r}")
            hops = 4
        return bool(cfg.get("enabled", True)), hops

    def _model_kind(self, room: Room, text: str, attachments: list[dict[str, Any]]) -> str:
        # /work はどの部屋でも、その発言だけ作業モデル（雑談部屋・個チャでも）
        if text.lstrip().startswith("/work"):
            return "work"
        if room.purpose == "work":
            return "work"
        if room.purpose == "chat":
            return "chat"
        if room.model in ("chat", "work"):
            return room.model
        # auto（声だけなら雑談のまま）
        if any(a.get("kind") != "audio" for a in attachments) or self.work_sticky.get(room.room_id):
            return "work"
        return "chat"

    # ------------------------------------------------------------------ 入口

    async def post(
        self,
        room_id: str,
        text: str,
        *,
        mentions: Optional[list[str]] = None,
        attachments: Optional[list[dict[str, Any]]] = None,
        kind: str = "user",
        target: Optional[str] = None,
        name: Optional[str] = None,
    ) -> asyncio.Task:
        """ユーザー発言を受けて処理を始める。生成中なら止めてから先頭で処理する [B7]。"""
        room = self.rooms.get(room_id)
        if room is None:
            raise errors.TTLError("F680", "router", "post", f"room_not_found:{room_id}")
        if kind in ("user", "action"):  # 頼んであったリマインダーは上限でも届ける
            self.check_daily_limit()
        lock = self._post_locks.setdefault(room_id, asyncio.Lock())
        async with lock:  # 止めるのを待つ間に同じルームの post が来ても、順番に1本ずつ受け付ける
            return await self._post_locked(room, room_id, text, mentions=mentions, attachments=attachments,
                                           kind=kind, target=target, name=name)

    async def _post_locked(
        self,
        room: Room,
        room_id: str,
        text: str,
        *,
        mentions: Optional[list[str]],
        attachments: Optional[list[dict[str, Any]]],
        kind: str,
        target: Optional[str],
        name: Optional[str],
    ) -> asyncio.Task:
        if room_id in self.runs:
            await self.cancel(room_id)
        if kind == "user" and not attachments:
            res = self._affection_cheat(room, text)
            if res is not False:  # 裏コード：好感度を直接動かす。履歴にもキャラにも渡さない
                done: asyncio.Future = asyncio.get_running_loop().create_future()
                done.set_result(res)
                return done  # type: ignore[return-value]
            act = actions.parse(text)
            if act is not None:  # 遊びのしぐさ（/pat など、actions.py）。キャラへの action として渡す
                key, who = act
                if target is None:
                    if room.kind == "private" and room.members:
                        target = room.members[0]
                    elif who:
                        c = self.registry.resolve(who)
                        target = c.character_id if c is not None and c.character_id in room.members else None
                # 学習用コーパス：直前のキャラ応答に対する正のフィードバック（/pat = reward +1 等）を紐づける
                fb_targets = [target] if target else list(room.members)
                hist_now = self.rooms.history(room_id)
                for cid in fb_targets:
                    c_fb = self.registry.get(cid)
                    if c_fb is None:
                        continue
                    tid = corpus_log.find_recent_char_turn_id(hist_now, cid)
                    if tid:
                        corpus_log.record_feedback(
                            self.paths.corpus_dir, c_fb, self.settings,
                            room_id=room_id, room_kind=room.kind, target_turn_id=tid, kind=key, source="slash_action",
                        )
                text, kind = actions.ACTIONS[key]["text"], "action"
        attachments = list(attachments or [])
        images = self._attachment_images(room, attachments)
        audio = self._attachment_audio(attachments)
        body = text
        if body.lstrip().startswith("/work"):
            body = body.lstrip()[5:].lstrip()
        shown = (body + "".join(_format_attachment(a) for a in attachments)).strip()
        pre_states: dict[str, dict[str, Any]] = {}
        if kind in ("user", "action"):
            # ユーザーからの入力：その部屋のキャラ全員の退屈・連投を戻す（ping とリマインダーは入力に数えない）
            self.last_user_input = time.time()
            for cid in room.members:
                c = self.registry.get(cid)
                if c is not None:
                    pre_states[cid] = turn_meta.compute_elapsed_pre_state(memory.load_state(c))
                    memory.on_user_input(c, self._template_meta(cid))
        start = self.rooms.count(room_id)  # 通し番号（履歴の窓がずれても変わらない）
        user_msg = self.rooms.append(room_id, speaker="user", name=name or self._user_name(room), text=shown, kind=kind,
                                     extra={**({"images": len(images)} if images else {}),
                                            **({"audio": len(audio)} if audio else {})} or None)
        if kind == "user":
            self.emit("user.message", {
                "room_id": room_id,
                "room_kind": room.kind,
                "workspace": room.workspace,
                "message": user_msg,
            })
        kind_model = self._model_kind(room, text, attachments)
        responders = [target] if target else self.responders(room, body, mentions)
        turn = Turn(room=room, start_index=start, images=images, audio=audio, user_msg_id=user_msg["id"],
                    pre_states=pre_states)
        task = asyncio.create_task(self._run(turn, responders, kind_model, body))
        self.runs[room_id] = RoomRun(task=task)
        task.add_done_callback(lambda t, rid=room_id: self._finish_run(rid, t))
        return task

    def _finish_run(self, room_id: str, task: asyncio.Task) -> None:
        run = self.runs.get(room_id)
        if run and run.task is task:
            self.runs.pop(room_id, None)

    async def wait(self, room_id: str) -> None:
        """そのルームの処理が終わるまで待つ。待っている側が止められても、処理は止めない。"""
        run = self.runs.get(room_id)
        if run:
            await asyncio.wait({run.task})

    async def cancel(self, room_id: str) -> bool:
        run = self.runs.pop(room_id, None)
        if not run:
            return False
        # タスクを止めると、生成中の _speak が CancelledError を受けてアダプタの cancel() を呼ぶ
        run.task.cancel()
        try:
            await run.task
        except (asyncio.CancelledError, Exception):
            pass
        return True

    async def ext_event(self, payload: dict[str, Any]) -> Optional[asyncio.Task]:
        """拡張機能からの入力（docs/spec/06 §2.2）。宣言して有効化した拡張だけ受け付ける。"""
        ext = payload.get("extension_id", "")
        etype = payload.get("type")
        if ext not in self.settings.get("extensions.enabled", []):
            errors.minor("M660", "ext", "event", ext or "-", "extension_not_enabled")
            return None
        if not self.ext.can_send(ext, str(etype)):
            # 宣言（extension.json の sends_events と capabilities: post_ext_event）が無い入力は受け取らない
            errors.minor("M660", "ext", "event", ext, f"not_declared:{etype}")
            return None
        if etype == "agent_message":
            room_id = str(payload.get("room_id") or "")
            room_obj = self.rooms.get(room_id)
            text = str(payload.get("text") or "").strip()
            if room_obj is None or not text:
                return None
            agent_id = str(payload.get("agent") or ext).strip() or ext
            display_name = str(payload.get("name") or agent_id).strip() or agent_id
            if payload.get("trigger_reply"):
                return await self.post(room_id, text, kind="user", name=display_name)
            extra: dict[str, Any] = {"extension_id": ext, "agent": agent_id}
            if payload.get("conversation_id"):
                extra["conversation_id"] = str(payload["conversation_id"])
            if payload.get("status"):
                extra["status"] = str(payload["status"])
            msg = self.rooms.append(
                room_id,
                speaker=f"ext:{agent_id}",
                name=display_name,
                text=text,
                kind="agent",
                extra=extra,
            )
            self.emit("ext.message", {"room_id": room_id, "message": msg})
            self.notice(f"[{display_name}] {text}", room_id=room_id)
            done: asyncio.Future = asyncio.get_running_loop().create_future()
            done.set_result(msg)
            return done  # type: ignore[return-value]
        char = self.registry.resolve(str(payload.get("character_id", "")))
        if char is None:
            return None
        room_id = payload.get("room_id") or f"dm:{char.character_id}"
        if etype == "touch":
            part = payload.get("part", "")
            gesture = payload.get("gesture", "")
            tid = corpus_log.find_recent_char_turn_id(self.rooms.history(room_id), char.character_id)
            if tid:
                room_obj = self.rooms.get(room_id)
                rkind = getattr(room_obj, "kind", "") if room_obj is not None else ""
                corpus_log.record_feedback(
                    self.paths.corpus_dir, char, self.settings,
                    room_id=room_id, room_kind=rkind, target_turn_id=tid,
                    kind=str(gesture or "tap"), source=f"ext_touch:{ext}", detail=str(part or ""),
                )
            desc = {"pat": "撫でられた", "poke": "つつかれた", "tap": "触られた"}.get(gesture, gesture or "触られた")
            where = {"head": "頭を", "cheek": "ほっぺを", "hand": "手を"}.get(part, f"{part}を" if part else "")
            return await self.post(room_id, f"（{where}{desc}）", kind="action", target=char.character_id)
        if etype == "voice_text":
            return await self.post(room_id, str(payload.get("text", "")))
        errors.minor("M660", "ext", "event", ext, f"unknown_type:{etype}")
        return None

    # ------------------------------------------------------------------ 処理本体

    def _user_name(self, room: Room) -> str:
        if room.kind == "private" and room.members:
            char = self.registry.get(room.members[0])
            if char:
                return memory.target_person(char)
        return "ユーザー"

    async def _run(self, turn: Turn, responders: list[str], kind: str, user_text: str) -> None:
        room = turn.room
        queue = list(responders)
        enabled, max_hops = self._a2a(room)
        hops = 0
        spoke: list[str] = []
        try:
            while queue:
                cid = queue.pop(0)
                char = self.registry.get(cid)
                if char is None:
                    continue
                said = await self._speak(turn, char, kind)
                spoke.append(cid)
                if room.kind != "group" or not said:
                    continue
                for nxt in self._mentions(said, room.members, exclude=cid):
                    if nxt in queue:
                        continue
                    if not enabled:
                        break
                    if hops >= max_hops:
                        # 掛け合いを足すのをやめるだけ。ユーザーが話しかけた残りのメンバーは順番どおり話す
                        errors.minor("M680", "router", "a2a", room.room_id, f"max_hops={max_hops}")
                        break
                    hops += 1
                    queue.append(nxt)
        except errors.TTLError as exc:
            exc.record()
            self.notice(exc.marker, room.room_id)
            return
        except Exception as exc:  # 想定外（ネット切れなど）でも黙って消さない。記録して画面に出す
            err = errors.TTLError("F681", "router", "turn", f"{type(exc).__name__}:{str(exc)[:160]}")
            err.record()
            self.notice(err.marker, room.room_id)
            return
        # 呼び方が決まったキャラは、Stage B の状態で初期文脈を組み直す [F5]
        for cid in turn.unlocked:
            await self.drop_sessions(cid)
        # 蒸留のきっかけ：sleep_words か、キャラ自身の distill Tool [D4]
        targets = set(turn.distill_requests)
        for cid in room.members:
            char = self.registry.get(cid)
            if char and any(w in user_text for w in char.sleep_words):
                targets.add(cid)
        for cid in sorted(targets):
            char = self.registry.get(cid)
            if char:
                full = cid in turn.full_logs
                await self.run_distill(char, room.room_id, reason="full_log" if full else "sleep_word",
                                       archive_on_fail=full)

    def _input_for(self, room: Room, char: Character, live: LiveSession) -> tuple[str, list[dict[str, Any]]]:
        """このキャラがまだ受け取っていない発言をまとめて入力にする。全メモ用に元の発言も返す。"""
        key = (room.room_id, char.character_id)
        start = self.seen.get(key, live.last_seen)
        new = [m for m in self.rooms.since(room.room_id, start) if m.get("speaker") != char.character_id]
        live.last_seen = self.seen[key] = self.rooms.count(room.room_id)
        if room.kind == "private":
            return "\n".join(m["text"] for m in new) or "（続けて）", new
        lines = []
        for m in new:
            tail = "（途中で止まった）" if m.get("interrupted") else ""
            text = split_reply.one_line(m["text"]) if m.get("kind") == "char" else m["text"]  # 連投は1行に
            lines.append(f"{m.get('name', m.get('speaker'))}: {text}{tail}")
        return "\n".join(lines) or "（続けて）", new

    def pipes_for(self, char: Character, room_id: str) -> ToxicPipes:
        """キャラ × ルームの記憶パイプ（全メモ・クリップボード・read_memory・しおり）。"""
        key = (char.character_id, room_id)
        pipes = self.pipes.get(key)
        if pipes is None:
            pipes = ToxicPipes(char.root, room_id=room_id, char_name=char.short_name,
                               session_header=lambda: memory.scratchpad_template(char, room_id),
                               semantic=self.semantic_for(char))
            if pipes.bookmark_hint.last_error_code:
                errors.minor("M624", "pipes", "routes", char.character_id, "associative_routes.json")
            if pipes.bookmark_hint.fulltext_error_code:
                errors.minor("M625", "pipes", "fulltext", char.character_id, "sqlite3 FTS5")
            self.pipes[key] = pipes
        return pipes

    def semantic_for(self, char: Character) -> Optional[SemanticIndex]:
        """しおりの意味検索の索引（memory.semantic が off・使えない時は None）。"""
        cfg = dict(self.settings.get("memory.semantic", {}) or {})
        if cfg != self._semantic_cfg:
            self._semantic_cfg = cfg
            self._semantic.clear()
            for p in self.pipes.values():
                p.bookmark_hint.semantic = None
            self._embedder, code, why = make_embedder(cfg, cache_dir=self.paths.runtime / "models")
            if code:
                errors.minor(code, "pipes", "semantic", str(cfg.get("backend")), why)
        if self._embedder is None:
            return None
        idx = self._semantic.get(char.character_id)
        if idx is None:
            cid = char.character_id
            idx = SemanticIndex(
                char.root, self._embedder,
                cache_dir=self.paths.runtime / "embeddings" / cid,
                min_score=cfg.get("min_score"), min_chars=int(cfg.get("min_chars") or 4),
                on_issue=lambda code, detail: errors.minor(code, "pipes", "semantic", cid, detail),
            )
            self._semantic[cid] = idx
        return idx

    def drop_pipes(self, char_id: str) -> None:
        """蒸留の後など、記憶ファイルが書き換わった時に作り直させる。"""
        for key in [k for k in self.pipes if k[0] == char_id]:
            del self.pipes[key]

    def _member_names(self, room: Room) -> list[str]:
        names = []
        for cid in room.members:
            c = self.registry.get(cid)
            names.append(f"{c.short_name}（@{c.short_name}）" if c else cid)
        return names

    def _sync_live_session_options(self, live: LiveSession, char: Character) -> LiveSession:
        spec_opts = getattr(getattr(live.session, "spec", None), "options", None)
        if isinstance(spec_opts, dict) and not spec_opts.get("_explicit_include_thoughts"):
            if corpus_log.is_enabled(char, self.settings):
                spec_opts["include_thoughts"] = True
            else:
                spec_opts.pop("include_thoughts", None)
        return live

    async def _session(self, turn: Turn, char: Character, kind: str) -> LiveSession:
        room = turn.room
        key = (room.room_id, char.character_id, kind)
        live = self.sessions.get(key)
        if live is not None:
            return self._sync_live_session_options(live, char)
        # 文脈を組む前に、別の端末で育った記憶を取り込む（memory_sync 有効時のみ）
        if self.modules.is_enabled("memory_sync"):
            await self.memory_pull(char.character_id, wait=float(self.settings.get("memory.pull_wait_sec", 5)))
        live = self.sessions.get(key)
        if live is not None:
            return self._sync_live_session_options(live, char)
        recent_n = int(self.settings.get("context.recent_messages", 20))
        recent = self.rooms.before(room.room_id, turn.start_index)[-recent_n:]
        system = context.build_system_context(
            char, room, member_names=self._member_names(room), recent=recent, model_kind=kind
        )
        adapter_id = char.adapter_for(kind)
        adapter = self.adapters.get(adapter_id)
        model = char.model_for(kind)
        opts = (
            dict(self.settings.get("adapters.openai_compat") or {}) if adapter_id == "openai_compat"
            else dict(self.settings.get("adapters.deepseek") or {}) if adapter_id == "deepseek"
            else {}
        )
        opts.update(char.provider.get("options", {}))
        if "context_cache" in char.provider and char.provider["context_cache"] is not None:
            opts["context_cache"] = bool(char.provider["context_cache"])
        effort_key = "effort_work" if kind == "work" else "effort_chat"
        if char.provider.get(effort_key):
            opts["effort"] = char.provider[effort_key]
        if "include_thoughts" in opts:
            opts["_explicit_include_thoughts"] = True
        elif corpus_log.is_enabled(char, self.settings):
            opts["include_thoughts"] = True
        opts.setdefault("context_cache", bool(self.settings.get("adapters.context_cache", True)))
        opts.setdefault("cache_ttl_sec", int(self.settings.get("adapters.cache_ttl_sec", 3600)))
        opts.setdefault("cache_disabled_models", list(self.settings.get("adapters.cache_disabled_models", []) or []))
        opts.setdefault("cache_caps_path", str(self.paths.runtime / "gemini_cache_unsupported.json"))
        opts.setdefault("_room_id", room.room_id)
        opts.setdefault("_character_id", char.character_id)
        history = [{"speaker": str(m.get("speaker") or ""), "text": str(m.get("text") or "")} for m in recent]
        spec = SessionSpec(model=model, model_kind=kind, system_context=system, history=history,
                           cache_key=f"{char.character_id}:{kind}", cache_prefix=context.static_prefix(char),
                           options=opts)
        session = adapter.open_session(spec)
        live = LiveSession(session=session, kind=kind,
                           last_seen=self.seen.get((room.room_id, char.character_id), turn.start_index))
        self.sessions[key] = live
        return live

    async def drop_sessions(self, char_id: str, room_id: Optional[str] = None) -> None:
        for key in [k for k in self.sessions if k[1] == char_id and (room_id is None or k[0] == room_id)]:
            live = self.sessions.pop(key)
            await live.session.close()
        for sk in [k for k in self.session_stores if k[1] == char_id and (room_id is None or k[0] == room_id)]:
            self.session_stores.pop(sk, None)
            self.last_assembled.pop(sk, None)
            self.seen.pop(sk, None)  # 作り直した文脈はルーム履歴から組み直すので、既読位置もこのターンから

    # ------------------------------------------------------------------ 実行前の確認（run_cmd の ask）

    async def request_approval(self, payload: dict[str, Any]) -> bool:
        """クライアントに approval.request を出して答えを待つ。誰も答えなければ断った扱い。"""
        rid = uuid.uuid4().hex[:10]
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self.approvals[rid] = fut
        self.approval_payloads[rid] = payload
        timeout = float(self.settings.get("tools.run_cmd.ask_timeout_sec", 300))
        self.emit("approval.request", {"request_id": rid, "timeout_sec": timeout, **payload})
        try:
            ok = bool(await asyncio.wait_for(fut, timeout))
        except asyncio.TimeoutError:
            ok = False
            errors.minor("M180", "tools", "approval", payload.get("command", "-"), "no_answer_timeout")
        finally:
            self.approvals.pop(rid, None)
            self.approval_payloads.pop(rid, None)
        self.emit("approval.done", {"request_id": rid, "approved": ok, "room_id": payload.get("room_id")})
        return ok

    def resolve_approval(self, request_id: str, approved: bool, always: bool = False) -> bool:
        """承認の答え。always（「〜を常に許可」）なら、payload の always をプログラム・サイト・フォルダの白リストに足す。"""
        fut = self.approvals.get(request_id)
        if fut is None or fut.done():
            return False
        if approved and always:
            spec = (self.approval_payloads.get(request_id) or {}).get("always") or {}
            from . import permissions

            if permissions.add(self.settings, str(spec.get("kind") or ""), str(spec.get("value") or "")):
                errors.minor("M780", "tools", "always_allow", str(spec.get("kind")), str(spec.get("value"))[:120])
                self.emit("permissions.changed", {"kind": spec.get("kind"), "value": spec.get("value")})
        fut.set_result(bool(approved))
        return True

    # ------------------------------------------------------------------ 時計（コアの放置蒸留だけ常駐。各モジュールの時計は modules/ が持つ）

    async def _clock_loop(self) -> None:
        """極小コア時計：放置蒸留チェックのみ。Heartbeat/リマインダー・サバスちゃん・記憶同期は各機能モジュールが独立所有する。"""
        while True:
            try:
                await self.check_idle_distill()
            except Exception as exc:  # 時計は止めない
                errors.minor("M000", "kernel", "distill_timer", "-", repr(exc))
            step = max(30.0, float(self.settings.get("distill.check_interval_sec", 3600) or 3600))
            await asyncio.sleep(step)

    # ------------------------------------------------------------------ 配布テンプレート

    def _template_meta(self, char_id: str) -> Optional[dict[str, Any]]:
        from .heartbeat import template_meta

        return template_meta(self.paths.templates, char_id)
