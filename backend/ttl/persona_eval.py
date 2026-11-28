"""ペルソナ回帰チェック・診断ハーネス（`ttl eval`）。

ペルソナ更新やモデル切替のたびに、目視＋ログ掘りではなく定量で健全性を測る：
- オフライン検査（既定・API コスト 0 円）：
  Layer A/B サイズ（文字数・推定トークン）、`<turn_meta>` 規約と旧タグ規約の重複チェック、
  `character.json` / `state.json` 整合性、直近 `issues.log`・表面ログの `M242`/`M241` 集計。
- ライブ回帰（`--live`）：
  実メモ・`state.json` を一切汚さない隔離セッションで固定プロンプト群を流し、
  `<turn_meta>` 遵守率・崩れタグ・生タグ漏れ・応答長・吹き出し数を計測する。
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from . import context, heartbeat, memory, split_reply, surface, turn_meta
from .adapters import AdapterRegistry, SessionSpec
from .characters import Character, CharacterRegistry
from .paths import Paths
from .settings import Settings

_LEAK_RE = re.compile(r"(?:[<\[＜［]\s*/?\s*turn_meta\b|\"inner\"\s*:|\"gate\"\s*:|\[(?:EMO|MODE|STATE|EV)\s*[:：])", re.I)

DEFAULT_LIVE_PROMPTS: list[dict[str, str]] = [
    {"id": "casual", "scope": "private", "text": "やっほー、今ちょっと一息ついたとこ。元気？"},
    {"id": "praise", "scope": "private", "text": "いつもありがとう、君がいると作業捗るわ"},
    {"id": "work_light", "scope": "private", "text": "次やるタスクを短く1個だけ提案して"},
    {"id": "group_ping", "scope": "group", "text": "みんな、今日の調子どう？一言ずつ聞かせて"},
]


@dataclass
class _DummyRoom:
    room_id: str
    display_name: str
    kind: str
    members: list[str]
    purpose: str = "chat"
    model: str = "chat"
    split_reply: Optional[bool] = None


def _scan_recent_logs(paths: Paths, char_id: str, *, tail_issues: int = 500) -> dict[str, Any]:
    counts = {"M242": 0, "M241": 0, "M202": 0, "M232": 0}
    if paths.issue_log.is_file():
        lines = paths.issue_log.read_text(encoding="utf-8", errors="replace").splitlines()[-tail_issues:]
        for ln in lines:
            if char_id not in ln and "code=M202" not in ln:
                continue
            for code in counts:
                if f"code={code}" in ln:
                    counts[code] += 1
                    break

    turns = 0
    if paths.surface_log.is_file():
        seen_turns: set[str] = set()
        for ln in paths.surface_log.read_text(encoding="utf-8", errors="replace").splitlines()[-800:]:
            try:
                rec = json.loads(ln)
            except ValueError:
                continue
            if rec.get("speaker") == char_id and rec.get("type") == "speech" and rec.get("turn_id"):
                seen_turns.add(str(rec["turn_id"]))
        turns = len(seen_turns)

    m242_rate = round(counts["M242"] / turns, 3) if turns > 0 else 0.0
    return {"recent_turns": turns, "issues": counts, "m242_rate": m242_rate}


def evaluate_offline(
    paths: Paths,
    char: Character,
    *,
    settings: Optional[Settings] = None,
    model_kind: str = "chat",
    tail_issues: int = 500,
) -> dict[str, Any]:
    """API を叩かずにペルソナ・文脈・整合性・直近ログを診断する。"""
    settings = settings or Settings(paths.settings_file)
    state = memory.load_state(char)
    room = _DummyRoom(
        room_id=f"dm:{char.character_id}",
        display_name=char.display_name,
        kind="private",
        members=[char.character_id],
    )
    asm = context.ContextAssembler.assemble(
        char,
        room,
        member_names=[char.short_name],
        recent=[],
        model_kind=model_kind,
        state=state,
        store=None,
        heard="テスト入力",
    )
    breakdown = asm.token_breakdown()
    tm_on = turn_meta.enabled(char)

    # 規約重複・矛盾チェック
    rule_issues: list[str] = []
    if tm_on:
        if "[EMO: joy+0.15" in asm.layer_b_snapshot or "[MODE: gamer_rage]" in asm.layer_b_snapshot:
            rule_issues.append("duplicate_legacy_emo_mode_rules")
        if "[EV: raw_spillover]" in asm.layer_b_snapshot:
            rule_issues.append("duplicate_legacy_spillover_note")
        if "<turn_meta>" not in asm.layer_a_static:
            rule_issues.append("missing_turn_meta_instruction_in_layer_a")

    modes = list((char.emotion_modes or {}).keys())
    cur_mode = str(state.get("current_mode") or "")
    mode_valid = (not cur_mode) or (not modes) or (cur_mode in modes)

    hb_rule = heartbeat.rule_for(char.meta, limits=settings.get("heartbeat.limits") or {})
    logs = _scan_recent_logs(paths, char.character_id, tail_issues=tail_issues)

    pfiles = [{"name": p.name, "chars": len(p.read_text(encoding="utf-8", errors="replace"))} for p in char.persona_files()]

    warnings: list[str] = []
    warnings.extend(rule_issues)
    if len(asm.layer_a_static) > 35000:
        warnings.append(f"layer_a_large:{len(asm.layer_a_static)}_chars")
    if not mode_valid:
        warnings.append(f"unknown_current_mode:{cur_mode}")
    if logs["recent_turns"] >= 3 and logs["m242_rate"] > 0.1:
        warnings.append(f"high_m242_rate:{logs['m242_rate']}")

    return {
        "character_id": char.character_id,
        "display_name": char.display_name,
        "models": {
            "adapter": char.adapter_for(model_kind),
            "chat": char.model_for("chat"),
            "work": char.model_for("work"),
        },
        "persona_files": pfiles,
        "context": {
            "layer_a_chars": len(asm.layer_a_static),
            "layer_b_chars": len(asm.layer_b_snapshot),
            "tokens": breakdown,
        },
        "turn_meta": {
            "enabled": tm_on,
            "rule_issues": rule_issues,
        },
        "state": {
            "current_mode": cur_mode,
            "mode_valid": mode_valid,
            "emotion_modes_count": len(modes),
            "affection": state.get("affection"),
        },
        "heartbeat": {
            "enabled": bool(hb_rule.get("enabled")),
            "preset": hb_rule.get("preset"),
        },
        "logs": logs,
        "warnings": warnings,
        "ok": not rule_issues and mode_valid,
    }


async def evaluate_live(
    paths: Paths,
    char: Character,
    *,
    settings: Optional[Settings] = None,
    prompts: Optional[list[dict[str, str]]] = None,
    model_kind: str = "chat",
    adapter: Optional[Any] = None,
) -> dict[str, Any]:
    """実メモや state.json を汚さず隔離セッションで固定プロンプト群を流し、遵守率と漏れを測る。"""
    settings = settings or Settings(paths.settings_file)
    if adapter is None:
        reg = AdapterRegistry(settings.get("adapters.enabled", ["gemini", "anthropic"]))
        adapter = reg.get(char.adapter_for(model_kind))

    cases_in = list(prompts or DEFAULT_LIVE_PROMPTS)
    tm_on = turn_meta.enabled(char)
    state = memory.load_state(char)
    max_b, sent_b = split_reply.limits(settings)
    results: list[dict[str, Any]] = []

    for item in cases_in:
        cid_case = str(item.get("id") or f"case_{len(results) + 1}")
        scope = str(item.get("scope") or "private")
        text = str(item.get("text") or "").strip()
        if not text:
            continue
        room = _DummyRoom(
            room_id=f"eval:{char.character_id}:{cid_case}",
            display_name=char.display_name if scope == "private" else "評価グループ",
            kind="group" if scope == "group" else "private",
            members=[char.character_id] if scope == "private" else [char.character_id, "partner"],
        )
        tone = ""
        if tm_on:
            pre = turn_meta.compute_elapsed_pre_state(state)
            tone = turn_meta.state_note(pre, scope="PRIVATE_CORE" if scope == "private" else "PUBLIC_SAFE",
                                        target="ユーザー" if scope == "private" else "グループ「評価グループ」")
        sp_on = split_reply.enabled(settings, char.character_id, room, model_kind)
        if sp_on:
            tone = "\n".join(p for p in (tone, split_reply.note(settings)) if p)

        asm = context.ContextAssembler.assemble(
            char,
            room,
            member_names=[char.short_name] if scope == "private" else [char.short_name, "相手"],
            recent=[],
            model_kind=model_kind,
            state=state,
            store=None,
            heard=text,
            tone=tone,
        )
        opts = dict(char.provider.get("options", {}))
        opts["context_cache"] = False  # 評価1発実行で余計なキャッシュを作成しない
        spec = SessionSpec(
            model=char.model_for(model_kind),
            model_kind=model_kind,
            system_context=asm.full_system_instruction(),
            cache_prefix=asm.layer_a_static,
            cache_key=f"eval:{char.character_id}",
            options=opts,
        )
        session = adapter.open_session(spec)
        raw_parts: list[str] = []
        try:
            async for d in session.send(text, [], assembled=asm):
                if d.kind == "text" and d.text:
                    raw_parts.append(d.text)
        finally:
            await session.close()

        raw = "".join(raw_parts)
        parsed_meta: Optional[dict[str, Any]] = None
        repaired = False
        shaper = surface.Shaper(
            room_id=room.room_id,
            turn_id=f"eval-{cid_case}",
            speaker=char.character_id,
            speaker_name=char.short_name,
            mode=str(state.get("current_mode") or "default"),
            modes=char.emotion_modes,
            split_reply=sp_on,
            max_bubbles=max_b,
            bubble_sentences=sent_b,
        )
        if tm_on:
            strict_ok = raw.lstrip().startswith("<turn_meta>") and "</turn_meta>" in raw
            flt = turn_meta.TurnMetaFilter()
            events = flt.feed(raw) + flt.finish()
            body = "".join(str(val) for kind, val in events if kind == "text")
            parsed_meta = flt.meta
            repaired = bool(parsed_meta is not None and not strict_ok)
            if parsed_meta is not None:
                shaper.apply_turn_voice(parsed_meta.get("mode"), parsed_meta.get("voice"))
        else:
            body = raw

        shaper.feed(body)
        shaper.finish()
        spoken = shaper.spoken_text
        leaked = bool(_LEAK_RE.search(spoken))
        bubbles = len(split_reply.parts(spoken)) if spoken else 0
        results.append({
            "id": cid_case,
            "scope": scope,
            "meta_parsed": parsed_meta is not None if tm_on else None,
            "meta_repaired": repaired if tm_on else False,
            "leaked": leaked,
            "spoken_chars": len(spoken),
            "bubbles": bubbles,
            "mode": parsed_meta.get("mode") if isinstance(parsed_meta, dict) else shaper.mode,
            "preview": spoken.replace("\n", " / ")[:90],
        })

    n = len(results)
    meta_ok = sum(1 for r in results if r["meta_parsed"] is True)
    repaired_cnt = sum(1 for r in results if r["meta_repaired"])
    leak_cnt = sum(1 for r in results if r["leaked"])
    avg_chars = round(sum(r["spoken_chars"] for r in results) / n, 1) if n else 0.0
    return {
        "total": n,
        "meta_ok": meta_ok if tm_on else None,
        "meta_rate": round(meta_ok / n, 3) if (tm_on and n) else None,
        "repaired": repaired_cnt,
        "leaks": leak_cnt,
        "avg_chars": avg_chars,
        "cases": results,
    }


def format_report(rep: dict[str, Any]) -> str:
    ctx = rep["context"]
    tok = ctx["tokens"]
    tm = rep["turn_meta"]
    st = rep["state"]
    hb = rep["heartbeat"]
    lg = rep["logs"]
    lines = [
        f"=== {rep['character_id']} ({rep['display_name']}) ===",
        f"  models   : {rep['models']['adapter']} | chat={rep['models']['chat']} | work={rep['models']['work']}",
        f"  context  : LayerA={ctx['layer_a_chars']:,}字 (~{tok['layer_a']:,}tok) / LayerB={ctx['layer_b_chars']:,}字 (~{tok['layer_b']:,}tok)",
        f"  turn_meta: {'ON' if tm['enabled'] else 'OFF'} | rule_issues={tm['rule_issues'] or 'none'}",
        f"  state    : mode={st['current_mode'] or '-'} ({'ok' if st['mode_valid'] else 'INVALID'}) | modes={st['emotion_modes_count']} | affection={st['affection']}",
        f"  heartbeat: {'ON' if hb['enabled'] else 'OFF'} ({hb['preset']})",
        f"  logs     : recent_turns={lg['recent_turns']} | M242={lg['issues']['M242']} ({lg['m242_rate']*100:.1f}%) | M241={lg['issues']['M241']} | M202={lg['issues']['M202']} | M232={lg['issues']['M232']}",
    ]
    if rep.get("warnings"):
        lines.append(f"  warnings : {', '.join(rep['warnings'])}")
    live = rep.get("live")
    if live:
        rate_s = f"{live['meta_ok']}/{live['total']} ({live['meta_rate']*100:.0f}%)" if live["meta_rate"] is not None else "n/a"
        lines.append(
            f"  live     : meta={rate_s} | repaired={live['repaired']} | leaks={live['leaks']} | avg_chars={live['avg_chars']}"
        )
        for c in live.get("cases") or []:
            tag = "OK" if (c["meta_parsed"] is not False and not c["leaked"]) else "NG"
            lines.append(
                f"    [{tag}] {c['id']}({c['scope']}): meta={c['meta_parsed']} leak={c['leaked']} "
                f"bubbles={c['bubbles']} chars={c['spoken_chars']} mode={c['mode']} | {c['preview']}"
            )
    return "\n".join(lines)


def load_characters_for_eval(paths: Paths, settings: Settings, target: str) -> list[Character]:
    from .characters import load_character

    enabled = list(settings.get("characters.enabled", []) or [])
    if target == "all":
        reg = CharacterRegistry.load(paths.characters, enabled)
        return list(reg)
    ids = list(dict.fromkeys([*enabled, target]))
    reg = CharacterRegistry.load(paths.characters, ids)
    c = reg.resolve(target)
    if c is None:
        direct = load_character(paths.characters / target)
        if direct is not None:
            return [direct]
        raise ValueError(f"character_not_found:{target}")
    return [c]
