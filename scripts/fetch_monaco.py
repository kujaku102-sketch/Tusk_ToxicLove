"""Monaco（monaco-editor 0.52.2 の min/vs）を取ってきて置く。標準ライブラリだけ。

    python scripts/fetch_monaco.py                 # src/vendor/monaco/vs（Tauri の殻に同梱する。git には入れない）
    python scripts/fetch_monaco.py --dest DIR      # 例: ユーザーデータの vendor/monaco（ttl serve が /vendor/monaco で配る）

置かなくても画面は動く（ttl-core の手元 → 同梱 → CDN → 素のテキスト欄の順で探す）。ネットなしで使いたい時や配布物を作る時に使う。
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import shutil
import sys
import tarfile
import urllib.request
from pathlib import Path

VERSION = "0.52.2"
URL = f"https://registry.npmjs.org/monaco-editor/-/monaco-editor-{VERSION}.tgz"
# npm レジストリの dist.integrity と同じ値。中身が違えば置かない
INTEGRITY = "sha512-GEQWEZmfkOGLdd3XK8ryrfWz3AIP8YymVXiPHEdewrUq7mh0qrKrfHLNCXcbB6sTnMLnOZ3ztSiKcciFUkIJwQ=="
PREFIX = "package/min/vs/"
REPO = Path(__file__).resolve().parents[1]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dest", type=Path, default=REPO / "src" / "vendor" / "monaco",
                    help="置き場（中に vs/ を作る）")
    args = ap.parse_args()
    dest: Path = args.dest.resolve()

    print(f"取得: {URL}")
    with urllib.request.urlopen(URL, timeout=60) as r:
        data = r.read()
    got = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
    if got != INTEGRITY:
        print(f"中身が違う（{got}）。置かずに終わる", file=sys.stderr)
        return 1

    vs = dest / "vs"
    if vs.exists():
        shutil.rmtree(vs)
    count = 0
    skipped_nls = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar.getmembers():
            if not m.isfile() or not m.name.startswith(PREFIX):
                continue
            rel = Path(m.name[len(PREFIX):])
            if rel.is_absolute() or ".." in rel.parts:
                continue
            # 日本語・英語以外のローカライズバンドルは配布サイズ削減のため除外
            if rel.name.startswith("nls.messages.") and rel.name != "nls.messages.ja.js":
                skipped_nls += 1
                continue
            out = vs / rel
            out.parent.mkdir(parents=True, exist_ok=True)
            with tar.extractfile(m) as src, open(out, "wb") as dst:
                shutil.copyfileobj(src, dst)
            count += 1
    print(f"置いた: {vs}（{count} ファイル、不要ロケール {skipped_nls} 件除外）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
