"""セッションの初期文脈と、ターンごとの追加資料（docs/spec/02 §4.2、連想ルーティング）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import memory
from .characters import Character

SURFACE_RULES = """\
【TTL の出力ルール】
- あなたの発言はそのまま画面に出て、読み上げられる。キャラとして話す言葉だけを書く。
- 見出し・箇条書き・太字などの Markdown は使わない。コードや表が必要な時だけコードブロック（```）や表を使う。それは画面にカードで出て、読み上げない。
- 感情が大きく動いた時は、その文の頭に [EMO: タグ名] を付けてよい（例：[EMO: SWEET_COQUET]）。タグは画面にも声にも出ない。
- 話し方のモードを切り替えた時は [MODE: モード名] を付けてよい（例：[MODE: gamer_rage]）。
- ツールを使う前置きや英語の独り言は書かない。"""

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


def build_system_context(
    char: Character,
    room: Any,
    *,
    member_names: list[str],
    recent: list[dict[str, Any]],
    model_kind: str,
) -> str:
    """ペルソナ → 地雷 → フォーカス → 状態値 → 手元メモ → 直近の会話 の順で結合する。"""
    parts: list[str] = []
    for p in char.persona_files():
        parts.append(_read(p))
    parts.append("# 地雷リスト（landmine.md）\n" + _read(char.focus / "landmine.md"))
    parts.append("# 現在のフォーカス（current_focus.md）\n" + _read(char.focus / "current_focus.md"))
    state = memory.load_state(char)
    parts.append("# いまの状態値（state.json）\n" + memory.state_as_text(state))
    parts.append("# 手元メモ（このルーム）\n" + memory.read_scratchpad(char, room.room_id))
    parts.append(SURFACE_RULES)
    if room.kind == "group":
        parts.append(GROUP_RULES.format(room_name=room.display_name, members="、".join(member_names)))
    if room.kind == "private" and not state.get("private_mode_unlocked", True):
        parts.append("【呼び方】ユーザーが自分の呼び方を指定したら propose_nickname を呼んで、その呼び方でいいか1回だけ確認する。"
                     "ユーザーが答えたら confirm_nickname を呼ぶ。呼び方や状態値を自分で書き換えたことにはしない。")
    if model_kind == "work":
        parts.append("【作業モード】ワークスペースのファイルを読む・書く・コマンドを実行するツールを使える。"
                     "作業は確実に、話し方はいつものキャラのまま。")
    if recent:
        lines = [f"{m.get('name', m.get('speaker'))}: {m.get('text', '')}" for m in recent]
        parts.append("# このルームの直近の会話\n" + "\n".join(lines))
    return "\n\n---\n\n".join(p.strip() for p in parts if p and p.strip())


def load_routes(char: Character) -> list[dict[str, Any]]:
    try:
        data = json.loads(char.routes_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return list(data.get("routes", []))


def route_materials(char: Character, text: str, *, private: bool, max_chars: int = 6000, max_files: int = 2) -> str:
    """発言のキーワードで associative_routes.json を引き、当たったファイルを追加資料にする [D7]。"""
    hits: list[tuple[int, dict[str, Any]]] = []
    for route in load_routes(char):
        if route.get("scope") == "PRIVATE_CORE" and not private:
            continue
        words = list(route.get("keywords", []))
        for vals in (route.get("aliases") or {}).values():
            words += list(vals)
        score = sum(1 for w in set(words) if w and w in text)
        if score:
            hits.append((score, route))
    hits.sort(key=lambda h: -h[0])
    out: list[str] = []
    for _, route in hits[:max_files]:
        f = route.get("file")
        if not f:
            continue
        body = _read(char.root / f, max_chars)
        if body:
            out.append(f"## 参考資料：{route.get('label', f)}\n{body}")
    return "\n\n".join(out)
