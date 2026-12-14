"""CUI コマンド：キャラ・ルーム・モデル一覧・アイコン・バンドル取込/雛形。"""

from __future__ import annotations

import argparse
import asyncio
import base64
import io
import json
import mimetypes
import re
import sys
import zipfile
from pathlib import Path
from typing import Any, Optional

from .. import errors
from ..paths import Paths


def _ask(prompt: str, default: str = "") -> str:
    try:
        ans = input(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
    except EOFError:
        return default
    return ans or default


def _char_new_options(args: argparse.Namespace) -> dict[str, Any]:
    from ..characters import DEFAULT_MODELS

    interactive = sys.stdin.isatty() and not args.yes
    name = args.name or (_ask("表示名", args.id) if interactive else args.id)
    adapter = args.adapter or (
        _ask(f"アダプタ（{' / '.join(k for k in DEFAULT_MODELS if k != 'mock')}）", "gemini")
        if interactive
        else "gemini"
    )
    if adapter not in DEFAULT_MODELS:
        raise ValueError(f"アダプタは {' / '.join(DEFAULT_MODELS)} のどれか: {adapter}")
    chat_default, work_default = DEFAULT_MODELS[adapter]
    model_chat = args.model_chat or (_ask("対話モデル", chat_default) if interactive else None)
    model_work = args.model_work or (_ask("作業モデル", work_default) if interactive else None)
    aliases = list(args.alias or [])
    if interactive and not aliases:
        aliases = [a for a in re.split(r"[,、\s]+", _ask("@で呼ぶ別名（カンマ区切り、無ければ空）")) if a]
    first_person = args.first_person or (_ask("一人称（空でもいい）") if interactive else None)
    call_user = args.call_user or (_ask("ユーザーの呼び方（空でもいい）") if interactive else None)
    return {
        "display_name": name, "adapter": adapter, "aliases": aliases,
        "model_chat": model_chat, "model_work": model_work,
        "first_person": first_person or None, "call_user": call_user or None,
    }


def _enable_after_create(kernel: Any, char_id: str, no_enable: bool) -> int:
    from .. import cli

    if no_enable:
        cli._out(f"有効化はまだ（ttl char enable {char_id}）")
        return 0
    enabled = list(kernel.settings.get("characters.enabled", []))
    if char_id not in enabled:
        enabled.append(char_id)
    kernel.settings.set("characters.enabled", enabled)
    kernel.reload()
    char = kernel.registry.get(char_id)
    if not char:
        cli._out(errors.minor_line("M040", "cli", "char_enable", char_id, "not_loaded_see_runtime/issues.log"))
        return 1
    cli._out(f"有効化した: {char_id}（ttl chat --char {char_id} で話せる）")
    return 0


def cmd_models(args: argparse.Namespace) -> int:
    from .. import cli, keys, models
    from ..settings import Settings

    paths = Paths.resolve()
    keys.load_into_env(paths.user_data)
    st = Settings(paths.settings_file)
    enabled = [a for a in st.get("adapters.enabled", []) if a in models.FETCHERS]
    for a, res in models.list_models(
        enabled,
        refresh=args.refresh,
        openai_options=st.get("adapters.openai_compat"),
        deepseek_options=st.get("adapters.deepseek"),
    ).items():
        cli._out(f"[{a}]" + (f"  取れなかった: {res['error']}" if res["error"] else ""))
        for m in res["models"]:
            cli._out(f"  {m}")
    return 0


def cmd_char(args: argparse.Namespace) -> int:
    from .. import cli
    from ..characters import scaffold
    from ..kernel import Kernel

    kernel = Kernel()
    enabled = list(kernel.settings.get("characters.enabled", []))
    if args.action == "list":
        for c in kernel.character_list():
            cli._out(f"{'*' if c['enabled'] else ' '} {c['character_id']:<20} {c['display_name']}  ({c['adapter']})")
        return 0
    if not args.id:
        cli._out("キャラIDを指定して")
        return 2
    if args.action == "enable":
        from ..characters import install_templates

        install_templates(kernel.paths.templates, kernel.paths.characters, [args.id])
        if args.id not in enabled:
            enabled.append(args.id)
        kernel.settings.set("characters.enabled", enabled)
        kernel.reload()
        if not kernel.registry.get(args.id):
            cli._out(errors.minor_line("M040", "cli", "char_enable", args.id, "not_loaded_see_runtime/issues.log"))
            return 1
        cli._out(f"有効化した: {args.id}")
        return 0
    if args.action == "disable":
        kernel.settings.set("characters.enabled", [e for e in enabled if e != args.id])
        cli._out(f"無効化した: {args.id}")
        return 0
    if args.action == "new":
        opts = _char_new_options(args)
        root = scaffold(kernel.paths.characters, args.id, opts.pop("display_name"), opts.pop("adapter"), **opts)
        cli._out(f"作った: {root}")
        cli._out("  ペルソナは 00_AGENT/00_PERSONA_*.md に書く。地雷は focus_cache/landmine.md。")
        return _enable_after_create(kernel, args.id, args.no_enable)
    if args.action == "workspace":
        char = kernel.registry.get(args.id) or kernel.registry.resolve(args.id)
        cid = char.character_id if char else args.id
        if not args.value:
            meta = char.meta if char else {}
            cli._out(f"{cid}: {meta.get('workspace') or 'default'}")
            return 0
        try:
            res = kernel.set_char_workspace(cid, args.value)
        except ValueError as exc:
            cli._out(errors.minor_line("M040", "cli", "char_workspace", args.id, str(exc)))
            return 1
        cli._out(f"{cid}: 場所 {res['workspace']}")
        return 0
    if args.action == "model":
        char = kernel.registry.get(args.id) or kernel.registry.resolve(args.id)
        if char is None:
            cli._out(errors.minor_line("M040", "cli", "char_model", args.id, "not_loaded"))
            return 1
        cur = {k: {"adapter": char.adapter_for(k), "model": char.model_for(k)} for k in ("chat", "work")}
        if not args.value:
            for k, v in cur.items():
                cli._out(f"{k:<5} {v['adapter']:<10} {v['model']}")
            return 0
        if args.value not in ("chat", "work") or not args.value2:
            cli._out("ttl char model <キャラ> chat|work <モデル> [--adapter gemini|anthropic|deepseek|openai_compat]")
            return 2
        work = cur["work"] if char.provider.get("model_work") else None
        if args.value == "work" and args.value2 == "same":
            work = None
        else:
            inferred = (
                "anthropic" if args.value2.startswith("claude")
                else "deepseek" if args.value2.startswith("deepseek")
                else "gemini"
            )
            slot = {
                "model": args.value2,
                "adapter": args.adapter or inferred,
            }
            if args.value == "chat":
                cur["chat"] = slot
            else:
                work = slot
        try:
            res = asyncio.run(kernel.set_char_models(char.character_id, cur["chat"], work))
        except ValueError as exc:
            cli._out(errors.minor_line("M040", "cli", "char_model", args.id, str(exc)))
            return 1
        cli._out(f"chat  {res['adapter_chat']:<10} {res['model_chat']}")
        cli._out(f"work  {res['adapter_work']:<10} {res['model_work']}")
        return 0
    if args.action == "affection":
        from .. import affection, memory

        char = kernel.registry.get(args.id) or kernel.registry.resolve(args.id)
        if char is None:
            cli._out(errors.minor_line("M040", "cli", "affection", args.id, "not_loaded"))
            return 1
        if args.value in ("on", "off"):
            kernel.set_affection_enabled(char.character_id, args.value == "on")
            cli._out(f"{char.character_id}: 好感度 {args.value.upper()}")
            return 0
        if not args.value:
            st = memory.load_state(char)
            lv = affection.level_for(
                affection.levels(char.meta, kernel._template_meta(char.character_id)),
                float(st.get("affection") or 0.0),
            ) or {}
            cli._out(f"{st.get('affection')}  {lv.get('label', '')}  {st.get('current_mode')}")
            return 0
        try:
            res = kernel.set_affection(char.character_id, args.value)
        except ValueError as exc:
            cli._out(errors.minor_line("M040", "cli", "affection", args.id, str(exc)))
            return 1
        cli._out(f"{res['before']} → {res['after']}  {res['level']}  {res['mode']}")
        return 0
    if args.action == "refresh":
        from ..characters import refresh_from_template

        try:
            res = refresh_from_template(
                kernel.paths.templates, kernel.paths.characters, args.id, reset_affection=args.reset_affection
            )
        except FileNotFoundError as exc:
            cli._out(errors.minor_line("M040", "cli", "char_refresh", args.id, str(exc)))
            return 1
        if not res["changed"]:
            cli._out(f"もうテンプレートと同じ: {args.id}")
            return 0
        for rel in res["changed"]:
            cli._out(f"  更新: {rel}")
        if res["state"]:
            a, m = res["state"]["affection"], res["state"]["current_mode"]
            cli._out(f"  好感度 {a[0]} → {a[1]}、モード {m[0]} → {m[1]}")
        if res["backup"]:
            cli._out(f"前のは {res['backup']} に残した")
        cli._out("動いている TTL があれば再起動して")
        return 0
    if args.action == "add":
        from ..characters import import_character

        root = import_character(Path(args.id), kernel.paths.characters, args.new_id)
        cli._out(f"取り込んだ: {root}")
        return _enable_after_create(kernel, root.name, args.no_enable)
    if args.action == "export":
        from .. import bundles

        cid = str(args.id or "").strip()
        root = kernel.paths.characters / cid
        if not cid or not (root / "character.json").is_file():
            cli._out(errors.minor_line("M040", "cli", "char_export", cid or "-", "not_found"))
            return 1
        name, data = bundles.export_character(root, include_memory=bool(getattr(args, "include_memory", False)))
        dest = Path(args.out) if getattr(args, "out", None) else Path.cwd() / name
        dest.write_bytes(data)
        cli._out(f"書き出した: {dest}（{len(data):,} bytes）")
        return 0
    return 2


def cmd_room(args: argparse.Namespace) -> int:
    from .. import cli
    from ..kernel import Kernel

    kernel = Kernel()
    if args.action == "list":
        for r in kernel.room_list():
            cli._out(f"{r['room_id']:<28} {r['kind']:<8} {r['purpose']:<7} {r['display_name']}  [{', '.join(r['members'])}]")
        return 0
    if args.action == "new":
        members = []
        for m in (args.members or "").split(","):
            c = kernel.registry.resolve(m) if m.strip() else None
            if m.strip() and c is None:
                cli._out(errors.minor_line("M040", "cli", "room_new", m, "character_not_enabled"))
                return 1
            if c:
                members.append(c.character_id)
        try:
            room = kernel.create_group(args.id, args.name or args.id, members, args.purpose, args.model, args.workspace)
        except ValueError as exc:
            cli._out(errors.minor_line("M040", "cli", "room_new", args.id or "-", str(exc)))
            return 1
        cli._out(f"作った: {room.room_id}（{room.display_name}）  場所: {room.workspace}")
        return 0
    if args.action == "set":
        room = kernel.find_room(args.id or "")
        if room is None or not args.pairs:
            cli._out("ttl room set <id> key=value...")
            return 2
        changes: dict[str, Any] = {}
        for pair in args.pairs:
            key, sep, raw = pair.partition("=")
            if not sep:
                cli._out(f"key=value の形で: {pair}")
                return 2
            if key == "members":
                value: Any = [
                    kernel.registry.resolve(m).character_id if kernel.registry.resolve(m) else m
                    for m in raw.split(",") if m.strip()
                ]
            elif raw in ("null", "none", ""):
                value = None
            else:
                try:
                    value = json.loads(raw)
                except json.JSONDecodeError:
                    value = raw
            if key.startswith("a2a."):
                changes.setdefault("a2a", dict(room.a2a or {}))[key[4:]] = value
            else:
                changes[key] = value
        try:
            room = asyncio.run(kernel.update_room(room.room_id, changes))
        except (KeyError, ValueError) as exc:
            cli._out(errors.minor_line("M040", "cli", "room_set", room.room_id, str(exc)))
            return 1
        cli._out(json.dumps(room.to_json(), ensure_ascii=False))
        return 0
    if args.action == "rm":
        ok = asyncio.run(kernel.delete_room(args.id or ""))
        cli._out("消した（会話履歴は残した）" if ok else f"消せない: {args.id}")
        return 0 if ok else 1
    return 2


def _import_check_lines(check: dict) -> list[str]:
    lines = []
    for c in check.get("children") or [check]:
        lines.append(f"[{c.get('kind') or '?'}] {c.get('id') or ''}")
        for i in c["items"]:
            mark = "OK" if i["ok"] else ("--" if i.get("optional") else "NG")
            lines.append(f"  {mark} {i['path']}" + (f"  {i['why']}" if i.get("why") and not i["ok"] else ""))
        if c.get("formats"):
            lines += [f"  {k}: {v}" for k, v in c["formats"].items()]
    return lines


def cmd_import(args: argparse.Namespace) -> int:
    from .. import bundles, cli
    from ..kernel import Kernel

    kernel = Kernel()
    try:
        added = bundles.import_folder(kernel, Path(args.path).expanduser(), enable=not args.no_enable)
    except bundles.ImportCheckError as exc:
        for line in _import_check_lines(exc.check):
            cli._out(line)
        return 1
    except (OSError, ValueError) as exc:
        cli._out(errors.minor_line("M040", "cli", "import", args.path, str(exc)))
        return 1
    for a in added:
        cli._out(f"{a['kind']:<12} {a['id']}")
    if any(a["kind"] == "extension" for a in added):
        cli._out("拡張は入れただけ。使うなら設定 > 拡張 で有効にする")
    return 0


def _git_root(path: Path) -> Optional[Path]:
    """path（まだ無くてもよい）か、その上のどこかが git の作業ツリーなら、その根を返す。"""
    for d in (path.resolve(), *path.resolve().parents):
        if (d / ".git").exists():
            return d
    return None


def cmd_kit(args: argparse.Namespace) -> int:
    from .. import bundles, cli
    from ..kernel import Kernel

    try:
        name, data = bundles.build_kit(Kernel(), args.kind)
    except ValueError as exc:
        cli._out(errors.minor_line("M040", "cli", "kit", args.kind, str(exc)))
        return 1
    if args.dest:
        dest = Path(args.dest).expanduser()
    else:
        # 既定はカレントではなくワークスペースの kits/（リポジトリの中で打っても散らからない）
        dest = Paths.resolve().workspace / "kits"
        repo = _git_root(dest)
        if repo is not None:
            cli._out(errors.minor_line("M040", "cli", "kit", str(dest), f"default_dest_inside_git_repo:{repo}"))
            cli._out("書き出し先を指定して：ttl kit <種類> <フォルダ>")
            return 2
        dest.mkdir(parents=True, exist_ok=True)
    top = dest / name[:-4]
    if top.exists():
        cli._out(f"もうある: {top}")
        return 1
    zipfile.ZipFile(io.BytesIO(data)).extractall(dest)
    cli._out(str(top))
    return 0


def cmd_icon(args: argparse.Namespace) -> int:
    from .. import cli
    from ..kernel import Kernel
    from ..server import _icon_set

    kernel = Kernel()
    data = None
    if args.action == "set":
        if not args.file:
            cli._out("画像のパスを指定して")
            return 2
        f = Path(args.file).expanduser()
        mime = mimetypes.guess_type(f.name)[0] or ""
        data = f"data:{mime};base64," + base64.b64encode(f.read_bytes()).decode()
    target = {"room_id": args.id} if kernel.rooms.get(args.id) else {"character_id": args.id}
    try:
        res = _icon_set(kernel, {**target, "data": data})
    except (OSError, ValueError) as exc:
        cli._out(errors.minor_line("M040", "cli", "icon", args.id, str(exc)))
        return 1
    cli._out(res["icon"] or "頭文字に戻した")
    return 0
