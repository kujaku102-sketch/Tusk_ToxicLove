"""ペルソナ編集・安全検証・世代バックアップ・character.json 部分マージ（Persona Studio コア）。

AI ツール用の secret_guard 境界は一切緩めない。このモジュールは認証済みのローカル GUI / CLI からの
人間操作と、明示設定されたペルソナ同期だけから呼ばれる。
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from . import characters as chars_mod
from . import persona_eval

PERSONA_DIRS: tuple[str, ...] = ("00_AGENT", "10_SOURCE", "20_INTERPRETATION")
PERSONA_FOCUS_FILES: tuple[str, ...] = (
    "focus_cache/landmine.md",
    "focus_cache/state_simulation_rule.md",
    "focus_cache/distillation_rule.md",
    "focus_cache/associative_routes.json",
)
PERSONA_EXTS = {".md", ".txt", ".json"}
PERSONA_MAX_BYTES = 512_000
BACKUP_KEEP = 20

# character.json のうち「人格定義」として同期・フォーム編集するキー
PERSONA_TOP_KEYS: tuple[str, ...] = (
    "display_name",
    "short_name",
    "aliases",
    "sleep_words",
    "routes_file",
    "greetings",
    "emotion_modes",
    "surface_filters",
    "turn_meta",
    "memory",
    "affection_cheats",
)
# 端末固有（同期で絶対に上書きしない）キー
LOCAL_ONLY_TOP_KEYS: frozenset[str] = frozenset({"provider", "workspace", "memory_git", "icon"})
HEARTBEAT_PERSONA_KEYS: tuple[str, ...] = ("directives", "anxiety_directives")
AFFECTION_LOCAL_KEYS: tuple[str, ...] = ("enabled",)

_CHAR_ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_BACKUP_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,64}$")


def char_root(paths: Any, cid: str) -> Path:
    cid = str(cid or "").strip()
    root = paths.characters / cid
    if not _CHAR_ID_RE.match(cid) or not (root / "character.json").is_file():
        raise ValueError(f"not_found:{cid}")
    return root


def normalize_rel(rel: str) -> str:
    clean = str(rel or "").replace("\\", "/").strip().lstrip("/")
    while "//" in clean:
        clean = clean.replace("//", "/")
    return clean


def is_persona_rel(rel: str) -> bool:
    """ペルソナ編集・同期のホワイトリストに含まれる相対パスか。記憶・セッション・秘密は完全拒否。"""
    clean = normalize_rel(rel)
    if not clean or clean.endswith("/"):
        return False
    parts = clean.split("/")
    if any(p in ("", ".", "..") or p.startswith(".") for p in parts):
        return False
    if clean == "character.json":
        return True
    if clean in PERSONA_FOCUS_FILES:
        return True
    if len(parts) >= 2 and parts[0] in PERSONA_DIRS:
        ext = Path(parts[-1]).suffix.lower()
        return ext in PERSONA_EXTS
    return False


def resolve_persona_path(root: Path, rel: str) -> tuple[str, Path]:
    clean = normalize_rel(rel)
    if not is_persona_rel(clean):
        raise ValueError(f"path_not_in_persona_scope:{rel}")
    base = root.resolve()
    target = (base / clean).resolve()
    if base not in target.parents:
        raise ValueError(f"path_outside_character:{rel}")
    return clean, target


def _group_of(rel: str) -> str:
    if rel == "character.json":
        return "meta"
    top = rel.split("/", 1)[0]
    if top in PERSONA_DIRS:
        return top
    return "focus_cache"


def _deletable(root: Path, rel: str) -> bool:
    top = rel.split("/", 1)[0]
    if top not in PERSONA_DIRS:
        return False
    if top == "00_AGENT" and Path(rel).name.startswith("00_PERSONA_") and rel.endswith(".md"):
        existing = list((root / "00_AGENT").glob("00_PERSONA_*.md"))
        if len(existing) <= 1:
            return False
    return True


def list_files(root: Path) -> list[dict[str, Any]]:
    """編集可能なペルソナ関連ファイルをカテゴリ順で一覧する。"""
    order = {"00_AGENT": 0, "10_SOURCE": 1, "20_INTERPRETATION": 2, "focus_cache": 3, "meta": 4}
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(rel: str, p: Path) -> None:
        if rel in seen or not p.is_file():
            return
        seen.add(rel)
        st = p.stat()
        rows.append({
            "path": rel,
            "name": p.name,
            "group": _group_of(rel),
            "size": st.st_size,
            "mtime": int(st.st_mtime),
            "deletable": _deletable(root, rel),
        })

    for d in PERSONA_DIRS:
        base = root / d
        if base.is_dir():
            for p in sorted(base.rglob("*")):
                if p.is_file():
                    rel = p.relative_to(root).as_posix()
                    if is_persona_rel(rel):
                        add(rel, p)
    for rel in PERSONA_FOCUS_FILES:
        add(rel, root / rel)
    add("character.json", root / "character.json")
    rows.sort(key=lambda r: (order.get(r["group"], 9), r["path"]))
    return rows


def read_file(root: Path, rel: str) -> dict[str, Any]:
    clean, p = resolve_persona_path(root, rel)
    if not p.is_file():
        raise ValueError(f"not_found:{clean}")
    if p.stat().st_size > PERSONA_MAX_BYTES:
        raise ValueError(f"file_too_large:{clean}")
    text = p.read_text(encoding="utf-8", errors="replace")
    return {
        "path": clean,
        "group": _group_of(clean),
        "text": text,
        "size": len(text.encode("utf-8")),
        "deletable": _deletable(root, clean),
    }


def validate_character_meta(meta: Any, expected_id: Optional[str] = None) -> dict[str, Any]:
    """character.json の構造を保存前に検証する。壊れた JSON でキャラが消える事故を防ぐ。"""
    if not isinstance(meta, dict):
        raise ValueError("character.json は JSON オブジェクトにして")
    cid = str(meta.get("character_id") or "").strip()
    if expected_id and cid and cid != expected_id:
        raise ValueError(f"character_id がフォルダ名と一致しない: {cid} != {expected_id}")
    if not str(meta.get("display_name") or "").strip():
        raise ValueError("display_name は必須")
    prov = meta.get("provider")
    if not isinstance(prov, dict) or not str(prov.get("adapter") or "").strip():
        raise ValueError("provider.adapter は必須")
    aff = meta.get("affection")
    if aff is not None:
        if not isinstance(aff, dict):
            raise ValueError("affection はオブジェクトにして")
        lvls = aff.get("levels")
        if lvls is not None and not isinstance(lvls, list):
            raise ValueError("affection.levels は配列にして")
    modes = meta.get("emotion_modes")
    if modes is not None and not isinstance(modes, dict):
        raise ValueError("emotion_modes はオブジェクトにして")
    return meta


def validate_file_content(rel: str, text: str, expected_char_id: Optional[str] = None) -> None:
    raw = text.encode("utf-8")
    if len(raw) > PERSONA_MAX_BYTES:
        raise ValueError(f"大きすぎる（最大 {PERSONA_MAX_BYTES // 1000} KB）")
    if rel.endswith(".json"):
        try:
            obj = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSON 構文エラー: {exc}") from None
        if rel == "character.json":
            validate_character_meta(obj, expected_id=expected_char_id)


# ---------------------------------------------------------------- 世代バックアップ・復元

def _backup_dir(user_data: Path, cid: str) -> Path:
    return user_data / "backups" / "persona" / cid


def backup_files(user_data: Path, root: Path, rels: list[str], reason: str = "edit") -> Optional[str]:
    """指定ファイルを世代フォルダへ退避する。1件も存在しなければ None。"""
    existing = [(normalize_rel(r), root / normalize_rel(r)) for r in rels]
    existing = [(r, p) for r, p in existing if p.is_file()]
    if not existing:
        return None
    broot = _backup_dir(user_data, root.name)
    bid = f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    box = broot / bid
    box.mkdir(parents=True, exist_ok=True)
    saved: list[str] = []
    for rel, src in existing:
        dst = box / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        saved.append(rel)
    (box / "meta.json").write_text(
        json.dumps({"id": bid, "ts": int(time.time()), "reason": reason, "files": saved}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    boxes = sorted(p for p in broot.iterdir() if p.is_dir())
    for old in boxes[:-BACKUP_KEEP]:
        shutil.rmtree(old, ignore_errors=True)
    return bid


def list_backups(user_data: Path, cid: str) -> list[dict[str, Any]]:
    broot = _backup_dir(user_data, cid)
    if not broot.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for box in sorted((p for p in broot.iterdir() if p.is_dir()), reverse=True):
        try:
            meta = json.loads((box / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        out.append({
            "id": str(meta.get("id") or box.name),
            "ts": int(meta.get("ts") or 0),
            "reason": str(meta.get("reason") or "edit"),
            "files": list(meta.get("files") or []),
        })
    return out


def restore_backup(user_data: Path, root: Path, backup_id: str) -> dict[str, Any]:
    bid = str(backup_id or "").strip()
    if not _BACKUP_ID_RE.match(bid):
        raise ValueError(f"invalid_backup_id:{bid}")
    box = _backup_dir(user_data, root.name) / bid
    meta_file = box / "meta.json"
    if not meta_file.is_file():
        raise ValueError(f"backup_not_found:{bid}")
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    files = [normalize_rel(f) for f in (meta.get("files") or []) if is_persona_rel(f)]
    if not files:
        raise ValueError("backup_empty")
    # 戻す前の現在版も退避しておく（やり直し可能）
    pre_backup = backup_files(user_data, root, files, reason=f"before_restore:{bid}")
    restored: list[str] = []
    for rel in files:
        src = box / rel
        if not src.is_file():
            continue
        _clean, dst = resolve_persona_path(root, rel)
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        restored.append(rel)
    return {"backup_id": bid, "restored": restored, "pre_backup": pre_backup}


# ---------------------------------------------------------------- 書き込み・削除・フォーム編集

def write_file(user_data: Path, root: Path, rel: str, text: str, *, reason: str = "edit") -> dict[str, Any]:
    clean, p = resolve_persona_path(root, rel)
    validate_file_content(clean, text, expected_char_id=root.name)
    existed = p.exists()
    bid = backup_files(user_data, root, [clean], reason=f"{reason}:{clean}") if existed else None
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="")
    os.replace(tmp, p)
    return {"path": clean, "created": not existed, "size": len(text.encode("utf-8")), "backup_id": bid}


def delete_file(user_data: Path, root: Path, rel: str) -> dict[str, Any]:
    clean, p = resolve_persona_path(root, rel)
    if not p.is_file():
        raise ValueError(f"not_found:{clean}")
    if not _deletable(root, clean):
        raise ValueError(f"cannot_delete_required:{clean}")
    bid = backup_files(user_data, root, [clean], reason=f"delete:{clean}")
    p.unlink()
    return {"path": clean, "deleted": True, "backup_id": bid}


def meta_get(root: Path) -> dict[str, Any]:
    """GUI のかんたんフォーム編集向けに character.json の人格定義項目を返す。"""
    meta = json.loads((root / "character.json").read_text(encoding="utf-8"))
    hb = meta.get("heartbeat") if isinstance(meta.get("heartbeat"), dict) else {}
    aff = meta.get("affection") if isinstance(meta.get("affection"), dict) else {}
    tm = meta.get("turn_meta") if isinstance(meta.get("turn_meta"), dict) else {}
    gr = meta.get("greetings") if isinstance(meta.get("greetings"), dict) else {}
    return {
        "character_id": meta.get("character_id") or root.name,
        "display_name": meta.get("display_name") or "",
        "short_name": meta.get("short_name") or "",
        "aliases": list(meta.get("aliases") or []),
        "sleep_words": list(meta.get("sleep_words") or []),
        "greetings": {
            "first_chat": str(gr.get("first_chat") or ""),
            "intro_full": str(gr.get("intro_full") or ""),
        },
        "affection": {
            "enabled": bool(aff.get("enabled", False)),
            "initial": aff.get("initial", 0.0),
            "growth": dict(aff.get("growth") or {}),
            "levels": copy.deepcopy(list(aff.get("levels") or [])),
        },
        "turn_meta": {
            "enabled": bool(tm.get("enabled", False)),
            "public_fallback_mode": str(tm.get("public_fallback_mode") or ""),
            "affection_delta": bool(tm.get("affection_delta", True)),
            "private_only_modes": list(tm.get("private_only_modes") or []),
        },
        "heartbeat_directives": copy.deepcopy(dict(hb.get("directives") or {})),
        "emotion_modes": copy.deepcopy(dict(meta.get("emotion_modes") or {})),
    }


def meta_patch(user_data: Path, root: Path, patch: dict[str, Any]) -> dict[str, Any]:
    """かんたんフォームの入力を character.json へ安全に反映する（端末固有の provider/workspace 等は触らない）。"""
    f = root / "character.json"
    meta = json.loads(f.read_text(encoding="utf-8"))
    if "display_name" in patch:
        val = str(patch["display_name"] or "").strip()
        if not val:
            raise ValueError("display_name は空にできない")
        meta["display_name"] = val
    if "short_name" in patch:
        val = str(patch["short_name"] or "").strip()
        if val:
            meta["short_name"] = val
        else:
            meta.pop("short_name", None)
    if "aliases" in patch:
        meta["aliases"] = [str(x).strip() for x in (patch["aliases"] or []) if str(x).strip()]
    if "sleep_words" in patch:
        sw = [str(x).strip() for x in (patch["sleep_words"] or []) if str(x).strip()]
        if sw:
            meta["sleep_words"] = sw
    if "greetings" in patch and isinstance(patch["greetings"], dict):
        gr = dict(meta.get("greetings") or {})
        for k in ("first_chat", "intro_full"):
            if k in patch["greetings"]:
                v = str(patch["greetings"][k] or "").strip()
                if v:
                    gr[k] = v
                else:
                    gr.pop(k, None)
        meta["greetings"] = gr
    if "affection" in patch and isinstance(patch["affection"], dict):
        aff = dict(meta.get("affection") or {})
        pa = patch["affection"]
        if "initial" in pa and pa["initial"] is not None:
            aff["initial"] = float(pa["initial"])
        if "growth" in pa and isinstance(pa["growth"], dict):
            aff["growth"] = {k: float(v) for k, v in pa["growth"].items() if v is not None and str(v) != ""}
        if "levels" in pa and isinstance(pa["levels"], list):
            cleaned_lvls = []
            for lv in pa["levels"]:
                if not isinstance(lv, dict):
                    continue
                row = dict(lv)
                row["min"] = float(row.get("min") or 0.0)
                row["label"] = str(row.get("label") or "").strip()
                row["mode"] = str(row.get("mode") or "").strip()
                row["tone"] = str(row.get("tone") or "").strip()
                cleaned_lvls.append(row)
            cleaned_lvls.sort(key=lambda x: x["min"])
            aff["levels"] = cleaned_lvls
        meta["affection"] = aff
    if "turn_meta" in patch and isinstance(patch["turn_meta"], dict):
        tm = dict(meta.get("turn_meta") or {})
        pt = patch["turn_meta"]
        if "enabled" in pt:
            tm["enabled"] = bool(pt["enabled"])
        if "public_fallback_mode" in pt:
            v = str(pt["public_fallback_mode"] or "").strip()
            if v:
                tm["public_fallback_mode"] = v
            else:
                tm.pop("public_fallback_mode", None)
        if "affection_delta" in pt:
            tm["affection_delta"] = bool(pt["affection_delta"])
        if "private_only_modes" in pt and isinstance(pt["private_only_modes"], list):
            tm["private_only_modes"] = [str(x).strip() for x in pt["private_only_modes"] if str(x).strip()]
        meta["turn_meta"] = tm
    if "heartbeat_directives" in patch and isinstance(patch["heartbeat_directives"], dict):
        hb = dict(meta.get("heartbeat") or {})
        hb["directives"] = {str(k): str(v) for k, v in patch["heartbeat_directives"].items() if str(v).strip()}
        meta["heartbeat"] = hb
    if "emotion_modes" in patch and isinstance(patch["emotion_modes"], dict):
        meta["emotion_modes"] = patch["emotion_modes"]

    validate_character_meta(meta, expected_id=root.name)
    text = json.dumps(meta, ensure_ascii=False, indent=2) + "\n"
    res = write_file(user_data, root, "character.json", text, reason="meta_patch")
    return {**res, "meta": meta_get(root)}


# ---------------------------------------------------------------- character.json 安全部分マージ（ペルソナ同期用）

def extract_persona_meta(meta: dict[str, Any]) -> dict[str, Any]:
    """外部同期（Push）用：端末固有設定（モデル・場所・ON/OFF）を除いた人格定義 JSON を作る。"""
    out: dict[str, Any] = {}
    if meta.get("schema_version") is not None:
        out["schema_version"] = meta["schema_version"]
    if meta.get("character_id"):
        out["character_id"] = meta["character_id"]
    for k in PERSONA_TOP_KEYS:
        if k in meta:
            out[k] = copy.deepcopy(meta[k])
    if isinstance(meta.get("affection"), dict):
        aff = {k: copy.deepcopy(v) for k, v in meta["affection"].items() if k not in AFFECTION_LOCAL_KEYS}
        if aff:
            out["affection"] = aff
    if isinstance(meta.get("heartbeat"), dict):
        hb = {k: copy.deepcopy(meta["heartbeat"][k]) for k in HEARTBEAT_PERSONA_KEYS if k in meta["heartbeat"]}
        if hb:
            out["heartbeat"] = hb
    return out


def merge_persona_meta(local_meta: dict[str, Any], remote_meta: dict[str, Any]) -> dict[str, Any]:
    """外部（remote）の character.json から人格定義キーだけを安全に取り込み、端末固有設定は必ず守る。"""
    merged = copy.deepcopy(local_meta)
    for k in PERSONA_TOP_KEYS:
        if k in remote_meta and k not in LOCAL_ONLY_TOP_KEYS:
            merged[k] = copy.deepcopy(remote_meta[k])
    if isinstance(remote_meta.get("affection"), dict):
        cur_aff = dict(merged.get("affection") or {}) if isinstance(merged.get("affection"), dict) else {}
        local_enabled = cur_aff.get("enabled")
        next_aff = copy.deepcopy(remote_meta["affection"])
        if local_enabled is not None:
            next_aff["enabled"] = local_enabled
        elif "enabled" not in next_aff:
            next_aff["enabled"] = True
        merged["affection"] = next_aff
    if isinstance(remote_meta.get("heartbeat"), dict):
        cur_hb = dict(merged.get("heartbeat") or {}) if isinstance(merged.get("heartbeat"), dict) else {}
        for k in HEARTBEAT_PERSONA_KEYS:
            if k in remote_meta["heartbeat"]:
                cur_hb[k] = copy.deepcopy(remote_meta["heartbeat"][k])
        if cur_hb:
            merged["heartbeat"] = cur_hb
    return merged


# ---------------------------------------------------------------- 同梱テンプレート差分・ホットリロード

def template_diff(templates: Path, root: Path) -> dict[str, Any]:
    """配布テンプレートとの差分ファイル一覧を返す（まだ書き換えない）。"""
    cid = root.name
    src = templates / cid
    if not (src / "character.json").is_file():
        return {"has_template": False, "changed": [], "unchanged": 0}
    changed: list[str] = []
    unchanged = 0
    rels = [
        f.relative_to(src).as_posix()
        for d in chars_mod.REFRESH_DIRS if (src / d).is_dir()
        for f in sorted((src / d).rglob("*")) if f.is_file()
    ]
    rels += [r for r in chars_mod.REFRESH_FILES if (src / r).is_file()]
    for rel in rels:
        cur = root / rel
        if cur.is_file() and cur.read_bytes() == (src / rel).read_bytes():
            unchanged += 1
        else:
            changed.append(rel)
    try:
        tmeta = json.loads((src / "character.json").read_text(encoding="utf-8"))
        lmeta = json.loads((root / "character.json").read_text(encoding="utf-8"))
        sim = merge_persona_meta(lmeta, tmeta)
        if json.dumps(sim, ensure_ascii=False, sort_keys=True) != json.dumps(lmeta, ensure_ascii=False, sort_keys=True):
            changed.append("character.json")
        else:
            unchanged += 1
    except (OSError, ValueError):
        pass
    return {"has_template": True, "changed": changed, "unchanged": unchanged}


async def apply_after_edit(kernel: Any, cid: str, commit_msg: str = "persona(edit): 更新") -> dict[str, Any]:
    """ペルソナ書き換え後に即時ホットリロード・セッション再構築・裏 git コミット・オフライン診断を行う。"""
    kernel.reload()
    await kernel.drop_sessions(cid)
    kernel.drop_pipes(cid)
    char = kernel.registry.get(cid) or chars_mod.load_character(char_root(kernel.paths, cid))
    if char is not None:
        try:
            await kernel.memory_commit(char, commit_msg)
        except Exception:
            pass
    kernel.emit("character.updated", {"character_id": cid, "persona": True})
    ev = persona_eval.evaluate_offline(kernel.paths, char, settings=kernel.settings) if char is not None else None
    return {"reloaded": True, "eval": ev}
