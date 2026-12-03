"""2026-12-04 の穴探し：CLI まわり（9・26・28 と軽いもの）。"""

import json

import pytest


def _lines(capsys):
    return capsys.readouterr().out.splitlines()


# ---------------------------------------------------------------- 9：カーネルとの通信エラーは 1 行マーカーで非0


def test_remote_rpc_refusal_prints_kernel_marker(paths, monkeypatch, capsys):
    from ttl import cli

    marker = "[TUSK_FORCE_STOP] code=F621 program_id=TTL run_id=x component=distill step=run reason=boom"

    def boom(*a, **k):
        raise RuntimeError(marker)

    monkeypatch.setattr(cli, "_running_port", lambda p: 8765)
    monkeypatch.setattr(cli, "_remote_call", boom)
    assert cli.main(["distill", "--char", "nanakiba_iroha"]) == cli.EXIT_FORCE_STOP
    assert _lines(capsys)[-1] == marker


@pytest.mark.parametrize("exc", [ConnectionRefusedError("refused"), TimeoutError(), "invalid_message"])
def test_remote_transport_errors_become_one_line(paths, monkeypatch, capsys, exc):
    from websockets.exceptions import InvalidMessage

    from ttl import cli

    err = InvalidMessage("bad handshake") if exc == "invalid_message" else exc

    def boom(*a, **k):
        raise err

    monkeypatch.setattr(cli, "_running_port", lambda p: 8765)
    monkeypatch.setattr(cli, "_remote_call", boom)
    assert cli.main(["hub", "crawl"]) == cli.EXIT_FORCE_STOP
    out = _lines(capsys)
    assert out[-1].startswith("[TUSK_FORCE_STOP] code=F000 ") and "component=cli step=hub" in out[-1]


def test_hub_on_saves_and_reports_reload_failure(paths, monkeypatch, capsys):
    from websockets.exceptions import InvalidMessage

    from ttl import cli
    from ttl.settings import Settings

    def boom(*a, **k):
        raise InvalidMessage("bad")

    monkeypatch.setattr(cli, "_running_port", lambda p: 8765)
    monkeypatch.setattr(cli, "_remote_call", boom)
    assert cli.main(["hub", "on"]) == 0
    out = capsys.readouterr().out
    assert "[TUSK_MINOR_ISSUE] code=M040 " in out and "step=reload_running" in out and "中立ハブ: ON" in out
    assert Settings(paths.settings_file).get("neutral_hub.enabled") is True


class _ClosedWS:
    """送れるが、読むとすぐ切れる WebSocket（カーネルが落ちた時）。"""

    def __init__(self):
        self.sent = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def send(self, raw):
        self.sent.append(json.loads(raw))

    def __aiter__(self):
        return self

    async def __anext__(self):
        from websockets.exceptions import ConnectionClosedError

        raise ConnectionClosedError(None, None)


def test_chat_remote_connection_closed_fails_pending_calls(paths, monkeypatch, capsys):
    import websockets

    from ttl import cli

    monkeypatch.setattr(cli, "_running_port", lambda p: 8765)
    monkeypatch.setattr(websockets, "connect", lambda *a, **k: _ClosedWS())
    # 以前は reader が終わった後も room.list の返事を永久に待った
    assert cli.main(["chat", "--char", "nanakiba_iroha", "-m", "やあ"]) == cli.EXIT_FORCE_STOP
    last = _lines(capsys)[-1]
    assert last.startswith("[TUSK_FORCE_STOP] code=F000 ") and "kernel_connection_closed" in last


# ---------------------------------------------------------------- 26：別名でも個チャを引く


def test_match_char_uses_aliases():
    from ttl.cli_cmds.chat import _match_char

    chars = [
        {"character_id": "nanakiba_iroha", "display_name": "虹牙いろは", "aliases": ["虹牙いろは", "いろは", "Iroha"]},
        {"character_id": "other", "display_name": "他", "aliases": ["他"]},
    ]
    assert _match_char(chars, "いろは")["character_id"] == "nanakiba_iroha"
    assert _match_char(chars, "@iroha")["character_id"] == "nanakiba_iroha"
    assert _match_char(chars, "虹牙いろは")["character_id"] == "nanakiba_iroha"
    assert _match_char(chars, "other")["character_id"] == "other"
    assert _match_char(chars, "だれ") is None


# ---------------------------------------------------------------- 強制停止の notice はこのルームの分だけ


def test_force_stop_notice_filtered_by_room():
    from ttl.cli_cmds.chat import _is_own_force_stop

    stop = "[TUSK_FORCE_STOP] code=F681 program_id=TTL run_id=x component=router step=turn reason=x"
    assert _is_own_force_stop({"line": stop, "room_id": "dm:a"}, "dm:a", False)
    assert not _is_own_force_stop({"line": stop, "room_id": "dm:b"}, "dm:a", True)
    assert _is_own_force_stop({"line": stop}, "dm:a", True)
    assert not _is_own_force_stop({"line": stop}, "dm:a", False)
    assert not _is_own_force_stop({"line": "ふつうのお知らせ"}, "dm:a", True)


# ---------------------------------------------------------------- 28：読むだけの CLI では reload しない


@pytest.mark.parametrize(
    "argv,mutating",
    [
        (["char", "list"], False),
        (["char", "export", "x"], False),
        (["char", "workspace", "x"], False),
        (["char", "workspace", "x", "default"], True),
        (["char", "model", "x"], False),
        (["char", "enable", "x"], True),
        (["config", "get"], False),
        (["config", "set", "a", "1"], True),
        (["memory", "status"], False),
        (["memory", "conflicts"], False),
        (["memory", "git", "x", "on"], True),
        (["changes"], False),
        (["changes", "list"], False),
        (["changes", "dm:x"], False),
        (["changes", "show", "t1"], False),
        (["changes", "revert", "t1"], True),
        (["room", "list"], False),
        (["room", "new", "r"], True),
        (["workspace", "list"], False),
        (["workspace", "add", "n", "p"], True),
        (["reminder", "list"], False),
        (["reminder", "cancel", "x"], True),
        (["heartbeat"], False),
        (["heartbeat", "x"], False),
        (["heartbeat", "x", "on"], True),
        (["heartbeat", "x", "preset", "shy"], True),
        (["persona", "files", "x"], False),
        (["persona", "read", "x", "a.md"], False),
        (["persona", "write", "x", "a.md"], True),
        (["import", "p"], True),
        (["icon", "rm", "x"], True),
        (["hints", "x", "y"], False),
    ],
)
def test_is_mutating_per_action(argv, mutating):
    from ttl import cli

    assert cli._is_mutating(cli.build_parser().parse_args(argv)) is mutating


def test_read_only_command_does_not_reload(paths, monkeypatch):
    from ttl import cli

    calls = []
    monkeypatch.setattr(cli, "_running_port", lambda p: 8765)
    monkeypatch.setattr(cli, "_remote_call", lambda port, cmd, args=None, timeout=0: calls.append(cmd))
    assert cli.main(["config", "get"]) == 0
    assert calls == []
    assert cli.main(["config", "set", "gui.danmaku", "false"]) == 0
    assert calls == ["kernel.reload"]


# ---------------------------------------------------------------- 軽いもの


def test_eval_missing_prompts_file_is_marker(paths, tmp_path, capsys):
    from ttl import cli

    assert cli.main(["eval", "--prompts", str(tmp_path / "nope.json")]) == 2
    last = _lines(capsys)[-1]
    assert last.startswith("[TUSK_MINOR_ISSUE] code=M040 ") and "prompts_unreadable" in last
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")
    assert cli.main(["eval", "--prompts", str(bad)]) == 2
    assert "prompts_invalid_json" in _lines(capsys)[-1]
    obj = tmp_path / "obj.json"
    obj.write_text("{}", encoding="utf-8")
    assert cli.main(["eval", "--prompts", str(obj)]) == 2
    assert "prompts_must_be_array" in _lines(capsys)[-1]


def test_config_set_under_scalar_is_marker(paths, capsys):
    from ttl import cli
    from ttl.settings import Settings

    assert cli.main(["config", "set", "zz.b", "2"]) == 0
    capsys.readouterr()
    assert cli.main(["config", "set", "zz.b.c", "2"]) == 2
    last = _lines(capsys)[-1]
    assert last.startswith("[TUSK_MINOR_ISSUE] code=M040 ") and "not_a_table:zz.b" in last
    assert Settings(paths.settings_file).get("zz.b") == 2


def test_cache_n_zero_prints_no_rows_and_negative_rejected(paths, capsys):
    from ttl import cli, usage_log

    usage_log.configure(paths.cache_log)
    try:
        usage_log.record("usage", who="iroha:chat", model="m", prompt=5000, cached=0, output=20)
        assert cli.main(["cache", "-n", "1"]) == 0
        with_row = capsys.readouterr().out.splitlines()
        assert cli.main(["cache", "-n", "0"]) == 0
        no_row = capsys.readouterr().out.splitlines()
        assert len(no_row) == len(with_row) - 1
        assert cli.main(["cache", "-n", "-1"]) == 2
        assert "code=M040" in capsys.readouterr().out
    finally:
        usage_log.configure(None)


def test_distill_unknown_char_is_input_warning(paths, capsys):
    from ttl import cli

    assert cli.main(["distill", "--char", "no_such_char"]) == 1
    last = _lines(capsys)[-1]
    assert last.startswith("[TUSK_MINOR_ISSUE] code=M040 ") and "target=no_such_char" in last
    assert "F620" not in last


def test_minor_line_validates_code():
    from ttl import errors

    assert " code=M040 " in errors.minor_line("M040", "c", "s", "t", "d")
    assert " code=M000 " in errors.minor_line("M999", "c", "s", "t", "d")
    assert " code=M000 " in errors.minor_line("F600", "c", "s", "t", "d")


def test_kit_default_goes_to_workspace_not_cwd(paths, monkeypatch, tmp_path, capsys):
    from ttl import cli

    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.chdir(cwd)
    assert cli.main(["kit", "character"]) == 0
    out = _lines(capsys)[-1]
    assert out.startswith(str(paths.workspace / "kits"))
    assert list(cwd.iterdir()) == []


def test_kit_default_refused_inside_git_repo(paths, monkeypatch, tmp_path, capsys):
    from ttl import cli

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    monkeypatch.setenv("TTL_WORKSPACE", str(repo / "ws"))
    assert cli.main(["kit", "character"]) == 2
    assert "default_dest_inside_git_repo" in capsys.readouterr().out
    assert not (repo / "ws" / "kits").exists()
    dest = tmp_path / "explicit"
    assert cli.main(["kit", "character", str(dest)]) == 0  # 明示した先にはそのまま書く
    assert any(dest.iterdir())
