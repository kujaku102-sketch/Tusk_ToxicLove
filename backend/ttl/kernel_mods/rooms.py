"""カーネルのモジュール：ルームの設定とワークスペース（docs/spec/03 §1、01 §4）。"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Optional

from .. import bundles, corpus_log, errors, memory
from ..rooms import Room

_TURN_HEAD_ID_RE = re.compile(r"^### \[[^\]]*\] turn=\d+ id=(\S+)\s*$")


def _drop_turn_blocks(path: Path, turn_ids: set[str]) -> bool:
    """手元メモ③から、見出しの id が turn_ids に入るターンを見出しごと消す。消したら True。

    取り消し・再生成でボツにした返事を、次の文脈（③から組み直す履歴の控え）に戻さないため。
    ①②と、③の他のターンはそのまま。
    """
    if not turn_ids or not path.is_file():
        return False
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return False
    if memory.BUFFER_MARK in text:
        head, buf = text.split(memory.BUFFER_MARK, 1)
        head += memory.BUFFER_MARK
    else:
        head, buf = "", text
    out: list[str] = []
    skipping = False
    dropped = False
    for line in buf.splitlines(keepends=True):
        if line.startswith("### ["):
            m = _TURN_HEAD_ID_RE.match(line.rstrip("\r\n"))
            skipping = bool(m and m.group(1) in turn_ids)
            dropped = dropped or skipping
            if skipping and out and not out[-1].strip():
                out.pop()  # 見出しの前の空行も一緒に
        if not skipping:
            out.append(line)
    if not dropped:
        return False
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(head + "".join(out), encoding="utf-8")
    os.replace(tmp, path)
    return True


class RoomOps:
    """ルームの設定を変える・消す・表示を切り替える。ワークスペースの登録と引き当て。self は Kernel。"""

    def room_icon_version(self, room: Room) -> Optional[int]:
        if room.kind == "private":
            c = self.registry.get(room.members[0]) if room.members else None
            return bundles.icon_version(bundles.char_icon_file(c.root, c.meta)) if c else None
        return bundles.icon_version(bundles.room_icon_file(self.paths.rooms, room.icon))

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

    async def rewind_room(self, room_id: str, *, regenerate: bool = False) -> dict[str, Any]:
        """直前ターンを巻き戻し（regenerate=True なら直前ユーザー発言を再送して再生成する）。"""
        room = self.rooms.get(room_id)
        if room is None:
            raise errors.TTLError("F280", "router", "rewind", f"room_not_found:{room_id}")
        await self.cancel(room_id)
        res = self.rooms.rewind_last_turn(room_id, pop_user=bool(regenerate))
        removed = res.get("removed") or []
        last_user = res.get("last_user")
        removed_tids = [str(m["turn_id"]) for m in removed if m.get("turn_id")]
        # 学習用コーパス：取り消し・再生成でボツになったキャラ発言を DPO 負例（reject）として追記する
        room_obj = self.rooms.get(room_id)
        rkind = getattr(room_obj, "kind", "") if room_obj is not None else ""
        for m in removed:
            if m.get("kind") == "char" and m.get("turn_id"):
                c_rej = self.registry.get(str(m.get("speaker") or ""))
                if c_rej is not None:
                    corpus_log.record_reject(
                        self.paths.corpus_dir, c_rej, self.settings,
                        room_id=room_id,
                        room_kind=rkind,
                        target_turn_id=str(m["turn_id"]),
                        reason="regenerate" if regenerate else "undo",
                        rejected_speech=str(m.get("text") or ""),
                    )
        had_changes = self.changes is not None and any(bool(self.changes.load(tid)) for tid in removed_tids)
        # ボツにした返事を手元メモ③から消す（③は履歴の控えの正本なので、残すと次の文脈に戻ってくる）。
        # そのターンで聞いた発言も一緒に消えるので、そのキャラの既読位置は自分の前の発言の直後まで戻して聞き直させる
        reheard: dict[str, int] = {}
        if removed_tids and room_obj is not None:
            hist = self.rooms.history(room_id)
            dropped_n = self.rooms.count(room_id) - len(hist)
            for cid in room_obj.members:
                c = self.registry.get(cid)
                if c is None:
                    continue
                try:
                    hit = _drop_turn_blocks(memory.scratchpad_path(c, room_id), set(removed_tids))
                except OSError as exc:
                    errors.minor("M221", "pipes", "rewind", f"{cid}@{room_id}", repr(exc))
                    continue
                if hit:
                    prev = next((i for i in range(len(hist) - 1, -1, -1) if hist[i].get("speaker") == cid), None)
                    reheard[cid] = dropped_n + (prev + 1 if prev is not None else 0)
        # セッションと既読位置を巻き戻し後に揃える
        cur_count = self.rooms.count(room_id)
        for key in [k for k in self.sessions if k[0] == room_id]:
            try:
                await self.sessions.pop(key).session.close()
            except Exception:
                pass
        for key in [k for k in list(self.session_stores) if k[0] == room_id]:
            st = self.session_stores.get(key)
            if st is not None:
                st.clear()
        for key in [k for k in list(self.seen) if k[0] == room_id]:
            self.seen[key] = min(self.seen[key], cur_count, reheard.get(key[1], cur_count))
        self.emit("room.rewound", {
            "room_id": room_id,
            "removed_ids": [m.get("id") for m in removed if m.get("id")],
            "removed_turn_ids": removed_tids,
            "had_changes": had_changes,
            "regenerating": bool(regenerate and last_user),
        })
        if regenerate and last_user and str(last_user.get("text") or "").strip():
            await self.post(room_id, str(last_user["text"]))
        return {
            "removed": len(removed),
            "removed_turn_ids": removed_tids,
            "had_changes": had_changes,
            "regenerated": bool(regenerate and last_user),
        }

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
        from .. import secret_guard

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

    def remove_workspace(self, name: str) -> dict[str, str]:
        """登録を外すだけ。フォルダの中身は消さない。使っていたルームは default に戻る。"""
        if name == "default":
            raise ValueError("default は外せない")
        conf = dict(self.settings.get("workspaces") or {})
        conf.pop(name, None)
        self.settings.set("workspaces", conf)
        return {k: str(v) for k, v in self.workspace_roots().items()}
