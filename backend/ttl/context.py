"""セッションの初期文脈（docs/spec/02 §4.2）。

ターンごとの記憶の手がかりは ToxicPipes のしおり（kernel._speak）に任せ、ここでは丸ごと資料を入れない。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import memory
from .characters import Character

SURFACE_RULES = """\
【TTL の出力ルール】
- あなたの発言はそのまま画面に出て、読み上げられる。キャラとして話す言葉だけを書く。
- 見出し・箇条書き・太字などの Markdown は使わない。コードや表が必要な時だけコードブロック（```）や表を使う。それは画面にカードで出て、読み上げない。
- 会話の流れで感情や状態が動いた時は、その文の頭に相対増減タグを付けてよい（タグは画面にも声にも出ない。すべての値は 0.00〜1.00 で連続的に動く）。
  例：[EMO: joy+0.15, sorrow-0.20, fun+0.10] / [STATE: affection+0.03, anxiety-0.30, combat_focus+0.25]（[EMO: ...] に状態値を混ぜてもよい。従来の [EMO: RAGE_BURST] も可）
- 話し方のモードを切り替えた時は [MODE: モード名] を付けてよい（例：[MODE: gamer_rage]）。
- ツールを使う前置きや英語の独り言は書かない。"""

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


def stable_parts(char: Character) -> list[str]:
    """変化が少ない 1〜3（ペルソナ・地雷・フォーカス）。プロバイダーの文脈キャッシュに載せる（02 §4.2）。"""
    parts: list[str] = [_read(p) for p in char.persona_files()]
    parts.append("# 地雷リスト（landmine.md）\n" + _read(char.focus / "landmine.md"))
    parts.append("# 現在のフォーカス（current_focus.md）\n" + _read(char.focus / "current_focus.md"))
    return parts


def stable_prefix(char: Character) -> str:
    return _join(stable_parts(char))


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
    parts.append(SURFACE_RULES)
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
                     "頼まれた時や話に必要な時だけ使って、ふだんは会話を優先する。")
    parts.append("【絵】絵や画像を頼まれたら generate_image を呼ぶ（描くのは専用の画像モデルなので、自分で描けなくても断らない）。")
    if recent:
        lines = [f"{m.get('name', m.get('speaker'))}: {m.get('text', '')}" for m in recent]
        parts.append("# このルームの直近の会話\n" + "\n".join(lines))
    return _join(parts)


