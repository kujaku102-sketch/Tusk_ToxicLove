"""リマインダーを OS の通知で出す（os_notify.py）。本物の OS には触らない（conftest の FakeOSBackend）。"""

import json
import time
import xml.dom.minidom
from datetime import datetime, timedelta

import pytest

from ttl import errors, os_notify
from ttl.adapters import mock
from ttl.cli import main as cli_main
from ttl.reminders import ReminderStore


async def _ask(kernel, text="お風呂"):
    mock.SCRIPT.extend([{"tool": "set_reminder", "args": {"at": "30分後", "text": text}}, "言うね"])
    await kernel.post("dm:nanakiba_iroha", f"30分後に{text}って言って")
    await kernel.wait("dm:nanakiba_iroha")
    [r] = kernel.reminders.list()
    return r


async def test_set_reminder_schedules_os_task(kernel, os_backend):
    r = await _ask(kernel)
    assert r.os_scheduled
    at, runner, env = os_backend.scheduled[r.reminder_id]
    assert at == r.at and runner[-1] == r.reminder_id
    runner_file = kernel.paths.user_data / "runtime" / "reminder_notify.pyw"
    assert runner[-2] == str(runner_file) and runner_file.is_file()
    src = runner_file.read_text(encoding="utf-8")
    assert repr(str(kernel.paths.user_data)) in src and "run_scheduled" in src
    tool_result = [m for m in kernel.rooms.history("dm:nanakiba_iroha")]
    assert tool_result  # 返事は出ている


async def test_cancel_unschedules(kernel, os_backend):
    r = await _ask(kernel)
    assert kernel.reminders.cancel(r.reminder_id)
    assert r.reminder_id not in os_backend.scheduled


async def test_kernel_fire_shows_once_and_unschedules(kernel, os_backend):
    r = await _ask(kernel)
    mock.SCRIPT.append("お風呂の時間だよ〜")
    assert await kernel.fire_due_reminders(now=r.at + 1) == [r.reminder_id]
    await kernel.wait("dm:nanakiba_iroha")
    assert r.reminder_id not in os_backend.scheduled
    [(title, body, _icon)] = os_backend.shown
    assert body == "お風呂" and title  # キャラの名前
    assert not (kernel.paths.user_data / "runtime" / "reminders_notified" / r.reminder_id).exists()


async def test_scheduled_run_while_closed_then_late_in_chat(kernel, os_backend, monkeypatch):
    r = await _ask(kernel)
    # TTL を閉じている間に、OS が予約どおり起こした
    monkeypatch.setattr(time, "time", lambda: r.at + 5)
    assert os_notify.run_scheduled(r.reminder_id) == 0
    assert len(os_backend.shown) == 1
    assert os_notify.run_scheduled(r.reminder_id) == 0  # 2回目は出さない
    assert len(os_backend.shown) == 1
    monkeypatch.undo()
    # 次に開いた時：チャットには遅れて出すが、通知は重ねない
    mock.SCRIPT.append("遅れてごめん、お風呂！")
    assert await kernel.fire_due_reminders(now=r.at + 3600) == [r.reminder_id]
    await kernel.wait("dm:nanakiba_iroha")
    assert len(os_backend.shown) == 1
    hist = kernel.rooms.history("dm:nanakiba_iroha")
    assert "OS の通知" in hist[-2]["text"]


async def test_scheduled_run_after_cancel_does_nothing(kernel, os_backend):
    r = await _ask(kernel)
    kernel.reminders.cancel(r.reminder_id)
    assert os_notify.run_scheduled(r.reminder_id) == 0
    assert os_backend.shown == []


async def test_schedule_failure_is_m321_and_retried_on_start(kernel, os_backend, paths):
    errors.configure(paths.issue_log)
    os_backend.fail_schedule = True
    r = await _ask(kernel)
    assert not r.os_scheduled
    assert "code=M321" in paths.issue_log.read_text(encoding="utf-8")
    os_backend.fail_schedule = False
    await kernel.start()
    try:
        [r2] = kernel.reminders.list()
        assert r2.os_scheduled and r.reminder_id in os_backend.scheduled
    finally:
        await kernel.stop()


async def test_show_failure_is_m322_chat_still_fires(kernel, os_backend, paths):
    errors.configure(paths.issue_log)
    r = await _ask(kernel)
    os_backend.fail_show = True
    mock.SCRIPT.append("時間だよ")
    assert await kernel.fire_due_reminders(now=r.at + 1) == [r.reminder_id]
    await kernel.wait("dm:nanakiba_iroha")
    assert "code=M322" in paths.issue_log.read_text(encoding="utf-8")
    assert kernel.rooms.history("dm:nanakiba_iroha")[-1]["text"] == "時間だよ"


async def test_os_notify_off(kernel, os_backend):
    kernel.settings.set("reminders.os_notify", False)
    r = await _ask(kernel)
    assert not r.os_scheduled and os_backend.scheduled == {}
    mock.SCRIPT.append("時間")
    await kernel.fire_due_reminders(now=r.at + 1)
    await kernel.wait("dm:nanakiba_iroha")
    assert os_backend.shown == []


def test_old_reminders_json_still_loads(tmp_path):
    f = tmp_path / "reminders.json"
    f.write_text(json.dumps({"schema_version": 1, "reminders": [
        {"reminder_id": "abc", "character_id": "x", "room_id": "dm:x", "at": time.time() + 60,
         "text": "t", "created": time.time()}]}), encoding="utf-8")
    [r] = ReminderStore(f).list()
    assert r.os_scheduled is False


def test_card_late_and_icon(paths):
    root = paths.characters / "neko"
    root.mkdir(parents=True)
    (root / "character.json").write_text(json.dumps({"display_name": "ねこ"}), encoding="utf-8")
    (root / "icon.png").write_bytes(b"\x89PNG")
    at = time.time() - 3600
    c = os_notify.card(paths.user_data, "neko", "ごはん", at)
    assert c["title"] == "ねこ" and c["icon"].endswith("icon.png")
    assert c["body"].startswith("ごはん（") and "の分" in c["body"]
    assert os_notify.card(paths.user_data, "neko", "ごはん", time.time())["body"] == "ごはん"


def test_windows_xml_is_valid():
    start = datetime(2026, 11, 20, 9, 30)
    x = os_notify.task_xml(start, start + timedelta(days=7), r"C:\T T\core\python\pythonw.exe",
                           r'"C:\Users\a b\AppData\Roaming\Tusk_ToxicLove\runtime\reminder_notify.pyw" abc&<x>')
    dom = xml.dom.minidom.parseString(x.replace('encoding="UTF-16"', 'encoding="UTF-8"').encode("utf-8"))
    assert dom.getElementsByTagName("StartBoundary")[0].firstChild.data == "2026-11-20T09:30:00"
    assert dom.getElementsByTagName("StartWhenAvailable")[0].firstChild.data == "true"
    assert "abc&<x>" in dom.getElementsByTagName("Arguments")[0].firstChild.data
    t = os_notify.toast_xml("いろは", "お風呂 & <歯みがき>", r"C:\a b\icon.png")
    tdom = xml.dom.minidom.parseString(t)
    texts = [n.firstChild.data for n in tdom.getElementsByTagName("text")]
    assert texts == ["いろは", "お風呂 & <歯みがき>"]
    assert tdom.getElementsByTagName("image")[0].getAttribute("src").startswith("file:///")
    assert "-EncodedCommand" not in os_notify.toast_script(t, os_notify.APP_ID)  # スクリプトに XML は base64 で入る
    assert "<toast" not in os_notify.toast_script(t, os_notify.APP_ID)


def test_cli_test_and_list(paths, os_backend, capsys):
    assert cli_main(["reminder", "test"]) == 0
    assert os_backend.shown
    assert cli_main(["reminder", "list"]) == 0
