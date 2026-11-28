import json
from pathlib import Path

import pytest

from ttl.adapters import mock
from ttl.paths import Paths
from ttl.settings import Settings

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _testclient_host(monkeypatch):
    """TestClient は Host: testserver で来るので、テストの間だけ通す（guard.py の規則はそれ以外そのまま）。"""
    from ttl import guard

    monkeypatch.setattr(guard, "LOOPBACK_HOSTS", guard.LOOPBACK_HOSTS | {"testserver"})


@pytest.fixture(autouse=True)
def _no_real_embeddings(monkeypatch):
    """クラウドの GEMINI_API_KEY で本物の埋め込み API を叩かないように、カーネルの意味検索は既定で切る。

    意味検索のテストは test_semantic.py で偽の埋め込みを差し込む。
    """
    from ttl import kernel as kernel_mod

    monkeypatch.setattr(kernel_mod, "make_embedder", lambda cfg, cache_dir=None: (None, None, "off"))


class FakeOSBackend:
    """本物の schtasks / notify-send を叩かないように、OS の通知はここに記録だけする。"""

    name = "fake"
    can_schedule = True

    def __init__(self):
        self.scheduled: dict[str, tuple[float, list[str], dict]] = {}
        self.shown: list[tuple[str, str, object]] = []
        self.fail_schedule = False
        self.fail_show = False

    def schedule(self, rid, at, runner, env):
        if self.fail_schedule:
            raise RuntimeError("boom")
        self.scheduled[rid] = (at, runner, env)

    def unschedule(self, rid):
        self.scheduled.pop(rid, None)

    def show(self, title, body, icon):
        if self.fail_show:
            raise RuntimeError("boom")
        self.shown.append((title, body, icon))


@pytest.fixture(autouse=True)
def os_backend(monkeypatch):
    from ttl import os_notify

    fake = FakeOSBackend()
    monkeypatch.setattr(os_notify, "detect", lambda: fake)
    return fake


@pytest.fixture
def paths(tmp_path, monkeypatch):
    monkeypatch.setenv("TTL_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("TTL_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("TTL_TEMPLATES", str(REPO / "characters"))
    p = Paths.resolve()
    p.ensure()
    return p


@pytest.fixture
def kernel(paths):
    """全キャラを mock アダプタで動かすカーネル。"""
    from ttl import characters as chars_mod
    from ttl.kernel import Kernel

    s = Settings(paths.settings_file)
    s.set("adapters.enabled", ["mock", "gemini", "anthropic"])
    chars_mod.install_templates(paths.templates, paths.characters)
    for cid in ("nanakiba_iroha", "claude"):
        f = paths.characters / cid / "character.json"
        meta = json.loads(f.read_text(encoding="utf-8"))
        meta["provider"]["adapter"] = "mock"
        f.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    mock.SCRIPT.clear()
    mock.DELAY = 0.0
    k = Kernel(paths, s)
    yield k
    mock.SCRIPT.clear()


def surface_records(paths):
    if not paths.surface_log.exists():
        return []
    return [json.loads(l) for l in paths.surface_log.read_text(encoding="utf-8").splitlines() if l.strip()]


@pytest.fixture(autouse=True)
def _short_approval_timeout(monkeypatch):
    """ワークスペースの外は聞くようになった（permissions.py）。答える画面がいないテストで5分待たないよう、確認の時間切れを短くする。"""
    from ttl import settings as settings_mod

    monkeypatch.setitem(settings_mod.DEFAULTS["tools"]["run_cmd"], "ask_timeout_sec", 0.3)
