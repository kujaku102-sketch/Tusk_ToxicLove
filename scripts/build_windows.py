"""Windows 用の配布 zip を Linux から作る（署名なし・インストーラーなし）。標準ライブラリだけ。

    python scripts/build_windows.py            # dist/Tusk_ToxicLove-win64.zip

要るもの（Ubuntu の例）:
    apt install mingw-w64
    rustup target add x86_64-pc-windows-gnu
    ネット: api.nuget.org（Windows 用 Python）、pypi.org（依存の win_amd64 wheel）、registry.npmjs.org（Monaco）

できあがりの形:
    Tusk_ToxicLove/
      tusk-toxiclove.exe   GUI（Tauri の殻）。隣の core/ でカーネルを立てる
      WebView2Loader.dll
      ttl-core.exe         CUI 用（`ttl-core chat` など）。core/ の Python で `python -m ttl` を呼ぶだけ
      core/python/         Windows 用 Python（nuget の python パッケージ）
      core/lib/            ttl 本体と依存
      core/characters/ core/talk_screens/ core/gui/mock/   配布物（paths.py が ttl の2つ上を見る）

PyInstaller はクロスビルドできないので使わない（Wine もこの環境では動かなかった）。
"""

from __future__ import annotations

import io
import shutil
import subprocess
import sys
import tomllib
import urllib.request
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PY_VERSION = "3.13.17"
PY_TAG = "313"
TARGET = "x86_64-pc-windows-gnu"
DIST = REPO / "dist"
APP = DIST / "Tusk_ToxicLove"
CACHE = DIST / "_cache"

README = """Tusk_ToxicLove（Windows 64bit・署名なし）

起動: tusk-toxiclove.exe をダブルクリック。カーネルは勝手に立ち上がって、閉じると止まる。
  「WindowsによってPCが保護されました」が出たら「詳細情報」→「実行」。
APIキー: 画面の設定から入れる。ターミナルなら ttl-core.exe setup --cli
ターミナルで使う: ttl-core.exe chat / ttl-core.exe serve など（ttl と同じ）
データ: %APPDATA%\\Tusk_ToxicLove（キャラ・ルーム・設定）、ドキュメント\\Tusk_ToxicLove\\workspace
フォルダは丸ごと置いておく（core\\ を消すと動かない）。
"""


def run(*cmd: str, cwd: Path = REPO) -> None:
    print("$", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=cwd, check=True)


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


def cargo(crate: Path, *extra: str) -> Path:
    run("cargo", "build", "--release", "--target", TARGET, *extra, cwd=crate)
    return crate / "target" / TARGET / "release"


def main() -> int:
    shutil.rmtree(APP, ignore_errors=True)
    core = APP / "core"
    lib = core / "lib"
    python_runtime(core)
    python_deps(lib)
    copytree(REPO / "backend" / "ttl", lib / "ttl")
    copytree(REPO / "characters", core / "characters")
    copytree(REPO / "talk_screens", core / "talk_screens")
    copytree(REPO / "gui" / "mock", core / "gui" / "mock")

    if not (REPO / "src" / "vendor" / "monaco" / "vs").is_dir():
        run(sys.executable, "scripts/fetch_monaco.py")
    gui = cargo(REPO / "src-tauri", "--features", "tauri/custom-protocol")
    shutil.copy2(gui / "tusk-toxiclove.exe", APP)
    shutil.copy2(gui / "WebView2Loader.dll", APP)
    launcher = cargo(REPO / "scripts" / "ttl-core-launcher")
    shutil.copy2(launcher / "ttl-core.exe", APP)
    (APP / "はじめに.txt").write_text(README.replace("\n", "\r\n"), encoding="utf-8-sig")

    zpath = DIST / "Tusk_ToxicLove-win64.zip"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for p in sorted(APP.rglob("*")):
            z.write(p, p.relative_to(DIST).as_posix())
    zpath.write_bytes(buf.getvalue())
    print(f"できた: {zpath}（{zpath.stat().st_size / 1e6:.1f} MB）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
