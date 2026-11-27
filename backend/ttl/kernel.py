"""ttl-core の常駐カーネル（docs/spec/01 §1）。

常駐するのはルーター・セッション管理・表面ログ書き出し・モジュール呼び出しの4つだけ。
蒸留・Tools・アダプタは呼ばれた時に読み込む。GUI も CUI もここを叩く1クライアント。
"""

from __future__ import annotations

import asyncio
import importlib
import json
import random
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from . import characters as chars_mod
from . import actions, affection, bundles, context, errors, memory
from .extensions import ExtensionHost
from . import reminders as reminders_mod
from .adapters import AdapterRegistry, ProviderSession, SessionSpec, ToolResult
from .characters import Character, CharacterRegistry
from .paths import Paths
from .rooms import Room, RoomStore
from .settings import Settings
from .surface import Shaper, SurfaceLog
from .toxic_pipes import SemanticIndex, ToxicPipes, make_embedder

Listener = Callable[[str, dict[str, Any]], Any]
MAX_TOOL_ROUNDS = 24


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


def res_is_target(kernel: "Kernel", scope: str, key: str) -> bool:
    try:
        return kernel.memory_target(scope, key) is not None
    except errors.TTLError:
        return False


class Kernel:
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
        self.work_sticky: dict[str, bool] = {}
        self.pipes: dict[tuple[str, str], ToxicPipes] = {}  # (character_id, room_id) -> 記憶パイプ
        # しおりの意味検索（キャラごと。ルームをまたいで同じ索引を使う）。設定が変わったら作り直す
        self._semantic: dict[str, SemanticIndex] = {}
        self._semantic_cfg: Any = object()
        self._embedder: Any = None
        self._clock: Optional[asyncio.Task] = None
        self.last_user_input = 0.0  # どこかの部屋でユーザーが最後に打った時刻（Heartbeat の割り込み禁止に使う）
        self._last_ping_at = 0.0    # どのキャラでも、最後に Heartbeat が鳴った時刻
        self._git_missing_noted = False
        self._memsync_lock: Optional[asyncio.Lock] = None
        self._limit_noted = ""  # 自動の上限に当たったことを知らせた日
        from .os_notify import Notifier
        from .reminders import ReminderStore

        self.notifier = Notifier(self.paths.user_data, self.paths.workspace, self.paths.templates,
                                 enabled=lambda: bool(self.settings.get("reminders.os_notify", True)))
        self.reminders = ReminderStore(self.paths.user_data / "reminders.json", self.notifier)
        self._distill_lock = asyncio.Lock()
        self.approvals: dict[str, asyncio.Future] = {}
        from .changes import ChangeStore

        # AI が書き換えたファイルの控え（発言ごと）。差分を見せて、その発言の分を戻す
        self.changes = ChangeStore(self.paths.runtime / "changes",
                                   keep_turns=int(self.settings.get("changes.keep_turns", 300)),
                                   max_file_bytes=int(self.settings.get("changes.max_file_kb", 2048)) * 1024)
        from .origins import OriginStore

        # ファイルを作った会話窓（右画面の一覧で、横にルームのアイコンを出す）
        self.origins = OriginStore(self.paths.runtime / "origins.json")
        self.ext = ExtensionHost(self.paths.extensions, [])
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

    async def start(self) -> None:
        if self._clock is None:
            if self.settings.get("reminders.enabled", True):
                try:  # 前に頼んだ分で、まだ OS に予約していないものを予約する
                    await asyncio.to_thread(self.reminders.schedule_missing)
                except Exception as exc:
                    errors.minor("M321", "kernel", "reminder_sync", "-", repr(exc))
            self._clock = asyncio.create_task(self._clock_loop())

    async def stop(self) -> None:
        if self._clock:
            self._clock.cancel()
            self._clock = None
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
                errors.minor("M260", "kernel", "emit", event, repr(exc))

    def notice(self, line: str) -> None:
        self.emit("notice", {"line": line})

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
                                "icon_v": bundles.icon_version(bundles.char_icon_file(c.root, c.meta))})
        return out

    def room_icon_version(self, room: Room) -> Optional[int]:
        if room.kind == "private":
            c = self.registry.get(room.members[0]) if room.members else None
            return bundles.icon_version(bundles.char_icon_file(c.root, c.meta)) if c else None
        return bundles.icon_version(bundles.room_icon_file(self.paths.rooms, room.icon))

    def find_room(self, name: str) -> Optional[Room]:
        """ルームID か、キャラ名（→ そのキャラの個チャ）で引く。"""
        room = self.rooms.get(name) or self.rooms.get(f"dm:{name}")
        if room:
            return room
        char = self.registry.resolve(name)
        return self.rooms.get(f"dm:{char.character_id}") if char else None

    # ------------------------------------------------------------------ ルームの設定（docs/spec/03 §1）

    async def update_room(self, room_id: str, changes: dict[str, Any]) -> Room:
        """作った後で部屋の種類・モデル・トーク画面・メンバー・順番・掛け合い・ワークスペースを変える。"""
        if "workspace" in changes and changes["workspace"] not in (None, "default") \
                and changes["workspace"] not in self.workspace_roots():
            raise ValueError(f"知らないワークスペース: {changes['workspace']}")
        before = self.rooms.get(room_id)
        old = dict(before.__dict__) if before else {}
        room = self.rooms.update(room_id, changes, known={c.character_id for c in self.registry})
        if room.kind == "private":
            self.rooms.load(list(self.registry))  # キャラの初期値に戻した項目を読み直す
            room = self.rooms.get(room_id) or room
        # 初期文脈（メンバー・部屋の名前・作業モード）が変わる時はセッションを作り直す。画面の会話は続く [C3]
        if any(old.get(k) != getattr(room, k) for k in ("members", "display_name", "purpose", "model")):
            for key in [k for k in self.sessions if k[0] == room_id]:
                await self.sessions.pop(key).session.close()
        if old.get("purpose") != room.purpose or old.get("model") != room.model:
            self.work_sticky.pop(room_id, None)
        self.emit("room.updated", room.to_json())
        return room

    async def delete_room(self, room_id: str) -> bool:
        room = self.rooms.get(room_id)
        if room is None or room.kind != "group":
            return False
        await self.cancel(room_id)
        for key in [k for k in self.sessions if k[0] == room_id]:
            await self.sessions.pop(key).session.close()
        for key in [k for k in self.pipes if k[1] == room_id]:
            del self.pipes[key]
        icon = room.icon
        ok = self.rooms.delete(room_id)
        if ok:
            bundles.set_room_icon(self.paths.rooms, room_id, None) if icon else None
            self.emit("room.deleted", {"room_id": room_id})
        return ok

    def focus_room(self, room_id: str) -> dict[str, Any]:
        """ユーザーが表示ルームを切り替えた。立ち絵の出し入れ用に表面ログへ room_change を書く（05 §3）。"""
        room = self.rooms.get(room_id)
        if room is None:
            raise errors.TTLError("F280", "router", "focus", f"room_not_found:{room_id}")
        rec = self.surface.write({"type": "room_change", "room_id": room_id, "members": list(room.members)})
        self.ext.on_room_change({"room_id": room_id}, room_id, list(room.members))
        return rec

    # ------------------------------------------------------------------ ワークスペース（01 §4）

    def workspace_roots(self) -> dict[str, Path]:
        """名前 → フォルダ。default はインストール時に作った場所（settings の workspaces.default で変えられる）。"""
        conf = dict(self.settings.get("workspaces") or {})
        roots = {"default": Path(conf.pop("default", None) or self.paths.workspace)}
        for name, path in conf.items():
            if path:
                roots[str(name)] = Path(path)
        return roots

    def workspace_for(self, room: Optional[Room] = None, name: Optional[str] = None) -> Path:
        roots = self.workspace_roots()
        want = name or (room.workspace if room else "default") or "default"
        if want not in roots:
            errors.minor("M040", "kernel", "workspace", want, "unknown_workspace_use_default")
            want = "default"
        root = roots[want]
        root.mkdir(parents=True, exist_ok=True)
        return root

    def add_workspace(self, name: str, path: str) -> dict[str, str]:
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,31}", name or ""):
            raise ValueError(f"ワークスペースの名前は英数字・_・- だけ: {name}")
        from . import secret_guard

        p = Path(path).expanduser()
        if not p.is_absolute():
            raise ValueError(f"絶対パスで: {path}")
        r = p.resolve()
        if r == Path(r.anchor) or r == Path.home().resolve():
            raise ValueError(f"ドライブやホームのまるごとはワークスペースにしない: {path}")
        if secret_guard.overlaps_protected(r):
            raise ValueError(f"TTL の設定と記憶の置き場と重なる場所はワークスペースにしない: {path}")
        p.mkdir(parents=True, exist_ok=True)
        conf = dict(self.settings.get("workspaces") or {})
        conf[name] = str(p)
        self.settings.set("workspaces", conf)
        return {k: str(v) for k, v in self.workspace_roots().items()}

    def default_workspace(self, members: list[str]) -> str:
        """新しい部屋の場所の初期値。メンバーの並び順で、既定の場所を持つ最初のキャラのもの（無ければ default）。"""
        roots = self.workspace_roots()
        for cid in members:
            c = self.registry.get(cid)
            ws = str((c.meta.get("workspace") if c else None) or "")
            if ws and ws in roots:
                return ws
        return "default"

    def create_group(self, room_id: str, display_name: str, members: list[str], purpose: str = "chat",
                     model: str = "chat", workspace: Optional[str] = None) -> Room:
        """グループを作る。workspace を渡さなければメンバーの既定の場所から決める。"""
        ws = workspace or self.default_workspace(members)
        if ws != "default" and ws not in self.workspace_roots():
            raise ValueError(f"知らないワークスペース: {ws}")
        return self.rooms.create_group(room_id, display_name, members, purpose, model, ws)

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

    def remove_workspace(self, name: str) -> dict[str, str]:
        """登録を外すだけ。フォルダの中身は消さない。使っていたルームは default に戻る。"""
        if name == "default":
            raise ValueError("default は外せない")
        conf = dict(self.settings.get("workspaces") or {})
        conf.pop(name, None)
        self.settings.set("workspaces", conf)
        return {k: str(v) for k, v in self.workspace_roots().items()}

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
                m = re.search(r"[@＠]" + re.escape(alias) + tail, text, re.IGNORECASE)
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
        cfg = {**(self.settings.get("router.a2a") or {}), **(room.a2a or {})}
        return bool(cfg.get("enabled", True)), int(cfg.get("max_hops", 4))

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
            raise errors.TTLError("F280", "router", "post", f"room_not_found:{room_id}")
        if kind in ("user", "action"):  # 頼んであったリマインダーは上限でも届ける
            self.check_daily_limit()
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
                text, kind = actions.ACTIONS[key]["text"], "action"
        attachments = list(attachments or [])
        images = self._attachment_images(room, attachments)
        audio = self._attachment_audio(attachments)
        body = text
        if body.lstrip().startswith("/work"):
            body = body.lstrip()[5:].lstrip()
        shown = (body + "".join(_format_attachment(a) for a in attachments)).strip()
        if kind in ("user", "action"):
            # ユーザーからの入力：その部屋のキャラ全員の退屈・連投を戻す（ping とリマインダーは入力に数えない）
            self.last_user_input = time.time()
            for cid in room.members:
                c = self.registry.get(cid)
                if c is not None:
                    memory.on_user_input(c, self._template_meta(cid))
        start = self.rooms.count(room_id)  # 通し番号（履歴の窓がずれても変わらない）
        user_msg = self.rooms.append(room_id, speaker="user", name=name or self._user_name(room), text=shown, kind=kind,
                                     extra={**({"images": len(images)} if images else {}),
                                            **({"audio": len(audio)} if audio else {})} or None)
        kind_model = self._model_kind(room, text, attachments)
        responders = [target] if target else self.responders(room, body, mentions)
        turn = Turn(room=room, start_index=start, images=images, audio=audio, user_msg_id=user_msg["id"])
        task = asyncio.create_task(self._run(turn, responders, kind_model, body))
        self.runs[room_id] = RoomRun(task=task)
        task.add_done_callback(lambda t, rid=room_id: self._finish_run(rid, t))
        return task

    def _attachment_images(self, room: Room, attachments: list[dict[str, Any]]) -> list[tuple[str, bytes]]:
        """kind: image の添付を読む（ワークスペースの path か、画面から来た data）。読めないものは捨てる。"""
        import base64

        from .tools import IMAGE_TYPES, MAX_IMAGE_BYTES, ToolError, safe_path

        out: list[tuple[str, bytes]] = []
        for a in attachments:
            if a.get("kind") != "image":
                continue
            try:
                if a.get("data"):
                    raw = str(a["data"])
                    mime = str(a.get("mime") or "")
                    if raw.startswith("data:"):
                        head, raw = raw.split(",", 1)
                        mime = mime or head[5:].split(";", 1)[0]
                    data = base64.b64decode(raw)
                else:
                    p = safe_path(self.workspace_for(room), str(a.get("path", "")))
                    mime = IMAGE_TYPES.get(p.suffix.lower(), "")
                    data = p.read_bytes()
            except (ToolError, OSError, ValueError) as exc:
                errors.minor("M040", "router", "attachment", str(a.get("path") or a.get("name") or "-"), repr(exc))
                continue
            if mime not in IMAGE_TYPES.values() or not data or len(data) > MAX_IMAGE_BYTES:
                errors.minor("M040", "router", "attachment", str(a.get("name") or a.get("path") or "-"),
                             f"image_rejected mime={mime} size={len(data)}")
                continue
            out.append((mime, data))
        return out

    def _attachment_audio(self, attachments: list[dict[str, Any]]) -> list[tuple[str, bytes]]:
        """kind: audio の添付（画面が録った声、data URL）を読む。文字起こしはしない。"""
        from . import voice

        out: list[tuple[str, bytes]] = []
        for a in attachments:
            if a.get("kind") != "audio":
                continue
            raw = str(a.get("data") or "")
            mime = str(a.get("mime") or "")
            if raw.startswith("data:"):
                mime = mime or raw[5:].split(",", 1)[0].split(";", 1)[0]
            try:
                data = voice.decode(raw)
            except voice.VoiceError as exc:
                errors.minor("M330", "router", "attachment", "audio", str(exc))
                continue
            mime = voice.plain_mime(mime)
            if not mime.startswith("audio/"):
                errors.minor("M330", "router", "attachment", "audio", f"audio_rejected mime={mime}")
                continue
            out.append((mime, data))
        return out

    async def _heard_for(self, turn: Turn, char: Character, fresh: bool, kind: str = "chat") -> tuple[list[tuple[str, bytes]], str]:
        """このキャラに渡す声と、プロンプトに添える一言。
        声を聞けるアダプタ（Gemini など）には録った声をそのまま渡す。聞けないアダプタ（Claude）にだけ、1回文字にして渡す。"""
        if not turn.audio or not fresh:
            return [], ""
        if getattr(self.adapters.get(char.adapter_for(kind)), "hears_audio", False):
            return list(turn.audio), "🎤 ユーザーの声が付いてる。聞いて、その中身に返事して。"
        if turn.heard_text is None:
            from . import voice

            texts = []
            for mime, data in turn.audio:
                try:
                    texts.append(await voice.transcribe_bytes(data, mime, self.settings.get("voice.model")))
                except voice.VoiceError:
                    pass
            turn.heard_text = " ".join(t for t in texts if t)
        if turn.heard_text:
            return [], f"🎤 ユーザーの声（文字にしたもの）：{turn.heard_text}"
        return [], "🎤 ユーザーの声が届いたけど、聞き取れなかった。"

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
            errors.minor("M260", "ext", "event", ext or "-", "extension_not_enabled")
            return None
        if not self.ext.can_send(ext, str(etype)):
            # 宣言（extension.json の sends_events と capabilities: post_ext_event）が無い入力は受け取らない
            errors.minor("M260", "ext", "event", ext, f"not_declared:{etype}")
            return None
        char = self.registry.resolve(str(payload.get("character_id", "")))
        if char is None:
            return None
        room_id = payload.get("room_id") or f"dm:{char.character_id}"
        if etype == "touch":
            part = payload.get("part", "")
            gesture = payload.get("gesture", "")
            desc = {"pat": "撫でられた", "poke": "つつかれた", "tap": "触られた"}.get(gesture, gesture or "触られた")
            where = {"head": "頭を", "cheek": "ほっぺを", "hand": "手を"}.get(part, f"{part}を" if part else "")
            return await self.post(room_id, f"（{where}{desc}）", kind="action", target=char.character_id)
        if etype == "voice_text":
            return await self.post(room_id, str(payload.get("text", "")))
        errors.minor("M260", "ext", "event", ext, f"unknown_type:{etype}")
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
                        errors.minor("M280", "router", "a2a", room.room_id, f"max_hops={max_hops}")
                        queue.clear()
                        break
                    hops += 1
                    queue.append(nxt)
        except errors.TTLError as exc:
            exc.record()
            self.notice(exc.marker)
            return
        except Exception as exc:  # 想定外（ネット切れなど）でも黙って消さない。記録して画面に出す
            err = errors.TTLError("F281", "router", "turn", f"{type(exc).__name__}:{str(exc)[:160]}")
            err.record()
            self.notice(err.marker)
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
            lines.append(f"{m.get('name', m.get('speaker'))}: {m['text']}{tail}")
        return "\n".join(lines) or "（続けて）", new

    def peek_room_logs(self, char: Character, current_room_id: str, *, max_rooms: int = 3, per_room: int = 6,
                       hours: float = 24.0) -> list[dict[str, Any]]:
        """char 以外のキャラがいて、ユーザーが最近話したルームの直近の会話（新しいルーム順）。読むだけ。

        いま話しているルームと、ほかのキャラがいないルームは入れない。Heartbeat の ping も入れない。
        """
        if float(hours) <= 0:  # 期間なし（ts は 1ms に丸めるので、now と比べると今の発言が入ることがある）
            return []
        since = time.time() - float(hours) * 3600
        found = []
        for r in self.rooms.list():
            if r.room_id == current_room_id:
                continue
            others = [cid for cid in r.members if cid != char.character_id]
            if not others:
                continue
            msgs = [m for m in self.rooms.history(r.room_id)
                    if m.get("kind") in ("user", "char") and float(m.get("ts") or 0) >= since
                    and str(m.get("text") or "").strip()]
            if not any(m.get("kind") == "user" for m in msgs):
                continue
            names = []
            for cid in others:
                c = self.registry.get(cid)
                names.append(c.short_name if c else cid)
            lines = [f"{m.get('name') or m.get('speaker')}: {' '.join(str(m.get('text')).split())[:100]}"
                     for m in msgs[-max(1, int(per_room)):]]
            found.append((float(msgs[-1].get("ts") or 0), {"room": r.display_name, "kind": r.kind,
                                                          "members": names, "lines": lines}))
        found.sort(key=lambda x: x[0], reverse=True)
        return [f for _, f in found[: max(0, int(max_rooms))]]

    def pipes_for(self, char: Character, room_id: str) -> ToxicPipes:
        """キャラ × ルームの記憶パイプ（全メモ・クリップボード・read_memory・しおり）。"""
        key = (char.character_id, room_id)
        pipes = self.pipes.get(key)
        if pipes is None:
            pipes = ToxicPipes(char.root, room_id=room_id, char_name=char.short_name,
                               session_header=lambda: memory.scratchpad_template(char, room_id),
                               semantic=self.semantic_for(char))
            if pipes.bookmark_hint.last_error_code:
                errors.minor("M224", "pipes", "routes", char.character_id, "associative_routes.json")
            if pipes.bookmark_hint.fulltext_error_code:
                errors.minor("M225", "pipes", "fulltext", char.character_id, "sqlite3 FTS5")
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

    def _member_names(self, room: Room) -> list[str]:
        names = []
        for cid in room.members:
            c = self.registry.get(cid)
            names.append(f"{c.short_name}（@{c.short_name}）" if c else cid)
        return names

    async def _session(self, turn: Turn, char: Character, kind: str) -> LiveSession:
        room = turn.room
        key = (room.room_id, char.character_id, kind)
        live = self.sessions.get(key)
        if live is not None:
            return live
        recent_n = int(self.settings.get("context.recent_messages", 20))
        recent = self.rooms.before(room.room_id, turn.start_index)[-recent_n:]
        system = context.build_system_context(
            char, room, member_names=self._member_names(room), recent=recent, model_kind=kind
        )
        adapter = self.adapters.get(char.adapter_for(kind))
        model = char.model_for(kind)
        opts = dict(char.provider.get("options", {}))
        effort_key = "effort_work" if kind == "work" else "effort_chat"
        if char.provider.get(effort_key):
            opts["effort"] = char.provider[effort_key]
        opts.setdefault("context_cache", bool(self.settings.get("adapters.context_cache", True)))
        opts.setdefault("cache_ttl_sec", int(self.settings.get("adapters.cache_ttl_sec", 3600)))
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

    async def drop_sessions(self, char_id: str, room_id: Optional[str] = None) -> None:
        for key in [k for k in self.sessions if k[1] == char_id and (room_id is None or k[0] == room_id)]:
            live = self.sessions.pop(key)
            await live.session.close()
        for sk in [k for k in self.session_stores if k[1] == char_id and (room_id is None or k[0] == room_id)]:
            self.session_stores.pop(sk, None)
            self.last_assembled.pop(sk, None)
            self.seen.pop(sk, None)  # 作り直した文脈はルーム履歴から組み直すので、既読位置もこのターンから

    async def _speak(self, turn: Turn, char: Character, kind: str) -> str:
        room = turn.room
        live = await self._session(turn, char, kind)
        run = self.runs.get(room.room_id)
        if run:
            run.speaking = live
        heard, new_msgs = self._input_for(room, char, live)
        state = memory.load_state(char)
        # 記憶のしおり：当たった記憶ファイルの場所だけ発言の前に添える。中身は要る時に read_memory で読む
        pipes = self.pipes_for(char, room.room_id)
        private = room.kind == "private" and bool(state.get("private_mode_unlocked"))
        pipes.denied_scopes = set() if private else {"PRIVATE_CORE"}
        if pipes.bookmark_hint.semantic is None:
            pipes.bookmark_hint.semantic = self.semantic_for(char)  # 設定で ON にした時
        # 意味検索は埋め込み API を 1 回呼ぶことがあるので、イベントループを止めないよう別スレッドで
        hints = await asyncio.to_thread(pipes.find_bookmark_hints, heard)
        hint_block = pipes.bookmark_hint.format_hint_block(hints)
        toolbox = self._toolbox(turn, char)
        tools = toolbox.specs_for(kind, auto=room.purpose == "custom" and room.model == "auto")
        force_tool = _force_tool(tools, new_msgs, state, has_hints=bool(hints))
        # 好感度の段階：いまの距離感を毎ターン発言の直前に添える（セッションの文脈はキャッシュされて、上がった好感度に追いつかないため）
        first = not any(m.get("speaker") == char.character_id for m in self.rooms.history(room.room_id))
        tone = affection.turn_note(char.meta, state, self._template_meta(char.character_id),
                                   first=first and room.kind == "private")
        # ユーザーが添えた画像・声は、そのユーザー発言をまだ受け取っていないキャラにだけ付ける
        fresh = any(m.get("id") == turn.user_msg_id for m in new_msgs)
        sound, sound_note = await self._heard_for(turn, char, fresh, kind)
        is_heartbeat = any(m.get("kind") == "heartbeat" for m in new_msgs)
        ext_before_notes: list[str] = []
        ext_before_images: list[tuple[str, bytes]] = []
        if self.ext.modules:
            before_ctx = {
                "room_id": room.room_id,
                "room_kind": room.kind,
                "speaker": char.character_id,
                "state": dict(state),
                "user_messages": [dict(m) for m in new_msgs],
                "is_heartbeat": is_heartbeat,
                "workspace": str(self.workspace_for(room)),
                # 他のルームの最近の会話（読むだけ）。拡張機能が要る時だけ呼ぶ（いろはの覗き見：TTL の画面は写さず、ログで読む）
                "read_room_logs": lambda **kw: self.peek_room_logs(char, room.room_id, **kw),
            }
            before_res = await asyncio.to_thread(self.ext.on_before_turn, before_ctx)
            if before_res.get("state_patch"):
                state = memory.merge_event_state(char, before_res["state_patch"])
            if before_res.get("mode"):
                memory.set_mode(char, before_res["mode"])
                state = memory.load_state(char)
            ext_before_notes = list(before_res.get("prompt_notes") or [])
            ext_before_images = list(before_res.get("images") or [])
        prompt = "\n\n".join(p for p in (hint_block, tone, *ext_before_notes, heard, sound_note) if p)
        images = (turn.images if fresh else []) + sound + ext_before_images or None
        ext_ctx = {"room_id": room.room_id, "speaker": char.character_id}
        used_tools: list[str] = []
        turn_tool_rounds: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = []

        # Stateless + ContextAssembler（docs/spec/11）：毎ターン 4 層を新鮮に組み立て、モデル横断で履歴を共有
        store_key = (room.room_id, char.character_id)
        recent_n = int(self.settings.get("context.recent_messages", 20))
        compress_age = int(self.settings.get("context.tool_compress_age", 2))
        recent_msgs = self.rooms.before(room.room_id, turn.start_index)[-recent_n:]

        def assemble(heard_text: str) -> tuple[context.SessionStore, context.AssembledContext]:
            st = self.session_stores.setdefault(store_key, context.SessionStore())
            self._sync_store(st, char, room, turn, recent_n)
            asm = context.ContextAssembler.assemble(
                char,
                room,
                member_names=self._member_names(room),
                recent=recent_msgs,
                model_kind=kind,
                state=state,
                store=st,
                heard=heard_text,
                hint_block=hint_block,
                tone=tone,
                ext_notes=ext_before_notes,
                sound_note=sound_note,
                max_turns=recent_n,
                compress_age=compress_age,
            )
            return st, asm

        store, assembled = assemble(heard)
        # 7割判定の一段目：送る前に、組んだ文脈の推定トークンで見る（長い貼り付けで溢れる前に手を打つ）
        pre = await self._precheck_context(turn, char, kind, live, assembled, assemble, heard)
        if pre is not None:
            live, store, assembled, heard = pre
            pipes = self.pipes_for(char, room.room_id)  # 蒸留で作り直した記憶パイプ
            toolbox = self._toolbox(turn, char)
            if run:
                run.speaking = live
            prompt = "\n\n".join(p for p in (hint_block, tone, *ext_before_notes, heard, sound_note) if p)
        self.last_assembled[store_key] = assembled

        turn_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:4]
        if self.settings.get("context.debug_dump", False):
            assembled.dump_jsonl(
                self.paths.runtime / "context_debug.jsonl",
                room_id=room.room_id,
                speaker=char.character_id,
                model=char.model_for(kind),
                turn_id=turn_id,
            )
        shaper = Shaper(
            room_id=room.room_id, turn_id=turn_id, speaker=char.character_id, speaker_name=char.display_name,
            mode=str(state.get("current_mode") or "default"), modes=char.emotion_modes,
            tag_deltas=char.meta.get("emotion_tags"), extra_filters=char.surface_filters,
            on_mode=lambda m: memory.set_mode(char, m),
            initial_emotion=state.get("voice_emotion"),
            on_emotion=lambda e: memory.save_voice_emotion(char, e),
            on_state_delta=lambda d: memory.apply_state_deltas(char, d),
            affection_tags=affection.enabled(char.meta, self._template_meta(char.character_id)),
        )
        self.surface.write({"type": "turn_start", "room_id": room.room_id, "turn_id": turn_id,
                            "speaker": char.character_id, "speaker_name": char.display_name})
        if self.settings.get("changes.enabled", True):
            toolbox.changes = self.changes.turn(room.room_id, turn_id, char.character_id, self.workspace_for(room))
        reason = "done"
        try:
            async def consume(stream) -> list:
                calls = []
                async for d in stream:
                    if d.kind == "text":
                        for rec in shaper.feed(self.ext.on_raw_text(ext_ctx, d.text)):
                            self._write_speech(ext_ctx, rec)
                    elif d.kind == "tool_call" and d.tool_call:
                        calls.append(d.tool_call)
                return calls

            max_steps = self._max_steps(kind)
            steps = 0
            refused = 0
            calls = await consume(live.session.send(prompt, tools, force_tool=force_tool, images=images, assembled=assembled))
            while calls:
                if steps >= max_steps:
                    # 上限：もう実行せず、ここまでの結果で言葉にさせる（呼び出しには必ず答えを返して履歴を壊さない）
                    if refused == 0:
                        errors.minor("M282", "router", "max_steps", f"{char.character_id}@{room.room_id}",
                                     f"{kind}={max_steps}")
                    if refused >= 2:
                        break
                    refused += 1
                    results: list[ToolResult] = [
                        ToolResult(c.call_id, c.name, "ツールを呼べる回数の上限。もう呼ばずに、ここまでの結果で答えて。", True)
                        for c in calls]
                else:
                    steps += 1
                    used_tools.extend(c.name for c in calls)
                    results = [await toolbox.run(c) for c in calls]
                    if toolbox.used_write_tool and room.purpose == "custom" and room.model == "auto":
                        self.work_sticky[room.room_id] = True
                turn_tool_rounds.append((
                    [{"call_id": c.call_id, "name": c.name, "args": dict(c.args or {})} for c in calls],
                    [{"call_id": r.call_id, "name": r.name, "content": r.content, "is_error": r.is_error} for r in results],
                ))
                calls = await consume(live.session.send_tool_results(results, tools))
            for rec in shaper.finish():
                self._write_speech(ext_ctx, rec)
        except asyncio.CancelledError:
            reason = "cancel"
            await live.session.cancel()
            self.surface.write({"type": "cancel", "room_id": room.room_id, "turn_id": turn_id,
                                "speaker": char.character_id, "speaker_name": char.display_name})
            errors.minor("M281", "router", "cancel", room.room_id, turn_id)
            raise
        except Exception:
            reason = "error"
            raise
        finally:
            said = shaper.spoken_text
            interrupted = reason != "done"
            touched = bool(toolbox.changes and toolbox.changes.touched)
            if said or interrupted or touched:  # 黙ってファイルだけ書いた発言も、差分を出せるように残す
                self.rooms.append(room.room_id, speaker=char.character_id, name=char.short_name,
                                  text=said, kind="char", interrupted=interrupted, extra={"turn_id": turn_id})
            live.last_seen = self.seen[store_key] = self.rooms.count(room.room_id)
            # 履歴の正本は手元メモ③（全メモ）。先にそこへ書いて、その見出しで控え（SessionStore）をつなぐ
            log_turn = self._auto_log(turn, char, pipes, new_msgs, said, interrupted, turn_id=turn_id)
            store.record_turn(
                user_text="" if is_heartbeat else heard,
                assistant_text=said + ("（途中で止まった）" if interrupted else ""),
                tool_rounds=turn_tool_rounds,
                meta={"turn_id": turn_id, "model_kind": kind, "is_heartbeat": is_heartbeat,
                      **({"log_turn": log_turn} if log_turn else {})},
            )
            if (said and context.spillover_enabled(char)
                    and any(context.is_spillover_tag(t) for t in shaper.event_tags)):
                # 手元メモ v2.0 ②本音ログ：蒸留しても残す（キャラごとに character.json の memory.spillover_log で ON）
                try:
                    memory.record_spillover(char, room.room_id, content=said,
                                            trigger="" if is_heartbeat else heard,
                                            refs=[h.path for h in hints])
                except OSError:
                    pass
            if self.ext.modules:
                touched_files = (
                    list(((toolbox.changes.rec or {}).get("files") or {}).keys())
                    if toolbox.changes
                    else []
                )
                after_ctx = {
                    "room_id": room.room_id,
                    "room_kind": room.kind,
                    "speaker": char.character_id,
                    "state": memory.load_state(char),
                    "user_messages": [dict(m) for m in new_msgs],
                    "reply_text": said,
                    "event_tags": list(shaper.event_tags),
                    "tool_names": list(used_tools),
                    "touched_files": touched_files,
                    "interrupted": interrupted,
                    "is_heartbeat": is_heartbeat,
                }
                after_res = await asyncio.to_thread(self.ext.on_after_turn, after_ctx)
                if after_res.get("state_patch"):
                    memory.merge_event_state(char, after_res["state_patch"])
                if after_res.get("state_deltas"):
                    ops = {k: ("+", float(v)) for k, v in after_res["state_deltas"].items()}
                    memory.apply_state_deltas(char, ops)
                if after_res.get("mode"):
                    memory.set_mode(char, after_res["mode"])
            if toolbox.changes is not None:
                ws_root = self.workspace_for(room)
                for rel in toolbox.changes.created:  # run_cmd で増えた分も（ツールの分は Toolbox が先に付けている）
                    self.origins.mark(ws_root, rel, room.room_id, char.character_id)
                for rel in toolbox.changes.removed:
                    if not (ws_root / rel).exists():
                        self.origins.drop(ws_root, rel)
            if touched:
                self.emit("changes.turn", {"room_id": room.room_id, "turn_id": turn_id})
            if touched or toolbox.used_write_tool:  # 控えを切っていても、書いたら一覧を読み直させる
                self.emit("workspace.changed", {"room_id": room.room_id, "turn_id": turn_id})
            self.surface.write({"type": "turn_end", "room_id": room.room_id, "turn_id": turn_id, "reason": reason})
            if run:
                run.speaking = None
        await self._maybe_rotate(char, room.room_id, live)
        return said

    def _max_steps(self, kind: str) -> int:
        default = MAX_TOOL_ROUNDS
        try:
            return max(1, int(self.settings.get(f"agent.max_steps.{kind}", default)))
        except (TypeError, ValueError):
            return default

    def _write_speech(self, ctx: dict[str, Any], rec: dict[str, Any]) -> None:
        """表面ログへ書く前に、モジュール型拡張の on_speech_chunk を通す（06 §2.3）。"""
        if rec.get("type") == "speech":
            rec = self.ext.on_speech_chunk(ctx, rec)
        self.surface.write(rec)

    def _auto_log(self, turn: Turn, char: Character, pipes: ToxicPipes, heard: list[dict[str, Any]],
                  said: str, interrupted: bool, *, turn_id: str = "") -> str:
        """全メモ：受け取った発言と自分の発言を、整形済みのまま手元メモへ機械的に追記する。

        手元メモ③が会話履歴の正本。書いたターンの見出し（「### [日時] turn=N id=…」）を返す。書かなかった・
        書けなかった時は空文字。
        """
        # Heartbeat の ping は記憶の入力にしない（キャラの返事だけ残す）
        others = [(str(m.get("name") or m.get("speaker")),
                   str(m.get("text", "")) + ("（途中で止まった）" if m.get("interrupted") else ""))
                  for m in heard if m.get("kind") != "heartbeat"]
        reply = said + ("（途中で止まった）" if interrupted else "")
        if not others and not reply:
            return ""
        res = pipes.append_auto_log(user_text="", reply_text=reply, other_messages=others, turn_id=turn_id)
        if not res.get("ok"):
            errors.minor("M221", "pipes", "auto_log", f"{char.character_id}@{turn.room.room_id}",
                         str(res.get("message", "")))
            return ""
        if res.get("needs_distill_hint"):
            turn.distill_requests.add(char.character_id)  # 全メモが閾値を超えたので、このターンの後に蒸留する
            turn.full_logs.add(char.character_id)
        return str(res.get("header") or "")

    def _sync_store(self, store: context.SessionStore, char: Character, room: Room, turn: Turn,
                    recent_n: int) -> str:
        """控え（SessionStore）を正本（手元メモ③）に合わせる。足りない分は、正本より前のルーム履歴で補う。

        再起動の直後は③のターンから、蒸留の直後（③が空）はルーム履歴の直近 recent_n 件から組み直す。
        """
        group = room.kind == "group"
        log = context.turns_from_log(memory.scratchpad_turn_blocks(char, room.room_id), char.short_name,
                                     group=group)
        had = bool(store.log_keys())
        status = store.sync_with_log(log)
        if had and status == "rebuilt":
            # 控えがあったのに正本とずれていた（蒸留に失敗して退避した・別端末の記憶と合流した など）
            errors.minor("M205", "sessions", "store_rebuilt", f"{char.character_id}@{room.room_id}",
                         f"log_turns={len(log)}")
        if status != "ok" and len(store.turns) < recent_n:
            hist = self.rooms.before(room.room_id, turn.start_index)
            older = self._room_before_log(hist, char.character_id, log)
            store.backfill_from_room(older[-recent_n:], char.character_id, group=group, limit=recent_n)
        return status

    @staticmethod
    def _room_before_log(hist: list[dict[str, Any]], speaker_id: str,
                         log: list[context.SessionTurn]) -> list[dict[str, Any]]:
        """ルーム履歴のうち、正本（手元メモ③）の最初のターンより前の分。③が空なら全部。

        ③の見出しの id とルーム履歴の turn_id で突き合わせる。見つからない時は重ならないよう何も足さない。
        """
        if not log:
            return list(hist)
        first = str(log[0].meta.get("log_turn") or "")
        tid = first.split(" id=", 1)[1].strip() if " id=" in first else ""
        if not tid:
            return []
        idx = next((i for i, m in enumerate(hist) if m.get("turn_id") == tid), None)
        if idx is None:
            return []
        # 最初のターンが聞いた発言は、その前の自分の発言の直後から。そこまでが「前の分」
        prev = next((i for i in range(idx - 1, -1, -1) if hist[i].get("speaker") == speaker_id), None)
        return list(hist[: prev + 1]) if prev is not None else []

    async def _precheck_context(self, turn: Turn, char: Character, kind: str, live: LiveSession,
                                assembled: context.AssembledContext, assemble, heard: str):
        """7割判定の一段目（送る前）。組んだ文脈の推定トークンが上限の7割を超えそうなら、送る前に手を打つ。

        1. 手元メモ③に未蒸留の分があれば、先に蒸留して文脈を作り直す（M203）。
        2. それでも入らなければ、古い履歴（Layer C）を外し、最後に今回の発言（長い貼り付け）の途中を省く（M204）。
        何もしなくてよければ None。手を打ったら (live, store, assembled, heard) を返す。
        二段目（モデルが返した実測トークン）は今までどおり _maybe_rotate が見る。
        """
        limit = live.session.context_limit() or 0
        ratio = float(self.settings.get("context.rotate_ratio", 0.7))
        if not limit or not self.settings.get("context.precheck", True):
            return None
        budget = int(limit * ratio)
        est = assembled.token_breakdown()["total"]
        if est <= budget:
            return None
        room = turn.room
        where = f"{char.character_id}@{room.room_id}"
        store = self.session_stores.get((room.room_id, char.character_id))
        if memory.scratchpad_buffer(char, room.room_id):
            errors.minor("M203", "sessions", "precheck", where, f"est={est}/{limit}")
            if not await self.run_distill(char, room.room_id, reason="context_precheck"):
                await self.drop_sessions(char.character_id, room.room_id)
            live = await self._session(turn, char, kind)
            store, assembled = assemble(heard)
            est = assembled.token_breakdown()["total"]
        if est > budget:
            hist = assembled.layer_c_history
            dropped = 0
            while hist and est > budget:
                est -= hist.pop(0).estimate_tokens()
                dropped += 1
            while hist and hist[0].role != "user":  # 履歴は user から始める
                est -= hist.pop(0).estimate_tokens()
                dropped += 1
            cut = 0
            if est > budget:
                over = est - budget
                short, cut = context.fit_text(heard, context.estimate_tokens(heard) - over)
                if cut and heard:
                    assembled.layer_d_current = assembled.layer_d_current.replace(heard, short, 1)
                    heard = short
                est = assembled.token_breakdown()["total"]
            assembled.meta["history_messages"] = len(hist)
            assembled.meta["precheck"] = {"dropped_messages": dropped, "cut_chars": cut}
            errors.minor("M204", "sessions", "precheck_trim", where,
                         f"est={est}/{limit} dropped={dropped} cut={cut}")
            if cut:
                self.notice(f"長すぎるので途中 {cut} 字を省いて送った")
        if store is None:
            store = self.session_stores.setdefault((room.room_id, char.character_id), context.SessionStore())
        return live, store, assembled, heard

    def _toolbox(self, turn: Turn, char: Character):
        from .tools import ToolContext, Toolbox

        ctx = ToolContext(
            character=char,
            room_id=turn.room.room_id,
            workspace=self.workspace_for(turn.room),
            run_cmd_policy=self.settings.get("tools.run_cmd.policy", "ask"),
            run_cmd_allowlist=list(self.settings.get("tools.run_cmd.allowlist", [])),
            run_cmd_read_only_auto=bool(self.settings.get("tools.run_cmd.read_only_auto", True)),
            run_cmd_timeout=int(self.settings.get("tools.run_cmd.timeout_sec", 120)),
            run_cmd_pass_env=list(self.settings.get("tools.run_cmd.pass_env") or []),
            request_distill=lambda: turn.distill_requests.add(char.character_id),
            open_artifact=lambda payload: self.emit("artifact.open", {**payload, "room_id": turn.room.room_id,
                                                                      "workspace": turn.room.workspace}),
            request_approval=self.request_approval,
            nickname_tools=self._nickname_tools(turn.room, char),
            pipes=self.pipes_for(char, turn.room.room_id),
            on_unlock=lambda _name: turn.unlocked.add(char.character_id),
            web_enabled=bool(self.settings.get("tools.web.enabled", True)),
            web_search_backend=str(self.settings.get("tools.web.search", "auto")),
            web_search_model=self.settings.get("tools.web.search_model"),
            web_fetch_max_chars=int(self.settings.get("tools.web.fetch_max_chars", 20000)),
            image_enabled=bool(self.settings.get("tools.image.enabled", True)),
            image_model=str(self.settings.get("tools.image.model") or "gemini-3.1-flash-image"),
            reminders=self.reminders if self.settings.get("reminders.enabled", True) else None,
            on_console=self.emit,
            origins=self.origins,
        )
        return Toolbox(ctx)

    def _nickname_tools(self, room: Room, char: Character) -> bool:
        """呼び方の切替は個チャだけ。解禁済みなら出さない [F5]。"""
        if room.kind != "private":
            return False
        return not bool(memory.load_state(char).get("private_mode_unlocked"))

    # ------------------------------------------------------------------ 実行前の確認（run_cmd の ask）

    async def request_approval(self, payload: dict[str, Any]) -> bool:
        """クライアントに approval.request を出して答えを待つ。誰も答えなければ断った扱い。"""
        rid = uuid.uuid4().hex[:10]
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self.approvals[rid] = fut
        timeout = float(self.settings.get("tools.run_cmd.ask_timeout_sec", 300))
        self.emit("approval.request", {"request_id": rid, "timeout_sec": timeout, **payload})
        try:
            ok = bool(await asyncio.wait_for(fut, timeout))
        except asyncio.TimeoutError:
            ok = False
            errors.minor("M180", "tools", "approval", payload.get("command", "-"), "no_answer_timeout")
        finally:
            self.approvals.pop(rid, None)
        self.emit("approval.done", {"request_id": rid, "approved": ok, "room_id": payload.get("room_id")})
        return ok

    def resolve_approval(self, request_id: str, approved: bool) -> bool:
        fut = self.approvals.get(request_id)
        if fut is None or fut.done():
            return False
        fut.set_result(bool(approved))
        return True

    async def _maybe_rotate(self, char: Character, room_id: str, live: LiveSession) -> None:
        """文脈が上限の7割を超えたら、蒸留してセッションを作り直す [C4]。"""
        limit = live.session.context_limit() or 0
        ratio = float(self.settings.get("context.rotate_ratio", 0.7))
        if limit and live.session.count_tokens() > limit * ratio:
            errors.minor("M201", "sessions", "rotate", f"{char.character_id}@{room_id}",
                         f"tokens={live.session.count_tokens()}/{limit}")
            if not await self.run_distill(char, room_id, reason="context_rotate"):
                await self.drop_sessions(char.character_id, room_id)

    # ------------------------------------------------------------------ リマインダー

    async def _clock_loop(self) -> None:
        """常駐の時計は1本だけ。リマインダーは毎 Tick、蒸留チェック・裏の git・Heartbeat はそれぞれの間隔で配る。"""
        last_distill = 0.0
        last_hb = last_git = time.time()
        while True:
            now = time.time()
            jobs = []
            if self.settings.get("reminders.enabled", True):
                jobs.append(("reminder_timer", self.fire_due_reminders))
            if now - last_distill >= float(self.settings.get("distill.check_interval_sec", 3600)):
                last_distill = now
                jobs.append(("distill_timer", self.check_idle_distill))
            if now - last_git >= float(self.settings.get("memory.git_interval_sec", 600)):
                last_git = now
                jobs.append(("memory_git", self.memory_git_tick))
            if now - last_hb >= float(self.settings.get("heartbeat.tick_sec", 60)):
                dt, last_hb = now - last_hb, now
                jobs.append(("heartbeat", lambda dt=dt: self.heartbeat_tick(dt=dt)))
            for name, job in jobs:
                try:
                    await job()
                except Exception as exc:  # 時計は止めない
                    errors.minor("M000", "kernel", name, "-", repr(exc))
            await asyncio.sleep(float(self.settings.get("reminders.check_interval_sec", 20)))

    # ------------------------------------------------------------------ 記憶の裏の git（memgit.py）

    def memory_git_on(self, char: Character) -> bool:
        """そのキャラの裏の git を回すか。character.json の memory_git（既定 ON）と、git が入っているか。"""
        from . import memgit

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
        from . import memgit

        def run() -> bool:
            memgit.ensure_repo(char.root)
            return memgit.commit(char.root, message, skip_state_only=skip_state_only)

        return await asyncio.to_thread(run)

    def memory_conflicts(self) -> list[dict[str, Any]]:
        """別の端末と両方で変わっていた記憶（画面で直せる、memgit.conflicts）。キャラごとに並べる。"""
        from . import memgit, memsync

        out = []
        for root in memsync.char_roots(self.paths.characters, include_off=True):
            if memgit.is_repo(root):
                out += [{"character_id": root.name, **x} for x in memgit.conflicts(root)]
        return out

    def emit_memory_conflicts(self) -> None:
        self.emit("memory.conflicts", {"count": len(self.memory_conflicts())})

    # ------------------------------------------------------------------ 記憶の同期先（memtargets.py、キャラ・グループごと）

    def memory_sync_status(self) -> dict[str, Any]:
        from . import memtargets

        chars = sorted(p.name for p in self.paths.characters.iterdir()
                       if (p / "character.json").is_file()) if self.paths.characters.is_dir() else []
        groups = [{"room_id": r.room_id, "display_name": r.display_name, "members": r.members}
                  for r in self.rooms.list() if r.kind == "group"]
        st = memtargets.status(self.paths.user_data, self.paths.runtime, chars, groups,
                               legacy_remote=self.settings.get("memory.remote"))
        from . import memgit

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
        from . import memtargets

        return memtargets.get_target(self.paths.user_data, scope, key)

    async def memory_target_sync(self, scope: str, key: str, message: Optional[str] = None) -> dict[str, Any]:
        """1件（キャラかグループ）を、その送り先と合わせる。送り先が無ければ {"result": "local"}。"""
        from . import memtargets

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
        from . import memtargets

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

    # ------------------------------------------------------------------ Heartbeat

    def _template_meta(self, char_id: str) -> Optional[dict[str, Any]]:
        from .heartbeat import template_meta

        return template_meta(self.paths.templates, char_id)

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
        from .heartbeat import LIMIT_KEYS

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
        if not self.settings.get("heartbeat.enabled", True) or self.auto_over_limit("heartbeat"):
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
                recall = hb.pick_recall_snippet(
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
        from . import usage_log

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
        from . import usage_log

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
                last = min(f.stat().st_mtime for f in files if f.exists())
            if now - last < hours * 3600 or not memory.all_room_ids_with_buffer(char):
                continue
            if any(rid in self.runs for rid in memory.all_room_ids_with_buffer(char)):
                continue
            errors.minor("M220", "distill", "schedule", char.character_id, f"idle_hours={hours}")
            if await self.run_distill(char, reason="idle"):
                out.append(char.character_id)
        return out


_RECALL_RE = re.compile(r"覚えて|憶えて|だっけ|(何|なん)だった|前に(言|話|教)|この前の")


def looks_like_recall_question(text: str) -> bool:
    """「〜覚えてる？」「〜だっけ」のように、記憶を確かめる聞き方か。"""
    return bool(_RECALL_RE.search(text))


def _force_tool(tools: list[Any], new_msgs: list[dict[str, Any]], state: dict[str, Any],
                has_hints: bool = False) -> Optional[str]:
    """対話モデルが呼ばずに口だけで済ませがちなツールを、当たったメッセージの時だけ必ず呼ばせる。

    * 「30分後に言って」→ set_reminder
    * 「〇〇って呼んで」→ propose_nickname／確認待ちに「うん」「違う」→ confirm_nickname
    * しおりが出ていて「〜覚えてる？」「〜だっけ」→ read_memory（しおりを見ずに作り話で答えるのを防ぐ）
    """
    names = {t.name for t in tools}
    texts = [str(m.get("text", "")) for m in new_msgs if m.get("kind") == "user"]
    if not texts:
        return None
    if "confirm_nickname" in names and state.get("pending_nickname") and any(
            memory.looks_like_nickname_answer(t) for t in texts):
        return "confirm_nickname"
    if "propose_nickname" in names and any(memory.looks_like_nickname_request(t) for t in texts):
        return "propose_nickname"
    if "set_reminder" in names and any(reminders_mod.looks_like_reminder_request(t) for t in texts):
        return "set_reminder"
    from .tools import looks_like_image_request

    if "generate_image" in names and any(looks_like_image_request(t) for t in texts):
        return "generate_image"  # 対話モデルが「描けない」と断らないように（描くのは専用の画像モデル）
    if has_hints and "read_memory" in names and any(looks_like_recall_question(t) for t in texts):
        return "read_memory"
    return None


def _one_line(v: Any) -> str:
    return " ".join(str(v if v is not None else "").split()).replace("]", ")")[:160]


def _fence(body: str) -> str:
    """囲みの ``` を、中身に出てくる一番長い ` の並びより長くする（出力に ``` が入っていても閉じない）。"""
    import re as _re

    longest = max((len(m) for m in _re.findall(r"`+", body)), default=0)
    return "`" * max(3, longest + 1)


def _format_attachment(a: dict[str, Any]) -> str:
    """添付をプロンプト用の文字にする。選択範囲メンション（docs/spec/07）・ファイル・画像。"""
    kind = a.get("kind")
    if kind == "file":
        note = "（ワークスペースの外なので read_artifact では読めない）" if a.get("outside_workspace") \
            else "（中身は read_artifact で読める）"
        return f"\n\n[📎 {a.get('path', '?')}]{note}"
    if kind == "image":
        return f"\n\n[🖼 {a.get('path') or a.get('name') or '画像'}]"
    if kind == "audio":
        sec = int(float(a.get("seconds") or 0))
        return f"\n\n[🎤 {sec // 60}:{sec % 60:02d}]"
    if kind == "console":
        body = str(a.get("text") or "")[-6000:]
        fence = _fence(body)
        return (f"\n\n[💻 $ {_one_line(a.get('command'))} · {_one_line(a.get('exit_code'))}]"
                f"（cwd={_one_line(a.get('cwd') or '.')}）\n{fence}text\n{body}\n{fence}")
    if kind == "grep":
        hits = [h for h in (a.get("hits") or []) if isinstance(h, dict)][:60]
        body = "\n".join(f"{h.get('path', '?')}:{h.get('line', '?')}: {str(h.get('text') or '')[:200]}" for h in hits)
        fence = _fence(body)
        more = "+" if a.get("truncated") else ""
        return (f"\n\n[🔍 {_one_line(a.get('query'))} · {len(hits)}{more}]（中身は read_artifact で読める）"
                f"\n{fence}text\n{body}\n{fence}")
    if kind != "selection":
        return ""
    path = a.get("path", "?")
    s, e = a.get("start_line"), a.get("end_line")
    loc = f":L{s}-L{e}" if s else ""
    note = "（ワークスペースの外なので read_artifact では読めない）" if a.get("outside_workspace") else ""
    lang = a.get("language", "")
    return f"\n\n[📌 {path}{loc}]{note}\n```{lang}\n{a.get('text', '')}\n```"
