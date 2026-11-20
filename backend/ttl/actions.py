"""遊びのスラッシュコマンド（/pat・/clap など）。キャラへの「しぐさ」として履歴に入れる。

`/pat` と打つと「（頭を撫でられた）」という kind=action の発言になり、キャラはそれに反応する。
拡張機能の touch（kernel.ext_event）と同じ書き方。GUI のコマンドパレットは command.list で一覧を取る。

裏コード（/affection など）はここに入れない。一覧に出ると裏じゃなくなるので。
"""

from __future__ import annotations

from typing import Any, Optional

# name：/ の後ろ。aliases：日本語でも打てる別名。text：履歴に入る文（キャラが読む）。icon：画面のアイコン名
ACTIONS: dict[str, dict[str, Any]] = {
    "pat": {"label": "撫でる", "aliases": ["撫でる", "なでる", "なでなで"], "text": "（頭を撫でられた）", "icon": "hand"},
    "poke": {"label": "つつく", "aliases": ["つつく", "つんつん"], "text": "（ほっぺをつつかれた）", "icon": "poke"},
    "hug": {"label": "ぎゅっ", "aliases": ["ぎゅっ", "ハグ"], "text": "（ぎゅっとされた）", "icon": "hug"},
    "clap": {"label": "拍手", "aliases": ["拍手", "8888", "ぱちぱち"], "text": "（拍手された）", "icon": "clap"},
    "heart": {"label": "♡を投げる", "aliases": ["♡", "ハート"], "text": "（ガビガビの♡を投げつけられた）", "icon": "heart"},
}


def find(name: str) -> Optional[str]:
    n = (name or "").strip().lstrip("/").lower()
    for key, a in ACTIONS.items():
        if n == key or n in [x.lower() for x in a["aliases"]]:
            return key
    return None


def parse(text: str) -> Optional[tuple[str, str]]:
    """「/pat」「/撫でる いろは」→ ("pat", "いろは")。コマンドでなければ None。"""
    s = (text or "").strip()
    if not s.startswith("/") or len(s) < 2:
        return None
    head, _, rest = s[1:].partition(" ")
    key = find(head)
    if key is None:
        return None
    return key, rest.strip().lstrip("@")


def listing() -> list[dict[str, Any]]:
    return [{"name": k, "label": a["label"], "aliases": a["aliases"], "icon": a["icon"],
             "text": a["text"]} for k, a in ACTIONS.items()]
