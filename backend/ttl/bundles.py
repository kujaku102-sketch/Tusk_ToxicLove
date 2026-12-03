"""アイコンと、外からフォルダごと入れる口。

* キャラのアイコン：キャラフォルダの character.json の icon（フォルダ内の画像の名前）か、
  無ければフォルダ直下の icon.png / .jpg / .webp / .gif。後から絵を置くだけでも効く。
* グループのアイコン：ユーザーデータの rooms/icons/<room_id>.<拡張子>。ルームの icon に名前を書く。
* 画面のアイコン（線画の SVG）：ユーザーデータの ui_icons/<名前>.svg を置くと、同じ名前の組み込みと差し替わる。
* フォルダごと取り込み：中身を見てキャラ・拡張・トーク画面・画面のアイコンのどれかに振り分ける。
  画面からはファイルを送ってもらって一時フォルダに組み立て、CUI からはパスで渡す。
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import shutil
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any, Optional

IMAGE_EXTS = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
              ".gif": "image/gif"}
ICON_MAX = 2_000_000
UI_ICON_MAX = 32_000
UI_ICON_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_SVG_BAD = re.compile(r"<\s*(script|foreignObject|iframe|image|use|style)\b|\bon\w+\s*=|(?:xlink:)?href\s*=|javascript:",
                      re.IGNORECASE)
SURFACE_SCHEMA_V = 1
UPLOAD_MAX_FILES = 2000
UPLOAD_MAX_BYTES = 50_000_000
SKIP_PARTS = {".git", "__pycache__", ".DS_Store", "node_modules"}


# ---------------------------------------------------------------- 画像の読み書き

def decode_image(data: str) -> tuple[bytes, str]:
    """data:image/...;base64,... を中身と拡張子にする。png/jpg/webp/gif、2MB まで。"""
    m = re.match(r"^data:(image/(?:png|jpeg|webp|gif));base64,(.*)$", data or "", re.DOTALL)
    if not m:
        raise ValueError("画像は png / jpg / webp / gif")
    try:
        raw = base64.b64decode(m.group(2), validate=False)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"画像が読めない: {exc}") from exc
    if not raw:
        raise ValueError("画像が空")
    if len(raw) > ICON_MAX:
        raise ValueError("画像が大きすぎる（2MB まで）")
    ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "image/gif": ".gif"}[m.group(1)]
    return raw, ext


def _inside(root: Path, name: Optional[str]) -> Optional[Path]:
    if not name or not isinstance(name, str):
        return None
    p = (root / name).resolve()
    try:
        p.relative_to(root.resolve())
    except ValueError:
        return None
    return p if p.is_file() and p.suffix.lower() in IMAGE_EXTS else None


def char_icon_file(char_root: Path, meta: dict[str, Any]) -> Optional[Path]:
    hit = _inside(char_root, meta.get("icon"))
    if hit:
        return hit
    for ext in IMAGE_EXTS:
        p = char_root / f"icon{ext}"
        if p.is_file():
            return p
    return None


def room_icon_file(rooms_dir: Path, icon: Optional[str]) -> Optional[Path]:
    return _inside(rooms_dir / "icons", icon)


def icon_version(p: Optional[Path]) -> Optional[int]:
    """画面がキャッシュを捨てる目印（更新時刻）。アイコンが無ければ None。"""
    try:
        return int(p.stat().st_mtime * 1000) if p else None
    except OSError:
        return None


def set_char_icon(char_root: Path, data: Optional[str]) -> Optional[str]:
    """キャラのアイコンを置く（None で消す）。書いた名前を返す。"""
    meta_p = char_root / "character.json"
    meta = json.loads(meta_p.read_text(encoding="utf-8"))
    raw, ext = decode_image(data) if data else (b"", "")  # 読めない画像なら今のアイコンを消さない
    for e in IMAGE_EXTS:
        (char_root / f"icon{e}").unlink(missing_ok=True)
    name = None
    if data:
        name = f"icon{ext}"
        (char_root / name).write_bytes(raw)
    if name:
        meta["icon"] = name
    else:
        meta.pop("icon", None)
    meta_p.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return name


def set_room_icon(rooms_dir: Path, room_id: str, data: Optional[str]) -> Optional[str]:
    d = rooms_dir / "icons"
    raw, ext = decode_image(data) if data else (b"", "")
    for e in IMAGE_EXTS:
        (d / f"{room_id}{e}").unlink(missing_ok=True)
    if not data:
        return None
    d.mkdir(parents=True, exist_ok=True)
    name = f"{room_id}{ext}"
    (d / name).write_bytes(raw)
    return name


# ---------------------------------------------------------------- 画面のアイコン（SVG）

def check_ui_icon(text: str) -> None:
    if len(text) > UI_ICON_MAX:
        raise ValueError("SVG が大きすぎる")
    if "<svg" not in text:
        raise ValueError("SVG でない")
    if _SVG_BAD.search(text):
        raise ValueError("SVG に script・href・外の参照は書けない（線と形だけ）")


def ui_icons(base: Path) -> dict[str, str]:
    out = {}
    for p in sorted(base.glob("*.svg")) if base.is_dir() else []:
        if not UI_ICON_RE.match(p.stem):
            continue
        try:
            text = p.read_text(encoding="utf-8")
            check_ui_icon(text)
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        out[p.stem] = text
    return out


def save_ui_icon(base: Path, name: str, text: Optional[str]) -> None:
    if not UI_ICON_RE.match(name or ""):
        raise ValueError(f"アイコンの名前は英小文字・数字・_・-: {name}")
    p = base / f"{name}.svg"
    if text is None:
        p.unlink(missing_ok=True)
        return
    check_ui_icon(text)
    base.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


# ---------------------------------------------------------------- フォルダごと取り込み

def stage_upload(files: list[dict[str, Any]], dest: Path) -> Path:
    """画面から送られたファイル（{path, data}、data は base64 か data: URL）を dest に組み立てる。"""
    if not files:
        raise ValueError("ファイルが無い")
    if len(files) > UPLOAD_MAX_FILES:
        raise ValueError(f"ファイルが多すぎる（{UPLOAD_MAX_FILES} まで）")
    total = 0
    for f in files:
        rel = PurePosixPath(str(f.get("path") or "").replace("\\", "/"))
        if rel.is_absolute() or not rel.parts or any(x in ("..", "") for x in rel.parts):
            raise ValueError(f"おかしなパス: {f.get('path')}")
        if any(x in SKIP_PARTS for x in rel.parts):
            continue
        data = str(f.get("data") or "")
        if data.startswith("data:"):
            data = data.split(",", 1)[1] if "," in data else ""
        try:
            raw = base64.b64decode(data, validate=False)
        except (binascii.Error, ValueError) as exc:
            raise ValueError(f"読めない: {rel}") from exc
        total += len(raw)
        if total > UPLOAD_MAX_BYTES:
            raise ValueError("大きすぎる（50MB まで）")
        p = dest.joinpath(*rel.parts)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(raw)
    return dest


FORMATS = {
    "character": "<キャラID>/character.json + 00_AGENT/00_PERSONA_*.md（icon.png は任意）",
    "extension": "<拡張ID>/extension.json（module なら entry の .py も）",
    "talk_screens": "<名前>.css（:root に CSS 変数だけ）",
    "ui_icons": "<アイコン名>.svg（線と形だけ）",
}
TALK_SCREEN_BAD = re.compile(r"</|@import|url\(\s*['\"]?\s*(javascript|https?):", re.IGNORECASE)


class ImportCheckError(ValueError):
    """取り込む前の確認で足りない物があった。check に何が足りないかが入る。"""

    def __init__(self, check: dict[str, Any]):
        self.check = check
        bad = [i for c in _flat(check) for i in c["items"] if not i["ok"] and not i.get("optional")]
        msg = "; ".join(f"{i['path']}: {i.get('why') or '無い'}" for i in bad) or "何のフォルダか分からない"
        super().__init__(msg)


def _flat(check: dict[str, Any]) -> list[dict[str, Any]]:
    return check.get("children") or [check]


def _top(root: Path) -> Path:
    """中身がフォルダ1つだけなら、その中を見る（「フォルダを落とした」時はたいていこれ）。"""
    items = [p for p in root.iterdir() if p.name not in SKIP_PARTS]
    if len(items) == 1 and items[0].is_dir():
        return items[0]
    return root


def guess(root: Path) -> tuple[Optional[str], Path]:
    """フォルダの種類を見る。character / extension / many / talk_screens / ui_icons、分からなければ None。"""
    root = _top(root)
    if (root / "character.json").is_file():
        return "character", root
    if (root / "extension.json").is_file():
        return "extension", root
    subs = [p for p in root.iterdir() if p.is_dir() and p.name not in SKIP_PARTS]
    if subs and all((p / "character.json").is_file() or (p / "extension.json").is_file() for p in subs):
        return "many", root
    css = list(root.glob("*.css"))
    svg = list(root.glob("*.svg"))
    if css and not svg:
        return "talk_screens", root
    if svg and not css:
        return "ui_icons", root
    # それらしい名前のフォルダなら、足りない物を出せるようにその種類で見る
    low = root.name.lower()
    if "ext" in low:
        return "extension", root
    if any((root / d).is_dir() for d in ("00_AGENT", "focus_cache", "long_term_memory")):
        return "character", root
    return None, root


def detect(root: Path) -> tuple[str, Path]:
    kind, root = guess(root)
    if kind is None:
        raise ImportCheckError(check_folder(root))
    return kind, root


def _item(path: str, ok: bool, why: Optional[str] = None, optional: bool = False) -> dict[str, Any]:
    return {"path": path, "ok": bool(ok), "why": None if ok else why, "optional": optional}


def check_folder(src: Path, characters: Optional[Path] = None, extensions: Optional[Path] = None) -> dict[str, Any]:
    """取り込む前に形を確かめる。{kind, id, ok, items:[{path, ok, why, optional}]}（many は children）。"""
    from .characters import CHAR_ID_RE, DEFAULT_MODELS

    kind, root = guess(src)
    out: dict[str, Any] = {"kind": kind, "id": root.name, "ok": False, "items": []}
    items = out["items"]
    if kind is None:
        out["formats"] = FORMATS
        return out
    if kind == "many":
        out["children"] = [check_folder(p, characters, extensions)
                           for p in sorted(x for x in root.iterdir() if x.is_dir() and x.name not in SKIP_PARTS)]
        out["ok"] = all(c["ok"] for c in out["children"])
        return out
    if kind == "character":
        meta: dict[str, Any] = {}
        p = root / "character.json"
        try:
            meta = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else {}
            good = isinstance(meta, dict) and p.is_file()
            items.append(_item("character.json", good, "無い" if not p.is_file() else "JSON のオブジェクトでない"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            items.append(_item("character.json", False, f"JSON が読めない（{exc.__class__.__name__}）"))
        meta = meta if isinstance(meta, dict) else {}
        cid = str(meta.get("character_id") or root.name)
        out["id"] = cid
        items.append(_item("character.json › character_id", CHAR_ID_RE.match(cid), f"英小文字・数字・_・- だけ: {cid}"))
        if characters is not None and CHAR_ID_RE.match(cid) and (characters / cid).exists():
            items.append(_item("character.json › character_id", False, f"同じIDのキャラがもういる: {cid}"))
        items.append(_item("character.json › display_name", str(meta.get("display_name") or "").strip(), "名前が無い"))
        adapter = (meta.get("provider") or {}).get("adapter") if isinstance(meta.get("provider"), dict) else None
        known = (*DEFAULT_MODELS, "mock")
        items.append(_item("character.json › provider.adapter", adapter in known, "gemini / anthropic のどれか"))
        personas = sorted((root / "00_AGENT").glob("00_PERSONA_*.md")) if (root / "00_AGENT").is_dir() else []
        items.append(_item("00_AGENT/00_PERSONA_*.md", personas, "ペルソナが無い"))
        icon = next((root / f"icon{e}" for e in IMAGE_EXTS if (root / f"icon{e}").is_file()), None)
        items.append(_item(icon.name if icon else "icon.png", icon, "無ければ頭文字", optional=True))
        for name in ("landmine.md", "current_focus.md"):
            items.append(_item(f"focus_cache/{name}", (root / "focus_cache" / name).is_file(), "無ければ空で作る",
                               optional=True))
    elif kind == "extension":
        from .extensions import validate as validate_ext

        items.append(_item("extension.json", (root / "extension.json").is_file(), "無い"))
        if (root / "extension.json").is_file():
            m, problems = validate_ext(root) if root.name else (None, [])
            try:
                data = json.loads((root / "extension.json").read_text(encoding="utf-8"))
                ext_id = str(data.get("extension_id") or "") if isinstance(data, dict) else ""
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                ext_id = ""
            out["id"] = ext_id or root.name
            # 取り込み先ではフォルダ名を extension_id にそろえるので、名前の食い違いは問題にしない
            problems = [x for x in problems if not x.startswith("extension_id がフォルダ名と違う")]
            if not re.match(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$", ext_id):
                problems.insert(0, f"extension_id がおかしい: {ext_id or '（無い）'}")
            if extensions is not None and ext_id and (extensions / ext_id).exists():
                problems.append(f"同じIDの拡張がもうある: {ext_id}")
            for x in problems:
                items.append(_item("extension.json", False, x))
            if not problems:
                items.append(_item("extension.json › kind", True))
    elif kind == "talk_screens":
        for p in sorted(root.glob("*.css")):
            why = None
            if not re.match(r"^[A-Za-z0-9_-]{1,40}$", p.stem):
                why = "名前は英数字・_・- だけ"
            else:
                try:
                    if TALK_SCREEN_BAD.search(p.read_text(encoding="utf-8")):
                        why = "@import と外部の url() は使えない"
                except (OSError, UnicodeDecodeError):
                    why = "UTF-8 で読めない"
            items.append(_item(p.name, why is None, why))
    else:
        for p in sorted(root.glob("*.svg")):
            why = None
            if not UI_ICON_RE.match(p.stem.lower()):
                why = "名前は英小文字・数字・_・-"
            else:
                try:
                    check_ui_icon(p.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, ValueError) as exc:
                    why = str(exc)
            items.append(_item(p.name, why is None, why))
    out["ok"] = all(i["ok"] or i["optional"] for i in items) and bool(items)
    return out


def import_folder(kernel: Any, src: Path, enable: bool = True, staged: bool = False) -> list[dict[str, Any]]:
    """フォルダを見て振り分ける。取り込んだものを [{kind, id}] で返す。"""
    from . import server  # 循環を避ける
    from .characters import import_character
    from .extensions import validate as validate_ext

    kind, root = detect(src)
    check = check_folder(root if kind != "many" else src, kernel.paths.characters, kernel.paths.extensions)
    if not check["ok"]:
        raise ImportCheckError(check)  # 足りない物があれば何も入れない（まとめて入れる時も全部そろってから）
    if kind == "many":
        out = []
        for p in sorted(x for x in root.iterdir() if x.is_dir() and x.name not in SKIP_PARTS):
            out += import_folder(kernel, p, enable, staged)
        return out
    if kind == "character":
        if staged:
            # 画面から送ると空のフォルダは届かないので、決まったフォルダはここで足す
            from .characters import REQUIRED_DIRS

            for d in REQUIRED_DIRS:
                (root / d).mkdir(exist_ok=True)
        target = import_character(root, kernel.paths.characters)
        if enable:
            server._enable(kernel, target.name)
        return [{"kind": "character", "id": target.name}]
    if kind == "extension":
        data = json.loads((root / "extension.json").read_text(encoding="utf-8"))
        ext_id = str(data.get("extension_id") or "")
        if not re.match(r"^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$", ext_id):
            raise ValueError(f"extension_id がおかしい: {ext_id}")
        target = kernel.paths.extensions / ext_id
        if target.exists():
            raise FileExistsError(str(target))
        shutil.copytree(root, target, ignore=shutil.ignore_patterns(*SKIP_PARTS))
        m, problems = validate_ext(target)
        if m is None:
            shutil.rmtree(target)
            raise ValueError("拡張の宣言がおかしい: " + "; ".join(problems))
        # 拡張は勝手に有効にしない（他人のコードが動くので、自分で入れる）
        return [{"kind": "extension", "id": ext_id}]
    if kind == "talk_screens":
        out = []
        for p in sorted(root.glob("*.css")):
            server._talk_screen_save(kernel, p.stem, p.read_text(encoding="utf-8"))
            out.append({"kind": "talk_screen", "id": p.stem})
        return out
    out = []
    for p in sorted(root.glob("*.svg")):
        name = p.stem.lower()
        save_ui_icon(kernel.paths.ui_icons, name, p.read_text(encoding="utf-8"))
        out.append({"kind": "ui_icon", "id": name})
    kernel.emit("ui_icons.changed", {"names": [x["id"] for x in out]})
    return out


def import_upload(kernel: Any, files: list[dict[str, Any]], enable: bool = True) -> list[dict[str, Any]]:
    with tempfile.TemporaryDirectory(prefix="ttl-import-") as tmp:
        root = stage_upload(files, Path(tmp))
        return import_folder(kernel, root, enable, staged=True)


# ---------------------------------------------------------------- 雛形（説明書つき）

KIT_KINDS = ("character", "extension", "talk_screens", "ui_icons")
SAMPLE_MODULE = """\"\"\"TTL の拡張（module）の見本。要らない関数は消していい。docs/spec/06 §2.3\"\"\"


def on_raw_text(ctx, text):
    \"\"\"キャラの返事を整形する前。文字を返すと差し替わる（None なら何もしない）。\"\"\"
    return None


def on_speech_chunk(ctx, record):
    \"\"\"表面ログに書く前の1かたまり。dict を返すと差し替わる。\"\"\"
    return record


def on_room_change(ctx, room_id, members):
    \"\"\"ユーザーが見ているルームを変えた。\"\"\"
"""


def build_kit(kernel: Any, kind: str, icons: Optional[dict[str, str]] = None) -> tuple[str, bytes]:
    """取り込み用の雛形を zip にする。中に説明書（README.md、キャラは INSTRUCTIONS.md も）を入れる。"""
    import io
    import zipfile

    from .characters import scaffold
    from .paths import default_import_kits

    if kind not in KIT_KINDS:
        raise ValueError(f"雛形は {' / '.join(KIT_KINDS)} のどれか: {kind}")
    docs = default_import_kits() / kind
    with tempfile.TemporaryDirectory(prefix="ttl-kit-") as tmp:
        top = Path(tmp) / f"ttl_{kind}_kit"
        top.mkdir()
        if kind == "character":
            scaffold(top, "new_char", "新しい キャラ", "gemini")
            meta_p = top / "new_char" / "character.json"
            meta = json.loads(meta_p.read_text(encoding="utf-8"))
            meta["aliases"] = ["キャラ"]
            meta_p.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            # v4 一次資料・考察層のテンプレート雛形を同梱
            src_dir = top / "new_char" / "10_SOURCE"
            interp_dir = top / "new_char" / "20_INTERPRETATION"
            (src_dir / "01_ストーリー・背景_TEMPLATE.md").write_text(
                "# 01 ストーリー・背景（一次情報）\n\n- 公式プロフィール・物語の事実をそのまま貯める（解釈は 20_INTERPRETATION へ分離）。\n",
                encoding="utf-8",
            )
            (src_dir / "02_セリフDB・発話パターン_TEMPLATE.md").write_text(
                "# 02 セリフDB・発話パターン\n\n- 特徴的な言い回し・語彙・リズムの傾向（丸暗記・オウム返し禁止、参考用）。\n",
                encoding="utf-8",
            )
            (src_dir / "04_セリフ生データ_TEMPLATE.md").write_text(
                "# 04 セリフ生データ集\n\n- 原作・配信・公式テキストの一次発話ログを加工せず保管する。\n",
                encoding="utf-8",
            )
            (interp_dir / "01_深層心理・メカニズム考察_TEMPLATE.md").write_text(
                "# 01 深層心理・発話メカニズム考察\n\n- 非公式考察・自作ノベルなど多角的な視点で掘った輪郭を整理する。\n",
                encoding="utf-8",
            )
            (interp_dir / "02_関係性・価値観分解_TEMPLATE.md").write_text(
                "# 02 関係性・価値観分解\n\n- 語録DBから脱却し、価値観の優先順位・相手との距離感・話すリズムへ分解する。\n",
                encoding="utf-8",
            )
            for d in (top / "new_char").rglob("*"):
                if d.is_dir() and not any(d.iterdir()):
                    (d / ".keep").write_text("", encoding="utf-8")  # 空のフォルダも zip に残す
            readme_dir = top
        elif kind == "extension":
            ext = top / "sample_ext"
            ext.mkdir()
            (ext / "extension.json").write_text(json.dumps({
                "extension_id": "sample_ext", "kind": "module", "entry": "main.py",
                "speakers": [], "sends_events": [], "capabilities": [],
                "core_compatibility": {"ttl_surface_schema": SURFACE_SCHEMA_V},
            }, ensure_ascii=False, indent=2), encoding="utf-8")
            (ext / "main.py").write_text(SAMPLE_MODULE, encoding="utf-8")
            readme_dir = top
        elif kind == "talk_screens":
            top = top.parent / "my_screens"
            top.mkdir()
            from .server import talk_screen_file

            src = talk_screen_file(kernel.paths, "vanilla")
            css = src.read_text(encoding="utf-8") if src else ":root {\n}\n"
            (top / "my_screen.css").write_text(css.replace("vanilla", "my_screen", 1), encoding="utf-8")
            readme_dir = top
        else:
            top = top.parent / "my_icons"
            top.mkdir()
            wrote = 0
            for name, svg in sorted((icons or {}).items()):
                if UI_ICON_RE.match(name):
                    try:
                        check_ui_icon(svg)
                    except ValueError:
                        continue
                    (top / f"{name}.svg").write_text(svg, encoding="utf-8")
                    wrote += 1
            if not wrote:
                (top / "send.svg").write_text(
                    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
                    'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">'
                    '<path d="M4.5 4.5 20 12 4.5 19.5 7 12z"/><path d="M7 12h6"/></svg>\n', encoding="utf-8")
            readme_dir = top
        for md in sorted(docs.glob("*.md")) if docs.is_dir() else []:
            shutil.copy(md, readme_dir / md.name)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for p in sorted(top.rglob("*")):
                if p.is_file():
                    z.write(p, str(p.relative_to(top.parent)).replace("\\", "/"))
        return f"{top.name}.zip", buf.getvalue()


# ---------------------------------------------------------------- キャラ配布用 ZIP 書き出し（記憶抜き）

# 配布 ZIP（記憶抜き）は「入れてよい物だけ」を並べる許可リスト。並べていない物（.sync_conflicts.json・
# .sync_backups/・state.tmp・育った landmine.md / associative_routes.json・日記など）は入れない。
_EXPORT_ALLOW_DIRS = ("00_AGENT", "10_SOURCE", "20_INTERPRETATION")
_EXPORT_ALLOW_FILES = {"character.json", "ARCHITECTURE_MAP.md"}
_EXPORT_RULE_RE = re.compile(r"^focus_cache/[^/]+_rule\.md$")  # distillation_rule.md・state_simulation_rule.md など
_EXPORT_ALWAYS_SKIP_DIRS = {".git", "__pycache__"}


def _export_never(rel: Path) -> bool:
    """記憶の有無にかかわらず入れない物：. で始まる名前（どの階層でも）と *.tmp。"""
    if any(part.startswith(".") for part in rel.parts):
        return True
    if set(rel.parts[:-1]) & _EXPORT_ALWAYS_SKIP_DIRS:
        return True
    return rel.name.lower().endswith(".tmp")


def _export_allowed(rel: Path, icon_rel: Optional[str]) -> bool:
    posix = rel.as_posix()
    if rel.parts[0] in _EXPORT_ALLOW_DIRS and len(rel.parts) > 1:
        return True
    if posix in _EXPORT_ALLOW_FILES or _EXPORT_RULE_RE.match(posix):
        return True
    if icon_rel and posix == icon_rel:
        return True
    return len(rel.parts) == 1 and rel.stem == "icon" and rel.suffix.lower() in IMAGE_EXTS


def export_character(char_root: Path, *, include_memory: bool = False) -> tuple[str, bytes]:
    """キャラフォルダを配布用 ZIP にまとめる。既定（include_memory=False）では許可リストにある物だけを入れ、
    個人記憶・状態・パスは入れない（地雷・連想ルートは育つので、初期の雛形を入れる）。"""
    import io
    import zipfile

    root = Path(char_root).resolve()
    meta_path = root / "character.json"
    if not meta_path.is_file():
        raise FileNotFoundError(f"character.json が無い: {root}")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    cid = str(meta.get("character_id") or root.name)
    icon = char_icon_file(root, meta)
    try:
        icon_rel = icon.resolve().relative_to(root).as_posix() if icon else None
    except ValueError:
        icon_rel = None
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(root.rglob("*")):
            if not p.is_file():
                continue
            rel = p.relative_to(root)
            if _export_never(rel):
                continue
            if not include_memory and not _export_allowed(rel, icon_rel):
                continue
            arc = f"{cid}/{rel.as_posix()}"
            if rel.as_posix() == "character.json" and not include_memory:
                cleaned = dict(meta)
                cleaned.pop("workspace", None)
                cleaned.pop("memory_git", None)
                z.writestr(arc, json.dumps(cleaned, ensure_ascii=False, indent=2) + "\n")
            else:
                z.write(p, arc)
        if not include_memory:
            init_aff = float(((meta.get("affection") or {}).get("initial")) or 0.5)
            clean_state = {
                "current_mode": "default",
                "affection": init_aff,
                "private_mode_unlocked": False,
                "last_chat_time": 0,
            }
            z.writestr(f"{cid}/focus_cache/state.json", json.dumps(clean_state, ensure_ascii=False, indent=2) + "\n")
            z.writestr(f"{cid}/focus_cache/current_focus.md", "# 現在のフォーカス\n\n（初期状態）\n")
            z.writestr(f"{cid}/long_term_memory/.keep", "")
            z.writestr(f"{cid}/focus_cache/landmine.md",
                       "# 地雷リスト\n\n- （言われたら傷つくこと・触れてはいけない話題を箇条書きで書く）\n")
            z.writestr(f"{cid}/focus_cache/associative_routes.json", json.dumps(
                {"schema_version": 1, "character_id": cid, "routes": []}, ensure_ascii=False, indent=2) + "\n")
    suffix = "full" if include_memory else "share"
    return f"{cid}-{suffix}.zip", buf.getvalue()
