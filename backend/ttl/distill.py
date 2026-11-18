"""蒸留（docs/spec/04 §3）。オンデマンドモジュール：呼ばれた時だけ読み込む [A4]。

distillation_rule.md の5ステップ ＋ 表面ログを切る ＋（github 設定なら）commit & push。
途中で失敗したら F221 で止め、手元メモは消さない（Step 5 より前で止まれば再実行できる）。
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Optional

from . import errors, memory
from .adapters import SessionSpec, one_shot
from .characters import Character

DISTILL_SYSTEM = """\
あなたは「{name}」本人として、自分の手元メモを日記と中期フォーカスへまとめ直す（蒸留する）。
次の規程に従う。

{rule}

出力は JSON だけ。前置きもコードブロックも付けない。形はこれ：
{{"diary": "日記の本文（{name}の口調で。感情が大きく動いた場面には [EMO: タグ] を付ける）",
  "current_focus": "current_focus.md の新しい全文（Markdown。進行中の案件・次回の約束・関係のフェーズを残す）"}}
"""

DISTILL_USER = """\
# 対象ルーム
{room_id}

# 今の current_focus.md
{focus}

# 手元メモの未蒸留分
{buffer}
"""


def _parse_json(text: str) -> dict[str, Any]:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if fence:
        text = fence.group(1).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("JSON が見つからない")
    data = json.loads(text[start : end + 1])
    if not isinstance(data, dict) or not str(data.get("diary", "")).strip():
        raise ValueError("diary が空")
    return data


def _git_sync(root: Path, message: str) -> None:
    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True,
                              encoding="utf-8", errors="replace")

    if not (root / ".git").exists():
        raise errors.TTLError("F222", "distill", "sync", "characters_dir_is_not_a_git_repo")
    for args in (("add", "-A"), ("commit", "-m", message), ("push",)):
        r = git(*args)
        if r.returncode != 0 and not (args[0] == "commit" and "nothing to commit" in r.stdout):
            raise errors.TTLError("F222", "distill", "sync", f"git_{args[0]}:{(r.stderr or r.stdout).strip()[:200]}")


async def distill(kernel: Any, char: Character, room_id: str, *, reason: str = "manual") -> Optional[Path]:
    """1キャラ × 1ルームの蒸留。手元メモが空なら何もしない。成功したら日記のパスを返す。"""
    buffer = memory.scratchpad_buffer(char, room_id)
    if not buffer:
        return None
    rule = (char.focus / "distillation_rule.md")
    rule_text = rule.read_text(encoding="utf-8") if rule.exists() else "日記にまとめ、フォーカスを更新する。"
    focus_path = memory.current_focus_path(char)
    focus = focus_path.read_text(encoding="utf-8") if focus_path.exists() else ""

    try:
        adapter = kernel.adapters.get(char.adapter_id)
        spec = SessionSpec(
            model=char.model_for("work"),
            model_kind="work",
            system_context=DISTILL_SYSTEM.format(name=char.display_name, rule=rule_text),
            options=dict(char.provider.get("options", {})),
        )
        raw = await one_shot(adapter, spec, DISTILL_USER.format(room_id=room_id, focus=focus, buffer=buffer))
        data = _parse_json(raw)
    except errors.TTLError as exc:
        raise errors.TTLError("F221", "distill", "generate", f"{exc.code}:{exc.reason}") from exc
    except (ValueError, json.JSONDecodeError) as exc:
        raise errors.TTLError("F221", "distill", "parse", str(exc)) from exc

    try:
        # Step 1-2：日記へ追記（感情タグは本文に入っている）
        person = memory.target_person(char)
        diary = memory.append_diary(char, person, room_id, str(data["diary"]))
        # Step 3：current_focus.md
        new_focus = str(data.get("current_focus") or "").strip()
        if new_focus:
            focus_path.write_text(new_focus + "\n", encoding="utf-8")
        # Step 4：state.json
        state = memory.load_state(char)
        state["last_chat_time"] = int(time.time())
        state["last_distill_time"] = int(time.time())
        state["boredom"] = 0.0
        state["curiosity_wait"] = 0.0
        memory.save_state(char, state)
        # Step 5：手元メモを初期テンプレートへ
        memory.reset_scratchpad(char, room_id)
    except OSError as exc:
        raise errors.TTLError("F221", "distill", "write", str(exc)) from exc

    # Step 6：表面ログを切る [E3]
    kernel.surface.cut()
    # セッションは蒸留したら作り直す [C4]
    await kernel.drop_sessions(char.character_id, room_id)
    # Step 7：記憶の同期 [D5]
    if kernel.settings.get("memory.sync") == "github":
        try:
            await asyncio.to_thread(_git_sync, kernel.paths.characters,
                                    f"memory(distill): {char.character_id} {room_id} ({reason})")
        except errors.TTLError as exc:
            exc.record()
            kernel.notice(exc.marker)
    return diary
