"""カーネルのモジュール：キャラ1人の1回の発言（文脈を組む → 送る → ツールを回す → 書き残す）。"""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from typing import TYPE_CHECKING, Any, Optional

from .. import affection, context, corpus_log, errors, memory, split_reply, turn_meta
from .. import reminders as reminders_mod
from ..adapters import ToolResult
from ..characters import Character
from ..rooms import Room
from ..surface import Shaper
from ..toxic_pipes import ToxicPipes

if TYPE_CHECKING:
    from ..kernel import LiveSession, Turn

MAX_TOOL_ROUNDS = 24


class SpeakOps:
    """1回の発言の流れ。ルーター（kernel.Kernel._run）から呼ばれる。self は Kernel。"""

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
            if before_res.get("state_deltas"):
                ops = {k: ("+", float(v)) for k, v in before_res["state_deltas"].items()}
                state = memory.apply_state_deltas(char, ops)
            if before_res.get("mode"):
                memory.set_mode(char, before_res["mode"])
                state = memory.load_state(char)
            ext_before_notes = list(before_res.get("prompt_notes") or [])
            ext_before_images = list(before_res.get("images") or [])
        # <turn_meta> 先行ストリーム（turn_meta.py）：経過時間を反映した実効ステートを発言の直前に添える
        tmpl = self._template_meta(char.character_id)
        tm_on = turn_meta.enabled(char)
        tm_cfg = turn_meta.config(char.meta, tmpl)
        private = room.kind == "private" and bool(state.get("private_mode_unlocked"))
        state_before_turn = dict(state)
        if tm_on:
            pre0 = turn.pre_states.get(char.character_id) or turn_meta.compute_elapsed_pre_state(state)
            pre = {**state, **{k: pre0[k] for k in ("boredom", "curiosity_wait", "anxiety", "_elapsed_min")
                               if k in pre0}}
            state_before_turn = dict(pre)
            who = memory.target_person(char) if room.kind == "private" else f"グループ「{room.display_name}」"
            note = turn_meta.state_note(pre, scope="PRIVATE_CORE" if private else "PUBLIC_SAFE", target=who)
            tone = "\n".join(p for p in (tone, note) if p)
        # 久々の会話（コールドスタート）：Heartbeat OFF のキャラにもサバスちゃんの未消費シードを1枚だけ裏から渡す
        if not is_heartbeat and self.modules.is_enabled("neutral_hub"):
            pre_el = turn.pre_states.get(char.character_id) or turn_meta.compute_elapsed_pre_state(state)
            elapsed_m = float(pre_el.get("_elapsed_min") or 0.0)
            chat_seed = self.hub_seed_for_chat(char, room, state, elapsed_m)
            if chat_seed:
                seed_note = (
                    f"[サバスちゃんが集めた最近のネタ（話のきっかけに使いたければ自然に拾っていい。無理に触れなくてよい）]\n"
                    f"- {chat_seed['title']}: {chat_seed['excerpt']}"
                )
                tone = "\n".join(p for p in (tone, seed_note) if p)
        # 吹き出しの連投（TTL だけ。人格には書かない）：毎ターン発言の直前に一言添えて、表面ログの整形で分ける
        split_on = split_reply.enabled(self.settings, char.character_id, room, kind)
        if split_on:
            tone = "\n".join(p for p in (tone, split_reply.note(self.settings)) if p)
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
            split_reply=split_on,
            max_bubbles=split_reply.limits(self.settings)[0],
            bubble_sentences=split_reply.limits(self.settings)[1],
        )
        self.surface.write({"type": "turn_start", "room_id": room.room_id, "turn_id": turn_id,
                            "speaker": char.character_id, "speaker_name": char.display_name})
        if self.changes is not None and self.settings.get("changes.enabled", True):
            toolbox.changes = self.changes.turn(room.room_id, turn_id, char.character_id, self.workspace_for(room))
        reason = "done"
        # <turn_meta> は ON/OFF に関わらず必ず抜く（中身＝本心を画面・声・拡張・履歴へ出さない）
        tmf = turn_meta.TurnMetaFilter()
        thought_chunks: list[str] = []

        def put(segs: list) -> None:
            for seg, val in segs:
                if seg == "text":
                    for rec in shaper.feed(self.ext.on_raw_text(ext_ctx, val)):
                        self._write_speech(ext_ctx, rec)
                elif tm_on:
                    self._on_turn_meta(char, room, turn_id, shaper, val, state=state, private=private,
                                       cfg=tm_cfg, tmpl=tmpl)

        try:
            async def consume(stream) -> list:
                calls = []
                async for d in stream:
                    if d.kind == "text":
                        put(tmf.feed(d.text))
                    elif d.kind == "thought" and d.text:
                        thought_chunks.append(d.text)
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
                    results = []
                    for c in calls:
                        raw_b = str(
                            (c.args or {}).get("path")
                            or (c.args or {}).get("command")
                            or (c.args or {}).get("query")
                            or (c.args or {}).get("url")
                            or (c.args or {}).get("glob")
                            or ""
                        ).strip()
                        brief = raw_b.splitlines()[0][:60] if raw_b else ""
                        self.emit("tool.status", {
                            "room_id": room.room_id,
                            "turn_id": turn_id,
                            "speaker": char.character_id,
                            "tool": c.name,
                            "state": "start",
                            "detail": brief,
                        })
                        r_one = await toolbox.run(c)
                        results.append(r_one)
                        self.emit("tool.status", {
                            "room_id": room.room_id,
                            "turn_id": turn_id,
                            "speaker": char.character_id,
                            "tool": c.name,
                            "state": "end",
                            "is_error": bool(r_one.is_error),
                            "detail": brief,
                        })
                    if toolbox.used_write_tool and room.purpose == "custom" and room.model == "auto":
                        self.work_sticky[room.room_id] = True
                if split_on:
                    put(tmf.feed("\n\n"))  # ツールの前後で言ったことは別の吹き出しに
                turn_tool_rounds.append((
                    [{"call_id": c.call_id, "name": c.name, "args": dict(c.args or {})} for c in calls],
                    [{"call_id": r.call_id, "name": r.name, "content": r.content, "is_error": r.is_error} for r in results],
                ))
                calls = await consume(live.session.send_tool_results(results, tools))
            put(tmf.finish())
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
            # turn_end と speaking=None は、後処理のどこで止められても・失敗しても必ず書く（表面ログの cut が止まらないように）
            late_cancel = False
            try:
                said = shaper.spoken_text
                interrupted = reason != "done"
                touched = bool(toolbox.changes and toolbox.changes.touched)
                atts = shaper.atts  # 話したコード・URL（画面で色づけして出す。文脈・記憶には入れない）
                if said or interrupted or touched or atts:  # 黙ってファイルだけ書いた発言も、差分を出せるように残す
                    self.rooms.append(room.room_id, speaker=char.character_id, name=char.short_name,
                                      text=said, kind="char", interrupted=interrupted,
                                      extra={"turn_id": turn_id, **({"atts": atts} if atts else {})})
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
                if tm_on:
                    self._after_turn_meta(char, room, turn_id, shaper, tmf, private=private, cfg=tm_cfg, tmpl=tmpl,
                                          said=said, interrupted=interrupted)
                # 学習用 Append-Only 月別 JSONL コーパス（character.json の corpus_log.enabled 時のみ）
                user_kind = str(new_msgs[-1].get("kind") or "user") if new_msgs else "user"
                corpus_log.record_turn(
                    self.paths.corpus_dir,
                    char,
                    self.settings,
                    turn_id=turn_id,
                    room_id=room.room_id,
                    room_kind=room.kind,
                    scope="PRIVATE_CORE" if private else "PUBLIC_SAFE",
                    model_kind=kind,
                    model=char.model_for(kind),
                    state_before=state_before_turn,
                    recent_msgs=recent_msgs,
                    user_text="" if is_heartbeat else heard,
                    user_kind=user_kind,
                    meta=tmf.meta,
                    thoughts="".join(thought_chunks).strip(),
                    speech=said,
                    final_mode=shaper.mode,
                    final_voice=shaper.emotion,
                    used_tools=used_tools,
                    is_heartbeat=is_heartbeat,
                    interrupted=interrupted,
                )
                spill_tag = bool(said and context.spillover_enabled(char)
                                 and any(context.is_spillover_tag(t) for t in shaper.event_tags))
                # T13：PRIVATE_CORE で meta が本音吐露（t13 / raw_spillover）を出したターンも自動で刻む
                spill_meta = bool(said and tm_on and private and turn_meta.is_t13(tmf.meta))
                if spill_tag or spill_meta:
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
                    # 後処理の途中で止められても、拡張の結果は受け取ってから止まる（turn_end を書き損ねない）
                    hook = asyncio.ensure_future(asyncio.to_thread(self.ext.on_after_turn, after_ctx))
                    try:
                        after_res = await asyncio.shield(hook)
                    except asyncio.CancelledError:
                        late_cancel = True
                        after_res = await hook
                    if after_res.get("state_patch"):
                        memory.merge_event_state(char, after_res["state_patch"])
                    if after_res.get("state_deltas"):
                        ops = {k: ("+", float(v)) for k, v in after_res["state_deltas"].items()}
                        memory.apply_state_deltas(char, ops)
                    if after_res.get("mode"):
                        memory.set_mode(char, after_res["mode"])
                if toolbox.changes is not None and self.origins is not None:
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
                if is_heartbeat and said and not interrupted and self.settings.get("heartbeat.os_notify", True):
                    if getattr(self, "notifier", None) is not None:
                        asyncio.create_task(
                            asyncio.to_thread(self.notifier.notify_now, char.character_id, split_reply.one_line(said))
                        )
            finally:
                self.surface.write({"type": "turn_end", "room_id": room.room_id, "turn_id": turn_id,
                                    "reason": reason})
                if run:
                    run.speaking = None
            if late_cancel and reason == "done":
                raise asyncio.CancelledError()  # 話し終えた後で止められた。後処理を済ませてから止まる
        await self._maybe_rotate(char, room.room_id, live)
        return said

    def _on_turn_meta(self, char: Character, room: Room, turn_id: str, shaper: Shaper, meta: dict[str, Any], *,
                      state: dict[str, Any], private: bool, cfg: dict[str, Any],
                      tmpl: Optional[dict[str, Any]]) -> None:
        """meta が読めた瞬間：mode / voice をこのターンの最初の言葉から乗せる（声・立ち絵は表面ログから読む）。"""
        from ..surface import compute_emotion

        mode = turn_meta.resolve_mode(meta.get("mode"), current=shaper.mode, modes=char.emotion_modes,
                                      private=private, cfg=cfg)
        mode = turn_meta.snap_level_mode(mode, affection.levels(char.meta, tmpl),
                                         turn_meta.clamp(state.get("affection"), 0.0, 1.0))
        base = shaper.emotion or compute_emotion(mode or shaper.mode, None, shaper.modes, shaper.tag_deltas)
        voice = turn_meta.scope_voice(turn_meta.meta_voice(meta, base), mode or shaper.mode, private=private,
                                      cfg=cfg)
        shaper.apply_turn_voice(mode, voice)
        # 立ち絵・読み上げ向けの口：最初の言葉より先に、このターンの声色だけを出す（本心・判定・メモは出さない）
        self.surface.write({"type": "turn_state", "room_id": room.room_id, "turn_id": turn_id,
                            "speaker": char.character_id, "mode": shaper.mode, "voice_emotion": dict(voice)})
        if self.settings.get("turn_meta.debug_log", False):
            self._turn_meta_debug(char, room, turn_id, meta)

    def _turn_meta_debug(self, char: Character, room: Room, turn_id: str, meta: dict[str, Any]) -> None:
        """turn_meta.debug_log が ON の時だけ、meta をまるごと runtime/turn_meta_debug.jsonl に残す（手元の確認用）。"""
        import json

        try:
            path = self.paths.runtime / "turn_meta_debug.jsonl"
            path.parent.mkdir(parents=True, exist_ok=True)
            rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "room_id": room.room_id,
                   "speaker": char.character_id, "turn_id": turn_id, "meta": meta}
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False, default=str) + "\n")
        except OSError:
            pass

    def _after_turn_meta(self, char: Character, room: Room, turn_id: str, shaper: Shaper,
                         tmf: turn_meta.TurnMetaFilter, *, private: bool, cfg: dict[str, Any],
                         tmpl: Optional[dict[str, Any]], said: str, interrupted: bool) -> None:
        """ターンの後：ハイブリッド状態エンジンで state.json を更新する。meta が無ければ今の状態のまま。"""
        where = f"{char.character_id}@{room.room_id}"
        if tmf.broken:
            errors.minor("M243", "surface", "turn_meta", where, ",".join(tmf.broken))
        if tmf.meta is None:
            if said and not interrupted and not tmf.broken:
                errors.minor("M242", "surface", "turn_meta", where, f"turn={turn_id}")
            return
        try:
            st = memory.load_state(char)
            new = turn_meta.apply_hybrid(
                st, tmf.meta, modes=char.emotion_modes, private=private, cfg=cfg,
                affection_on=turn_meta.affection_moves(char.meta, tmpl, cfg), levels=affection.levels(char.meta, tmpl),
                final_mode=shaper.mode, final_voice=shaper.emotion)
            memory.save_state(char, new)
        except OSError as exc:
            errors.minor("M243", "surface", "turn_meta_state", where, str(exc)[:120])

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
        from ..tools import ToolContext, Toolbox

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
            reminders=self.reminders if (self.reminders is not None and self.settings.get("reminders.enabled", True)) else None,
            on_console=self.emit,
            origins=self.origins,
            browser=self.browser if (self.browser is not None and self.settings.get("browser.enabled", True)) else None,
            browser_write_policy=str(self.settings.get("browser.write_policy", "ask")),
            write_policy=str(self.settings.get("tools.write.policy", "auto")),
            browser_allow_sites=list(self.settings.get("browser.allow_sites") or []),
            allow_dirs=list(self.settings.get("tools.files.allow_dirs") or []),
            developer_mode=bool(self.settings.get("permissions.developer_mode", False)),
            core_port=int(getattr(self, "core_port", 0) or self.settings.get("server.port", 8765) or 0),
            hub_sticky=self.hub_sticky_tool if self.hub_enabled() else None,
            hub_research=self.hub_research if self.hub_enabled() else None,
            mcp=getattr(self, "mcp", None),
            mcp_allow_servers=list(self.settings.get("mcp.allow_servers") or []),
            module_host=self.modules,
        )
        return Toolbox(ctx)

    def _nickname_tools(self, room: Room, char: Character) -> bool:
        """呼び方の切替は個チャだけ。解禁済みなら出さない [F5]。"""
        if room.kind != "private":
            return False
        return not bool(memory.load_state(char).get("private_mode_unlocked"))

    async def _maybe_rotate(self, char: Character, room_id: str, live: LiveSession) -> None:
        """文脈が上限の7割を超えたら、蒸留してセッションを作り直す [C4]。"""
        limit = live.session.context_limit() or 0
        ratio = float(self.settings.get("context.rotate_ratio", 0.7))
        if limit and live.session.count_tokens() > limit * ratio:
            errors.minor("M201", "sessions", "rotate", f"{char.character_id}@{room_id}",
                         f"tokens={live.session.count_tokens()}/{limit}")
            if not await self.run_distill(char, room_id, reason="context_rotate"):
                await self.drop_sessions(char.character_id, room_id)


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
    from ..tools import looks_like_image_request

    if "generate_image" in names and any(looks_like_image_request(t) for t in texts):
        return "generate_image"  # 対話モデルが「描けない」と断らないように（描くのは専用の画像モデル）
    if has_hints and "read_memory" in names and any(looks_like_recall_question(t) for t in texts):
        return "read_memory"
    return None
