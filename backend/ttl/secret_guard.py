"""API キーと秘密ファイルを AI のツールから守る。

* ファイル：ワークスペースの中でも .env・.git・secrets などは読み書きさせない（F300、記録は M303）。
  並びは Tusk_core の config/policy-profile.json（denied_segments / denied_suffixes / denied_names）に合わせ、
  .env.local のような .env の派生も足した（.env.example などの見本は通す）。
* 環境変数：run_cmd の子プロセスには、キー・トークン・パスワードらしい名前の変数を渡さない。
  `echo %GEMINI_API_KEY%` で会話とログにキーが出るのを止める。どうしても渡したい名前は
  settings の tools.run_cmd.pass_env に書く。
* 出力：それでもツールの結果にキーの値が混ざったら伏せ字にする（M304）。

GUI のエディタ（server.py）や添付（ユーザーが自分で選ぶもの）は対象にしない。止めるのは AI が呼ぶツールだけ。
"""

from __future__ import annotations

import os
import re
from pathlib import PurePath
from typing import Iterable, Mapping, Optional

# Tusk_core config/policy-profile.json と同じ
DENIED_SEGMENTS = {".git", ".env", "secrets", "credentials", "truststore", "__pycache__"}
DENIED_SUFFIXES = {".pem", ".pfx", ".p12", ".key"}
DENIED_NAMES = {"token.json", "credentials.json", "developer.key.json", "id_rsa", "id_ed25519"}
# TTL で足した分：.env の派生（.env.local / .env.production など）。見本だけは通す
ENV_SAMPLE_SUFFIXES = {".example", ".sample", ".template", ".dist"}

# 名前を _ と数字の切れ目で割って、どれかの語がこれなら秘密とみなす（GITHUB_TOKEN、AWS_SECRET_ACCESS_KEY など）
SECRET_ENV_WORDS = {"KEY", "APIKEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD", "CREDENTIAL", "CREDENTIALS",
                    "PRIVATE", "AUTH"}
# 語の判定に当たっても渡すもの（切ると普段のコマンドが動かなくなる）
SAFE_ENV_NAMES = {"SSH_AUTH_SOCK", "TTL_KEYS_FILE_BACKEND"}
REDACTED = "[伏せ字]"
MIN_REDACT_LEN = 8


def denied_reason(path: str | PurePath) -> Optional[str]:
    """秘密の場所なら理由（当たった部分）を返す。大文字小文字は見ない（Windows に合わせる）。"""
    parts = [p.lower() for p in PurePath(str(path).replace("\\", "/")).parts if p not in ("/", "")]
    for part in parts:
        if part in DENIED_SEGMENTS:
            return part
        if part.startswith(".env.") and PurePath(part).suffix not in ENV_SAMPLE_SUFFIXES:
            return part
    if parts:
        name = parts[-1]
        if name in DENIED_NAMES:
            return name
        suffix = PurePath(name).suffix
        if suffix in DENIED_SUFFIXES:
            return suffix
    return None


_TOKEN_SPLIT = re.compile(r"[\s\"'`=,;|&<>()]+")


def command_mentions_secret(command: str) -> Optional[str]:
    """コマンドの文字列に秘密の場所が出てくるか（`type .env`、`cat .git/config` など）。当たった部分を返す。"""
    for token in _TOKEN_SPLIT.split(command or ""):
        token = token.strip()
        if not token or token.startswith("-"):
            continue
        hit = denied_reason(token)
        if hit:
            return hit
    return None


def is_secret_env(name: str) -> bool:
    upper = name.upper()
    if upper in SAFE_ENV_NAMES:
        return False
    words = [w for w in re.split(r"[_\d]+", upper) if w]
    if any(w in SECRET_ENV_WORDS for w in words):
        return True
    return upper.endswith(("APIKEY", "_PAT"))


def child_env(pass_env: Iterable[str] = (), environ: Optional[Mapping[str, str]] = None) -> dict[str, str]:
    """子プロセスに渡す環境変数。秘密らしい名前を抜く。pass_env に書いた名前だけは残す。"""
    src = os.environ if environ is None else environ
    keep = {n.upper() for n in pass_env}
    return {k: v for k, v in src.items() if k.upper() in keep or not is_secret_env(k)}


def secret_values(environ: Optional[Mapping[str, str]] = None) -> list[str]:
    src = os.environ if environ is None else environ
    vals = {v for k, v in src.items() if is_secret_env(k) and v and len(v) >= MIN_REDACT_LEN}
    return sorted(vals, key=len, reverse=True)


def redact(text: str, environ: Optional[Mapping[str, str]] = None) -> tuple[str, int]:
    """キーの値が混ざっていたら伏せ字にする。(伏せた後の文, 伏せた数)"""
    if not text:
        return text, 0
    n = 0
    for v in secret_values(environ):
        if v in text:
            n += text.count(v)
            text = text.replace(v, REDACTED)
    return text, n
