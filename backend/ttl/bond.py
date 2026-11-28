"""絆・思い出ビュー（`pane-bond`）と本体軽量立ち絵（`portraits/`）のデータ供給モジュール。

すべて既存のユーザーデータ（state.json / focus_cache/sessions/*.md / long_term_memory/**/diary_log.md /
portraits/）から読み取るだけで、新しい保存先を増やさない。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Optional

from . import affection, memmerge, memory
from .characters import Character

PORTRAIT_EXTS = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
}

_SPILL_HEADER_RE = re.compile(r"^##\s+.*本音ログ.*$", re.MULTILINE)
_NEXT_H2_RE = re.compile(r"^##\s+", re.MULTILINE)


def _extract_spillovers(char: Character, limit: int = 30) -> list[dict[str, Any]]:
    sessions_dir = char.focus / "sessions"
    if not sessions_dir.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for path in sorted(sessions_dir.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            text = memmerge.normalize_newlines(path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        m = _SPILL_HEADER_RE.search(text)
        if not m:
            continue
        rest = text[m.end():]
        end_m = _NEXT_H2_RE.search(rest)
        sec = rest[: end_m.start()] if end_m else rest
        for ln in sec.splitlines():
            s = ln.strip()
            if s.startswith("- ") and not s.startswith("- （"):
                rows.append({"room": path.stem, "text": s[2:].strip()})
                if len(rows) >= limit:
                    return rows
    return rows


def _extract_diaries(char: Character, limit: int = 40) -> list[dict[str, Any]]:
    ltm = char.root / "long_term_memory"
    if not ltm.is_dir():
        return []
    candidates: list[Path] = []
    main_diary = ltm / "diary_log.md"
    if main_diary.is_file():
        candidates.append(main_diary)
    people_dir = ltm / "people"
    if people_dir.is_dir():
        for p in sorted(people_dir.glob("*/diary_log.md")):
            if p.is_file():
                candidates.append(p)

    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for p in candidates:
        try:
            raw = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        rel = p.relative_to(char.root).as_posix()
        _, sections = memmerge.parse_markdown_sections(raw)
        for heading, body in reversed(sections):
            key = f"{heading.strip()}::{body.strip()[:60]}"
            if key in seen:
                continue
            seen.add(key)
            entries.append({
                "source": rel,
                "heading": heading.lstrip("#").strip(),
                "body": body.strip()[:1200],
            })
            if len(entries) >= limit:
                return entries
    return entries


def _affection_label(char: Character, state: dict[str, Any], template_meta: Optional[dict[str, Any]]) -> str:
    try:
        val = float(state.get("affection") or 0.0)
    except (TypeError, ValueError):
        return ""
    levels = affection.levels(char.meta, template_meta) or []
    best = ""
    best_min = -1.0
    for lv in levels:
        if not isinstance(lv, dict):
            continue
        lo = float(lv.get("min", lv.get("threshold", 0.0)) or 0.0)
        if val >= lo and lo >= best_min:
            best_min = lo
            best = str(lv.get("name") or lv.get("label") or lv.get("id") or "")
    return best


def bond_snapshot(char: Character, *, template_meta: Optional[dict[str, Any]] = None) -> dict[str, Any]:
    """右ペイン「絆・思い出」タブ向けの読み取り専用スナップショット。"""
    st = memory.load_state(char)
    tone_obj = st.get("tone_anchor")
    tone = tone_obj.get("tone", "") if isinstance(tone_obj, dict) else str(tone_obj or "")
    tone_at = tone_obj.get("updated_at", "") if isinstance(tone_obj, dict) else ""

    voice = st.get("voice_emotion") if isinstance(st.get("voice_emotion"), dict) else {}
    events_cleared = [str(x) for x in (st.get("events_cleared") or []) if str(x).strip()]
    event_cooldowns = st.get("event_cooldowns") if isinstance(st.get("event_cooldowns"), dict) else {}

    extra_events: dict[str, Any] = {}
    for k, v in st.items():
        if k.endswith("_events") or k in ("event_history", "special_cards"):
            extra_events[k] = v

    return {
        "character_id": char.character_id,
        "display_name": char.display_name,
        "short_name": char.short_name,
        "state": {
            "affection": st.get("affection"),
            "affection_label": _affection_label(char, st, template_meta),
            "current_mode": st.get("current_mode") or "",
            "tone_anchor": tone,
            "tone_updated_at": tone_at,
            "voice_emotion": {k: float(voice.get(k) or 0.0) for k in ("joy", "anger", "sorrow", "fun")},
            "boredom": st.get("boredom"),
            "anxiety": st.get("anxiety"),
            "combat_focus": st.get("combat_focus"),
            "curiosity_wait": st.get("curiosity_wait"),
            "last_chat_time": st.get("last_chat_time"),
            "private_mode_unlocked": bool(st.get("private_mode_unlocked")),
            "active_target_person": st.get("active_target_person") or "",
        },
        "spillovers": _extract_spillovers(char),
        "diaries": _extract_diaries(char),
        "events": {
            "cleared": events_cleared,
            "cooldowns": event_cooldowns,
            "extra": extra_events,
        },
    }


def _safe_under(root: Path, rel: str) -> Optional[Path]:
    clean = str(rel or "").replace("\\", "/").strip("/")
    if not clean or ".." in clean.split("/"):
        return None
    full = (root / clean).resolve()
    try:
        full.relative_to(root.resolve())
    except ValueError:
        return None
    if not full.is_file() or full.suffix.lower() not in PORTRAIT_EXTS:
        return None
    return full


def portrait_files(char: Character) -> dict[str, Path]:
    """キャラの立ち絵・表情差分マップ（portraits/ 自動認識 ＋ character.json の portraits 上書き）。"""
    found: dict[str, Path] = {}
    pdir = char.root / "portraits"
    if pdir.is_dir():
        for p in sorted(pdir.iterdir()):
            if p.is_file() and p.suffix.lower() in PORTRAIT_EXTS:
                found[p.stem.lower()] = p
    raw_map = char.meta.get("portraits")
    if isinstance(raw_map, dict):
        for k, rel in raw_map.items():
            key = str(k).strip().lower()
            if not key or not re.match(r"^[a-z0-9_-]+$", key):
                continue
            resolved = _safe_under(char.root, str(rel))
            if resolved is not None:
                found[key] = resolved
    return found


def resolve_portrait_file(char: Character, key: str) -> Optional[Path]:
    k = str(key or "").strip().lower()
    if not re.match(r"^[a-z0-9_-]+$", k):
        return None
    return portrait_files(char).get(k)


def portraits_catalog(char: Character) -> dict[str, Any]:
    files = portrait_files(char)
    cid = char.character_id
    avail = {k: f"/api/portraits/{cid}/{k}" for k in sorted(files)}
    default_key = "default" if "default" in avail else (next(iter(avail), None))
    return {
        "character_id": cid,
        "available": avail,
        "default": default_key,
    }
