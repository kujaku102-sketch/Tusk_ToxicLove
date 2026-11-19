"""溜まった全メモの退避（sessions/archive/）。TOXICPIPES_SPEC §4 Pipe 1 のローテーション。"""

import json

from ttl import context, memory
from ttl.adapters import mock

DM = "dm:nanakiba_iroha"


def _reply(diary):
    return json.dumps({"diary": diary, "current_focus": "# 現在のフォーカス\n\n- 金曜は配信\n"}, ensure_ascii=False)


def _iroha(kernel):
    return kernel.registry.get("nanakiba_iroha")


BROKEN = "JSONじゃない返事"  # 壊れた蒸留の返事


async def _talk(kernel, text, then=(), full=False):
    """1ターン話す。then はそのターンの後の蒸留に返す返事。"""
    if full:
        kernel.pipes_for(_iroha(kernel), DM).auto_log.max_lines_before_rotate_hint = 1
    mock.SCRIPT.append("うん")
    mock.SCRIPT.extend(then)
    await kernel.post(DM, text)
    await kernel.wait(DM)


async def test_full_log_archived_when_distill_fails(kernel, paths):
    iroha = _iroha(kernel)
    await _talk(kernel, "長話その1", then=[BROKEN], full=True)
    # 手元メモは空に戻り、未蒸留分は pending で退避されている
    assert memory.scratchpad_buffer(iroha, DM) == ""
    pending = memory.pending_archives(iroha, DM)
    assert len(pending) == 1 and pending[0].parent == iroha.sessions_dir / "archive" / "dm"
    assert "長話その1" in memory.archive_buffer(pending[0])
    log = paths.issue_log.read_text(encoding="utf-8")
    assert "F221" in log and "M226" in log
    # まだ蒸留対象として数えられる
    assert DM in memory.all_room_ids_with_buffer(iroha)
    # 次に作るセッションの初期文脈には、退避した分の末尾と場所が入る
    tail = context._scratch_tail(iroha, DM)
    assert "長話その1" in tail and "archive/dm/" in tail


async def test_next_distill_takes_archives_first(kernel, monkeypatch):
    from ttl import distill as distill_mod

    iroha = _iroha(kernel)
    await _talk(kernel, "長話その1", then=[BROKEN], full=True)
    archived = memory.pending_archives(iroha, DM)[0]

    prompts = []
    original = distill_mod.one_shot

    async def spy(adapter, spec, text):
        prompts.append(text)
        return await original(adapter, spec, text)

    monkeypatch.setattr(distill_mod, "one_shot", spy)
    kernel.pipes_for(iroha, DM).clip_remember("金曜は配信", tag="promise")
    await _talk(kernel, "おやすみ", then=[_reply("退避分の日記"), _reply("今の分の日記")])
    # 古い退避分 → 今の手元メモ の順に1本ずつ。クリップボードは最初の1本だけに渡す
    assert len(prompts) == 2
    assert "長話その1" in prompts[0] and "おやすみ" not in prompts[0] and "金曜は配信" in prompts[0]
    assert "おやすみ" in prompts[1] and "長話その1" not in prompts[1]
    assert "# クリップボード（必ず残す）\n（なし）" in prompts[1]
    diary = memory.diary_path(iroha, "ぷるり区民").read_text(encoding="utf-8")
    assert diary.index("退避分の日記") < diary.index("今の分の日記")
    # 退避分は distilled に、今の手元メモも生ログとして distilled で残る
    assert memory.pending_archives(iroha, DM) == []
    assert memory.archive_status(archived) == memory.ARCHIVE_DISTILLED
    kept = sorted((iroha.sessions_dir / "archive" / "dm").glob("*.md"))
    assert len(kept) == 2 and "おやすみ" in memory.archive_buffer(kept[-1])
    assert memory.scratchpad_buffer(iroha, DM) == ""
    assert memory.clipboard_entries(iroha) == []
    assert DM not in memory.all_room_ids_with_buffer(iroha)


async def test_keep_raw_off_discards_distilled(kernel):
    kernel.settings.set("distill.keep_raw", False)
    iroha = _iroha(kernel)
    await _talk(kernel, "長話その1", then=[BROKEN], full=True)
    await _talk(kernel, "おやすみ", then=[_reply("退避分"), _reply("今の分")])
    assert list((iroha.sessions_dir / "archive" / "dm").glob("*.md")) == []
    assert memory.scratchpad_buffer(iroha, DM) == ""


async def test_failure_midway_keeps_done_archives(kernel, paths):
    iroha = _iroha(kernel)
    for i in (1, 2):
        await _talk(kernel, f"長話その{i}", then=[BROKEN], full=True)
    first, second = memory.pending_archives(iroha, DM)
    # 1本目は蒸留できて、2本目で壊れた
    await _talk(kernel, "おやすみ", then=[_reply("1本目の日記"), BROKEN])
    assert memory.archive_status(first) == memory.ARCHIVE_DISTILLED
    assert memory.pending_archives(iroha, DM) == [second]
    assert "1本目の日記" in memory.diary_path(iroha, "ぷるり区民").read_text(encoding="utf-8")
    assert "おやすみ" in memory.scratchpad_buffer(iroha, DM)  # 閾値前なので退避しない
    assert memory.load_state(iroha)["last_distill_time"] > 0


async def test_sleep_word_failure_does_not_archive(kernel):
    iroha = _iroha(kernel)
    await _talk(kernel, "おやすみ", then=[BROKEN])
    assert memory.pending_archives(iroha, DM) == []
    assert "おやすみ" in memory.scratchpad_buffer(iroha, DM)


async def test_idle_distill_picks_up_archive_only_room(kernel):
    import time

    iroha = _iroha(kernel)
    await _talk(kernel, "長話その1", then=[BROKEN], full=True)
    memory.scratchpad_path(iroha, DM).unlink()  # 手元メモのファイルが無くても拾う
    assert memory.all_room_ids_with_buffer(iroha) == [DM]
    mock.SCRIPT.append(_reply("退避分の日記"))
    assert await kernel.check_idle_distill(now=time.time() + 25 * 3600) == ["nanakiba_iroha"]
    assert memory.pending_archives(iroha, DM) == []
