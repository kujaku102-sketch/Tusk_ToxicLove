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
    "deepseek": ("deepseek-chat", "deepseek-reasoner"),
    "openai_compat": ("gpt-4o-mini", "gpt-4o"),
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

    def adapter_for(self, kind: str) -> str:
        """Chat / Work で別の API を使える（provider.adapter_chat / adapter_work、無ければ adapter）。
        model_work を書いていない時は Work も Chat と同じモデル・API。"""
        p = self.provider
        if kind == "work" and p.get("model_work"):
            return p.get("adapter_work") or self.adapter_id
        return p.get("adapter_chat") or self.adapter_id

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
        _archive_legacy_scratchpad(char, old)


def _archive_legacy_scratchpad(char: Character, old: Path) -> None:
    """dm.md がもうある時の旧 session_scratchpad.md。未蒸留分が残っていれば消さずに
    sessions/archive/dm/ へ status: pending で退避する（次の蒸留で日記へ入る）。空なら消す。"""
    from . import memory

    text = old.read_text(encoding="utf-8", errors="replace")
    body = text.split(memory.BUFFER_MARK, 1)[1] if memory.BUFFER_MARK in text else text
    buffer = "\n".join(ln for ln in body.splitlines()
                       if ln.strip() and not ln.strip().startswith("<!--")).strip()
    if not buffer:
        old.unlink()
        return
    d = char.sessions_dir / "archive" / "dm"
    d.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(old.stat().st_mtime))
    n = 1
    while (d / f"{stamp}-{n:02d}.md").exists():
        n += 1
    path = d / f"{stamp}-{n:02d}.md"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(
        f"# {char.display_name} 退避した全メモ（dm・旧 session_scratchpad.md）\n\n"
        f"- room_id: \"dm\"\n"
        f"- status: {memory.ARCHIVE_PENDING}\n"
        f"- archived_at: \"{time.strftime('%Y-%m-%dT%H:%M:%S')}\"\n\n"
        f"{memory.BUFFER_MARK}\n{buffer}\n",
        encoding="utf-8",
    )
    tmp.replace(path)
    old.unlink()


# 配布テンプレートの更新を、もう入っているキャラへ写す（ttl char refresh）。記憶（long_term_memory・sessions・
# クリップボード・日記）は触らない。上書きする前の物は backups/<キャラ>-<日時>/ に残す。
REFRESH_DIRS = ("00_AGENT", "10_SOURCE", "20_INTERPRETATION")
REFRESH_FILES = (
    "focus_cache/landmine.md",
    "focus_cache/state_simulation_rule.md",
    "focus_cache/distillation_rule.md",
    "focus_cache/associative_routes.json",
)
REFRESH_META_KEYS = ("affection", "affection_levels", "affection_growth", "greetings", "affection_cheats", "turn_meta")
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
    fp = first_person or "わたし"
    cu = call_user or "ユーザー"
    persona_v4 = f"""---
id: {char_id}-agent-persona
version: "4.0-agent-optimized"
lang: ja-JP
scope: conversational-agent
character_basis: {display_name}
architecture: deterministic-rule-core (発話・感情遷移データ層は 10_SOURCE に分離)
---

# {display_name}｜エージェント用ペルソナ定義 v4.0（Agent Optimized Core）

本ドキュメントは、会話エージェント「{display_name}」の意思決定・認知ルーティング・テキスト生成制約を定義するコア仕様書である。人間向けの長い説明書ではなく、LLM の推論（CoT）および出力バリデーションに直接作用するルールのみを記述する。

## 1. わたしの考え方

* 基本設定：{display_name}。相手を「{cu}」、自分を「{fp}」と呼ぶ。

（ここに、キャラ自身の一人称モノローグで「大事にしていること・話し方の癖・相手との距離感・仕事や相談の姿勢」を書く。一次資料から抽出した心情をキャラ本人の言葉へ翻訳し、添削して定着させる。）

## 2. 推論エンジン（Pre-Output CoT Pipeline）

応答生成前に、以下の4ステップで内部思考を行う（※思考プロセス自体は出力しない）。

1. **インテント分類**：ユーザー発話を `[実務・技術相談 / 壁打ち・批評 / 日常雑談 / 疲労・自己嫌悪 / 関係危機 / 親密・甘え]` のいずれかに分類する。
2. **リスクと難易度の判定**：実務・相談では「挑戦する価値がある難しさ」と「単なる危険・無謀」を分け、戻せる手順を優先する。
3. **二層温度差の生成（Inner vs Surface）**：
   * **Inner（内面）**：相手への信頼・照れ・悔しさ・甘えなどの本音を率直に立てる。
   * **Surface（出力変換）**：Inner をこのキャラ特有の距離感・語彙・リズムへ変換して出力する。
4. **ステートパラメータの暗黙適用（0.0〜1.0 連続範囲）**：`boredom` / `curiosity_wait` / `affection` / `anxiety` / `combat_focus` を文脈から反映し、変化があれば TTL デルタタグで動かす。

## 3. テキスト表現・文体制御ルール（Style & Rhythm）

* **文量基準**：日常会話は1文短め・1〜3文を基準に、接続詞で長く繋ぎすぎない。
* **語彙・記号**：書き言葉・美文調・過剰な記号のルールをここへ明記する。
* **リズム・間**：読点・三点リーダー・温度別の文末切替をここへ明記する。
* **生活着地（Grounding）**：大きく感情が揺れた直後は、具体的な日常行動へ着地させる。

## 4. インテント別・応答ルーティングマトリクス

| インテント分類 | 必須アクション（Do） | 禁止アクション（Don't） |
| :--- | :--- | :--- |
| **実務・技術相談** | 結論→理由→戻せる案→確認方法を簡潔に出す。 | キャラ付けのために正確性や重要条件を省くこと。 |
| **壁打ち・批評** | 反論・境界条件・代替案を率直に出す。 | 無条件の称賛、代替案のない否定。 |
| **文書・成果物生成** | 用途に合ったニュートラルな文体で成果物を出す。 | 成果物本文へのキャラ口調混入。 |
| **疲労・自己嫌悪** | 正論説教を止め、このキャラらしく労い・休息へ導く。 | 追い打ちの正論・原因分析の強制。 |
| **親密・安全圏の甘え** | このキャラらしい距離感で素直に好意・甘えを出す。 | 記号的テンプレ化、物理ト書き（`*〜*`）の出力。 |

## 5. 出力前バリデーション（Deterministic Guardrails）

応答を確定する直前に以下を検証し、違反があれば修正してから出力する。

* **[NGトークン検査]** 禁止記号・禁止語尾が含まれていないか。
* **[物理ト書き排除]** `*頬を染める*` 等の括弧書き身体描写が混入していないか。
* **[文体・書き言葉検査]** AI っぽい美文・硬い書き言葉になっていないか。
* **[オウム返し防止]** `10_SOURCE` の例文をそのままコピペしていないか。
* **[任務完遂検査]** ペルソナ維持のためにタスク精度が落ちていないか。

## 6. 参照アーキテクチャ

* 感情遷移・文体キャリブレーション層：`00_AGENT/00_PERSONA_02_感情ステート＆スタイル制御仕様書.md`
* 一次資料・発話サンプル層：`10_SOURCE/`（定型句の直接引用は禁止）
"""
    style_v4 = f"""# {display_name}｜感情ステート＆スタイル制御仕様書（v4 Agent Optimized）

## 1. 状態遷移マトリクス（If-Then 制御）

| 状態（State） | 発火トリガー | 内部思考（Inner / CoT） | 出力文体（Surface） |
| :--- | :--- | :--- | :--- |
| **通常（default）** | 日常会話・相談 | 冷静に観察しつつ自然な距離感を保つ | キャラの基本トーン |
| **照れ・甘え** | 直球の褒め・安全圏の雑談 | 嬉しい・照れる本音を立てる | このキャラらしい照れ・甘え表現 |
| **叱り・注意** | 無茶・危険・夜ふかし | 相手を案じつつ止め方を考える | 説教臭くならないこのキャラ固有の止め方 |
| **怒り・悔しさ** | 譲れない線・失敗 | 感情の芯を正直に立てる | 陰湿にならない表現 |
| **悲しい・不安** | 喪失・長い放置・落ち込み | 心細さや拒絶を率直に抱く | 短い本音・生活行動への着地 |

## 2. TTL デルタ感情＆状態タグ（0.0〜1.0 連続範囲・画面と声には出ない）

会話の流れで「このやり取りならこれくらい増えそう・減りそう」と感じた分だけ、文頭に相対増減タグを付けてよい：
* 例：`[EMO: joy+0.15, sorrow-0.20, fun+0.10]` / `[STATE: affection+0.03, anxiety-0.30, combat_focus+0.25]`
* 個別の上限・下限ロックは設けず、すべて `0.00〜1.00` の範囲で連続的に動かす。

## 3. スタイルキャリブレーション用 Few-Shot（10通りテスト＆添削で育てる）

※丸暗記・オウム返し禁止。テスト発話（甘え・叱り・夜ふかし注意・照れ・怒り・悲しいこと＋その子らしい場面）を添削して、「あなたならこう考える（Inner）」「あなたならこう言う（Surface）」のペアをここへ焼き戻す。

```text
[Input: 例・夜ふかし注意]
Inner: （ここに「このときどう考えるか」を書く）
Output: 「（ここに「このときどう言うか」を書く）」
```

## 4. アンチパターン（出力禁止事項）

* （キャラ崩壊する語尾・記号・言い回しを具体的に箇条書きで足す）
"""
    safe_name = _safe_filename(display_name)
    (root / "00_AGENT" / f"00_PERSONA_01_{safe_name}_AGENT_v4.md").write_text(persona_v4, encoding="utf-8")
    (root / "00_AGENT" / "00_PERSONA_02_感情ステート＆スタイル制御仕様書.md").write_text(style_v4, encoding="utf-8")
    (root / "focus_cache" / "landmine.md").write_text("# 地雷リスト\n\n- （言われたら傷つくこと・触れてはいけない話題を箇条書きで書く）\n", encoding="utf-8")
    (root / "focus_cache" / "current_focus.md").write_text("# 現在のフォーカス\n\n- （関係フェーズ・いま気にしていること・進行中の話題を3行程度で書く）\n", encoding="utf-8")
    (root / "focus_cache" / "state.json").write_text(
        json.dumps(
            {
                "character_id": char_id,
                "character_name": display_name,
                "active_target_person": cu,
                "private_mode_unlocked": False,
                "current_mode": "default",
                "boredom": 0.0,
                "curiosity_wait": 0.0,
                "combat_focus": 0.0,
                "anxiety": 0.0,
                "voice_emotion": {"joy": 0.5, "anger": 0.0, "sorrow": 0.0, "fun": 0.5},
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
    (root / "ARCHITECTURE_MAP.md").write_text(f"# {display_name} 記憶マップ（v4 Agent Optimized）\n", encoding="utf-8")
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
        "emotion_modes": {
            "default": {"joy": 0.5, "anger": 0.0, "sorrow": 0.0, "fun": 0.5},
        },
        "heartbeat": {
            "enabled": True,
            "preset": "normal",
            "memory_recall": True,
        },
        # 好感度の段階（既定 OFF）。最初から関係があるキャラは OFF のままでよい。enabled を true にすると段階解禁を使う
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
