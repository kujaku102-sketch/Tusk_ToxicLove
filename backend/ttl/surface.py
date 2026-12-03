"""表面ログ（docs/spec/05_surface_log.md）。

生テキスト → ①整形・フィルタ → ②20文字分割 → ③感情付与 → ④書き出し（JSONL + イベント）。
画面・声・立ち絵・外部の読み上げは全部ここだけを読む。生トークンは置かない [E4]。
"""

from __future__ import annotations

import json
import re
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable, Optional

from . import errors

# ------------------------------------------------------------------ ③ 感情

VOICE_EMOTION_KEYS = ("joy", "anger", "sorrow", "fun")
AFFECTION_TAG_MAX = 0.05  # モデルのタグで1発言に動かせる好感度の幅（= の直接指定は受けない）
STATE_DELTA_KEYS = ("affection", "anxiety", "boredom", "combat_focus", "curiosity_wait")
DEFAULT_BASE = {"joy": 0.5, "anger": 0.0, "sorrow": 0.0, "fun": 0.5}

# 感情タグ → VoiceEmotion4 の補正（キャラの character.json の emotion_tags で上書き・追加できる）
DEFAULT_TAG_DELTAS: dict[str, dict[str, float]] = {
    "SWEET_COQUET": {"joy": 0.15, "fun": 0.05},
    "FLUSTERED_BLUSH": {"joy": 0.2, "fun": -0.2, "sorrow": 0.05},
    "RAGE_BURST": {"anger": 0.6, "fun": 0.1, "joy": -0.2},
    "WORK_RAGE": {"anger": 0.5, "joy": -0.2},
    "JEALOUSY_UNLOCK": {"anger": 0.25, "sorrow": 0.1, "joy": -0.1},
    "CARE": {"joy": 0.2, "sorrow": 0.1, "fun": -0.3},
    "SPOOK": {"sorrow": 0.3, "joy": -0.3},
}


def clamp01(v: float) -> float:
    return max(0.0, min(1.0, float(v)))


def normalize_emotion(raw: Optional[dict[str, Any]]) -> Optional[dict[str, float]]:
    if not isinstance(raw, dict) or not any(k in raw for k in VOICE_EMOTION_KEYS):
        return None
    return {k: round(clamp01(raw.get(k, DEFAULT_BASE[k])), 3) for k in VOICE_EMOTION_KEYS}


def compute_emotion(
    mode: str,
    tag: Optional[str],
    modes: dict[str, dict[str, float]],
    tag_deltas: Optional[dict[str, dict[str, float]]] = None,
) -> dict[str, float]:
    """モードのベース値 → 感情タグで補正 → 0〜1 に収める [E1][F4]。"""
    base = dict(DEFAULT_BASE)
    base.update(modes.get(mode, {}))
    if tag:
        deltas = {**DEFAULT_TAG_DELTAS, **(tag_deltas or {})}
        for k, dv in deltas.get(tag, {}).items():
            base[k] = base.get(k, 0.0) + dv
    return {k: round(clamp01(base.get(k, 0.0)), 3) for k in VOICE_EMOTION_KEYS}


_KV_OP_RE = re.compile(r"([A-Za-z_]+)\s*([+\-=＋－＝])\s*([+-]?\d+(?:\.\d+)?)")
_LEGACY_TAG_RE = re.compile(r"^[A-Za-z0-9_\-]+$")


def parse_delta_tag(raw: str) -> tuple[dict[str, tuple[str, float]], Optional[str]]:
    """`joy+0.15, sorrow-0.2, affection+0.03` や `joy=0.8` を (ops, None) に分解。
    数値指定が無くて単一識別子なら従来のタグ名 ( {}, "RAGE_BURST" ) として返す。
    """
    ops: dict[str, tuple[str, float]] = {}
    for key, op, num in _KV_OP_RE.findall(raw or ""):
        k = key.strip().lower()
        if k not in VOICE_EMOTION_KEYS and k not in STATE_DELTA_KEYS:
            continue
        norm_op = "+" if op in ("+", "＋") else ("-" if op in ("-", "－") else "=")
        try:
            ops[k] = (norm_op, float(num))
        except ValueError:
            continue
    if ops:
        return ops, None
    s = (raw or "").strip()
    if _LEGACY_TAG_RE.match(s):
        return {}, s.upper()
    return {}, None


def apply_emotion_ops(base: dict[str, float], ops: dict[str, tuple[str, float]]) -> dict[str, float]:
    """現在の感情4値へ相対増減（+/-）または直接指定（=）を適用し、0.0〜1.0 に収める。"""
    out = {k: float(base.get(k, DEFAULT_BASE[k])) for k in VOICE_EMOTION_KEYS}
    for k, (op, val) in ops.items():
        if k not in VOICE_EMOTION_KEYS:
            continue
        if op == "+":
            out[k] = out[k] + val
        elif op == "-":
            out[k] = out[k] - val
        else:
            out[k] = val
    return {k: round(clamp01(out[k]), 3) for k in VOICE_EMOTION_KEYS}


# ------------------------------------------------------------------ ① 整形・フィルタ

TAG_RE = re.compile(r"\[(EMO|MODE|STATE|EVENT|EV)\s*[:：]\s*([^\]]+)\]")
GROWTH_RE = re.compile(r"\[GROWTH_[A-Z_]+\s*[:：][^\]]*\]")
URL_RE = re.compile(r"https?://[^\s　」』）)\]]+")
MD_INLINE_RE = re.compile(r"(\*\*|__|~~|`)")
MD_LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)]+)\)")
MD_HEAD_RE = re.compile(r"^\s{0,3}(#{1,6}\s+|>\s?|[-*+]\s+|\d+[.)]\s+)")
JP_RE = re.compile(r"[぀-ヿ㐀-鿿ｦ-ﾟ]")
STRONG_END = "。！？!?♡\n"
CLOSERS = "」』）)】〕♪〜~ー♡！？!? 　"
_SENTENCE_END_RE = re.compile(r"[。！？!?♡]+|…{2,}")
_SENTENCE_ENDS = ("。", "！", "？", "!", "?", "♡", "……")
_BUBBLE_TAIL = "」』）)】〕♪〜~ー 　"


def _is_word_char(ch: str) -> bool:
    return ch.isascii() and ch.isalnum()


def _clean_break(s: str, i: int, *, words: bool = True) -> bool:
    """s[:i] と s[i:] の間で切ってよいか。

    絵文字の合字（ZWJ・肌色・異体字セレクタ・国旗の対）や結合文字の途中、「……」の真ん中では切らない。
    words=True なら英単語の途中（英数字どうしの間）でも切らない。
    """
    if i <= 0 or i >= len(s):
        return True
    a, b = s[i - 1], s[i]
    if a == "\u200d" or b == "\u200d":
        return False
    if b in "\ufe0e\ufe0f\u20e3" or "\U0001F3FB" <= b <= "\U0001F3FF" or "\U000E0020" <= b <= "\U000E007F":
        return False
    if unicodedata.combining(b):
        return False
    if "\U0001F1E6" <= a <= "\U0001F1FF" and "\U0001F1E6" <= b <= "\U0001F1FF":
        return False
    if a == "…" and b == "…":
        return False
    if words and _is_word_char(a) and _is_word_char(b):
        return False
    return True


def _open_bracket_from(s: str) -> int:
    """書きかけの [..] タグ・[label](url) が始まる位置。無ければ len(s)。そこから後ろでは切らない。"""
    i = s.rfind("[")
    if i < 0:
        return len(s)
    close = s.find("]", i)
    if close < 0 or close == len(s) - 1:
        return i  # まだ閉じていない、または直後に (url) が来るかもしれない
    if s[close + 1] == "(" and s.find(")", close + 2) < 0:
        return i
    return len(s)


def _is_meta_english(line: str) -> bool:
    """日本語を含まない英語の文（「I'll call the tool…」等）。"""
    s = line.strip()
    if not s or JP_RE.search(s):
        return False
    return len(re.findall(r"[A-Za-z]{2,}", s)) >= 3


class Shaper:
    """1ターン分の生テキストを受け取り、表面ログのレコードを作る。"""

    FIRST_MIN = 10
    MIN = 15
    TARGET = 20
    MAX = 25
    MAX_ATTS = 12          # 履歴に残すコード・URL の数（1発言）
    MAX_ATT_CHARS = 20000  # 1つのコードの文字数

    def __init__(
        self,
        *,
        room_id: str,
        turn_id: str,
        speaker: str,
        speaker_name: str,
        mode: str,
        modes: dict[str, dict[str, float]],
        tag_deltas: Optional[dict[str, dict[str, float]]] = None,
        extra_filters: Optional[list[dict[str, str]]] = None,
        on_mode: Optional[Callable[[str], None]] = None,
        initial_emotion: Optional[dict[str, float]] = None,
        on_emotion: Optional[Callable[[dict[str, float]], None]] = None,
        on_state_delta: Optional[Callable[[dict[str, tuple[str, float]]], None]] = None,
        on_event: Optional[Callable[[str], None]] = None,
        affection_tags: bool = True,
        affection_tag_max: float = AFFECTION_TAG_MAX,
        split_reply: bool = False,
        max_bubbles: int = 4,
        bubble_sentences: int = 2,
    ):
        self.room_id = room_id
        self.turn_id = turn_id
        self.speaker = speaker
        self.speaker_name = speaker_name
        self.mode = mode
        self.modes = modes
        self.tag_deltas = tag_deltas or {}
        self.extra_filters = [(re.compile(f["pattern"]), f.get("replace", "")) for f in (extra_filters or [])]
        self.on_mode = on_mode
        self.on_emotion = on_emotion
        self.on_state_delta = on_state_delta
        self.on_event = on_event
        self.affection_tags = affection_tags  # 好感度の段階が OFF のキャラは、タグで好感度を動かさない
        self.affection_tag_max = max(0.0, float(affection_tag_max))
        self._affection_moved = 0.0  # この発言でタグが動かした好感度の合計（±affection_tag_max まで）
        self.event_tags: list[str] = []
        self.emotion: Optional[dict[str, float]] = normalize_emotion(initial_emotion)
        self.tag: Optional[str] = None
        self.raw = ""            # まだ整形していない生テキスト
        self.clean = ""          # 整形済みでまだ分割していない文字
        self.in_code = False
        self.code_lang = ""
        self.code_lines: list[str] = []
        self.table_lines: list[str] = []
        self.first = True
        self.spoken: list[str] = []   # このターンで話した文字（履歴用）
        self.atts: list[dict[str, Any]] = []  # 話したコード・URL（履歴の atts。at は spoken_text の何文字目の後か）
        self.filtered = 0
        # 吹き出しの連投（split_reply.py）：空行か、文が溜まりすぎたところで次の吹き出しへ。履歴では空行で区切る
        self.split_reply = bool(split_reply)
        self.max_bubbles = max(1, int(max_bubbles))
        self.bubble_sentences = max(1, int(bubble_sentences))
        self.bubble = 0
        self._bubble_text = ""
        self._bubble_ends = 0
        self._bubble_closed = False   # 今の吹き出しの最後の言葉が文の終わりか
        self._want_break = False      # 空行を見た。次の言葉から次の吹き出し
        self._mid_line = False        # 行の途中まで先に整形して流した（次に来るのは同じ行の続き）

    # ---- 入口

    def _limit_affection(self, ops: dict[str, tuple[str, float]]) -> dict[str, tuple[str, float]]:
        """タグの affection は +/- の増減だけ、1発言の合計で ±affection_tag_max まで。= の直接指定や OFF のキャラは捨てる。"""
        if "affection" not in ops:
            return ops
        out = dict(ops)
        op, val = out.pop("affection")
        if not self.affection_tags or op not in ("+", "-"):
            return out
        signed = abs(float(val)) * (1 if op == "+" else -1)
        cap = self.affection_tag_max
        new_total = max(-cap, min(cap, self._affection_moved + signed))
        step = round(new_total - self._affection_moved, 4)
        self._affection_moved = new_total
        if step:
            out["affection"] = ("+", step) if step > 0 else ("-", -step)
        return out

    def apply_turn_voice(self, mode: Optional[str], emotion: Optional[dict[str, float]]) -> None:
        """`<turn_meta>` の mode / voice を、このターンの次の言葉から乗せる（turn_meta.py）。

        meta がこのターンの好感度の正本になるので、タグ（[STATE: affection+…]）では好感度を動かさない。
        """
        if mode:
            self.mode = mode
        norm = normalize_emotion(emotion)
        if norm is not None:
            self.emotion = norm
            self.tag = None
        self.affection_tags = False

    def feed(self, text: str) -> list[dict[str, Any]]:
        self.raw += text
        out: list[dict[str, Any]] = []
        out += self._consume_lines(final=False)
        out += self._split(final=False)
        return out

    def finish(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        out += self._consume_lines(final=True)
        out += self._flush_blocks()
        out += self._split(final=True)
        # 最後のチャンクに is_final を付ける。話していなければ空の final を出す
        speech = [r for r in out if r["type"] == "speech"]
        if speech:
            speech[-1]["is_final"] = True
        else:
            out.append(self._speech("", final=True))
        if self.filtered:
            errors.minor("M240", "surface", "filter", self.turn_id, f"dropped={self.filtered}")
        return out

    @property
    def spoken_text(self) -> str:
        return "".join(self.spoken).strip()

    # ---- ① 行単位の整形

    def _consume_lines(self, final: bool) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        while "\n" in self.raw:
            line, self.raw = self.raw.split("\n", 1)
            out += self._line(line, complete=True)
        if not self.raw:
            return out
        if final:
            line, self.raw = self.raw, ""
            out += self._line(line, complete=True)
            return out
        # 行の途中：コード・表・見出しかもしれない間は待つ。文が区切れたところまで先に整形する
        head = self.raw.lstrip()
        if self.in_code or head.startswith(("`", "|", "#", "[", "-", "*", ">")) or len(head) < 2:
            return out
        if not self._mid_line and not JP_RE.search(self.raw):
            # 日本語の無い行は meta の英語かもしれない。行が終わるまで待って、行全体で決める
            return out
        raw = self.raw
        limit = _open_bracket_from(raw)  # 書きかけのタグ・リンクの中では切らない
        urls = [(m.start(), m.end()) for m in URL_RE.finditer(raw)]

        def ok(c: int) -> bool:
            if c + 1 > limit:
                return False
            for a, b in urls:  # URL の途中（? や ! を含む）・まだ続くかもしれない URL の中では切らない
                if a <= c and (c < b - 1 or b == len(raw)):
                    return False
            return c + 1 >= len(raw) or _clean_break(raw, c + 1)

        def last(chars: str, start: int) -> int:
            for c in range(start, -1, -1):
                if raw[c] in chars and ok(c):
                    return c
            return -1

        cut = last("。！？!?♡", len(raw) - 1)
        if cut < 0 and len(raw) > self.MAX:
            # 句点が来ない長い文は、読点までで先に整形して流す（最後まで溜めると声が遅れる）
            cut = last("、,，", len(raw) - 1)
            if cut < 0 and len(raw) > self.MAX * 2:
                # 末尾の1字は残す（次の字と合わせて英単語・絵文字の途中かどうかを見る）
                cut = next((c for c in range(len(raw) - 2, -1, -1) if ok(c)), -1)
        if cut >= 0:
            part, self.raw = self.raw[: cut + 1], self.raw[cut + 1 :]
            out += self._line(part, complete=False)
        return out

    def _line(self, line: str, complete: bool) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        stripped = line.strip()
        cont = self._mid_line  # 先に流した行の続き（行頭の記号の判定はしない・前後の空白は削らない）
        self._mid_line = not complete
        # コードブロック
        if not cont and stripped.startswith("```"):
            if self.in_code:
                out += self._emit_code()
            else:
                out += self._split(final=True)  # 先に話していた分を出してからカードにする
                out += self._flush_table()
                self.in_code = True
                self.code_lang = stripped[3:].strip()
                self.code_lines = []
            return out
        if self.in_code:
            self.code_lines.append(line)
            return out
        # 表
        if not cont and stripped.startswith("|"):
            if not self.table_lines:
                out += self._split(final=True)
            self.table_lines.append(stripped)
            return out
        out += self._flush_table()

        text = line
        for pat, rep in self.extra_filters:
            text = pat.sub(rep, text)
        # 感情・状態・モードのタグ（相対増減 [EMO: joy+0.15, affection+0.03] / [STATE: anxiety-0.3] / 従来タグ全対応）
        for kind, raw_value in TAG_RE.findall(text):
            if kind in ("EMO", "STATE"):
                ops, legacy = parse_delta_tag(raw_value)
                if ops:
                    voice_ops = {k: v for k, v in ops.items() if k in VOICE_EMOTION_KEYS}
                    state_ops = self._limit_affection({k: v for k, v in ops.items() if k in STATE_DELTA_KEYS})
                    if voice_ops:
                        cur = self.emotion if self.emotion is not None else compute_emotion(
                            self.mode, self.tag, self.modes, self.tag_deltas
                        )
                        self.emotion = apply_emotion_ops(cur, voice_ops)
                        self.tag = None
                        if self.on_emotion:
                            self.on_emotion(dict(self.emotion))
                    if state_ops and self.on_state_delta:
                        self.on_state_delta(state_ops)
                elif legacy and kind == "EMO":
                    self.tag = legacy
                    if self.emotion is not None:
                        deltas = {**DEFAULT_TAG_DELTAS, **self.tag_deltas}
                        tag_ops = {k: ("+", dv) for k, dv in deltas.get(legacy, {}).items() if k in VOICE_EMOTION_KEYS}
                        if tag_ops:
                            self.emotion = apply_emotion_ops(self.emotion, tag_ops)
                            if self.on_emotion:
                                self.on_emotion(dict(self.emotion))
            elif kind == "MODE":
                value = raw_value.strip()
                if value:
                    self.mode = value
                    if value in self.modes:
                        self.emotion = compute_emotion(value, None, self.modes, self.tag_deltas)
                        if self.on_emotion:
                            self.on_emotion(dict(self.emotion))
                    if self.on_mode:
                        self.on_mode(value)
            elif kind in ("EVENT", "EV"):
                value = raw_value.strip()
                if value:
                    self.event_tags.append(value)
                    if self.on_event:
                        self.on_event(value)
        text = TAG_RE.sub("", text)
        text = GROWTH_RE.sub("", text)
        # リンク・URL は添付へ
        for label, url in MD_LINK_RE.findall(text):
            out.append(self._attachment("link", preview=url, label=label))
        text = MD_LINK_RE.sub(lambda m: m.group(1), text)
        for url in URL_RE.findall(text):
            out.append(self._attachment("link", preview=url))
        text = URL_RE.sub("", text)
        # Markdown 記号
        if not cont:
            text = MD_HEAD_RE.sub("", text)
        text = MD_INLINE_RE.sub("", text)
        # meta の英語かは行全体で決める。途中まで流した行は日本語を含んでいた（_consume_lines）ので落とさない
        if complete and not cont and _is_meta_english(text):
            self.filtered += 1
            return out
        if self.split_reply and complete and not cont and not stripped:
            out += self._split(final=True)  # 空行＝吹き出しの区切り。ここまでを今の吹き出しで出し切る
            self._want_break = True
            return out
        # 吹き出し分割 ON 時、モデルが空行代わりに「/ セリフ」や「。 / セリフ」を出したら吹き出し区切りとして扱う
        if self.split_reply and text.strip():
            s_txt = text.strip()
            if not cont and (s_txt.startswith("/ ") or s_txt.startswith("／ ")):
                if self.clean or self._bubble_text:
                    out += self._split(final=True)
                    self._want_break = True
                text = s_txt[2:].lstrip()
            elif re.search(r"(?<=[。！？!?…])\s+[/／]\s+", s_txt):
                segs = [p.strip() for p in re.split(r"(?<=[。！？!?…])\s+[/／]\s+", s_txt) if p.strip()]
                if len(segs) > 1:
                    for idx_seg, seg in enumerate(segs):
                        if idx_seg > 0:
                            out += self._split(final=True)
                            self._want_break = True
                        self.clean += seg + ("\n" if complete and idx_seg == len(segs) - 1 else "")
                    return out
        if not text.strip():
            if complete and self.clean and self.clean[-1] not in STRONG_END:
                self.clean += "\n"
            elif not complete and cont and text and self.clean:
                self.clean += " "  # 英単語の間の空白だけが来た
            return out
        # 行の途中で区切った分は空白を削らない（英単語の間の空白が消えないように）
        if complete:
            piece = text.rstrip() if cont else text.strip()
        else:
            piece = text if cont else text.lstrip()
        self.clean += piece + ("\n" if complete else "")
        return out

    def _flush_table(self) -> list[dict[str, Any]]:
        if not self.table_lines:
            return []
        rec = self._attachment("table", preview="\n".join(self.table_lines))
        self.table_lines = []
        return [rec]

    def _emit_code(self) -> list[dict[str, Any]]:
        rec = self._attachment("code", preview="\n".join(self.code_lines), language=self.code_lang)
        self.in_code = False
        self.code_lines = []
        return [rec]

    def _flush_blocks(self) -> list[dict[str, Any]]:
        out = self._flush_table()
        if self.in_code:
            out += self._emit_code()
        return out

    # ---- ② 20文字分割

    def _split(self, final: bool) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        while True:
            self.clean = self.clean.lstrip(" 　\n")
            if not self.clean:
                return out
            cut, forced = self._find_cut(self.clean, final)
            if cut is None:
                return out
            chunk, self.clean = self.clean[:cut], self.clean[cut:]
            chunk = chunk.replace("\n", "").strip()
            if forced:
                errors.minor("M241", "surface", "split", self.turn_id, f"len={len(chunk)}")
            if chunk:
                out += self._speech_parts(chunk) if self.split_reply else [self._speech(chunk, final=False)]

    def _boundaries(self, s: str) -> tuple[list[int], list[int]]:
        strong, weak = [], []
        i, n = 0, min(len(s), self.MAX + 4)
        while i < n:
            ch = s[i]
            end = None
            if s.startswith("……", i):
                end = i + 2
            elif ch in STRONG_END:
                end = i + 1
            elif ch in "、,，":
                j = i + 1
                while j < len(s) and s[j] in CLOSERS:
                    j += 1
                if j <= self.MAX:
                    weak.append(j)
                i += 1
                continue
            if end is not None:
                while end < len(s) and s[end] in CLOSERS and s[end] not in "\n":
                    end += 1
                if end <= self.MAX:
                    strong.append(end)
                i = end
                continue
            i += 1
        return strong, weak

    def _find_cut(self, s: str, final: bool) -> tuple[Optional[int], bool]:
        strong, weak = self._boundaries(s)
        if self.first:
            early = [b for b in strong if b >= self.FIRST_MIN]
            if early:
                return early[0], False
        # まだ続きが来るなら、窓（25文字）が埋まるまで待つ
        if not final and len(s) < self.MAX + 1:
            return None, False
        if final and len(s) <= self.MAX:
            return len(s), False
        lo = self.FIRST_MIN if self.first else self.MIN
        closest = lambda bs: min(bs, key=lambda b: (abs(b - self.TARGET), -b))
        in_range = [b for b in strong if lo <= b <= self.MAX]
        if in_range:
            return closest(in_range), False
        in_range = [b for b in weak if lo <= b <= self.MAX]
        if in_range:
            return closest(in_range), False
        if strong:
            return strong[-1], False
        return self._forced_cut(s, lo), True

    @staticmethod
    def _forced_cut(s: str, lo: int) -> int:
        """区切りの無い長い文を MAX で割る時の位置。英単語・絵文字の合字・「……」の途中は避ける。"""
        cut = min(Shaper.MAX, len(s))
        for words in (True, False):
            i = cut
            while i > max(lo, 1) and not _clean_break(s, i, words=words):
                i -= 1
            if _clean_break(s, i, words=words):
                return i
        i = cut  # 戻れない時は、字の切れ目まで先へ進む
        while i < len(s) and not _clean_break(s, i, words=False):
            i += 1
        return i

    # ---- レコード

    def _next_bubble(self) -> None:
        if self._bubble_text and self.bubble + 1 < self.max_bubbles:
            self.bubble += 1
            self.spoken.append("\n\n")
            self._bubble_text = ""
            self._bubble_ends = 0
            self._bubble_closed = False
        self._want_break = False

    def _bubble_full(self) -> bool:
        """空行が来なくても、文がこの数だけ溜まった吹き出しは閉じる（短すぎる吹き出しは作らない）。"""
        if not self._bubble_closed:
            return False
        n = len(self._bubble_text)
        return (self._bubble_ends >= self.bubble_sentences and n >= self.FIRST_MIN) or n >= self.MAX * 4

    def _track_bubble(self, text: str) -> None:
        if not text:
            return
        if self._want_break or self._bubble_full():
            self._next_bubble()
        self._bubble_text += text
        self._bubble_ends += len(_SENTENCE_END_RE.findall(text))
        self._bubble_closed = text.rstrip(_BUBBLE_TAIL).endswith(_SENTENCE_ENDS)

    def _speech_parts(self, chunk: str) -> list[dict[str, Any]]:
        """20文字のかたまりが文をまたぐ時、今の吹き出しが埋まる文の終わりで切って、残りを次の吹き出しへ回す。"""
        out: list[dict[str, Any]] = []
        while chunk:
            cut = None
            if self.bubble + 1 < self.max_bubbles and not self._want_break:
                ends = self._bubble_ends
                for m in _SENTENCE_END_RE.finditer(chunk):
                    ends += 1
                    j = m.end()
                    while j < len(chunk) and chunk[j] in _BUBBLE_TAIL:
                        j += 1
                    head = len(self._bubble_text) + j
                    if j < len(chunk) and ((ends >= self.bubble_sentences and head >= self.FIRST_MIN) or head >= self.MAX * 4):
                        cut = j
                        break
            if cut is None:
                out.append(self._speech(chunk, final=False))
                break
            out.append(self._speech(chunk[:cut].strip(), final=False))
            chunk = chunk[cut:].strip()
        return out

    def _speech(self, text: str, final: bool) -> dict[str, Any]:
        self.first = False
        if self.split_reply:
            self._track_bubble(text)
        self.spoken.append(text)
        rec = {
            "type": "speech",
            "room_id": self.room_id,
            "turn_id": self.turn_id,
            "speaker": self.speaker,
            "speaker_name": self.speaker_name,
            "text": text,
            "is_final": final,
            "breath_after": bool(text) and text[-1] in "、。！？!?…♡",
            "mode": self.mode,
            "emotion_tag": self.tag,
            "voice_emotion": (
                dict(self.emotion)
                if self.emotion is not None
                else compute_emotion(self.mode, self.tag, self.modes, self.tag_deltas)
            ),
        }
        if self.split_reply:
            rec["bubble"] = self.bubble
        return rec

    def _attachment(self, kind: str, preview: str, **extra: Any) -> dict[str, Any]:
        rec = {"type": "attachment", "room_id": self.room_id, "turn_id": self.turn_id,
               "speaker": self.speaker, "kind": kind, "preview": preview}
        rec.update({k: v for k, v in extra.items() if v})
        if kind in ("code", "link") and len(self.atts) < self.MAX_ATTS:
            keep = {k: v for k, v in rec.items() if k in ("kind", "preview", "language", "label")}
            keep["preview"] = str(keep.get("preview", ""))[: self.MAX_ATT_CHARS]
            keep["at"] = len("".join(self.spoken).lstrip())
            self.atts.append(keep)
        return rec


# ------------------------------------------------------------------ ④ 書き出し

class SurfaceLog:
    """runtime/surface_speech_stream.jsonl。全ルーム・全キャラで1本。1行書いたらすぐ flush。"""

    SCHEMA = 1

    def __init__(self, path: Path, on_record: Optional[Callable[[dict[str, Any]], None]] = None):
        self.path = path
        self.on_record = on_record
        self._lock = threading.Lock()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.seq = self._last_seq()
        self._open: set[str] = set()  # 喋っている途中のターン（turn_start は来たが turn_end がまだ）
        self._cut_pending = False

    def _last_seq(self) -> int:
        if not self.path.exists():
            return 0
        last = 0
        try:
            with self.path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    try:
                        last = max(last, int(json.loads(line).get("seq", 0)))
                    except (json.JSONDecodeError, ValueError):
                        continue
        except OSError:
            return 0
        return last

    def write(self, record: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self.seq += 1
            rec = {"schema": self.SCHEMA, "seq": self.seq, "type": record["type"], "ts": round(time.time(), 3)}
            rec.update({k: v for k, v in record.items() if k != "type"})
            try:
                with self.path.open("a", encoding="utf-8") as fh:
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    fh.flush()
            except OSError as exc:
                raise errors.TTLError("F240", "surface", "write", str(exc)) from exc
        tid = str(rec.get("turn_id") or "")
        if rec["type"] == "turn_start" and tid:
            self._open.add(tid)
        elif rec["type"] == "turn_end":
            self._open.discard(tid)
        if self.on_record:
            self.on_record(rec)
        if rec["type"] == "turn_end" and self._cut_pending and not self._open:
            self._cut_now()
        return rec

    @property
    def prev_path(self) -> Path:
        """切る前の中身の置き場（読み遅れた拡張が、取りこぼした分をここで読める）。"""
        return self.path.with_name(self.path.stem + ".prev" + self.path.suffix)

    def cut(self) -> None:
        """蒸留が終わったら cut を書き、ファイルを空にして seq を 0 から振り直す [E3]。

        ほかのルームで喋っている途中なら、そのターンが終わるまで待ってから切る（途中で seq が戻らないように）。
        切る前の中身は surface_speech_stream.prev.jsonl に残す（cut を読む前に空になった拡張が追える）。
        """
        if self._open:
            self._cut_pending = True
            return
        self._cut_now()

    def _cut_now(self) -> None:
        self._cut_pending = False
        self.write({"type": "cut", "reason": "distilled"})
        with self._lock:
            try:
                if self.path.exists():
                    self.path.replace(self.prev_path)
                self.path.write_text("", encoding="utf-8")
            except OSError as exc:
                raise errors.TTLError("F240", "surface", "cut", str(exc)) from exc
            self.seq = 0
