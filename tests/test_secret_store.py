"""資格情報ストア（secret_store）と、Drive の鍵をストアから使う経路（gdrive_native）のテスト。"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

import pytest

from ttl import gdrive_native, secret_store


@pytest.fixture
def fake_store(monkeypatch):
    box: dict[str, str] = {}
    monkeypatch.setattr(secret_store, "write", lambda n, v: box.__setitem__(n, v))
    monkeypatch.setattr(secret_store, "read", lambda n: box.get(n))
    monkeypatch.setattr(secret_store, "delete", lambda n: box.pop(n, None) is not None)
    return box


@pytest.mark.skipif(sys.platform != "win32", reason="Windows の資格情報マネージャー")
def test_windows_credential_round_trip():
    name = f"test/{uuid.uuid4().hex}"
    try:
        secret_store.write(name, '{"refresh_token":"r","日本語":"ok"}')
        assert json.loads(secret_store.read(name))["日本語"] == "ok"
        secret_store.write(name, "second")
        assert secret_store.read(name) == "second"
    finally:
        assert secret_store.delete(name) is True
    assert secret_store.read(name) is None
    assert secret_store.delete(name) is False


def test_store_keeps_no_access_token(fake_store):
    gdrive_native.save_stored("gdrive/default", {
        "refresh_token": "R", "client_id": "C", "client_secret": "S", "token": "ACCESS", "expiry": "x"})
    kept = json.loads(fake_store["gdrive/default"])
    assert kept == {"refresh_token": "R", "client_id": "C", "client_secret": "S"}
    with pytest.raises(ValueError):
        gdrive_native.save_stored("gdrive/default", {"client_id": "C"})


def test_target_uses_store_when_no_file(fake_store, tmp_path: Path):
    target = {"provider": "gdrive", "mappings": [{"file_id": "f", "local_path": "a.md"}]}
    assert gdrive_native.can_sync_native(target) is False
    gdrive_native.save_stored("gdrive/default", {"refresh_token": "R", "client_id": "C", "client_secret": "S"})
    assert gdrive_native.can_sync_native(target) is True
    cli = gdrive_native.client_for_target(target)
    assert cli.token_path is None and cli._cred["refresh_token"] == "R"
    # token_store で別の鍵を指す
    assert gdrive_native.can_sync_native({**target, "token_store": "other"}) is False


def test_file_wins_over_store(fake_store, tmp_path: Path):
    tok = tmp_path / "token.json"
    tok.write_text(json.dumps({"refresh_token": "FILE", "client_id": "C", "client_secret": "S"}), encoding="utf-8")
    gdrive_native.save_stored("gdrive/default", {"refresh_token": "STORE", "client_id": "C", "client_secret": "S"})
    cli = gdrive_native.client_for_target({"provider": "gdrive", "token_path": str(tok)})
    assert cli._cred["refresh_token"] == "FILE"


def test_refresh_writes_back_only_rotated_token(fake_store):
    def opener(req, timeout):
        return json.dumps({"access_token": "A2", "expires_in": 3600, "refresh_token": "R2"}).encode()

    saved: list[dict] = []
    cli = gdrive_native.GDriveRestClient(
        cred={"refresh_token": "R1", "client_id": "C", "client_secret": "S"},
        save=lambda c: saved.append(dict(c)), opener=opener)
    assert cli._access_token() == "A2"
    assert saved and saved[0]["refresh_token"] == "R2"
