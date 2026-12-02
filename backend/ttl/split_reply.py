"""返事を短い吹き出しに分けて連投する（TTL だけのギミック）。

キャラの人格（character.json・人格 md）には書かない。TTL の外（Antigravity など）では長い返事が要るので、
TTL のハーネスだけで完結させる：

* 発言の直前に「1吹き出し1〜2文、足りなければ空行で区切って連投」の一言を添える（NOTE）。
* 表面ログの整形（surface.Shaper）が空行で吹き出しを分ける。空行が無くても、文が溜まりすぎたら分ける（保険）。
* ルーム履歴は1発言1件のまま（吹き出しの間は空行）。既読位置（件数）・手元メモ③・蒸留は今までどおり。

ON/OFF：settings の chat.split_reply.enabled（既定 ON）→ キャラごとは off_characters → グループは部屋の
split_reply（null ならキャラ・全体のまま）。作業（Work のモデル）で話す時は分けない。
"""

from __future__ import annotations

import re
from typing import Any, Optional

DEFAULT_MAX_BUBBLES = 4
DEFAULT_SENTENCES = 2

NOTE = ("[TTLの吹き出し] 1つの吹き出しは1〜2文。短く済む時は1つだけで終えていい。"
        "言い足りない時だけ空行で区切って連投する（多くても{max}つ）。<turn_meta> は最初に1回だけ。コード・表はそのままでいい。")

_SPLIT_RE = re.compile(r"\n[ \t　]*\n+")


def config(settings: Any) -> dict[str, Any]:
    cfg = settings.get("chat.split_reply", {}) if settings is not None else {}
    return cfg if isinstance(cfg, dict) else {}


def enabled(settings: Any, char_id: str, room: Any, kind: str = "chat") -> bool:
    """この発言を吹き出しに分けるか。部屋で明示設定があれば最優先。無ければ個チャは work でもキャラ・全体設定に従い、グループは work 時は分けない。"""
    cfg = config(settings)
    over = getattr(room, "split_reply", None)
    if over is not None:
        return bool(over)
    if kind == "work" and getattr(room, "kind", "") != "private":
        return False
    if char_id in set(cfg.get("off_characters") or []):
        return False
    return bool(cfg.get("enabled", True))


def limits(settings: Any) -> tuple[int, int]:
    """(吹き出しの最大数, 1吹き出しの文の数)。"""
    cfg = config(settings)
    try:
        mx = max(1, int(cfg.get("max_bubbles", DEFAULT_MAX_BUBBLES)))
    except (TypeError, ValueError):
        mx = DEFAULT_MAX_BUBBLES
    try:
        sn = max(1, int(cfg.get("sentences", DEFAULT_SENTENCES)))
    except (TypeError, ValueError):
        sn = DEFAULT_SENTENCES
    return mx, sn


def note(settings: Any) -> str:
    return NOTE.format(max=limits(settings)[0])


def parts(text: str) -> list[str]:
    """ルーム履歴の1発言を吹き出しごとに分ける（吹き出しの間は空行）。"""
    return [p.strip() for p in _SPLIT_RE.split(str(text or "")) if p.strip()]


def one_line(text: str, sep: str = " ") -> str:
    """吹き出しの区切りを1行にする（グループで他のキャラへ渡す時など、「名前: 発言」を1行に保つ）。"""
    ps = parts(text)
    return sep.join(ps) if len(ps) > 1 else str(text or "")


def set_character(settings: Any, char_id: str, on: Optional[bool]) -> bool:
    """キャラごとの ON/OFF（settings の off_characters）。None は全体の設定に戻す。今の実効値を返す。"""
    cfg = dict(config(settings))
    off = [c for c in (cfg.get("off_characters") or []) if c != char_id]
    if on is False:
        off.append(char_id)
    settings.set("chat.split_reply.off_characters", off)
    return char_id not in off and bool(cfg.get("enabled", True))
