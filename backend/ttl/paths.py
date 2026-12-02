"""置き場の解決（docs/spec/01_process_and_kernel.md §4）。

* ユーザーデータ：育ったキャラ・ルーム・設定・runtime
* ワークスペース：チャットで作った物。Tools のファイル操作はここだけ
* 配布物：templates（初期キャラ）

開発・テスト用に環境変数 TTL_HOME / TTL_WORKSPACE / TTL_TEMPLATES で上書きできる。
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

APP_NAME = "Tusk_ToxicLove"


# 前に配ったトーク画面の中身（sha256）。手つかずなら新しい配布物に入れ替える
SHIPPED_TALK_SCREENS = {
    "edb6a5f8a08942c52a3926c687bcc78ec4c2a54a3b91fdccf6d450ece6ece412",  # vanilla（灰青、2026-11-19 まで）
}


def _sha256(p: Path) -> str:
    import hashlib

    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return ""


def _default_user_data() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / APP_NAME


def _default_workspace() -> Path:
    return Path.home() / "Documents" / APP_NAME / "workspace"


def _default_templates() -> Path:
    # 開発時はリポジトリの characters/。exe 化した時は同梱先（PyInstaller の _MEIPASS）。
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        return Path(bundle) / "templates" / "characters"
    return Path(__file__).resolve().parents[2] / "characters"


def _default_gui() -> Path:
    # 仮 GUI（gui/mock/）。exe 化した時は同梱先。本番 GUI は Tauri の殻に載せる
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        return Path(bundle) / "gui" / "mock"
    return Path(__file__).resolve().parents[2] / "gui" / "mock"


def default_import_kits() -> Path:
    # 取り込み用の雛形につける説明書（import_kits/<種類>/*.md）
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        return Path(bundle) / "templates" / "import_kits"
    return Path(__file__).resolve().parents[2] / "import_kits"


def _default_talk_screens() -> Path:
    # 配布するトーク画面（vanilla.css と初期キャラ分）。docs/spec/09
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        return Path(bundle) / "templates" / "talk_screens"
    return Path(__file__).resolve().parents[2] / "talk_screens"


@dataclass(frozen=True)
class Paths:
    user_data: Path
    workspace: Path
    templates: Path

    @classmethod
    def resolve(cls) -> "Paths":
        return cls(
            user_data=Path(os.environ.get("TTL_HOME") or _default_user_data()),
            workspace=Path(os.environ.get("TTL_WORKSPACE") or _default_workspace()),
            templates=Path(os.environ.get("TTL_TEMPLATES") or _default_templates()),
        )

    @property
    def characters(self) -> Path:
        return self.user_data / "characters"

    @property
    def rooms(self) -> Path:
        return self.user_data / "rooms"

    @property
    def runtime(self) -> Path:
        return self.user_data / "runtime"

    @property
    def settings_file(self) -> Path:
        return self.user_data / "settings.json"

    @property
    def surface_log(self) -> Path:
        return self.runtime / "surface_speech_stream.jsonl"

    @property
    def issue_log(self) -> Path:
        return self.runtime / "issues.log"

    @property
    def cache_log(self) -> Path:
        """文脈キャッシュの効き目（作成・使い回し・応答ごとのキャッシュ済みトークン数）。ttl cache で読む。"""
        return self.runtime / "cache.jsonl"

    @property
    def corpus_dir(self) -> Path:
        """ファインチューニング用の追記専用（Append-Only）月別 JSONL コーパス置き場（完全ローカル専用）。"""
        return self.runtime / "corpus"

    @property
    def port_file(self) -> Path:
        return self.runtime / "core.port"

    @property
    def token_file(self) -> Path:
        return self.runtime / "core.token"

    @property
    def gui(self) -> Path:
        """ttl serve が / で配る仮 GUI の置き場（TTL_GUI で上書き）。"""
        return Path(os.environ.get("TTL_GUI") or _default_gui())

    @property
    def monaco(self) -> Path:
        """Monaco を手元に置く時の場所（中に vs/loader.js）。無ければ GUI は CDN から読む。"""
        return Path(os.environ.get("TTL_MONACO_DIR") or (self.user_data / "vendor" / "monaco"))

    @property
    def talk_screens(self) -> Path:
        """トーク画面（CSS 変数だけの .css）の置き場。ユーザーが編集・追加する（docs/spec/09）。"""
        return self.user_data / "talk_screens"

    @property
    def extensions(self) -> Path:
        """拡張機能の宣言（extensions/<id>/extension.json）の置き場（docs/spec/06 §3）。"""
        return self.user_data / "extensions"

    @property
    def ui_icons(self) -> Path:
        """画面のアイコンの差し替え（ui_icons/<名前>.svg）。同じ名前の組み込みより先に使う。"""
        return self.user_data / "ui_icons"

    @property
    def talk_screen_templates(self) -> Path:
        return _default_talk_screens()

    def ensure(self) -> None:
        """インストール時（初回起動時）にワークスペースとユーザーデータを作る [C6]。"""
        for p in (self.user_data, self.characters, self.rooms, self.runtime, self.workspace, self.talk_screens,
                  self.extensions, self.ui_icons):
            p.mkdir(parents=True, exist_ok=True)
        # 配布するトーク画面は、無い時か、前に配ったまま手つかずの時だけ置く（ユーザーが編集したものは上書きしない）
        if self.talk_screen_templates.is_dir():
            for src in self.talk_screen_templates.glob("*.css"):
                dst = self.talk_screens / src.name
                if not dst.exists() or _sha256(dst) in SHIPPED_TALK_SCREENS:
                    data = src.read_bytes()
                    if not dst.exists() or dst.read_bytes() != data:
                        dst.write_bytes(data)
