"""CUI コマンド：自律行動（heartbeat / reminder）・中立ハブ（hub）・着脱可能モジュール（module）。"""

from __future__ import annotations

import argparse
import asyncio
import json
import time
from typing import Any

from .. import errors
from ..paths import Paths

PRESET_WORDS = {"clingy": "甘えん坊", "normal": "普通", "shy": "控えめ", "quiet": "静か"}


def _hb_line(rule: dict[str, Any]) -> str:
    cap = f"最大{rule['max_pings']}回" if int(rule.get("max_pings") or 0) else "上限なし"
    return (
        f"{PRESET_WORDS.get(rule['preset'], rule['preset'])}（{rule['minutes_to_max']}分で退屈が満タン、"
        f"{rule['per_minutes']}分ごとにダイス、{cap}、間隔 {rule['min_gap_min']}分以上、放置 {rule['min_idle_min']}分から）"
    )


def cmd_heartbeat(args: argparse.Namespace) -> int:
    from .. import characters as chars_mod
    from .. import cli
    from .. import heartbeat as hb
    from ..settings import Settings

    paths = Paths.resolve()
    s = Settings(paths.settings_file)
    forced = set(s.get("heartbeat.characters", []) or [])
    limits = s.get("heartbeat.limits") or {}
    if args.char == "status":
        cli._out(f"Heartbeat: {'ON' if s.get('heartbeat.enabled', True) else 'OFF（全体）'}")
        for p in sorted(paths.characters.iterdir()) if paths.characters.is_dir() else []:
            c = chars_mod.load_character(p) if p.is_dir() else None
            if c is None:
                continue
            rule = hb.rule_for(c.meta, c.character_id in forced, hb.template_meta(paths.templates, c.character_id), limits)
            cli._out(f"  {c.character_id}: {'ON ' if rule['enabled'] else 'OFF'}  {_hb_line(rule)}")
        return 0
    root = paths.characters / args.char
    if not (root / "character.json").is_file():
        cli._out(errors.minor_line("M040", "cli", "heartbeat", args.char, "not_found"))
        return 1
    if args.action in ("on", "off"):
        hb.write_setting(root, hb.template_meta(paths.templates, args.char), enabled=args.action == "on")
    elif args.action == "preset" and args.value:
        hb.write_setting(root, hb.template_meta(paths.templates, args.char), preset=args.value[0])
    elif args.action == "set" and args.value:
        values: dict[str, Any] = {}
        for pair in args.value:
            k, _, v = pair.partition("=")
            values[k] = v if v != "" else None
        hb.write_setting(root, hb.template_meta(paths.templates, args.char), values=values)
    else:
        cli._out("ttl heartbeat <キャラID> on|off  /  preset clingy|normal|shy|quiet  /  set max_pings=5 min_gap_min=20")
        return 2
    meta = json.loads((root / "character.json").read_text(encoding="utf-8"))
    rule = hb.rule_for(meta, args.char in forced, hb.template_meta(paths.templates, args.char), limits)
    cli._out(f"{args.char}: Heartbeat {'ON' if rule['enabled'] else 'OFF'}  {_hb_line(rule)}")
    return 0


async def cmd_hub(args: argparse.Namespace) -> int:
    from .. import cli
    from ..neutral_hub import HubStore, pick_adapter
    from ..settings import Settings

    paths = Paths.resolve()
    paths.ensure()
    s = Settings(paths.settings_file)
    store = HubStore(paths.user_data / "neutral_hub")
    store.ensure()
    port = cli._running_port(paths)
    act = args.action
    if act in ("on", "off"):
        s.set("neutral_hub.enabled", act == "on")
        if port:
            try:
                await asyncio.to_thread(cli._remote_call, port, "kernel.reload", {}, 10)
            except cli.REMOTE_ERRORS as exc:  # 設定は保存済み。動いているカーネルへの反映だけ失敗
                cli._out(errors.minor_line("M040", "cli", "reload_running", str(port), repr(exc)[:120]))
        cli._out(f"中立ハブ: {act.upper()}")
        return 0
    if act == "feed":
        feeds = [str(u) for u in (s.get("neutral_hub.feeds") or [])]
        sub_act = args.value[0] if args.value else "list"
        url = args.value[1] if len(args.value) > 1 else ""
        if sub_act == "add" and url:
            if url not in feeds:
                feeds.append(url)
        elif sub_act == "rm" and url:
            feeds = [u for u in feeds if u != url]
        elif sub_act != "list":
            cli._out("ttl hub feed add URL / rm URL / list")
            return 2
        if sub_act != "list":
            s.set("neutral_hub.feeds", feeds)
        for u in feeds:
            cli._out(f"  {u}")
        if not feeds:
            cli._out("  （フィードなし）")
        return 0
    if act == "rm":
        if not args.value:
            cli._out("ttl hub rm <シードID>")
            return 2
        ok = store.remove(args.value[0])
        cli._out("消した" if ok else "そのシードは無い")
        return 0 if ok else 1
    if act == "crawl":
        if port:
            res = await asyncio.to_thread(cli._remote_call, port, "hub.crawl", {})
            n = int(res.get("added") or 0)
            why = res.get("skipped")
        else:
            from ..kernel import Kernel

            kernel = Kernel(paths, s)
            out = await kernel.hub_crawl(reason="cli")
            n, why = len(out.get("added") or []), out.get("skipped")
        cli._out(
            f"シードを {n} 枚作った"
            if n
            else {"nothing_new": "新しい材料なし", "no_key": "モデルのキーが無い（ttl setup）",
                  "busy": "もう回ってる"}.get(str(why), f"作れなかった（{why}）")
        )
        return 0
    seeds = store.seeds()
    if act == "seeds":
        for sd in reversed(seeds[-30:]):
            used = ",".join(sd.get("consumed_by") or []) or "-"
            cli._out(f"{sd['id']}  [{sd.get('source')}/{sd.get('scope')}]  {sd.get('topic')}  （使った: {used}）")
            cli._out(f"    {sd.get('summary')}")
        if not seeds:
            cli._out("（シードなし）")
        return 0
    adapter = pick_adapter(str(s.get("neutral_hub.adapter", "auto") or "auto"))
    st = store.state()
    last = st.get("last_crawl")
    cli._out(
        f"中立ハブ: {'ON' if s.get('neutral_hub.enabled', True) else 'OFF'}  モデル: {adapter or 'キーなし'}"
        f"  シード: {len(seeds)} 枚  最後の巡回: {time.strftime('%m/%d %H:%M', time.localtime(last)) if last else '-'}"
    )
    cli._out(f"  置き場: {store.inbox}")
    return 0


def cmd_reminder(args: argparse.Namespace) -> int:
    from .. import cli
    from ..os_notify import Notifier, run_scheduled
    from ..reminders import ReminderStore
    from ..settings import Settings

    paths = Paths.resolve()
    paths.ensure()
    settings = Settings(paths.settings_file)
    notifier = Notifier(
        paths.user_data, paths.workspace, paths.templates,
        enabled=lambda: bool(settings.get("reminders.os_notify", True)),
    )
    store = ReminderStore(paths.user_data / "reminders.json", notifier)
    if args.action == "notify":
        return run_scheduled(args.id or "")
    if args.action == "test":
        ok = notifier.test()
        cli._out(f"出した（{notifier.backend.name}）" if ok else f"出せなかった（{notifier.backend.name}）。runtime/issues.log の M722")
        return 0 if ok else 1
    if args.action == "list":
        items = store.list()
        if not items:
            cli._out("（リマインダーは無い）")
        for r in items:
            cli._out(f"{r.reminder_id}  {r.at_text()}  {'OS' if r.os_scheduled else '  '}  {r.character_id:<16} "
                     f"{r.room_id:<20} {r.text}")
        return 0
    if args.action == "cancel":
        if not args.id:
            cli._out("ttl reminder cancel <id>")
            return 2
        ok = store.cancel(args.id)
        cli._out("消した" if ok else f"見つからない: {args.id}")
        return 0 if ok else 1
    return 2


def cmd_module(args: argparse.Namespace) -> int:
    from .. import cli

    try:
        if args.action in ("on", "off"):
            if not args.id:
                cli._out(f"ttl module {args.action} <module_id>")
                return 2
            rows = cli._core("modules.set", {"module_id": args.id, "enabled": args.action == "on"})
        else:
            rows = cli._core("modules.list")
    except (RuntimeError, ValueError) as exc:
        cli._out(str(exc))
        return 1
    for m in rows or []:
        err = f"  ※{m['error']}" if m.get("error") else ""
        cli._out(f"  {m['module_id']:<16} {'ON ' if m.get('enabled') else 'OFF'}  {m.get('title', '')}{err}")
    return 0
