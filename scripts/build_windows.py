"""Windows 用の配布物を Linux または Windows から作る（署名なし）。標準ライブラリだけ。

    python scripts/build_windows.py                 # zip とインストーラーの両方
    python scripts/build_windows.py --no-installer  # zip だけ（makensis が無い時もこうなる）

要るもの:
    Linux クロスビルド: apt install mingw-w64 nsis && rustup target add x86_64-pc-windows-gnu
    Windows ネイティブ: Rust (x86_64-pc-windows-msvc) + Python 3.11+（makensis が無ければ zip のみ）
    ネット: api.nuget.org（Windows 用 Python）、pypi.org（依存の win_amd64 wheel）、crates.io、registry.npmjs.org（Monaco）

できるもの（dist/）:
    Tusk_ToxicLove-win64-setup.exe   インストーラー（ユーザーごと・管理者いらない。scripts/installer/ttl.nsi）
    Tusk_ToxicLove-win64.zip         置くだけ版。中身は下の4つだけ
      Tusk_ToxicLove/
        tusk-toxiclove.exe   GUI（Tauri の殻）。隣の ttl-core.exe でカーネルを立てる
        WebView2Loader.dll
        ttl-core.exe         単体 exe。Windows 用 Python ＋ ttl ＋ 依存 ＋ characters などを中に抱えていて、
                             初回だけ %LOCALAPPDATA%\\Tusk_ToxicLove\\core\\<ハッシュ> に展開する（scripts/ttl-core-launcher）
        はじめに.txt

PyInstaller はクロスビルドできないので使わない（Wine もこの環境では動かなかった）。
代わりに Rust のランチャーに core を zip で埋め込んで、自前で展開する。
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
import tomllib
import urllib.request
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PY_VERSION = "3.13.17"
PY_TAG = "313"
DEFAULT_TARGET = "x86_64-pc-windows-msvc" if os.name == "nt" else "x86_64-pc-windows-gnu"
TARGET = DEFAULT_TARGET
DIST = REPO / "dist"
APP = DIST / "Tusk_ToxicLove"
CACHE = DIST / "_cache"

README = """Tusk_ToxicLove（Windows 64bit・署名なし）

起動: tusk-toxiclove.exe をダブルクリック。カーネルは勝手に立ち上がって、閉じると止まる。
  「WindowsによってPCが保護されました」が出たら「詳細情報」→「実行」。
  初回だけ ttl-core.exe が中身を展開するので、少し待つ。
APIキー: 画面の設定から入れる。ターミナルなら ttl-core.exe setup --cli
ターミナルで使う: ttl-core.exe chat / ttl-core.exe serve など（ttl と同じ）
データ: %APPDATA%\\Tusk_ToxicLove（キャラ・ルーム・設定）、ドキュメント\\Tusk_ToxicLove\\workspace
展開物: %LOCALAPPDATA%\\Tusk_ToxicLove\\core（消しても次の起動で作り直す）
アンインストールしてもデータとワークスペースは残る。
"""


def run(*cmd: str, cwd: Path = REPO, env: dict[str, str] | None = None) -> None:
    print("$", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=cwd, check=True, env={**os.environ, **env} if env else None)


def fetch(url: str, dest: Path) -> Path:
    if not dest.exists():
        print("取得:", url, flush=True)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(url) as r:
            dest.write_bytes(r.read())
    return dest


def copytree(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"), dirs_exist_ok=True)


def python_runtime(core: Path) -> None:
    pkg = fetch(f"https://api.nuget.org/v3-flatcontainer/python/{PY_VERSION}/python.{PY_VERSION}.nupkg",
                CACHE / f"python.{PY_VERSION}.nupkg")
    out = core / "python"
    with zipfile.ZipFile(pkg) as z:
        for name in z.namelist():
            if not name.startswith("tools/") or name.endswith("/"):
                continue
            rel = name[len("tools/"):]
            if rel.split("/")[0] in ("include", "libs") or rel.startswith(("Lib/ensurepip/", "Lib/site-packages/")):
                continue
            target = out / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(name))


def python_deps(lib: Path) -> None:
    deps = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    run(sys.executable, "-m", "pip", "install", "--quiet", "--no-compile", "--target", str(lib),
        "--platform", "win_amd64", "--python-version", PY_VERSION.rsplit(".", 1)[0],
        "--implementation", "cp", "--abi", f"cp{PY_TAG}", "--only-binary=:all:", *deps)
    shutil.rmtree(lib / "bin", ignore_errors=True)  # Linux 用の起動スクリプトは要らない


def _msvc_env() -> dict[str, str]:
    """Windows で link.exe が PATH に無ければ Visual Studio BuildTools の vcvars64.bat を自動で取り込む。"""
    if os.name != "nt" or "msvc" not in TARGET or shutil.which("link.exe"):
        return {}
    candidates = [
        Path(r"C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars64.bat"),
        Path(r"C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars64.bat"),
        Path(r"C:\Program Files\Microsoft Visual Studio\2022\Professional\VC\Auxiliary\Build\vcvars64.bat"),
        Path(r"C:\Program Files\Microsoft Visual Studio\2022\Enterprise\VC\Auxiliary\Build\vcvars64.bat"),
    ]
    vcvars = next((p for p in candidates if p.is_file()), None)
    if vcvars is None:
        return {}
    out = subprocess.check_output(
        f'call "{vcvars}" >nul && set',
        shell=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    env: dict[str, str] = {}
    for line in out.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            if k:
                env[k] = v
    return env


def cargo(crate: Path, *extra: str, env: dict[str, str] | None = None) -> Path:
    merged = {**_msvc_env(), **(env or {})}
    run("cargo", "build", "--release", "--target", TARGET, *extra, cwd=crate, env=merged or None)
    return crate / "target" / TARGET / "release"


def stage_core(core: Path) -> None:
    """ttl-core.exe に埋め込む core/ を組む（paths.py は ttl の2つ上に characters などを探す）。"""
    shutil.rmtree(core, ignore_errors=True)
    lib = core / "lib"
    python_runtime(core)
    python_deps(lib)
    copytree(REPO / "backend" / "ttl", lib / "ttl")
    for name in ("characters", "talk_screens", "import_kits"):
        copytree(REPO / name, core / name)
    copytree(REPO / "gui" / "mock", core / "gui" / "mock")
    if sys.version_info[:2] == tuple(int(x) for x in PY_VERSION.split(".")[:2]):
        # 同じ 3.x なら .pyc は OS に依らない。展開先は書き換わらないので中身のハッシュで確かめる形にしない
        run(sys.executable, "-m", "compileall", "-q", "-j0", "--invalidation-mode", "unchecked-hash", str(lib))


def pack(src: Path, dest: Path, prefix: str = "", fixed_date: bool = True) -> bytes:
    """フォルダを zip に。日付を固定すると、中身が同じなら同じバイト列（＝同じハッシュ）になる。"""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p in sorted(src.rglob("*")):
            if p.is_dir():
                continue
            info = zipfile.ZipInfo(prefix + p.relative_to(src).as_posix(), date_time=(2020, 1, 1, 0, 0, 0) if fixed_date else time.localtime(p.stat().st_mtime)[:6])
            info.external_attr = (p.stat().st_mode & 0o777 | 0o100000) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, p.read_bytes(), compresslevel=9)
    dest.write_bytes(buf.getvalue())
    return buf.getvalue()


def installer(version: str, appdir: Path) -> Path | None:
    """appdir（今回ステージしたばかりのフォルダ）からインストーラーを作る。dist/Tusk_ToxicLove の古い中身は使わない。"""
    makensis = shutil.which("makensis")
    if not makensis:
        print("makensis が無いのでインストーラーは作らない（apt install nsis）")
        return None
    out = DIST / "Tusk_ToxicLove-win64-setup.exe"
    run(makensis, "-V2", "-INPUTCHARSET", "UTF8", f"-DVERSION={version}", f"-DAPPDIR={appdir}",
        f"-DICON={REPO / 'src-tauri' / 'icons' / 'icon.ico'}", f"-DOUTFILE={out}",
        str(REPO / "scripts" / "installer" / "ttl.nsi"))
    return out


def main() -> int:
    global TARGET
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--no-installer", action="store_true", help="zip だけ作る")
    ap.add_argument("--target", default=DEFAULT_TARGET, help=f"Rust ターゲット（既定: {DEFAULT_TARGET}）")
    opts = ap.parse_args()
    TARGET = opts.target
    version = json.loads((REPO / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))["version"]

    core = DIST / "_core"
    stage_core(core)
    payload = DIST / "_cache" / "core-payload.zip"
    payload.parent.mkdir(parents=True, exist_ok=True)
    payload_id = hashlib.sha256(pack(core, payload)).hexdigest()[:16]
    print(f"core: {payload.stat().st_size / 1e6:.1f} MB（{payload_id}）", flush=True)

    stage_app = DIST / "_stage" / APP.name
    shutil.rmtree(stage_app, ignore_errors=True)
    stage_app.mkdir(parents=True, exist_ok=True)
    if not (REPO / "src" / "vendor" / "monaco" / "vs").is_dir():
        run(sys.executable, "scripts/fetch_monaco.py")
    # 既存の Monaco 展開先からも日本語・英語以外の nls.messages.*.js を整理して配布サイズを抑える
    monaco_vs = REPO / "src" / "vendor" / "monaco" / "vs"
    if monaco_vs.is_dir():
        for nls in monaco_vs.glob("nls.messages.*.js"):
            if nls.name != "nls.messages.ja.js":
                nls.unlink(missing_ok=True)
    gui = cargo(REPO / "src-tauri", "--features", "tauri/custom-protocol")
    shutil.copy2(gui / "tusk-toxiclove.exe", stage_app)
    wv2 = gui / "WebView2Loader.dll"
    if not wv2.is_file():
        wv2 = next((p for p in gui.glob("build/webview2-com-sys-*/out/x64/WebView2Loader.dll") if p.is_file()), wv2)
    if wv2.is_file():
        shutil.copy2(wv2, stage_app)
    launcher = cargo(REPO / "scripts" / "ttl-core-launcher",
                     env={"TTL_CORE_PAYLOAD": str(payload), "TTL_CORE_PAYLOAD_ID": payload_id})
    shutil.copy2(launcher / "ttl-core.exe", stage_app)
    (stage_app / "はじめに.txt").write_text(README.replace("\n", "\r\n"), encoding="utf-8-sig")

    zpath = DIST / "Tusk_ToxicLove-win64.zip"
    pack(stage_app, zpath, prefix=APP.name + "/", fixed_date=False)
    print(f"できた: {zpath}（{zpath.stat().st_size / 1e6:.1f} MB）")

    # インストーラーは今回ステージした中身から作る（dist/Tusk_ToxicLove がロックされていても古いバイナリを混ぜない）
    if not opts.no_installer and (setup := installer(version, stage_app)):
        print(f"できた: {setup}（{setup.stat().st_size / 1e6:.1f} MB）")
    # 既存の dist/Tusk_ToxicLove が起動中でロックされていなければ直接更新する。更新できなければ失敗で終わる
    shutil.rmtree(APP, ignore_errors=True)
    if APP.exists():
        print(f"失敗: {APP} が使用中（起動中）で更新できなかった。中身は古いまま（一部だけ消えている場合もある）。"
              f"閉じてからやり直すか、zip / {stage_app} を使って。", file=sys.stderr)
        return 1
    shutil.copytree(stage_app, APP)
    return 0


if __name__ == "__main__":
    sys.exit(main())
