"""キャラ定義の読み込み・検証・テンプレートからのコピー（docs/spec/02 §3）。

カーネルはキャラ名を一切ハードコードしない。settings.json の
characters.enabled に書いたキャラだけ読み込む。
"""

from __future__ import annotations

import json
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from . import errors
from .affection import DEFAULT_GROWTH, DEFAULT_INITIAL, DEFAULT_LEVELS

REQUIRED_DIRS = ("00_AGENT", "10_SOURCE", "20_INTERPRETATION", "focus_cache", "long_term_memory")
CHAR_ID_RE = re.compile(r"^[a-z0-9_][a-z0-9_-]{0,63}$")

DEFAULT_SLEEP_WORDS = ["おやすみ"]

# `ttl char new` でモデルを指定しなかった時の既定（対話, 作業）
DEFAULT_MODELS: dict[str, tuple[str, str]] = {
    "gemini": ("gemini-3.5-flash-lite", "gemini-4-hydrogen"),
    "anthropic": ("claude-opus-5-5", "claude-opus-5-5"),
    "mock": ("mock-chat", "mock-work"),
    "webhook": ("webhook-chat", "webhook-work"),
}


@dataclass
class Character:
    character_id: str
    root: Path
    meta: dict[str, Any]

    @property
    def display_name(self) -> str:
        return self.meta.get("display_name") or self.character_id

    @property
    def short_name(self) -> str:
        """吹き出しやCUIに出す短い名前。"""
        return self.meta.get("short_name") or self.display_name

    @property
    def aliases(self) -> list[str]:
        names = [self.character_id, self.display_name, self.short_name]
        names += list(self.meta.get("aliases", []))
        out: list[str] = []
        for n in names:
            n = str(n).strip()
            if n and n not in out:
                out.append(n)
        # 長い名前から先に当てる（「虹牙いろは」を「いろは」より先に）
        return sorted(out, key=len, reverse=True)

    @property
    def provider(self) -> dict[str, Any]:
        return self.meta.get("provider", {})

    @property
    def adapter_id(self) -> str:
        return self.provider.get("adapter", "gemini")

    def model_for(self, kind: str) -> str:
        key = "model_work" if kind == "work" else "model_chat"
        return self.provider.get(key) or self.provider.get("model_chat") or ""

    @property
    def sleep_words(self) -> list[str]:
        return list(self.meta.get("sleep_words") or DEFAULT_SLEEP_WORDS)

    @property
    def focus(self) -> Path:
        return self.root / "focus_cache"

    @property
    def sessions_dir(self) -> Path:
        return self.focus / "sessions"

    @property
    def state_file(self) -> Path:
        return self.focus / "state.json"

    @property
    def routes_file(self) -> Path:
        return self.root / self.meta.get("routes_file", "focus_cache/associative_routes.json")

    def persona_files(self) -> list[Path]:
        return sorted((self.root / "00_AGENT").glob("00_PERSONA_*.md"))

    @property
    def emotion_modes(self) -> dict[str, dict[str, float]]:
        return self.meta.get("emotion_modes", {})

    @property
    def surface_filters(self) -> list[dict[str, str]]:
        return self.meta.get("surface_filters", [])


def validate(root: Path) -> list[str]:
    """足りない物の一覧を返す。空なら OK。"""
    missing = [d for d in REQUIRED_DIRS if not (root / d).is_dir()]
    if not (root / "character.json").is_file():
        missing.append("character.json")
    return missing


def load_character(root: Path) -> Optional[Character]:
    missing = validate(root)
    if missing:
        errors.minor("M040", "characters", "load", root.name, "missing=" + ",".join(missing))
        return None
    try:
        meta = json.loads((root / "character.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        errors.minor("M040", "characters", "load", root.name, f"character.json:{exc}")
        return None
    cid = meta.get("character_id") or root.name
    return Character(character_id=cid, root=root, meta=meta)


def migrate_layout(char: Character) -> None:
    """旧 session_scratchpad.md を sessions/dm.md へ移す（docs/spec/04 §1）。"""
    char.sessions_dir.mkdir(parents=True, exist_ok=True)
    old = char.focus / "session_scratchpad.md"
    new = char.sessions_dir / "dm.md"
    if old.exists() and not new.exists():
        shutil.move(str(old), str(new))
    elif old.exists():
        old.unlink()


# 配布テンプレートの更新を、もう入っているキャラへ写す（ttl char refresh）。記憶（long_term_memory・sessions・
# クリップボード・日記）は触らない。上書きする前の物は backups/<キャラ>-<日時>/ に残す。
REFRESH_DIRS = ("00_AGENT", "10_SOURCE", "20_INTERPRETATION")
REFRESH_FILES = ("focus_cache/landmine.md", "focus_cache/state_simulation_rule.md", "focus_cache/distillation_rule.md")
REFRESH_META_KEYS = ("affection", "affection_levels", "affection_growth", "greetings", "affection_cheats")
LEGACY_AFFECTION_KEYS = ("affection_levels", "affection_growth", "affection_cheats")  # 前の版はトップに置いていた
REFRESH_HEARTBEAT_KEYS = ("directives", "anxiety_directives")  # ON/OFF・性格・上限はユーザーが決めたまま


def refresh_from_template(templates: Path, dest: Path, char_id: str, *, reset_affection: bool = False,
                          backup_root: Optional[Path] = None) -> dict[str, Any]:
    """テンプレートのペルソナ・ルール・character.json の一部をユーザーデータのキャラへ写す。何を変えたかを返す。

    * ペルソナ（00_AGENT / 10_SOURCE / 20_INTERPRETATION）と地雷・状態ルール・蒸留ルールは、中身が違えば上書き。
    * character.json は affection（段階・上がり方・裏コード。ON/OFF はユーザーが決めたまま）/ greetings と、
      emotion_modes の足りないモード、heartbeat の directives だけ写す（モデル・ON/OFF・性格・上限はそのまま）。
      テンプレートが affection ブロックなら、前の版のトップの affection_levels などは消す。
    * アイコンはユーザー側に絵が無い時だけテンプレートの絵を写す（自分で置いた絵はそのまま）。
    * reset_affection=True の時だけ state.json の affection と current_mode をテンプレートの初期値に戻す
      （affection は character.json の affection.initial、無ければテンプレートの state.json）。
    """
    src = templates / char_id
    root = dest / char_id
    if not (src / "character.json").is_file():
        raise FileNotFoundError(f"template:{char_id}")
    if not (root / "character.json").is_file():
        raise FileNotFoundError(f"character:{char_id}")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    backup = (backup_root or dest.parent / "backups") / f"{char_id}-{stamp}"
    changed: list[str] = []

    def keep(rel: str) -> None:
        old = root / rel
        if old.exists():
            (backup / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(old, backup / rel)

    rels = [f.relative_to(src).as_posix() for d in REFRESH_DIRS if (src / d).is_dir()
            for f in sorted((src / d).rglob("*")) if f.is_file()]
    rels += [r for r in REFRESH_FILES if (src / r).is_file()]
    for rel in rels:
        new = (src / rel).read_bytes()
        cur = root / rel
        if cur.is_file() and cur.read_bytes() == new:
            continue
        keep(rel)
        cur.parent.mkdir(parents=True, exist_ok=True)
        cur.write_bytes(new)
        changed.append(rel)

    tmeta = json.loads((src / "character.json").read_text(encoding="utf-8"))
    meta = json.loads((root / "character.json").read_text(encoding="utf-8"))
    before = json.dumps(meta, ensure_ascii=False, sort_keys=True)
    from .bundles import char_icon_file

    ticon = char_icon_file(src, tmeta)
    if ticon and not char_icon_file(root, meta):  # ユーザーが置いた絵は触らない
        rel = ticon.resolve().relative_to(src.resolve()).as_posix()
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ticon, root / rel)
        meta["icon"] = rel
        changed.append(rel)
    user_on = (meta.get("affection") or {}).get("enabled") if isinstance(meta.get("affection"), dict) else None
    for k in REFRESH_META_KEYS:
        if k in tmeta:
            meta[k] = tmeta[k]
    if isinstance(tmeta.get("affection"), dict):
        for k in LEGACY_AFFECTION_KEYS:
            if k not in tmeta:
                meta.pop(k, None)
        if user_on is not None:
            meta["affection"] = {**tmeta["affection"], "enabled": user_on}
    modes = dict(meta.get("emotion_modes") or {})
    for k, v in (tmeta.get("emotion_modes") or {}).items():
        modes.setdefault(k, v)
    meta["emotion_modes"] = modes
    if meta.get("heartbeat") is not None and tmeta.get("heartbeat"):
        for k in REFRESH_HEARTBEAT_KEYS:
            if k in tmeta["heartbeat"]:
                meta["heartbeat"][k] = tmeta["heartbeat"][k]
    if json.dumps(meta, ensure_ascii=False, sort_keys=True) != before:
        keep("character.json")
        (root / "character.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        changed.append("character.json")

    state_note = None
    if reset_affection:
        sfile = root / "focus_cache" / "state.json"
        tstate = json.loads((src / "focus_cache" / "state.json").read_text(encoding="utf-8"))
        try:
            state = json.loads(sfile.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            state = {}
        keep("focus_cache/state.json")
        state_note = {"affection": [state.get("affection"), tstate.get("affection")],
                      "current_mode": [state.get("current_mode"), tstate.get("current_mode")]}
        from .affection import pick, initial

        if pick("initial", tmeta) is not None:
            tstate = {**tstate, "affection": initial(tmeta)}
            state_note["affection"][1] = tstate["affection"]
        for k in ("affection", "current_mode"):
            if k in tstate:
                state[k] = tstate[k]
        for k in ("affection_day", "affection_day_gain"):
            state.pop(k, None)
        sfile.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        changed.append("focus_cache/state.json")
    return {"changed": changed, "backup": str(backup) if backup.exists() else None, "state": state_note}


def install_templates(templates: Path, dest: Path, ids: Optional[list[str]] = None) -> list[str]:
    """配布テンプレートをユーザーデータへコピーする。既にあるキャラは触らない [D6]。"""
    copied: list[str] = []
    if not templates.is_dir():
        return copied
    for src in sorted(templates.iterdir()):
        if not src.is_dir() or (ids is not None and src.name not in ids):
            continue
        if validate(src):
            continue
        target = dest / src.name
        if target.exists():
            continue
        shutil.copytree(src, target)
        copied.append(src.name)
    return copied


def scaffold(
    dest: Path,
    char_id: str,
    display_name: str,
    adapter: str = "gemini",
    *,
    aliases: Optional[list[str]] = None,
    model_chat: Optional[str] = None,
    model_work: Optional[str] = None,
    first_person: Optional[str] = None,
    call_user: Optional[str] = None,
) -> Path:
    """`ttl char new` の雛形。5フォルダと character.json を作る [F3]。"""
    if adapter not in DEFAULT_MODELS:
        raise ValueError(f"アダプタは {' / '.join(DEFAULT_MODELS)} のどれか: {adapter}")
    if not CHAR_ID_RE.match(char_id):
        raise ValueError(f"キャラIDは英小文字・数字・_・- だけ: {char_id}")
    root = dest / char_id
    if root.exists():
        raise FileExistsError(str(root))
    for d in REQUIRED_DIRS:
        (root / d).mkdir(parents=True)
    (root / "focus_cache" / "sessions").mkdir()
    (root / "long_term_memory" / "people").mkdir()
    (root / "long_term_memory" / "projects").mkdir()
    persona = [f"# {display_name} ペルソナ", ""]
    if first_person:
        persona.append(f"* 一人称：{first_person}")
    if call_user:
        persona.append(f"* ユーザーの呼び方：{call_user}")
    persona += ["", "（口調・一人称・相手の呼び方・してはいけないことをここに書く）", ""]
    (root / "00_AGENT" / f"00_PERSONA_{_safe_filename(display_name)}.md").write_text(
        "\n".join(persona), encoding="utf-8")
    (root / "focus_cache" / "landmine.md").write_text("# 地雷リスト\n\n", encoding="utf-8")
    (root / "focus_cache" / "current_focus.md").write_text("# 現在のフォーカス\n\n", encoding="utf-8")
    (root / "focus_cache" / "state.json").write_text(
        json.dumps(
            {
                "character_id": char_id,
                "character_name": display_name,
                "active_target_person": call_user or "ユーザー",
                "private_mode_unlocked": False,
                "current_mode": "default",
                "boredom": 0.0,
                "curiosity_wait": 0.0,
                "anxiety": 0.0,
                "last_chat_time": 0,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    (root / "focus_cache" / "associative_routes.json").write_text(
        json.dumps({"schema_version": 1, "character_id": char_id, "routes": []}, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (root / "ARCHITECTURE_MAP.md").write_text(f"# {display_name} 記憶マップ\n", encoding="utf-8")
    meta = {
        "schema_version": 1,
        "character_id": char_id,
        "display_name": display_name,
        "aliases": [a.strip() for a in (aliases or []) if a.strip()],
        "provider": {
            "adapter": adapter,
            "model_chat": model_chat or DEFAULT_MODELS[adapter][0],
            "model_work": model_work or model_chat or DEFAULT_MODELS[adapter][1],
        },
        "talk_screen": "vanilla",
        "sleep_words": DEFAULT_SLEEP_WORDS,
        "routes_file": "focus_cache/associative_routes.json",
        # 好感度の段階（既定 OFF）。enabled を true にすると使う。affection はここに無く、最初に話した時に initial から始まる
        "affection": {
            "enabled": False,
            "initial": DEFAULT_INITIAL,
            "levels": [dict(lv) for lv in DEFAULT_LEVELS],
            "growth": dict(DEFAULT_GROWTH),
            "cheats": {},
        },
    }
    (root / "character.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return root


def _safe_filename(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", name).strip("._") or "character"


def import_character(src: Path, dest: Path, char_id: Optional[str] = None) -> Path:
    """育成キットなどで作ったキャラフォルダを取り込む（コピー）。元のフォルダは触らない。"""
    src = src.expanduser().resolve()
    missing = validate(src)
    if missing:
        raise ValueError(f"キャラフォルダとして足りない物がある: {', '.join(missing)}")
    meta = json.loads((src / "character.json").read_text(encoding="utf-8"))
    cid = char_id or meta.get("character_id") or src.name
    if not CHAR_ID_RE.match(cid):
        raise ValueError(f"キャラIDは英小文字・数字・_・- だけ: {cid}")
    target = dest / cid
    if target.exists():
        raise FileExistsError(str(target))
    if dest.resolve() in (src, *src.parents):
        raise ValueError("取り込み元がユーザーデータの中にある")
    shutil.copytree(src, target, ignore=shutil.ignore_patterns(".git", "__pycache__"))
    if meta.get("character_id") != cid:
        meta["character_id"] = cid
        (target / "character.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    char = load_character(target)
    if char is None:
        shutil.rmtree(target)
        raise ValueError("character.json が読めない")
    migrate_layout(char)
    return target


@dataclass
class CharacterRegistry:
    characters: dict[str, Character] = field(default_factory=dict)

    @classmethod
    def load(cls, base: Path, enabled: list[str]) -> "CharacterRegistry":
        reg = cls()
        for cid in enabled:
            char = load_character(base / cid)
            if char is None:
                continue
            migrate_layout(char)
            reg.characters[char.character_id] = char
        return reg

    def get(self, cid: str) -> Optional[Character]:
        return self.characters.get(cid)

    def resolve(self, name: str) -> Optional[Character]:
        """ID・表示名・別名のどれでも引ける。"""
        name = name.strip().lstrip("@＠")
        if name in self.characters:
            return self.characters[name]
        low = name.lower()
        for char in self.characters.values():
            if any(a.lower() == low for a in char.aliases):
                return char
        return None

    def __iter__(self):
        return iter(self.characters.values())
