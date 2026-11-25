"""7割判定の二段構え（送る前の推定＋送った後の実測）と、履歴の正本（手元メモ③）への一本化。docs/spec/11 §3・§6。"""

from __future__ import annotations

import json

from ttl import context, memory
from ttl.adapters import mock
from ttl.kernel import Kernel

DM = "dm:nanakiba_iroha"
CID = "nanakiba_iroha"


def _iroha(kernel):
    return kernel.registry.get(CID)


def _diary():
    return json.dumps({"diary": "- 長い話をした", "current_focus": "# 現在のフォーカス\n\n- 貼り付けを読む\n"},
                      ensure_ascii=False)


async def _talk(kernel, text, *replies):
    mock.SCRIPT.extend(replies or ["うん"])
    await kernel.post(DM, text)
    await kernel.wait(DM)


def _set_limit(kernel, limit):
    _iroha(kernel).provider.setdefault("options", {})["context_limit"] = limit
    for key, live in kernel.sessions.items():
        if key[1] == CID:
            live.session.spec.options["context_limit"] = limit


def _issues(paths):
    return paths.issue_log.read_text(encoding="utf-8") if paths.issue_log.exists() else ""


# ------------------------------------------------------------------ 履歴の正本

async def test_store_turn_is_linked_to_scratchpad_heading(kernel):
    await _talk(kernel, "こんにちは", "やっほー")
    iroha = _iroha(kernel)
    blocks = memory.scratchpad_turn_blocks(iroha, DM)
    store = kernel.session_stores[(DM, CID)]
    turn_id = store.turns[-1].meta["turn_id"]
    assert len(blocks) == 1 and blocks[0][0].endswith(f" id={turn_id}")
    assert store.log_keys() == [blocks[0][0]]
    # 正本のターン → SessionTurn
    log = context.turns_from_log(blocks, iroha.short_name, group=False)
    assert log[0].user_text == "こんにちは" and log[0].assistant_text == "やっほー"


async def test_restart_rebuilds_layer_c_from_scratchpad_not_room(kernel, paths):
    await _talk(kernel, "プリンの約束覚えてる？", "固めのやつでしょ")
    await _talk(kernel, "そうそう", "まかせて")
    # ルーム履歴だけ書き換えても、組み直すのは正本（手元メモ③）から
    room_file = kernel.rooms._path(DM)
    room_file.write_text(room_file.read_text(encoding="utf-8").replace("プリンの約束", "ルーム側だけの書き換え"),
                         encoding="utf-8")
    k2 = Kernel(paths, kernel.settings)  # 再起動
    mock.SCRIPT.append("うん")
    await k2.post(DM, "次は？")
    await k2.wait(DM)
    sess = k2.sessions[(DM, CID, "chat")].session
    texts = [m.text for m in sess.assembled[-1].layer_c_history]
    assert texts[:4] == ["プリンの約束覚えてる？", "固めのやつでしょ", "そうそう", "まかせて"]
    assert all(t.meta.get("log_turn") for t in k2.session_stores[(DM, CID)].turns)


async def test_store_rebuilt_when_scratchpad_changes_under_it(kernel, paths):
    await _talk(kernel, "一つ目", "はい1")
    await _talk(kernel, "二つ目", "はい2")
    iroha = _iroha(kernel)
    store = kernel.session_stores[(DM, CID)]
    assert len(store.log_keys()) == 2
    # 蒸留に失敗して退避した時のように、③だけが空になる → 控えは正本に合わせて組み直し、前はルーム履歴の直近で補う
    memory.archive_scratchpad(iroha, DM)
    kernel.drop_pipes(CID)
    await _talk(kernel, "三つ目", "はい3")
    assert "M205" in _issues(paths)
    sess = kernel.sessions[(DM, CID, "chat")].session
    texts = [m.text for m in sess.assembled[-1].layer_c_history]
    assert texts == ["一つ目", "はい1", "二つ目", "はい2"]
    assert "三つ目" in sess.assembled[-1].layer_d_current
    # 新しいターンはまた正本の見出しにつながる
    assert store is kernel.session_stores[(DM, CID)]
    assert store.log_keys() == [memory.scratchpad_turn_blocks(iroha, DM)[-1][0]]


def test_sync_keeps_cached_turn_for_same_heading():
    store = context.SessionStore()
    store.record_turn(user_text="複数行\nの発言", assistant_text="うん", meta={"log_turn": "### [t] turn=1 id=a"},
                      tool_rounds=[([{"call_id": "1", "name": "read_memory", "args": {}}],
                                    [{"call_id": "1", "name": "read_memory", "content": "中身"}])])
    log = [context.SessionTurn("複数行 / の発言", "うん", meta={"log_turn": "### [t] turn=1 id=a"}),
           context.SessionTurn("別端末の分", "へえ", meta={"log_turn": "### [t] turn=2 id=b"})]
    assert store.sync_with_log(log) == "rebuilt"
    assert store.turns[0].user_text == "複数行\nの発言" and store.turns[0].tool_rounds  # 控えの方を使う
    assert store.turns[1].user_text == "別端末の分"
    assert store.sync_with_log(log) == "ok"


# ------------------------------------------------------------------ 7割判定の一段目（送る前）

async def test_precheck_distills_before_sending_long_paste(kernel, paths):
    await _talk(kernel, "こんにちは", "やっほー")
    base = kernel.last_assembled[(DM, CID)].token_breakdown()["total"]
    _set_limit(kernel, int((base + 400) / 0.7))  # いつもの発言は入る、2000字の貼り付けは入らない
    paste = "あ" * 2000
    await _talk(kernel, paste, _diary(), "読んだ")
    iroha = _iroha(kernel)
    assert "M203" in _issues(paths)
    # 送る前に蒸留した：日記ができて、③は今回のターンだけ
    assert list((iroha.root / "long_term_memory").rglob("*.md"))
    blocks = memory.scratchpad_turn_blocks(iroha, DM)
    assert len(blocks) == 1 and blocks[0][1][-1] == (iroha.short_name, "読んだ")
    sess = kernel.sessions[(DM, CID, "chat")].session
    asm = sess.assembled[-1]
    assert asm.token_breakdown()["total"] <= int(sess.context_limit() * 0.7)
    assert "省いた" in asm.layer_d_current  # 蒸留しても入りきらない分は途中を省く
    assert asm.layer_c_history == [] or asm.layer_c_history[0].role == "user"


async def test_precheck_trims_paste_without_distill_when_nothing_to_distill(kernel, paths):
    await _talk(kernel, "こんにちは", "やっほー")
    base = kernel.last_assembled[(DM, CID)].token_breakdown()["total"]
    iroha = _iroha(kernel)
    memory.reset_scratchpad(iroha, DM)
    kernel.drop_pipes(CID)
    await kernel.drop_sessions(CID, DM)
    _set_limit(kernel, int((base + 300) / 0.7))
    await _talk(kernel, "い" * 3000, "長いね")
    log = _issues(paths)
    assert "M204" in log and "M203" not in log
    sess = kernel.sessions[(DM, CID, "chat")].session
    asm = sess.assembled[-1]
    assert "省いた" in asm.layer_d_current
    assert asm.token_breakdown()["total"] <= int(sess.context_limit() * 0.7)
    # 正本（手元メモ）には貼り付けた全文が残る
    assert "い" * 3000 in memory.scratchpad_buffer(iroha, DM)


async def test_precheck_can_be_turned_off(kernel, paths):
    await _talk(kernel, "こんにちは", "やっほー")
    kernel.settings.set("context.precheck", False)
    _set_limit(kernel, 10_000_000)
    await _talk(kernel, "う" * 3000, "うん")
    assert "M203" not in _issues(paths) and "M204" not in _issues(paths)


def test_fit_text_keeps_head_and_tail():
    text = "頭" * 50 + "中" * 1000 + "尻" * 50
    short, cut = context.fit_text(text, 300)
    assert cut > 0 and short.startswith("頭") and short.endswith("尻")
    assert context.estimate_tokens(short) <= 300
    assert context.fit_text("短い", 100) == ("短い", 0)
