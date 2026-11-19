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


def _top(root: Path) -> Path:
    """中身がフォルダ1つだけなら、その中を見る（「フォルダを落とした」時はたいていこれ）。"""
    items = [p for p in root.iterdir() if p.name not in SKIP_PARTS]
    if len(items) == 1 and items[0].is_dir():
        return items[0]
    return root


def detect(root: Path) -> tuple[str, Path]:
    """フォルダの種類を見る。character / extension / talk_screens / ui_icons。"""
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
    raise ValueError("何のフォルダか分からない（character.json / extension.json / *.css / *.svg のどれも無い）")


def import_folder(kernel: Any, src: Path, enable: bool = True, staged: bool = False) -> list[dict[str, Any]]:
    """フォルダを見て振り分ける。取り込んだものを [{kind, id}] で返す。"""
    from . import server  # 循環を避ける
    from .characters import import_character
    from .extensions import validate as validate_ext

    kind, root = detect(src)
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
