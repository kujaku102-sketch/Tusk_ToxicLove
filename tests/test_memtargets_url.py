"""記憶の同期先を URL で指定（GitHub リポ／Drive フォルダ）＋紐づける前の確認（memory.target_check）。"""

import hashlib

import pytest

from ttl import errors, gdrive_native, memtargets

from test_memtargets import FakeGitHub, make_char


# ---------------------------------------------------------------- URL の読み取り

@pytest.mark.parametrize("url,want", [
    ("https://github.com/me/Nanakiba-Tasko", {"provider": "github", "repo": "me/Nanakiba-Tasko"}),
    ("https://github.com/me/Nanakiba-Tasko.git", {"provider": "github", "repo": "me/Nanakiba-Tasko"}),
    ("https://github.com/me/home/tree/ttl-mem", {"provider": "github", "repo": "me/home", "branch": "ttl-mem"}),
    ("https://github.com/me/home?tab=readme", {"provider": "github", "repo": "me/home"}),
    ("me/home", {"provider": "github", "repo": "me/home"}),
    ("https://drive.google.com/drive/folders/1AbCdEfGhIjKlMn_op-Q", {"provider": "gdrive", "folder_id": "1AbCdEfGhIjKlMn_op-Q"}),
    ("https://drive.google.com/drive/u/1/folders/1AbCdEfGhIjKlMn?usp=sharing", {"provider": "gdrive", "folder_id": "1AbCdEfGhIjKlMn"}),
    ("https://drive.google.com/open?id=1AbCdEfGhIjKlMn", {"provider": "gdrive", "folder_id": "1AbCdEfGhIjKlMn"}),
    ("G:\\マイドライブ\\TTL", {"provider": "drive", "path": "G:\\マイドライブ\\TTL"}),
    ("/mnt/drive/TTL", {"provider": "drive", "path": "/mnt/drive/TTL"}),
])
def test_parse_url(url, want):
    assert memtargets.parse_url(url) == want


@pytest.mark.parametrize("url", ["", "https://example.com/x", "https://gitlab.com/a/b", "hello"])
def test_parse_url_rejects(url):
    with pytest.raises(errors.TTLError) as ei:
        memtargets.parse_url(url)
    assert ei.value.code == "F623"


def test_normalize_url_and_distribution_repo(tmp_path):
    t = memtargets.normalize({"url": "https://github.com/me/home/tree/dev"}, tmp_path)
    assert t == {"provider": "github", "repo": "me/home", "branch": "dev"}
    with pytest.raises(errors.TTLError) as ei:
        memtargets.normalize({"url": "https://github.com/me/Tusk_ToxicLove"}, tmp_path)
    assert "distribution_repo" in ei.value.reason
    g = memtargets.normalize({"url": "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMn"}, tmp_path)
    assert g == {"provider": "gdrive", "folder_id": "1AbCdEfGhIjKlMn"}
    assert memtargets.url_of(g) == "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMn"


# ---------------------------------------------------------------- Drive フォルダ（API）

class FakeDrive:
    """GDriveRestClient の代わり（フォルダの読み書きで使う所だけ）。"""

    FOLDER = gdrive_native.FOLDER_MIME

    def __init__(self, root="ROOTFOLDER01", name="TTL記憶"):
        self.items = {root: {"id": root, "name": name, "mimeType": self.FOLDER, "parent": None}}
        self.data = {}
        self.n = 0

    def get_meta(self, fid):
        if fid not in self.items:
            raise RuntimeError("gdrive_http_404:not found")
        return dict(self.items[fid])

    def list_children(self, fid):
        out = []
        for it in self.items.values():
            if it["parent"] == fid:
                row = {k: it[k] for k in ("id", "name", "mimeType")}
                if it["mimeType"] != self.FOLDER:
                    row["md5Checksum"] = hashlib.md5(self.data[it["id"]]).hexdigest()
                out.append(row)
        return out

    def read_bytes(self, fid):
        return self.data[fid]

    def create(self, name, parent, *, folder=False, text=None):
        self.n += 1
        fid = f"id{self.n:04d}xxxxxx"
        self.items[fid] = {"id": fid, "name": name, "mimeType": self.FOLDER if folder else "text/plain", "parent": parent}
        if not folder:
            self.data[fid] = (text or "").encode("utf-8")
        return fid

    def write_text(self, fid, mime, text):
        self.data[fid] = text.encode("utf-8")

    def path_of(self, fid):
        parts = []
        while self.items[fid]["parent"] is not None:
            parts.append(self.items[fid]["name"])
            fid = self.items[fid]["parent"]
        return "/".join(reversed(parts))

    def files(self):
        return {self.path_of(f): b for f, b in self.data.items()}


GD = {"provider": "gdrive", "folder_id": "ROOTFOLDER01"}


def test_drive_folder_two_pcs(tmp_path):
    drive = FakeDrive()
    pc1 = make_char(tmp_path / "pc1")
    pc2 = make_char(tmp_path / "pc2", diary="# 日記\n\n## 11/27\n別のPC\n")
    res = memtargets.sync_character(tmp_path, pc1, target=GD, gdrive_client=drive, runtime=tmp_path / "rt1")
    assert res["result"] == "pushed"
    f = drive.files()
    assert "nanakiba_tasko/long_term_memory/diary_log.md" in f
    assert not any("sessions" in k for k in f)
    # 2回目は変わってなければ何もしない（md5 で比べて読まない）
    assert memtargets.sync_character(tmp_path, pc1, target=GD, gdrive_client=drive,
                                     runtime=tmp_path / "rt1")["result"] == "up_to_date"
    memtargets.sync_character(tmp_path, pc2, target=GD, gdrive_client=drive, runtime=tmp_path / "rt2")
    diary = (pc2 / "long_term_memory" / "diary_log.md").read_text(encoding="utf-8")
    assert "最初の日" in diary and "別のPC" in diary
    # 同じ名前のフォルダを作り増やさない
    names = [it["name"] for it in drive.items.values() if it["mimeType"] == drive.FOLDER]
    assert names.count("nanakiba_tasko") == 1 and names.count("long_term_memory") == 1


def test_drive_folder_missing_and_not_folder(tmp_path):
    drive = FakeDrive()
    with pytest.raises(errors.TTLError) as ei:
        memtargets.make_store({"provider": "gdrive", "folder_id": "NOPE_NOPE_1"}, "", gdrive_client=drive).check()
    assert ei.value.code == "F623" and "drive_folder_not_found" in ei.value.reason
    fid = drive.create("a.md", "ROOTFOLDER01", text="x")
    with pytest.raises(errors.TTLError) as ei:
        memtargets.make_store({"provider": "gdrive", "folder_id": fid}, "", gdrive_client=drive).check()
    assert ei.value.reason == "not_a_folder"


def test_drive_folder_without_token(tmp_path, monkeypatch):
    monkeypatch.setenv("TTL_GDRIVE_CREDENTIALS_DIR", str(tmp_path / "nocreds"))
    monkeypatch.delenv("TTL_GDRIVE_TOKEN", raising=False)
    with pytest.raises(errors.TTLError) as ei:
        memtargets.make_store(GD, "").check()
    assert ei.value.reason == "gdrive_token_not_found"


# ---------------------------------------------------------------- 紐づける前の確認

def test_preview_counts_remote_memory_and_saves_nothing(tmp_path):
    make_char(tmp_path)
    gh = FakeGitHub(files={"README.md": b"#", "long_term_memory/diary_log.md": "# 日記\n".encode()})
    out = memtargets.preview(tmp_path, "character", "nanakiba_tasko",
                             {"url": "https://github.com/me/Nanakiba-Tasko"}, api=gh)
    assert out["target"] == {"provider": "github", "repo": "me/Nanakiba-Tasko", "branch": "main"}
    assert out["files"] == 1 and out["url"] == "https://github.com/me/Nanakiba-Tasko"
    assert not memtargets.config_path(tmp_path).exists()  # まだ保存しない
    with pytest.raises(errors.TTLError) as ei:
        memtargets.preview(tmp_path, "character", "nanakiba_tasko",
                           {"url": "https://github.com/me/x"}, api=FakeGitHub(private=False))
    assert ei.value.reason == "remote_is_public"


def test_preview_drive_folder_gets_name_and_replaces(tmp_path):
    ud = tmp_path / "ud"
    memtargets.set_target(ud, "group", "lab", {"provider": "drive", "path": str(tmp_path / "old")})
    out = memtargets.preview(ud, "group", "lab",
                             {"url": "https://drive.google.com/drive/folders/ROOTFOLDER01"}, gdrive_client=FakeDrive())
    assert out["target"]["name"] == "TTL記憶" and out["label"] == "TTL記憶" and out["files"] == 0
    assert out["replaces"] == str(tmp_path / "old")


async def test_target_check_command(kernel, tmp_path):
    from ttl.server import dispatch

    drive = tmp_path / "Drive"
    drive.mkdir()
    chk = await dispatch(kernel, "memory.target_check", {"scope": "character", "id": "nanakiba_iroha", "url": str(drive)})
    assert chk["target"] == {"provider": "drive", "path": str(drive)} and chk["files"] == 0
    st = await dispatch(kernel, "memory.status", {})
    assert {c["character_id"]: c["target"] for c in st["chars"]}["nanakiba_iroha"] is None  # 確認だけでは紐づかない
    bad = await dispatch(kernel, "memory.target_check", {"scope": "character", "id": "nanakiba_iroha", "url": "hello"})
    assert bad["error"] == "bad_url"
    res = await dispatch(kernel, "memory.target", {"scope": "character", "id": "nanakiba_iroha", "target": chk["target"]})
    assert res["result"]["result"] == "pushed"


def test_switch_from_docs_mappings_to_folder_url(tmp_path):
    (tmp_path / "memory_sync.json").write_text(
        '{"characters": {"nanakiba_tasko": {"provider": "gdrive", "token_path": "~/t.json",'
        ' "mappings": [{"file_id": "abc", "local_path": "long_term_memory/diary_log.md"}]}}}', encoding="utf-8")
    t = memtargets.set_target(tmp_path, "character", "nanakiba_tasko",
                              {"url": "https://drive.google.com/drive/folders/1AbCdEfGhIjKlMn"})
    assert "mappings" not in t and memtargets.is_folder_gdrive(t) and t["token_path"] == "~/t.json"


def test_renamed_drive_folder_keeps_base(tmp_path):
    a = {"provider": "gdrive", "folder_id": "ROOTFOLDER01", "name": "古い名前"}
    b = {**a, "name": "新しい名前"}
    memtargets.save_base(tmp_path, "character", "x", a, {"f.md": "h"})
    assert memtargets.load_base(tmp_path, "character", "x", b) == {"f.md": "h"}


def test_persona_sync_follows_drive_folder_memory_target(tmp_path):
    memtargets.set_target(tmp_path, "character", "nanakiba_tasko", dict(GD))
    t, is_dist = memtargets._persona_effective_target(tmp_path, "nanakiba_tasko", {"mode": "pull"})
    assert t is not None and t["folder_id"] == "ROOTFOLDER01" and not is_dist
