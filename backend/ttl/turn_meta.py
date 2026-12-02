"""`<turn_meta>` 先行ストリームとハイブリッド状態エンジン（v4.1、キャラ非依存）。

正本は Nanakiba-Tasko の scripts/common/tasko_api_chat.py（04a66ac）。TTL ではキャラ固有の値（モード・相手の名前・
スコープ）を character.json と state.json から読み、どのキャラでも同じ仕組みで動かす。

流れ（思考 → 文脈ゲート → ステート → 言葉）：

1. 発言の前に、経過時間を反映した実効ステート（compute_elapsed_pre_state）と出力規約（instruction）を文脈に入れる。
2. モデルは `<turn_meta>{inner, gate, mode, delta, voice, t13, tone_note}</turn_meta>` を先に出してから話す。
   TurnMetaFilter が流れてくる生テキストからそれを抜き取り、残りの言葉だけを表面ログへ流す。
   inner（生の本心）は画面・声・拡張・履歴のどこにも出さない（デバッグログを ON にした時だけ runtime に残す）。
3. 抜いた meta の mode / voice は、そのターンの最初の言葉から表面ログ（声・立ち絵）に乗せる。
4. ターンが終わったら apply_hybrid で state.json を「重力減衰 ＋ LLM のデルタ」で更新する。

character.json（どれも省略できる）::

    "turn_meta": {
      "enabled": true,                      書かなければ focus_cache/state_simulation_rule.md があるキャラだけ ON
      "private_only_modes": ["toxic_jealous", "rebel_care", "deep_resonance", "raw_spillover"],
      "public_fallback_mode": "pamper_tease_stream",   PUBLIC_SAFE で private 専用モードが来た時の行き先
      "public_rage_fun_min": 0.50,                    PUBLIC_SAFE のキレ芸（anger >= 0.70）で保つ fun
      "affection_delta": true                         好感度の段階を持たないキャラでも、meta の delta.affection で
                                                      affection（親愛・共犯度）を動かす（たすこ。段階・距離感・♡は使わない）
    }
"""

from __future__ import annotations

import json
import math
import re
import time
from datetime import datetime
from typing import Any, Optional

OPEN = "<turn_meta>"
CLOSE = "</turn_meta>"
MAX_META_CHARS = 1200

# モデルはタグを崩して出すことがある（`[turn_meta>`・`＜turn_meta＞`・`【turn_meta】`・`<turn meta>` など）。
# 開き・閉じとも括弧の種類と全角半角、間の空白、大小文字を問わずに受ける。
_LB = "<\\[＜〈《【「(（{｛"
_RB = ">\\]＞〉》】」)）}｝"
_OPEN_RE = re.compile(rf"[{_LB}][ \t　]*turn[ \t　_＿-]?meta[ \t　]*[{_RB}]", re.I)
_CLOSE_RE = re.compile(rf"[{_LB}][ \t　]*[/／][ \t　]*turn[ \t　_＿-]?meta[ \t　]*[{_RB}]", re.I)
# タグごと落としてJSONだけ出した時：先頭なら meta のキーどれか、途中なら "inner" で始まる {…} を meta とみなす
_BARE_HEAD_RE = re.compile(r'\{[ \t\r\n]*"(?:inner|gate|mode|delta|voice|t13|tone_note)"[ \t]*:')
_BARE_MID_RE = re.compile(r'\{[ \t\r\n]*"inner"[ \t]*:')
_BARE_PROBES = ('{"inner":', '{"gate":', '{"mode":', '{"delta":', '{"voice":', '{"t13":', '{"tone_note":')

DEFAULT_PRIVATE_ONLY = ("toxic_jealous", "rebel_care", "deep_resonance", "raw_spillover")
DEFAULT_PUBLIC_FALLBACK = "pamper_tease_stream"
VOICE_KEYS = ("joy", "anger", "sorrow", "fun")
SPILLOVER_MODE = "raw_spillover"

# delta の幅（正本 §3）
DELTA_RANGE = {
    "affection": (-0.05, 0.05),
    "combat_focus": (-0.50, 0.50),
    "anxiety": (-0.50, 0.50),
    "boredom": (-0.50, 0.30),
}


# ------------------------------------------------------------------ 設定


def config(meta: dict[str, Any], template_meta: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    for m in (meta, template_meta):
        block = (m or {}).get("turn_meta")
        if isinstance(block, dict):
            return block
    return {}


def enabled(char: Any, template_meta: Optional[dict[str, Any]] = None) -> bool:
    """このキャラで turn_meta を使うか。書いていなければ状態シミュレーション規程を持つキャラだけ ON。"""
    cfg = config(char.meta, template_meta)
    if "enabled" in cfg:
        return bool(cfg.get("enabled"))
    try:
        return (char.focus / "state_simulation_rule.md").is_file()
    except (AttributeError, OSError):
        return False


def affection_moves(meta: dict[str, Any], template_meta: Optional[dict[str, Any]] = None,
                    cfg: Optional[dict[str, Any]] = None) -> bool:
    """このターンの meta で affection を動かすか。

    好感度の段階が ON なら動かす（ただし turn_meta.affection_delta が明示的に false なら動かさない）。
    段階を持たないキャラでも turn_meta.affection_delta が true なら、
    affection を状態値（親愛・共犯度）として delta だけで動かす。ただし ♡ を明示的に OFF にしたキャラは動かさない。
    """
    from . import affection as aff_mod

    cfg = config(meta, template_meta) if cfg is None else cfg
    if cfg.get("affection_delta") is False:
        return False
    if aff_mod.enabled(meta, template_meta):
        return True
    return bool(cfg.get("affection_delta")) and aff_mod.pick("enabled", meta, template_meta) is None


def _str_set(raw: Any, default: tuple[str, ...]) -> set[str]:
    if isinstance(raw, (list, tuple)):
        return {str(x).strip().lower() for x in raw if str(x).strip()}
    return set(default)


# ------------------------------------------------------------------ 数の守り


def num(val: Any, default: float = 0.0) -> float:
    """モデルが出した値を数にする。数でない・NaN・無限大・真偽値は default（state.json を壊さない・返事を落とさない）。"""
    if isinstance(val, bool):
        return float(default)
    try:
        f = float(val)
    except (TypeError, ValueError):
        return float(default)
    return f if math.isfinite(f) else float(default)


def clamp(val: Any, lo: float, hi: float, default: float = 0.0) -> float:
    return max(lo, min(hi, num(val, default)))


def _truthy(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("true", "1", "yes")
    return False


# ------------------------------------------------------------------ 出力規約（文脈に入れる）

INSTRUCTION = """\
【出力の順番：`<turn_meta>` 先行思考（v4.1）】
話す言葉の前に、必ず先頭で `<turn_meta>{{1行のJSON}}</turn_meta>` を出してから、閉じタグの直後に改行して話す言葉だけを書く。
`<turn_meta>` の中身は画面にも声にも出ない。コードブロックで囲まない。閉じタグ `</turn_meta>` を忘れない、タグは半角の `<` `>` のまま（`[` や全角に変えない）。グループでも同じ。
キーはこの順に、左から順に考えて、そのまま言葉に熱を乗せる：
1. "inner"：フィルターなしの本心（嬉しい・面白い・ヤキモチ・心細さも検閲せず{inner_hint}）
2. "gate"：いまの状態・話の流れ・スコープからどう表に出すか（{gate_hint} ＋ 短い理由）
3. "mode"：このターンの話し方のモード（{modes}）{private_note}
4. "delta"：会話の意味で動いた内部ステートの増減 {{"affection": -0.05〜+0.05, "combat_focus": -0.50〜+0.50, "anxiety": -0.50〜+0.50, "boredom": -0.50〜+0.30}}
5. "voice"：このターンの声の感情 {{"joy": 0〜1, "anger": 0〜1, "sorrow": 0〜1, "fun": 0〜1}}
6. "t13"：こらえきれずに本音がこぼれたターンだけ true、ふだんは false
7. "tone_note"：次のターンへ持ち越したい空気や心境の変化（無ければ ""）
例：
<turn_meta>{{"inner":"その話が来て嬉しい。一緒にやれるのが楽しみ","gate":"PASS_RAW: 乗り気をそのまま出す","mode":"{example_mode}","delta":{{"affection":0.01,"combat_focus":0.3,"anxiety":-0.1,"boredom":-0.3}},"voice":{{"joy":0.75,"anger":0.0,"sorrow":0.0,"fun":0.8}},"t13":false,"tone_note":"一緒に作業してワクワク中"}}</turn_meta>
（ここから話す言葉）"""


def instruction(char: Any, template_meta: Optional[dict[str, Any]] = None) -> str:
    """キャラのモード一覧から出力規約を作る（Layer A に入る。キャラごとに固定なので文脈キャッシュに乗る）。"""
    cfg = config(char.meta, template_meta)
    modes = [str(m) for m in (char.emotion_modes or {})]
    private_only = _str_set(cfg.get("private_only_modes"), DEFAULT_PRIVATE_ONLY)
    shown = [m for m in modes if m.lower() not in private_only]
    hidden = [m for m in modes if m.lower() in private_only]
    note = ""
    if hidden:
        note = f"。1対1で呼び方が決まった相手にだけ使える：{' / '.join(hidden)}"
    example = shown[0] if shown else (modes[0] if modes else "default")
    inner_hint = str(cfg.get("inner_hint") or "").strip() or "1〜2文"
    gate_hint = str(cfg.get("gate_hint") or "").strip() or "PASS_RAW / PLAY_TEASE / HOLD_DARK / PUBLIC_MASK / RAW_SPILLOVER"
    return INSTRUCTION.format(
        modes=" / ".join(shown) or "default",
        private_note=note,
        example_mode=example,
        inner_hint=inner_hint,
        gate_hint=gate_hint,
    )


# ------------------------------------------------------------------ 時計（会話の前）


def compute_elapsed_pre_state(state: dict[str, Any], now_epoch: Optional[float] = None) -> dict[str, Any]:
    """前回の会話からの経過時間を反映した、会話直前の実効ステート（退屈・待ち・放置不安）。state は書き換えない。"""
    now_ts = int(time.time() if now_epoch is None else now_epoch)
    last_ts = int(num(state.get("last_chat_time"), 0) or now_ts)
    elapsed_min = max(0, now_ts - last_ts) / 60.0

    boredom = clamp(state.get("boredom"), 0.0, 1.0)
    curiosity_wait = clamp(state.get("curiosity_wait"), 0.0, 1.0)
    anxiety = clamp(state.get("anxiety"), 0.0, 1.0)
    if elapsed_min >= 30.0:
        boredom = max(boredom, min(0.95, elapsed_min / 150.0))
        curiosity_wait = max(curiosity_wait, min(0.95, elapsed_min / 240.0))
    if elapsed_min >= 60.0:
        anxiety = max(anxiety, min(0.45, (elapsed_min / 60.0) * 0.15))

    eff = dict(state)
    eff["boredom"] = round(boredom, 3)
    eff["curiosity_wait"] = round(curiosity_wait, 3)
    eff["anxiety"] = round(anxiety, 3)
    eff["_elapsed_min"] = round(elapsed_min, 1)
    return eff


def _fmt_elapsed(minutes: float) -> str:
    if minutes < 1:
        return "1分未満"
    if minutes < 120:
        return f"{minutes:.0f}分"
    if minutes < 48 * 60:
        return f"{minutes / 60:.1f}時間"
    return f"{minutes / 1440:.1f}日"


def state_note(pre: dict[str, Any], *, scope: str, target: str) -> str:
    """発言の直前に添える、いまの内部ステート（経過時間を反映済み）。数値は口に出させない。"""
    tone = ((pre.get("tone_anchor") or {}) if isinstance(pre.get("tone_anchor"), dict) else {}).get("tone", "")
    voice = pre.get("voice_emotion") if isinstance(pre.get("voice_emotion"), dict) else {}
    lines = [
        "[いまの内部ステート（経過時間を反映済み。数値やモード名は口に出さない）]",
        f"- 相手: {target}（scope: {scope}）",
        f"- 前回発言からの経過時間: {_fmt_elapsed(num(pre.get('_elapsed_min'), 0.0))}",
        f"- current_mode: {pre.get('current_mode') or '-'}",
    ]
    for k in ("affection", "combat_focus", "anxiety", "boredom", "curiosity_wait"):
        if k in pre:
            lines.append(f"- {k}: {round(num(pre.get(k)), 3)}")
    if voice:
        lines.append("- voice_emotion: " + json.dumps({k: voice.get(k) for k in VOICE_KEYS if k in voice},
                                                     ensure_ascii=False))
    if tone:
        lines.append(f"- tone_anchor: {tone}")
    return "\n".join(lines)


# ------------------------------------------------------------------ ストリームの分離


def _load_meta(blob: str) -> Optional[dict[str, Any]]:
    try:
        obj = json.loads(blob.strip())
    except (json.JSONDecodeError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None


_FENCE_OPEN_RE = re.compile(r"```[A-Za-z0-9_+-]*[ \t]*")
_FENCE_BEFORE_RE = re.compile(r"```[A-Za-z0-9_+-]*[ \t]*\r?\n[ \t]*$")
_META_LINE_RE = re.compile(r'"(?:inner|gate|mode|delta|voice|t13|tone_note)"\s*:')


def _could_be_fence_open(tail: str) -> bool:
    """tail（``` から末尾まで）が「```lang\\n<turn_meta>」の書きかけかもしれないか。"""
    m = _FENCE_OPEN_RE.match(tail)
    if not m:
        return False
    rest = tail[m.end():]
    if not rest:
        return True
    if rest.startswith("\r\n"):
        rest = rest[2:]
    elif rest.startswith("\n") or rest == "\r":
        rest = rest[1:]
    else:
        return False
    rest = rest.lstrip(" \t")
    return not rest or _tag_prefix(rest, close=False)


def _tag_prefix(t: str, close: bool) -> bool:
    """t が（崩れた形も含む）開き／閉じタグの書きかけかもしれないか。"""
    if not t or t[0] not in _LB.replace("\\", ""):
        return False
    r = t[1:].lstrip(" \t　")
    if close:
        if not r:
            return True
        if r[0] not in "/／":
            return False
        r = r[1:].lstrip(" \t　")
    r = r.lower().replace(" ", "_").replace("　", "_").replace("＿", "_").replace("-", "_")
    r = r.rstrip("_") if r.startswith("turn_meta") else r
    return len(r) <= len("turn_meta") and "turn_meta".startswith(r)


def _bare_prefix(t: str) -> bool:
    """t が `{"inner":` など、タグ無し meta の書き出しの書きかけかもしれないか。"""
    c = re.sub(r"[ \t\r\n]+", "", t)
    return bool(c) and len(c) < 14 and any(p.startswith(c) for p in _BARE_PROBES)


def _holdback(s: str) -> int:
    """s の末尾のうち、`<turn_meta>`（崩れた括弧・前に ``` 囲みが付く形・タグ無しの `{"inner":` も含む）の
    書きかけかもしれない長さ。その分だけ待つ。"""
    best = 0
    for k in range(1, min(len(s), 16) + 1):
        if _tag_prefix(s[-k:], close=False) or _bare_prefix(s[-k:]):
            best = k
    idx = s.rfind("```")
    if idx >= 0 and _could_be_fence_open(s[idx:]):
        best = max(best, len(s) - idx)
    elif s.endswith("``"):
        best = max(best, 2)
    elif s.endswith("`"):
        best = max(best, 1)
    return best


def salvage_speech(broken: str) -> str:
    """JSON が読めないまま閉じタグも来なかった中身から、話した言葉だけを拾う（meta らしい行は全部捨てる）。"""
    keep = []
    for line in _CLOSE_RE.sub("\n", broken).splitlines():
        s = line.strip()
        if not s or s.startswith(("{", "}", '"', "```")) or _META_LINE_RE.search(s):
            continue
        keep.append(line)
    return "\n".join(keep).strip()


class TurnMetaFilter:
    """生テキストのストリームから `<turn_meta>…</turn_meta>` を抜く（チャンク境界・コードブロック囲み・閉じタグ欠損・
    先頭に一言ある・ツールの後にもう一度出る、のどれでも中身を外へ出さない）。

    feed / finish は [("text", 言葉), ("meta", dict), ...] を出る順に返す。言葉は待たずにそのまま流し、
    `<` や ``` で終わる時だけ、タグの書きかけかもしれない分（最大で ```lang\\n<turn_meta の長さ）を次まで待つ。
    """

    def __init__(self, max_meta_chars: int = MAX_META_CHARS):
        self.max_meta_chars = max_meta_chars
        self.buf = ""
        self.meta_buf = ""
        self.in_meta = False
        self.after_close = False
        self.fenced = False
        self.open_tag = ""
        self.bare = False          # タグ無しで {…} だけ出した meta を読んでいる
        self.started = False       # 言葉を1文字でも出したか（先頭の空白・改行は捨てる）
        self.meta: Optional[dict[str, Any]] = None  # 最初に読めた meta
        self.metas = 0             # 見つけた <turn_meta> の数
        self.broken: list[str] = []  # 救出した壊れ方（no_close / bad_json / overflow）

    # ---- 入口

    def feed(self, text: str) -> list[tuple[str, Any]]:
        if not text:
            return []
        self.buf += text
        return self._run(final=False)

    def finish(self) -> list[tuple[str, Any]]:
        out = self._run(final=True)
        if self.in_meta:
            out += self._close_broken(final=True)
            out += self._run(final=True)
        if self.buf:
            out += self._text(self.buf)
            self.buf = ""
        return out

    # ---- 本体

    def _text(self, s: str) -> list[tuple[str, Any]]:
        if not self.started:
            s = s.lstrip(" \t\r\n")
        if not s:
            return []
        self.started = True
        return [("text", s)]

    def _meta(self, meta: Optional[dict[str, Any]]) -> list[tuple[str, Any]]:
        if meta is not None and self.meta is None:
            self.meta = meta
            return [("meta", meta)]
        return []

    def _run(self, final: bool) -> list[tuple[str, Any]]:
        out: list[tuple[str, Any]] = []
        while True:
            if self.in_meta:
                self.meta_buf += self.buf
                self.buf = ""
                body = self.meta_buf.lstrip(" \t\r\n")
                if body and not self.bare and not self.fenced and not body.startswith(("{", "`")):
                    # タグの後が {…} じゃない：タグの話をしているだけ。タグごと言葉に戻す
                    self.in_meta = False
                    self.metas -= 1
                    out += self._text(self.open_tag)
                    self.buf = self.meta_buf
                    self.meta_buf = ""
                    continue
                got = self._consume_meta(final)
                if got is None:
                    return out
                out += got
                continue
            if self.after_close and not self._strip_after_close(final):
                return out
            found = self._find_open()
            if found is not None:
                i, j, bare = found
                head = self.buf[:i]
                m = _FENCE_BEFORE_RE.search(head)
                self.fenced = bool(m)
                if m:
                    head = head[: m.start()]
                out += self._text(head)
                self.open_tag = self.buf[i:j]
                self.buf = self.buf[j:]
                self.in_meta = True
                self.bare = bare
                self.meta_buf = ""
                self.metas += 1
                continue
            if not self.started and not final and _bare_prefix(self.buf):
                return out  # 先頭が `{"in` まで：タグ無し meta の書き出しかもしれないので待つ
            keep = 0 if final else _holdback(self.buf)
            if not self.started and not final:
                # 先頭の空白だけなら、まだ何も出さない（```\n<turn_meta> の前の改行など）
                if not self.buf.strip():
                    return out
            emit, self.buf = self.buf[: len(self.buf) - keep], self.buf[len(self.buf) - keep:]
            out += self._text(emit)
            return out

    def _find_open(self) -> Optional[tuple[int, int, bool]]:
        """meta の始まり（タグの位置, 中身の始まり, タグ無しか）。崩れた開きタグ・タグ無しの {…} も拾う。"""
        hits = []
        m = _OPEN_RE.search(self.buf)
        if m:
            hits.append((m.start(), m.end(), False))
        lead = len(self.buf) - len(self.buf.lstrip(" \t\r\n"))
        if not self.started and _BARE_HEAD_RE.match(self.buf, lead):
            hits.append((lead, lead, True))
        b = _BARE_MID_RE.search(self.buf)
        if b:
            hits.append((b.start(), b.start(), True))
        return min(hits) if hits else None

    def _consume_meta(self, final: bool) -> Optional[list[tuple[str, Any]]]:
        """meta の中身を読む。読み切ったら出すもの（[] もあり）、まだ足りなければ None。"""
        c = _CLOSE_RE.search(self.meta_buf)
        if c:
            blob, rest = self.meta_buf[: c.start()], self.meta_buf[c.end():]
            if self.bare:
                self.broken.append("no_tag")
            meta = _load_meta(_FENCE_OPEN_RE.sub("", blob) if blob.strip().startswith("```") else blob)
            if meta is None:
                self.broken.append("bad_json")
            self._end_meta(rest)
            return self._meta(meta)
        body = self.meta_buf.lstrip()
        if body.startswith("{"):
            try:
                obj, end = json.JSONDecoder().raw_decode(body)
            except (json.JSONDecodeError, ValueError):
                obj, end = None, -1
            if end >= 0:
                tail = body[end:]
                t = tail.lstrip()
                if not t and not final:
                    return None  # 閉じタグを待つ
                if t and _tag_prefix(t[:16], close=True) and not final:
                    return None  # 閉じタグの書きかけ
                # 閉じタグ抜け：JSON の終わりで meta を閉じて、続きは言葉として扱う
                self.broken.append("no_tag" if self.bare else "no_close")
                self._end_meta(tail)
                return self._meta(obj if isinstance(obj, dict) else None)
        if final or len(self.meta_buf) > self.max_meta_chars:
            return self._close_broken(final)
        return None

    def _close_broken(self, final: bool) -> list[tuple[str, Any]]:
        self.broken.append("overflow" if not final else "bad_json")
        speech = salvage_speech(self.meta_buf)
        self.in_meta = False
        self.bare = False
        self.meta_buf = ""
        self.fenced = False
        self.after_close = False
        return self._text(speech + ("\n" if speech else "")) if speech else []

    def _end_meta(self, rest: str) -> None:
        self.in_meta = False
        self.bare = False
        self.meta_buf = ""
        self.buf = rest + self.buf
        self.after_close = True

    def _strip_after_close(self, final: bool) -> bool:
        """閉じタグの後の改行と、囲みの閉じ ``` を捨てる。まだ判断できなければ False。"""
        s = self.buf.lstrip(" \t\r\n")
        if self.fenced:
            if s.startswith("```"):
                s = s[3:].lstrip(" \t\r\n")
            elif not final and len(s) < 3 and "```".startswith(s):
                return False
        if not s and not final:
            self.buf = ""
            return False
        self.buf = s
        self.after_close = False
        self.fenced = False
        return True


def _skip_ws(text: str, k: int) -> int:
    while k < len(text) and text[k] in " \t\r\n":
        k += 1
    return k


def scrub(text: str, *, strip: bool = True) -> str:
    """もう保存してある文（ルーム履歴・手元メモ）から、漏れた meta を剥がす。前の版で画面に出てしまった分の掃除用。

    タグ（崩れた形も）の直後が `{` の時だけ剥がす。タグの話をしているだけの文はそのまま。"""
    if not text or ("meta" not in text.lower() and '"inner"' not in text):
        return text
    dec = json.JSONDecoder()
    out: list[str] = []
    pos = 0
    changed = False
    while pos < len(text):
        m = _OPEN_RE.search(text, pos)
        b = _BARE_MID_RE.search(text, pos)
        cands = [x for x in ((m.start(), m.end()) if m else None, (b.start(), b.start()) if b else None) if x]
        if not cands:
            break
        i, j = min(cands)
        k = _skip_ws(text, j)
        fenced_in = text.startswith("```", k)
        if fenced_in:
            fm = _FENCE_OPEN_RE.match(text, k)
            k = _skip_ws(text, fm.end())
        end = -1
        if text.startswith("{", k):
            try:
                _, end = dec.raw_decode(text, k)
            except (json.JSONDecodeError, ValueError):
                c = _CLOSE_RE.search(text, k, k + MAX_META_CHARS * 2)
                end = c.start() if c else -1
        if end < 0:  # meta ではない（タグの話をしているだけ等）：そのまま残して先へ
            nxt = max(j, i + 1)
            out.append(text[pos:nxt])
            pos = nxt
            continue
        c = _CLOSE_RE.match(text, _skip_ws(text, end))
        if c:
            end = c.end()
        if fenced_in:
            e2 = _skip_ws(text, end)
            if text.startswith("```", e2):
                end = e2 + 3
        head = text[pos:i]
        f = _FENCE_BEFORE_RE.search(head)
        if f:
            head = head[: f.start()]
            e2 = _skip_ws(text, end)
            if text.startswith("```", e2):
                end = e2 + 3
        out.append(head)
        pos = _skip_ws(text, end)
        changed = True
    if not changed:
        return text
    out.append(text[pos:])
    joined = "".join(out)
    return joined.strip() if strip else joined


def split(raw: str) -> tuple[Optional[dict[str, Any]], str]:
    """ストリームでない返事用：(meta, 言葉)。"""
    f = TurnMetaFilter()
    parts = f.feed(raw) + f.finish()
    return f.meta, "".join(v for k, v in parts if k == "text").strip()


# ------------------------------------------------------------------ 状態エンジン（会話の後）


def scope_voice(voice: dict[str, float], mode: str, *, private: bool,
                cfg: Optional[dict[str, Any]] = None) -> dict[str, float]:
    """PUBLIC_SAFE の安全弁：キレ芸（anger >= 0.70）は fun >= 0.50 でカラッと笑えるプロレスにする。PRIVATE_CORE は素のまま。

    sorrow の上限は付けない（04 §5 で廃止。2026-11-27 せんせーの決定で PUBLIC_SAFE でも付けない）。
    fun の下限は character.json の turn_meta.public_rage_fun_min で変えられる（0.0 で弁なし）。
    """
    cfg = cfg or {}
    out = {k: round(clamp(voice.get(k), 0.0, 1.0), 3) for k in VOICE_KEYS}
    if private:
        return out
    if out["anger"] >= 0.70:
        out["fun"] = max(out["fun"], clamp(cfg.get("public_rage_fun_min"), 0.0, 1.0, default=0.50))
    return out


def meta_voice(meta: dict[str, Any], fallback: dict[str, float]) -> dict[str, float]:
    raw = meta.get("voice") if isinstance(meta.get("voice"), dict) else {}
    return {k: round(clamp(raw.get(k), 0.0, 1.0, default=num(fallback.get(k), 0.0)), 3) for k in VOICE_KEYS}


def resolve_mode(raw_mode: Any, *, current: str, modes: dict[str, Any], private: bool,
                 cfg: dict[str, Any]) -> str:
    """meta の mode をキャラのモードに合わせる。知らないモードは今のまま、PUBLIC_SAFE で private 専用は逃がす。"""
    want = str(raw_mode or "").strip()
    by_lower = {str(m).lower(): str(m) for m in (modes or {})}
    mode = by_lower.get(want.lower())
    if mode is None:
        mode = SPILLOVER_MODE if want.lower() == SPILLOVER_MODE else current
    private_only = _str_set(cfg.get("private_only_modes"), DEFAULT_PRIVATE_ONLY)
    if not private and mode.lower() in private_only:
        fb = str(cfg.get("public_fallback_mode") or DEFAULT_PUBLIC_FALLBACK)
        mode = by_lower.get(fb.lower()) or (current if current.lower() not in private_only else "")
        if not mode:
            mode = next((m for m in by_lower.values() if m.lower() not in private_only), "")
    if mode == SPILLOVER_MODE and SPILLOVER_MODE not in by_lower:
        mode = current  # 本音吐露はモードとしては持たないキャラ（t13 の印だけ残る）
    return mode


def snap_level_mode(mode: str, levels: list[dict[str, Any]], affection: float) -> str:
    """好感度の段階の基本モードは未到達の先取りだけ防ぐ（Lv.1 で沼のモードにしない）。到達済み段階や段階外モードはそのまま。"""
    from . import affection as aff_mod

    if not levels or not mode:
        return mode
    base_modes = {str(lv.get("mode")) for lv in levels if lv.get("mode")}
    unlocked = {str(lv.get("mode")) for lv in levels if lv.get("mode") and float(lv.get("min", 0.0)) <= affection}
    locked_modes = base_modes - unlocked
    want = (aff_mod.level_for(levels, affection) or {}).get("mode")
    if want and mode in locked_modes and mode != want:
        return str(want)
    return mode


def is_t13(meta: Optional[dict[str, Any]]) -> bool:
    if not meta:
        return False
    return _truthy(meta.get("t13")) or str(meta.get("mode") or "").strip().lower() == SPILLOVER_MODE


def apply_hybrid(
    state: dict[str, Any],
    meta: dict[str, Any],
    *,
    modes: dict[str, Any],
    private: bool,
    cfg: Optional[dict[str, Any]] = None,
    affection_on: bool = True,
    levels: Optional[list[dict[str, Any]]] = None,
    final_mode: Optional[str] = None,
    final_voice: Optional[dict[str, float]] = None,
    now: Optional[datetime] = None,
) -> dict[str, Any]:
    """重力減衰（ハーネス）＋ LLM の delta / mode / voice / tone_note を合わせた新しい state を返す。

    * affection は好感度の段階が ON のキャラだけ動かす（±0.05）。段階の基本モードは段階が決める。
    * final_mode / final_voice：ターン中のタグ（[MODE:] / [EMO:]）で後から動いた最終値。無ければ meta の値。
    * 連投の数・last_chat_time・相手はここでは触らない（ユーザーの入力時に memory.on_user_input が戻す）。
    """
    cfg = cfg or {}
    now_obj = now or datetime.now()
    out = dict(state)
    raw_delta = meta.get("delta") if isinstance(meta.get("delta"), dict) else {}
    d = {k: clamp(raw_delta.get(k), lo, hi) for k, (lo, hi) in DELTA_RANGE.items()}

    cur_aff = clamp(out.get("affection"), 0.0, 1.0)
    cur_cf = clamp(out.get("combat_focus"), 0.0, 1.0, default=0.5)
    cur_anx = clamp(out.get("anxiety"), 0.0, 1.0)
    cur_bor = clamp(out.get("boredom"), 0.0, 1.0)
    out["combat_focus"] = round(clamp(cur_cf * 0.85 + 0.50 * 0.15 + d["combat_focus"], 0.0, 1.0), 3)
    out["anxiety"] = round(clamp(cur_anx * 0.80 + d["anxiety"], 0.0, 1.0), 3)
    out["boredom"] = round(clamp(cur_bor * 0.25 + d["boredom"], 0.0, 1.0), 3)
    if affection_on and "affection" in out:  # まだ始まっていない（initial が入っていない）キャラは触らない
        new_aff = round(clamp(cur_aff + d["affection"], 0.0, 1.0), 4)
        out["affection"] = new_aff
        day = now_obj.strftime("%Y-%m-%d")
        gain = max(0.0, new_aff - cur_aff)
        if out.get("affection_day") != day:
            out["affection_day"] = day
            out["affection_day_gain"] = round(gain, 4)
        else:
            out["affection_day_gain"] = round(num(out.get("affection_day_gain")) + gain, 4)

    current = str(out.get("current_mode") or "")
    mode = resolve_mode(final_mode if final_mode is not None else meta.get("mode"),
                        current=current, modes=modes, private=private, cfg=cfg)
    mode = snap_level_mode(mode, levels or [], clamp(out.get("affection"), 0.0, 1.0))
    if mode:
        out["current_mode"] = mode

    old_voice = out.get("voice_emotion") if isinstance(out.get("voice_emotion"), dict) else {}
    base_voice = {k: num(old_voice.get(k), num((modes.get(mode) or {}).get(k), 0.5 if k in ("joy", "fun") else 0.0))
                  for k in VOICE_KEYS}
    voice = dict(final_voice) if final_voice else meta_voice(meta, base_voice)
    out["voice_emotion"] = scope_voice(voice, out.get("current_mode") or "", private=private, cfg=cfg)

    tone_note = str(meta.get("tone_note") or "").strip()
    if tone_note:
        ta = dict(out.get("tone_anchor") or {}) if isinstance(out.get("tone_anchor"), dict) else {}
        ta["tone"] = tone_note[:200]
        ta["updated_at"] = now_obj.astimezone().isoformat(timespec="seconds")
        out["tone_anchor"] = ta
    return out
