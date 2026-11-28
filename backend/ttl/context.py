"""セッションの初期文脈（docs/spec/02 §4.2）。

ターンごとの記憶の手がかりは ToxicPipes のしおり（kernel._speak）に任せ、ここでは丸ごと資料を入れない。
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence

from . import memory
from .characters import Character

SURFACE_RULES_BASE = """\
【TTL の出力ルール】
- あなたの発言はそのまま画面に出て、読み上げられる。キャラとして話す言葉だけを書く。
- 見出し・箇条書き・太字などの Markdown は使わない。コードや表が必要な時だけコードブロック（```）や表を使う。それは画面にカードで出て、読み上げない。
- ツールを使う前置きや英語の独り言は書かない。"""

SURFACE_RULES_LEGACY_TAGS = """\
- 会話の流れで感情や状態が動いた時は、その文の頭に相対増減タグを付けてよい（タグは画面にも声にも出ない。すべての値は 0.00〜1.00 で連続的に動く）。
  例：[EMO: joy+0.15, sorrow-0.20, fun+0.10] / [STATE: affection+0.03, anxiety-0.30, combat_focus+0.25]（[EMO: ...] に状態値を混ぜてもよい。従来の [EMO: RAGE_BURST] も可）
- 話し方のモードを切り替えた時は [MODE: モード名] を付けてよい（例：[MODE: gamer_rage]）。"""

SURFACE_RULES = SURFACE_RULES_BASE + "\n" + SURFACE_RULES_LEGACY_TAGS


def surface_rules_for(char: Character) -> str:
    """`<turn_meta>` 有効キャラでは旧 [EMO:]/[MODE:]/[STATE:] の重複指示を外し、規約を一本化する。"""
    from . import turn_meta

    if turn_meta.enabled(char):
        return SURFACE_RULES_BASE
    return SURFACE_RULES

MEMORY_TOOLS_NOTE = """\
【記憶の使い方】
- 発言の前に「[記憶のしおり候補]」が付いていたら、詳しく要る時だけ read_memory でその行を読む。足りるなら読まずに答える。
- 絶対に忘れたくない約束・好み・決めたことは remember でクリップボードにピン留めする（1〜2文）。
- 長期記憶やペルソナは書き換えない。書き換えるのは蒸留だけ。
- 「30分後に言って」「〇時に起こして」のように時間を決めて頼まれたら、返事を書く前に必ず set_reminder を呼ぶ。呼ばずに「言ってあげる」とだけ答えない（呼ばないと届かない）。"""

GROUP_RULES = """\
【グループのルール】
- ここは複数人のグループ「{room_name}」。メンバー：{members}。
- 他のメンバーに話を振りたい時だけ、発言に「@名前」を入れる。振らなくていい時は @ を付けない。
- 他のメンバーの個チャで聞いた話は、あなたが「言っていい」と判断した時だけ話す。
- グループでは創造主の個人情報（PRIVATE_CORE）は絶対に出さない。"""


def _read(p: Path, limit: int | None = None) -> str:
    try:
        text = p.read_text(encoding="utf-8")
    except OSError:
        return ""
    if limit and len(text) > limit:
        text = text[:limit] + "\n…（以下略）"
    return text


SCRATCH_TAIL_CHARS = 3000  # 初期文脈に入れる全メモの末尾。それより前は read_memory で読む


def _scratch_tail(char: Character, room_id: str) -> str:
    buf = memory.scratchpad_buffer(char, room_id)
    rel = f"focus_cache/sessions/{memory.room_key(room_id)}.md"
    pending = memory.pending_archives(char, room_id)
    note = ""
    if pending:
        # 退避したまま日記になっていない分。手元メモが短い時は、退避した最後の1本の末尾も足して話をつなぐ
        last = pending[-1].relative_to(char.root).as_posix()
        note = (f"（前の話は長くなったので退避してある。まだ日記になっていない。要る時は read_memory で {last} を読む"
                + (f"。ほか {len(pending) - 1} 本" if len(pending) > 1 else "") + "）\n")
        if len(buf) < SCRATCH_TAIL_CHARS:
            buf = (memory.archive_buffer(pending[-1]) + "\n" + buf).strip()
    if not buf:
        return f"（まだ無い。このルームの全メモは {rel} に溜まる）"
    if len(buf) <= SCRATCH_TAIL_CHARS:
        return note + buf
    return (note + f"（長いので末尾だけ。前の話が要る時は read_memory で {rel} を読む）\n"
            + buf[-SCRATCH_TAIL_CHARS:])


SEP = "\n\n---\n\n"


def _join(parts: list[str]) -> str:
    return SEP.join(p.strip() for p in parts if p and p.strip())


SPILLOVER_NOTE = (
    "【本音ログ】こらえきれずに本音がこぼれた発言だけ、行頭に [EV: raw_spillover] を付ける（画面には出ない）。"
    "その発言は手元メモの本音ログに残って、蒸留しても消えない。"
)


def spillover_enabled(char: Character) -> bool:
    """手元メモ v2.0 の②本音ログを使うキャラか（character.json の memory.spillover_log）。"""
    cfg = char.meta.get("memory") if isinstance(char.meta.get("memory"), dict) else {}
    return bool(cfg.get("spillover_log", False))


def is_spillover_tag(tag: str) -> bool:
    t = (tag or "").strip().lower()
    return t in ("raw_spillover", "t13") or t.startswith("t13:")


def static_parts(char: Character) -> list[str]:
    """Layer A（静的ペルソナ）：00_PERSONA と landmine.md。文脈キャッシュの固定土台（docs/spec/11）。"""
    parts: list[str] = [_read(p) for p in char.persona_files()]
    parts.append("# 地雷リスト（landmine.md）\n" + _read(char.focus / "landmine.md"))
    from . import turn_meta

    if turn_meta.enabled(char):  # 出力規約はキャラごとに固定なので、キャッシュに乗る土台に置く
        parts.append(turn_meta.instruction(char))
    return parts


def static_prefix(char: Character) -> str:
    return _join(static_parts(char))


def stable_parts(char: Character) -> list[str]:
    """変化が少ない 1〜3（ペルソナ・地雷・フォーカス）。既存互換用。"""
    parts: list[str] = static_parts(char)
    parts.append("# 現在のフォーカス（current_focus.md）\n" + _read(char.focus / "current_focus.md"))
    return parts


def stable_prefix(char: Character) -> str:
    return _join(stable_parts(char))


# ------------------------------------------------------------------ Stateless + ContextAssembler（docs/spec/11）

_BOOKMARK_BLOCK_RE = re.compile(
    r"\[記憶のしおり候補\][^\n]*(?:\n(?:[ \t]*[-*•・][^\n]*|[ \t]*（[^\n]*|[ \t]*※[^\n]*|[ \t]+[^\n]+))*",
    re.MULTILINE,
)


def strip_bookmark_block(text: str) -> str:
    """過去ターンに差し込んだ [記憶のしおり候補] ブロックを剥離する。"""
    if not text or "[記憶のしおり候補]" not in text:
        return text
    cleaned = _BOOKMARK_BLOCK_RE.sub("", text)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def estimate_tokens(text: str) -> int:
    """日本語混在テキストの軽量トークン推定（ゼロ依存・透明ログ用）。"""
    if not text:
        return 0
    # 日本語は概ね 1〜1.5 字/トークン、ASCII は ~4 字/トークンの中間近似
    ascii_chars = sum(1 for ch in text if ord(ch) < 128)
    non_ascii = len(text) - ascii_chars
    return max(1, (ascii_chars + 3) // 4 + non_ascii)


def fit_text(text: str, max_tokens: int) -> tuple[str, int]:
    """推定トークンが max_tokens に収まるよう、頭と尻を残して途中を省く。(収めた文, 省いた字数) を返す。"""
    if estimate_tokens(text) <= max_tokens:
        return text, 0
    keep = max(0, int(max_tokens) - 40)  # 省いた印のぶん
    lo, hi = 0, len(text)
    while lo < hi:  # 頭と尻を同じだけ残して、収まる一番長い長さを探す
        mid = (lo + hi + 1) // 2
        h = mid // 2
        if estimate_tokens(text[:h] + text[len(text) - (mid - h):]) <= keep:
            lo = mid
        else:
            hi = mid - 1
    h = lo // 2
    cut = len(text) - lo
    return f"{text[:h]}\n…（長いので途中 {cut} 字を省いた）…\n{text[len(text) - (lo - h):]}", cut


def summarize_tool_result(
    name: str,
    args: Optional[dict[str, Any]],
    content: str,
    *,
    is_error: bool = False,
) -> str:
    """2ターン以上前の重いツール結果を 1 行サマリへ畳み込む。"""
    args = args or {}
    detail = ""
    if name in ("read_memory", "read_artifact", "write_artifact", "edit_artifact", "open_in_artifact", "view_image"):
        p = str(args.get("path") or args.get("file") or "").strip()
        s_line = args.get("start_line")
        e_line = args.get("end_line")
        if p and s_line is not None and e_line is not None:
            detail = f"{p} L{s_line}-L{e_line}"
        elif p:
            detail = p
    elif name == "run_cmd":
        cmd = str(args.get("command") or args.get("cmd") or "").strip().splitlines()[0][:40] if args else ""
        detail = cmd or "command"
    elif name in ("web_search", "search_files"):
        q = str(args.get("query") or args.get("pattern") or "").strip()[:40]
        detail = f"q={q}" if q else ""
    elif name == "web_fetch":
        detail = str(args.get("url") or "").strip()[:60]
    status = "エラー" if is_error else f"{len(content)}字"
    inner = f"{detail}, {status}" if detail else status
    return f"[過去ツール参照済: {name} ({inner})]"


@dataclass
class NeutralMessage:
    """プロバイダ非依存の中立メッセージ（docs/spec/11）。"""

    role: str  # "user" | "assistant" | "tool"
    text: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    tool_results: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    def estimate_tokens(self) -> int:
        total = estimate_tokens(self.text)
        for tc in self.tool_calls:
            total += estimate_tokens(str(tc.get("name", "")) + json.dumps(tc.get("args") or {}, ensure_ascii=False))
        for tr in self.tool_results:
            total += estimate_tokens(str(tr.get("name", "")) + str(tr.get("content", "")))
        return total

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"role": self.role}
        if self.text:
            d["text"] = self.text
        if self.tool_calls:
            d["tool_calls"] = self.tool_calls
        if self.tool_results:
            d["tool_results"] = self.tool_results
        if self.meta:
            d["meta"] = self.meta
        return d


@dataclass
class SessionTurn:
    """1 ターンの記録（ユーザー入力 → 任意回のツール往復 → 最終応答）。"""

    user_text: str
    assistant_text: str
    tool_rounds: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = field(default_factory=list)
    ts: float = field(default_factory=time.time)
    meta: dict[str, Any] = field(default_factory=dict)


class SessionStore:
    """TTL カーネルが 100% 所有するプロバイダ非依存の短期会話履歴正本（docs/spec/11）。

    キーは (room_id, char_id) とし、chat（Flash-lite）⇄ work（4-hydrogen / Claude）切替時も履歴を共有する。
    """

    def __init__(self, max_keep: int = 40):
        self.turns: list[SessionTurn] = []
        self.max_keep = max_keep

    def record_turn(
        self,
        *,
        user_text: str,
        assistant_text: str,
        tool_rounds: Optional[list[tuple[list[dict[str, Any]], list[dict[str, Any]]]]] = None,
        meta: Optional[dict[str, Any]] = None,
    ) -> None:
        clean_user = strip_bookmark_block(user_text or "").strip()
        clean_asst = (assistant_text or "").strip()
        rounds = list(tool_rounds or [])
        if not clean_user and not clean_asst and not rounds:
            return
        self.turns.append(
            SessionTurn(
                user_text=clean_user,
                assistant_text=clean_asst,
                tool_rounds=rounds,
                meta=dict(meta or {}),
            )
        )
        if len(self.turns) > self.max_keep:
            self.turns = self.turns[-self.max_keep :]

    def clear(self) -> None:
        self.turns.clear()

    @staticmethod
    def room_turns(recent: Sequence[dict[str, Any]], speaker_id: str, *, group: bool) -> list[SessionTurn]:
        """ルーム履歴をターンに組み直す。自分の発言を assistant、その前に来た他の発言をまとめて user にする。

        Heartbeat の ping は入れない。最後に自分がまだ返していない分は返事なしのターンにする。
        """
        out: list[SessionTurn] = []
        pending: list[str] = []
        for m in recent:
            if m.get("kind") == "heartbeat":
                continue
            text = str(m.get("text") or "").strip()
            if not text:
                continue
            if m.get("interrupted"):
                text += "（途中で止まった）"
            if m.get("speaker") == speaker_id:
                out.append(SessionTurn(user_text="\n".join(pending), assistant_text=text, meta={"hydrated": "room"}))
                pending = []
            else:
                from .split_reply import one_line  # 他のキャラの連投は「名前: 発言」の1行に

                pending.append(f"{m.get('name') or m.get('speaker')}: {one_line(text)}" if group else text)
        if pending:
            out.append(SessionTurn(user_text="\n".join(pending), assistant_text="", meta={"hydrated": "room"}))
        return out

    def hydrate_from_room(self, recent: Sequence[dict[str, Any]], speaker_id: str, *, group: bool) -> int:
        """空の時だけ、ルーム履歴の直近をターンに組み直して入れる（再起動・蒸留の直後でも話がつながるように）。

        入れたターン数を返す。
        """
        if self.turns:
            return 0
        self.turns = self.room_turns(recent, speaker_id, group=group)[-self.max_keep :]
        return len(self.turns)

    # ---- 正本（手元メモ③バッファ）との同期（docs/spec/11 §6）

    def log_keys(self) -> list[str]:
        """手元メモの見出しにつながっているターンの見出し（古い順）。"""
        return [str(t.meta["log_turn"]) for t in self.turns if t.meta.get("log_turn")]

    def sync_with_log(self, log_turns: Sequence[SessionTurn]) -> str:
        """正本（手元メモ③）と突き合わせる。ずれていたら正本から組み直す。

        - 控えの見出しが正本の末尾とぴったり合う → そのまま（"ok"）。ルーム履歴から補った前置きも残す。
        - ずれている（再起動・蒸留や退避で③が空いた・別端末の合流で書き換わった）→ 正本のターンで作り直す
          （"rebuilt"）。同じ見出しの控えが残っていれば、そちらを使う（改行・ツール結果を保ったまま）。
        - 正本も控えも空 → "empty"（呼び出し側がルーム履歴の直近で補う）。
        """
        log_keys = [str(t.meta.get("log_turn") or "") for t in log_turns]
        mine = self.log_keys()
        if not log_keys and not mine:
            return "empty" if not self.turns else "ok"
        if mine and len(log_keys) >= len(mine) and log_keys[-len(mine):] == mine:
            return "ok"
        cached = {str(t.meta["log_turn"]): t for t in self.turns if t.meta.get("log_turn")}
        self.turns = [cached.get(k, t) for k, t in zip(log_keys, log_turns)][-self.max_keep :]
        return "rebuilt"

    def backfill_from_room(self, older: Sequence[dict[str, Any]], speaker_id: str, *, group: bool,
                           limit: int) -> int:
        """正本より前の会話を、ルーム履歴から最大 limit ターン前に足す（蒸留済み・まだ正本に無い分の文脈）。"""
        room = max(0, int(limit) - len(self.turns))
        if room <= 0 or not older:
            return 0
        add = self.room_turns(older, speaker_id, group=group)[-room:]
        self.turns = (add + self.turns)[-self.max_keep :]
        return len(add)

    def compact_history(self, *, max_turns: int = 20, compress_age: int = 2) -> list[NeutralMessage]:
        """Layer C 用の自動掃除済み履歴を返す。

        1. 過去ターンの [記憶のしおり候補] を剥離する。
        2. compress_age ターン以上前のツール生出力を 1 行サマリへ圧縮する。
        """
        selected = self.turns[-max_turns:] if max_turns > 0 else []
        out: list[NeutralMessage] = []
        total = len(selected)
        for idx, turn in enumerate(selected):
            age = total - idx  # 直前のターンが age=1、2ターン前が age=2
            if turn.user_text:
                out.append(NeutralMessage(role="user", text=strip_bookmark_block(turn.user_text), meta={"age": age}))
            if turn.tool_rounds:
                if age >= compress_age:
                    # 2ターン以上前のツール往復は 1 行サマリ束へ畳み、モデル応答の文脈だけ残す
                    summaries = []
                    for calls, results in turn.tool_rounds:
                        by_id = {str(c.get("call_id") or c.get("name")): c for c in calls}
                        for r in results:
                            cid = str(r.get("call_id") or r.get("name"))
                            c_args = (by_id.get(cid) or {}).get("args")
                            summaries.append(
                                summarize_tool_result(
                                    str(r.get("name") or "tool"),
                                    c_args,
                                    str(r.get("content") or ""),
                                    is_error=bool(r.get("is_error")),
                                )
                            )
                    if summaries:
                        combined = "\n".join(summaries)
                        asst_text = f"{combined}\n{turn.assistant_text}".strip() if turn.assistant_text else combined
                        out.append(NeutralMessage(role="assistant", text=asst_text, meta={"age": age, "compacted": True}))
                        continue
                else:
                    # 直近ターン（age < compress_age）はツール結果の要点を保ったまま中立表現へ
                    snippets = []
                    for calls, results in turn.tool_rounds:
                        for r in results:
                            body = str(r.get("content") or "")
                            if len(body) > 2000:
                                body = body[:2000] + "\n…（以下略）"
                            snippets.append(f"[ツール結果: {r.get('name')}] {body}")
                    if snippets:
                        joined = "\n".join(snippets)
                        asst_text = f"{joined}\n{turn.assistant_text}".strip() if turn.assistant_text else joined
                        out.append(NeutralMessage(role="assistant", text=asst_text, meta={"age": age}))
                        continue
            if turn.assistant_text:
                out.append(NeutralMessage(role="assistant", text=turn.assistant_text, meta={"age": age}))
        return out


def turns_from_log(blocks: Sequence[tuple[str, list[tuple[str, str]]]], char_name: str, *,
                   group: bool) -> list[SessionTurn]:
    """手元メモ③の1ターンずつ（memory.scratchpad_turn_blocks）を SessionTurn にする。

    自分（char_name）の行を assistant、それ以外を user にまとめる。ツールの往復は正本に無いので入らない
    （2ターン以上前は1行サマリに畳まれる分なので、要る時は read_memory で読める）。
    """
    out: list[SessionTurn] = []
    for header, lines in blocks:
        others = [(n, t) for n, t in lines if n != char_name]
        reply = " / ".join(t for n, t in lines if n == char_name)
        user = "\n".join(f"{n}: {t}" if group else t for n, t in others)
        if not user and not reply:
            continue
        out.append(SessionTurn(user_text=user, assistant_text=reply, meta={"log_turn": header, "hydrated": "log"}))
    return out


@dataclass
class AssembledContext:
    """送信直前の 4 層組み立て結果（完全透明化・モデル非依存）。"""

    layer_a_static: str
    layer_b_snapshot: str
    layer_c_history: list[NeutralMessage]
    layer_d_current: str
    meta: dict[str, Any] = field(default_factory=dict)

    def token_breakdown(self) -> dict[str, int]:
        a = estimate_tokens(self.layer_a_static)
        b = estimate_tokens(self.layer_b_snapshot)
        c = sum(m.estimate_tokens() for m in self.layer_c_history)
        d = estimate_tokens(self.layer_d_current)
        return {"layer_a": a, "layer_b": b, "layer_c": c, "layer_d": d, "total": a + b + c + d}

    def full_system_instruction(self) -> str:
        """キャッシュ非使用時（または単一 system 用）の Layer A + Layer B 結合。"""
        return _join([self.layer_a_static, self.layer_b_snapshot])

    def to_debug_dict(self) -> dict[str, Any]:
        return {
            "tokens": self.token_breakdown(),
            "meta": dict(self.meta),
            "layer_a_chars": len(self.layer_a_static),
            "layer_b_snapshot": self.layer_b_snapshot,
            "layer_c_history": [m.to_dict() for m in self.layer_c_history],
            "layer_d_current": self.layer_d_current,
        }

    def dump_jsonl(self, path: Path, *, room_id: str, speaker: str, model: str, turn_id: str) -> None:
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            rec = {
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "room_id": room_id,
                "speaker": speaker,
                "model": model,
                "turn_id": turn_id,
                **self.to_debug_dict(),
            }
            with path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        except OSError:
            pass


class ContextAssembler:
    """毎ターン 4 層（Layer A/B/C/D）を新鮮に組み立てるハーネス（docs/spec/11）。"""

    @staticmethod
    def build_layer_b(
        char: Character,
        room: Any,
        *,
        member_names: list[str],
        recent: list[dict[str, Any]],
        model_kind: str,
        state: dict[str, Any],
        has_store_history: bool,
        tone: str = "",
        ext_notes: Sequence[str] = (),
    ) -> str:
        parts: list[str] = []
        parts.append("# 現在のフォーカス（current_focus.md）\n" + _read(char.focus / "current_focus.md"))
        clips = memory.clipboard_entries(char)[-8:]
        if clips:
            parts.append("# 絶対覚えておくこと（クリップボード、新しい8件）\n" + "\n".join(clips))
        parts.append("# いまの状態値（state.json）\n" + memory.state_as_text(state))
        # 手元メモ v2.0：①ホット索引 ②本音ログ は毎ターン。③バッファの末尾は下の会話履歴と重なるので、履歴が空の時だけ
        kept = memory.scratchpad_kept_text(char, room.room_id, with_recent=not has_store_history)
        if kept:
            parts.append(kept)
        if has_store_history:
            rel = f"focus_cache/sessions/{memory.room_key(room.room_id)}.md"
            parts.append(f"# 手元メモ（このルームの全メモ）\n（直近の会話は履歴にある。それより前は read_memory で {rel} を読む）")
        else:
            parts.append("# 手元メモ（このルームの全メモ）\n" + _scratch_tail(char, room.room_id))
        parts.append(MEMORY_TOOLS_NOTE)
        parts.append(surface_rules_for(char))
        if room.kind == "group":
            parts.append(GROUP_RULES.format(room_name=room.display_name, members="、".join(member_names)))
        if room.kind == "private" and not state.get("private_mode_unlocked", True):
            parts.append(
                "【呼び方】ユーザーが自分の呼び方を指定したら propose_nickname を呼んで、その呼び方でいいか1回だけ確認する。"
                "ユーザーが答えたら confirm_nickname を呼ぶ。呼び方や状態値を自分で書き換えたことにはしない。"
            )
        if model_kind == "work":
            parts.append(
                "【作業モード】ワークスペースのファイルを読む・書く・コマンドを実行するツールを使える。"
                "作業は確実に、話し方はいつものキャラのまま。"
            )
        else:
            parts.append(
                "【ツール】雑談中でも、ワークスペースのファイルを読む・書く・コマンドを実行するツールを使える。"
                "頼まれた時や話に必要な時だけ使って、ふだんは会話を優先する。"
                "コマンド・ブラウザで押す/入れる・ワークスペースの外は、ユーザーの許可が出てから動く（断られたらやめる）。"
            )
        parts.append("【絵】絵や画像を頼まれたら generate_image を呼ぶ（描くのは専用の画像モデルなので、自分で描けなくても断らない）。")
        from . import turn_meta

        if spillover_enabled(char) and not turn_meta.enabled(char):
            parts.append(SPILLOVER_NOTE)
        if tone:
            parts.append(tone)
        for note in ext_notes:
            if note and note.strip():
                parts.append(note.strip())
        # SessionStore がまだ空（起動直後・蒸留直後）の時だけ、ルーム履歴の直近スナップショットを補う
        if recent and not has_store_history:
            from .split_reply import one_line  # 連投の吹き出しは1行に

            lines = [f"{m.get('name', m.get('speaker'))}: {one_line(m.get('text', ''))}" for m in recent]
            parts.append("# このルームの直近の会話\n" + "\n".join(lines))
        return _join(parts)

    @classmethod
    def assemble(
        cls,
        char: Character,
        room: Any,
        *,
        member_names: list[str],
        recent: list[dict[str, Any]],
        model_kind: str,
        state: dict[str, Any],
        store: Optional[SessionStore],
        heard: str,
        hint_block: str = "",
        tone: str = "",
        ext_notes: Sequence[str] = (),
        sound_note: str = "",
        max_turns: int = 20,
        compress_age: int = 2,
    ) -> AssembledContext:
        layer_a = static_prefix(char)
        if store is not None and not store.turns and recent:
            store.hydrate_from_room(recent, char.character_id, group=getattr(room, "kind", "") == "group")
        history = store.compact_history(max_turns=max_turns, compress_age=compress_age) if store else []
        layer_b = cls.build_layer_b(
            char,
            room,
            member_names=member_names,
            recent=recent,
            model_kind=model_kind,
            state=state,
            has_store_history=bool(history),
            tone=tone,
            ext_notes=ext_notes,
        )
        layer_d = "\n\n".join(p for p in (hint_block, heard, sound_note) if p)
        return AssembledContext(
            layer_a_static=layer_a,
            layer_b_snapshot=layer_b,
            layer_c_history=history,
            layer_d_current=layer_d,
            meta={
                "room_id": getattr(room, "room_id", ""),
                "speaker": char.character_id,
                "model_kind": model_kind,
                "history_messages": len(history),
            },
        )


def build_system_context(
    char: Character,
    room: Any,
    *,
    member_names: list[str],
    recent: list[dict[str, Any]],
    model_kind: str,
) -> str:
    """ペルソナ → 地雷 → フォーカス → クリップボード → 状態値 → 手元メモ（末尾） → 直近の会話 の順で結合する。"""
    parts: list[str] = stable_parts(char)
    clips = memory.clipboard_entries(char)[-8:]
    if clips:
        parts.append("# 絶対覚えておくこと（クリップボード、新しい8件）\n" + "\n".join(clips))
    state = memory.load_state(char)
    parts.append("# いまの状態値（state.json）\n" + memory.state_as_text(state))
    parts.append("# 手元メモ（このルームの全メモ）\n" + _scratch_tail(char, room.room_id))
    parts.append(MEMORY_TOOLS_NOTE)
    parts.append(surface_rules_for(char))
    if room.kind == "group":
        parts.append(GROUP_RULES.format(room_name=room.display_name, members="、".join(member_names)))
    if room.kind == "private" and not state.get("private_mode_unlocked", True):
        parts.append("【呼び方】ユーザーが自分の呼び方を指定したら propose_nickname を呼んで、その呼び方でいいか1回だけ確認する。"
                     "ユーザーが答えたら confirm_nickname を呼ぶ。呼び方や状態値を自分で書き換えたことにはしない。")
    if model_kind == "work":
        parts.append("【作業モード】ワークスペースのファイルを読む・書く・コマンドを実行するツールを使える。"
                     "作業は確実に、話し方はいつものキャラのまま。")
    else:
        parts.append("【ツール】雑談中でも、ワークスペースのファイルを読む・書く・コマンドを実行するツールを使える。"
                     "頼まれた時や話に必要な時だけ使って、ふだんは会話を優先する。"
                     "コマンド・ブラウザで押す/入れる・ワークスペースの外は、ユーザーの許可が出てから動く（断られたらやめる）。")
    parts.append("【絵】絵や画像を頼まれたら generate_image を呼ぶ（描くのは専用の画像モデルなので、自分で描けなくても断らない）。")
    if recent:
        lines = [f"{m.get('name', m.get('speaker'))}: {m.get('text', '')}" for m in recent]
        parts.append("# このルームの直近の会話\n" + "\n".join(lines))
    return _join(parts)


