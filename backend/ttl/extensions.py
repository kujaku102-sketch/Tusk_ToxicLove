"""拡張機能（docs/spec/06）。

* 宣言は ユーザーデータの extensions/<extension_id>/extension.json（Tusk_core EXTENSION_POLICY の形）。
* 読むのは settings.json の extensions.enabled に書いたものだけ。フォルダがあるだけでは読まない。
* ログ読み型（kind: log_reader）は TTL の外で動くので、ここでは宣言を確かめるだけ。
  /api/ext/event に入力を送れるのは、宣言の sends_events にその type があり、
  capabilities に post_ext_event がある拡張だけ（§2.2）。
* モジュール型（kind: module）は entry の .py をカーネルに読み込み、整形の前・書き出しの前・
  ルーム切替で呼ぶ（§2.3）。例外を出したらその拡張だけ止めて M660、発言は止めない。
"""

from __future__ import annotations

import importlib.util
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from . import errors

KINDS = ("log_reader", "module")
EVENT_TYPES = ("touch", "voice_text", "agent_message")
SURFACE_SCHEMA = 1


@dataclass
class Manifest:
    extension_id: str
    kind: str
    root: Path
    data: dict[str, Any]

    @property
    def sends_events(self) -> list[str]:
        return list(self.data.get("sends_events") or [])

    @property
    def capabilities(self) -> list[str]:
        return list(self.data.get("capabilities") or [])

    @property
    def speakers(self) -> list[str]:
        return list(self.data.get("speakers") or [])


def validate(root: Path) -> tuple[Optional[Manifest], list[str]]:
    """extension.json を読んで確かめる。おかしな所は文字で返す。"""
    p = root / "extension.json"
    if not p.is_file():
        return None, ["extension.json が無い"]
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, [f"extension.json を読めない: {exc}"]
    problems = []
    if not isinstance(data, dict):
        return None, ["extension.json がオブジェクトでない"]
    ext_id = data.get("extension_id")
    if ext_id != root.name:
        problems.append(f"extension_id がフォルダ名と違う: {ext_id}")
    kind = data.get("kind")
    if kind not in KINDS:
        problems.append(f"kind は log_reader / module: {kind}")
    compat = (data.get("core_compatibility") or {}).get("ttl_surface_schema")
    if compat is not None and compat != SURFACE_SCHEMA:
        problems.append(f"ttl_surface_schema が合わない: {compat}")
    for key in ("subscribes", "sends_events", "capabilities", "speakers"):
        if key in data and not isinstance(data[key], list):
            problems.append(f"{key} は配列")
    bad = [t for t in data.get("sends_events") or [] if t not in EVENT_TYPES]
    if bad:
        problems.append("知らない sends_events: " + ",".join(map(str, bad)))
    if kind == "module":
        entry = str(data.get("entry") or "")
        if not entry.endswith(".py") or not (root / entry).is_file():
            problems.append(f"module の entry（.py）が無い: {entry}")
    if problems:
        return None, problems
    return Manifest(extension_id=str(ext_id), kind=str(kind), root=root, data=data), []


@dataclass
class ExtensionHost:
    base: Path
    enabled: list[str]
    manifests: dict[str, Manifest] = field(default_factory=dict)
    modules: dict[str, Any] = field(default_factory=dict)
    problems: dict[str, list[str]] = field(default_factory=dict)

    @classmethod
    def load(cls, base: Path, enabled: list[str]) -> "ExtensionHost":
        host = cls(base=base, enabled=list(enabled))
        for ext_id in host.enabled:
            root = base / ext_id
            m, problems = validate(root)
            if m is None:
                host.problems[ext_id] = problems
                errors.minor("M040", "ext", "load", ext_id, "; ".join(problems))
                continue
            host.manifests[ext_id] = m
            if m.kind == "module":
                host._load_module(m)
        return host

    def _load_module(self, m: Manifest) -> None:
        path = m.root / str(m.data["entry"])
        try:
            spec = importlib.util.spec_from_file_location(f"ttl_ext_{m.extension_id.replace('-', '_')}", path)
            if spec is None or spec.loader is None:
                raise ImportError(str(path))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            obj = mod.create_module() if hasattr(mod, "create_module") else mod
        except Exception as exc:  # 拡張の不具合で起動を止めない
            self._fail(m.extension_id, "load", exc)
            return
        self.modules[m.extension_id] = obj

    def _fail(self, ext_id: str, step: str, exc: BaseException) -> None:
        self.modules.pop(ext_id, None)
        self.problems.setdefault(ext_id, []).append(f"{step}: {exc!r}")
        errors.minor("M660", "ext", step, ext_id, repr(exc))

    def list(self) -> list[dict[str, Any]]:
        out = []
        names = sorted({p.name for p in self.base.iterdir() if p.is_dir()} if self.base.is_dir() else set())
        for name in sorted(set(names) | set(self.enabled)):
            m = self.manifests.get(name)
            if m is None:
                m, _ = validate(self.base / name)
            out.append({"extension_id": name, "enabled": name in self.enabled,
                        "kind": m.kind if m else None, "running": name in self.modules,
                        "problems": self.problems.get(name, [])})
        return out

    # ---------------------------------------------------------------- 入力を返す口（§2.2）

    def can_send(self, ext_id: str, etype: str) -> bool:
        m = self.manifests.get(ext_id)
        return bool(m and etype in m.sends_events and "post_ext_event" in m.capabilities)

    # ---------------------------------------------------------------- モジュール型（§2.3）

    def _matches_speaker(self, ext_id: str, speaker: Optional[str]) -> bool:
        if not speaker:
            return True
        m = self.manifests.get(ext_id)
        if m is None or not m.speakers:
            return True
        return speaker in m.speakers

    def _call(self, hook: str, *args: Any, speaker: Optional[str] = None) -> list[tuple[str, Any]]:
        out = []
        for ext_id, mod in list(self.modules.items()):
            if not self._matches_speaker(ext_id, speaker):
                continue
            fn = getattr(mod, hook, None)
            if fn is None:
                continue
            try:
                out.append((ext_id, fn(*args)))
            except Exception as exc:
                self._fail(ext_id, hook, exc)
        return out

    def on_raw_text(self, ctx: dict[str, Any], text: str) -> str:
        if not self.modules:
            return text
        for _ext, res in self._call("on_raw_text", ctx, text, speaker=ctx.get("speaker")):
            if isinstance(res, str):
                text = res
                break
        return text

    def on_speech_chunk(self, ctx: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
        if not self.modules:
            return record
        rec = record
        speaker = ctx.get("speaker")
        for ext_id, mod in list(self.modules.items()):
            if not self._matches_speaker(ext_id, speaker):
                continue
            fn = getattr(mod, "on_speech_chunk", None)
            if fn is None:
                continue
            try:
                res = fn(ctx, dict(rec))
            except Exception as exc:
                self._fail(ext_id, "on_speech_chunk", exc)
                continue
            if isinstance(res, dict):
                # 順番・種類は拡張に変えさせない（seq・schema・ts は書き出す時にカーネルが振る）
                for k in ("schema", "seq", "ts"):
                    res.pop(k, None)
                res.update({k: rec[k] for k in ("type", "turn_id", "room_id", "speaker") if k in rec})
                rec = res
        return rec

    def on_before_turn(self, ctx: dict[str, Any]) -> dict[str, Any]:
        """ターン開始前フック（docs/spec/10）。プロット指示・添付画像・イベント状態更新を集約する。"""
        out: dict[str, Any] = {"prompt_notes": [], "images": [], "state_patch": {}, "state_deltas": {}, "mode": None}
        if not self.modules:
            return out
        for _ext, res in self._call("on_before_turn", dict(ctx), speaker=ctx.get("speaker")):
            if not isinstance(res, dict):
                continue
            note = res.get("prompt_note")
            if isinstance(note, str) and note.strip():
                out["prompt_notes"].append(note.strip())
            imgs = res.get("images")
            if isinstance(imgs, list):
                for item in imgs:
                    if (
                        isinstance(item, tuple)
                        and len(item) == 2
                        and isinstance(item[0], str)
                        and isinstance(item[1], (bytes, bytearray))
                    ):
                        out["images"].append((item[0], bytes(item[1])))
            patch = res.get("state_patch")
            if isinstance(patch, dict):
                out["state_patch"].update(patch)
            deltas = res.get("state_deltas")
            if isinstance(deltas, dict):
                for k, v in deltas.items():
                    try:
                        out["state_deltas"][str(k)] = out["state_deltas"].get(str(k), 0.0) + float(v)
                    except (TypeError, ValueError):
                        pass
            mode = res.get("mode")
            if isinstance(mode, str) and mode.strip():
                out["mode"] = mode.strip()
        return out

    def on_after_turn(self, ctx: dict[str, Any]) -> dict[str, Any]:
        """ターン終了後フック（docs/spec/10）。イベント完了・クールダウン・好感度ボーナスを集約する。"""
        out: dict[str, Any] = {"state_patch": {}, "state_deltas": {}, "mode": None}
        if not self.modules:
            return out
        for _ext, res in self._call("on_after_turn", dict(ctx), speaker=ctx.get("speaker")):
            if not isinstance(res, dict):
                continue
            patch = res.get("state_patch")
            if isinstance(patch, dict):
                out["state_patch"].update(patch)
            deltas = res.get("state_deltas")
            if isinstance(deltas, dict):
                for k, v in deltas.items():
                    try:
                        out["state_deltas"][str(k)] = out["state_deltas"].get(str(k), 0.0) + float(v)
                    except (TypeError, ValueError):
                        continue
            mode = res.get("mode")
            if isinstance(mode, str) and mode.strip():
                out["mode"] = mode.strip()
        return out

    def on_room_change(self, ctx: dict[str, Any], room_id: str, members: list[str]) -> None:
        if self.modules:
            self._call("on_room_change", ctx, room_id, list(members))
