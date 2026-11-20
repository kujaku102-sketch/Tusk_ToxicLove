"""API キーと秘密ファイルを AI のツールから守る（secret_guard.py）。"""

import asyncio
import json
import sys

import pytest

from ttl import errors, secret_guard
from ttl.adapters import ToolCall, mock
from ttl.settings import Settings
from ttl.tools import ToolContext, Toolbox

FAKE_KEY = "AIzaFAKE-0123456789abcdef"


class _Char:
    character_id, display_name = "nanakiba_iroha", "いろは"


def _box(workspace, **kw):
    char = _Char()
    return Toolbox(ToolContext(character=char, room_id="dm:x", workspace=workspace, **kw))


async def _call(box, name, **args):
    return await box.run(ToolCall("c1", name, args))


@pytest.mark.parametrize("path", [
    ".env", "sub/.env", ".ENV", ".env.local", ".git/config", "a/.git/HEAD", "secrets/x.txt", "Credentials/a",
    "certs/server.pem", "x.KEY", "token.json", "credentials.json", "developer.key.json", ".ssh/id_rsa",
    "pkg/__pycache__/a.pyc", "truststore/a",
])
def test_denied_paths(path):
    assert secret_guard.denied_reason(path)


@pytest.mark.parametrize("path", [
    "README.md", ".env.example", ".env.sample", "src/env.py", "keys.md", "dotenv/a.py", ".gitignore",
    "my_secrets_notes.md", "keyboard.json", ".github/workflows/ci.yml",
])
def test_allowed_paths(path):
    assert secret_guard.denied_reason(path) is None


def test_secret_env_names():
    secret = ["GEMINI_API_KEY", "GOOGLE_API_KEY", "ANTHROPIC_API_KEY", "FORGE_ANTHROPIC_API_KEY", "GITHUB_TOKEN",
              "GH_TOKEN", "AWS_SECRET_ACCESS_KEY", "DB_PASSWORD", "OPENAIAPIKEY", "GOOGLE_APPLICATION_CREDENTIALS",
              "gemini_api_key"]
    plain = ["PATH", "HOME", "SYSTEMROOT", "PWD", "TTL_HOME", "SSH_AUTH_SOCK", "TTL_KEYS_FILE_BACKEND", "KEYBOARD",
             "PYTHONPATH", "NUMBER_OF_PROCESSORS", "AUTHOR_NAME"]
    assert all(secret_guard.is_secret_env(n) for n in secret), [n for n in secret if not secret_guard.is_secret_env(n)]
    assert not any(secret_guard.is_secret_env(n) for n in plain), [n for n in plain if secret_guard.is_secret_env(n)]


def test_child_env_strips_and_passes():
    env = {"PATH": "/bin", "GEMINI_API_KEY": FAKE_KEY, "GITHUB_TOKEN": "ghp_x", "NPM_TOKEN": "n"}
    out = secret_guard.child_env(["npm_token"], env)
    assert out == {"PATH": "/bin", "NPM_TOKEN": "n"}


def test_command_mentions_secret():
    for c in ["type .env", "cat .git/config", "more secrets\\a.txt", "copy id_rsa x", 'cat "sub/.env.local"',
              "Get-Content -Path .env"]:
        assert secret_guard.command_mentions_secret(c), c
    for c in ["git status", "ls", "pip install python-dotenv", "cat .env.example", "cat README.md"]:
        assert not secret_guard.command_mentions_secret(c), c
    assert not Toolbox.is_read_only("cat .env") and not Toolbox.is_read_only("ls .git")


async def test_file_tools_refuse_secret_paths(tmp_path):
    (tmp_path / ".env").write_text(f"GEMINI_API_KEY={FAKE_KEY}", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("[core]", encoding="utf-8")
    (tmp_path / "a.txt").write_text("hello .env", encoding="utf-8")
    box = _box(tmp_path)
    for name, args in [("read_artifact", {"path": ".env"}), ("write_artifact", {"path": ".env", "content": "x"}),
                       ("edit_artifact", {"path": ".git/config", "old": "core", "new": "x"}),
                       ("write_artifact", {"path": "secrets/k.txt", "content": "x"}),
                       ("open_in_artifact", {"path": ".env"}), ("view_image", {"path": "id.pem"})]:
        r = await _call(box, name, **args)
        assert r.is_error and "F300" in r.content, (name, r.content)
    assert (tmp_path / ".env").read_text(encoding="utf-8").startswith("GEMINI_API_KEY")
    assert not (tmp_path / "secrets").exists()
    listed = (await _call(box, "list_files", glob="**/*")).content
    assert listed.strip() == "a.txt"
    found = (await _call(box, "search_files", query="GEMINI", glob="**/*")).content
    assert "（該当なし）" in found
    # .env.example は見本なので読める
    (tmp_path / ".env.example").write_text("GEMINI_API_KEY=", encoding="utf-8")
    assert not (await _call(box, "read_artifact", path=".env.example")).is_error


async def test_symlink_to_secret_is_refused(tmp_path):
    (tmp_path / ".env").write_text("x", encoding="utf-8")
    try:
        (tmp_path / "notes.txt").symlink_to(tmp_path / ".env")
    except OSError:
        pytest.skip("symlink not available")
    r = await _call(_box(tmp_path), "read_artifact", path="notes.txt")
    assert r.is_error and "F300" in r.content


async def test_run_cmd_does_not_leak_env_key(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    box = _box(tmp_path, run_cmd_policy="allow_all")
    cmd = f'"{sys.executable}" -c "import os; print(os.environ.get(\'GEMINI_API_KEY\', \'none\'))"'
    r = await _call(box, "run_cmd", command=cmd)
    assert "none" in r.content and FAKE_KEY not in r.content


async def test_result_redacts_key_value(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", FAKE_KEY)
    (tmp_path / "leak.txt").write_text(f"key is {FAKE_KEY}", encoding="utf-8")
    lines = []
    monkeypatch.setattr(errors, "_write", lambda line, echo: lines.append(line))
    r = await _call(_box(tmp_path), "read_artifact", path="leak.txt")
    assert FAKE_KEY not in r.content and secret_guard.REDACTED in r.content
    assert any("M304" in ln for ln in lines) and not any(FAKE_KEY in ln for ln in lines)


async def test_secret_command_asks_even_with_allow_all(tmp_path):
    asked = []

    async def approve(payload):
        asked.append(payload)
        return False

    box = _box(tmp_path, run_cmd_policy="allow_all", request_approval=approve)
    r = await _call(box, "run_cmd", command="cat .env")
    assert r.is_error and asked and asked[0]["secret"] == ".env"
    # 聞けない時（CUI の外など）は断る
    r = await _call(_box(tmp_path, run_cmd_policy="allow_all"), "run_cmd", command="cat .git/config")
    assert r.is_error
    # 秘密の場所を cwd にはできない
    (tmp_path / ".git").mkdir()
    r = await _call(_box(tmp_path, run_cmd_policy="allow_all"), "run_cmd", command="ls", cwd=".git")
    assert r.is_error and "F300" in r.content


def test_default_policy_is_ask(tmp_path):
    s = Settings(tmp_path / "settings.json")
    assert s.get("tools.run_cmd.policy") == "ask" and s.get("tools.run_cmd.pass_env") == []


def test_old_saved_allow_all_becomes_ask_once(tmp_path):
    f = tmp_path / "settings.json"
    f.write_text(json.dumps({"schema_version": 1, "tools": {"run_cmd": {"policy": "allow_all"}}}), encoding="utf-8")
    s = Settings(f)
    assert s.get("tools.run_cmd.policy") == "ask"
    s.set("tools.run_cmd.policy", "allow_all")  # 選び直したら、そのまま残る
    assert Settings(f).get("tools.run_cmd.policy") == "allow_all"


async def test_kernel_asks_by_default(kernel, paths):
    kernel.rooms.create_group("work", "作業部屋", ["nanakiba_iroha"], purpose="work")
    asked = []

    def listener(ev, data):
        if ev == "approval.request":
            asked.append(data)
            asyncio.get_running_loop().call_soon(kernel.resolve_approval, data["request_id"], False)

    kernel.subscribe(listener)
    mock.SCRIPT.extend([{"tool": "run_cmd", "args": {"command": "echo hi > out.txt"}}, "やめとく"])
    await kernel.post("work", "out.txt 作って")
    await kernel.wait("work")
    assert asked and asked[0]["command"] == "echo hi > out.txt"
    assert not (paths.workspace / "out.txt").exists()
