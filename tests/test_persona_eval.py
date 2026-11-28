"""ペルソナ回帰チェック CLI（persona_eval.py / `ttl eval`）のテスト。"""

from __future__ import annotations

import json

from ttl import cli, persona_eval
from ttl.adapters import mock


def test_eval_offline_reports_context_and_zero_rule_conflicts(kernel, capsys):
    rc = cli.main(["eval", "nanakiba_iroha", "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert len(data) == 1
    rep = data[0]
    assert rep["character_id"] == "nanakiba_iroha"
    assert rep["turn_meta"]["enabled"] is True
    assert rep["turn_meta"]["rule_issues"] == []
    assert rep["context"]["layer_a_chars"] > 0
    assert rep["ok"] is True


async def test_eval_live_measures_meta_rate_and_detects_missing_or_leak(kernel):
    char = kernel.registry.get("nanakiba_iroha")
    assert char is not None
    adapter = mock.MockAdapter()
    mock.SCRIPT.clear()
    mock.SCRIPT.extend([
        '<turn_meta>{"inner":"うれしい","gate":"PASS_RAW","mode":"sweet_core","delta":{"affection":0.01},"voice":{"joy":0.9,"anger":0.0,"sorrow":0.0,"fun":0.8},"t13":false,"tone_note":""}</turn_meta>\nやっほー！\n\n元気だよ！',
        '[turn_meta>{"inner":"照れる","gate":"PASS_RAW","mode":"blush","delta":{},"voice":{"joy":0.8,"anger":0.0,"sorrow":0.0,"fun":0.5},"t13":false,"tone_note":""}</turn_meta>\nべつに普通だし。',
        'メタなしでそのまま喋っちゃった。',
    ])
    prompts = [
        {"id": "p1", "scope": "private", "text": "やっほ"},
        {"id": "p2", "scope": "private", "text": "ありがとう"},
        {"id": "p3", "scope": "group", "text": "みんな調子どう？"},
    ]
    res = await persona_eval.evaluate_live(
        kernel.paths, char, settings=kernel.settings, prompts=prompts, adapter=adapter
    )
    mock.SCRIPT.clear()
    assert res["total"] == 3
    assert res["meta_ok"] == 2
    assert res["repaired"] == 1
    assert res["leaks"] == 0
    assert res["cases"][0]["bubbles"] == 2
    assert res["cases"][2]["meta_parsed"] is False
