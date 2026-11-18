import os
import stat

import pytest

from ttl import keys
from ttl.cli import main


@pytest.fixture(autouse=True)
def file_backend(monkeypatch):
    monkeypatch.setenv("TTL_KEYS_FILE_BACKEND", "1")
    for name, _ in keys.KEYS:
        monkeypatch.delenv(name, raising=False)
    for aliases in keys.ALIASES.values():
        for alias in aliases:
            monkeypatch.delenv(alias, raising=False)
    yield
    for name, _ in keys.KEYS:
        os.environ.pop(name, None)


def test_save_load_delete(paths):
    keys.save("GEMINI_API_KEY", "  AIza-test-1234  ", paths.user_data)
    f = keys.keys_file(paths.user_data)
    if os.name != "nt":  # Windows は chmod が読み取り専用ビットしか効かない
        assert stat.S_IMODE(f.stat().st_mode) == 0o600
    assert os.environ["GEMINI_API_KEY"] == "AIza-test-1234"
    os.environ.pop("GEMINI_API_KEY")
    assert keys.load_into_env(paths.user_data) == ["GEMINI_API_KEY"]
    assert os.environ["GEMINI_API_KEY"] == "AIza-test-1234"
    keys.save("GEMINI_API_KEY", None, paths.user_data)
    assert keys.stored("GEMINI_API_KEY", paths.user_data) is None
    assert "GEMINI_API_KEY" not in os.environ
    # settings.json には書かない
    assert not paths.settings_file.exists() or "AIza" not in paths.settings_file.read_text()


def test_env_var_wins(paths, monkeypatch):
    keys.save("ANTHROPIC_API_KEY", "from-file-xxxx", paths.user_data)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-env-yyyy")
    assert keys.load_into_env(paths.user_data) == []
    assert os.environ["ANTHROPIC_API_KEY"] == "from-env-yyyy"


def test_unknown_key_rejected(paths):
    with pytest.raises(ValueError):
        keys.save("OTHER_KEY", "x", paths.user_data)


def test_mask_never_shows_whole_key():
    assert keys.mask("sk-ant-abcdefgh1234") == "設定済み（…1234）"
    assert keys.mask(None) == "未設定"


def test_setup_cli_prompts_hidden(paths, monkeypatch, capsys):
    answers = iter(["AIza-secret-9999", ""])
    monkeypatch.setattr("getpass.getpass", lambda prompt="": next(answers))
    assert main(["setup", "--cli"]) == 0
    out = capsys.readouterr().out
    assert "AIza-secret-9999" not in out and "…9999" in out
    assert keys.stored("GEMINI_API_KEY", paths.user_data) == "AIza-secret-9999"
    assert keys.stored("ANTHROPIC_API_KEY", paths.user_data) is None


def test_kernel_picks_up_saved_key(paths):
    keys.save("GEMINI_API_KEY", "AIza-kernel-0000", paths.user_data)
    os.environ.pop("GEMINI_API_KEY")
    from ttl.kernel import Kernel

    Kernel(paths)
    assert os.environ["GEMINI_API_KEY"] == "AIza-kernel-0000"


def test_missing_key_hint(paths, capsys):
    assert main(["chat", "--char", "いろは", "-m", "おはよ", "--local"]) == 1
    assert "ttl setup" in capsys.readouterr().err


def test_alias_is_read_when_official_name_missing(paths, monkeypatch):
    monkeypatch.setenv("FORGE_ANTHROPIC_API_KEY", " sk-ant-alias-9999 ")
    assert "ANTHROPIC_API_KEY" in keys.load_into_env(paths.user_data)
    assert os.environ["ANTHROPIC_API_KEY"] == "sk-ant-alias-9999"
    # 別名は保存先に書き写さない
    assert keys.stored("ANTHROPIC_API_KEY", paths.user_data) is None
