"""コードで使っている F/M コードは全部 errors.CODES に載っている（載ってないと M000/F000 で記録される）。"""

import re
from pathlib import Path

from ttl import errors

ROOT = Path(__file__).resolve().parents[1]
CODE_RE = re.compile(r"""["']([FM]\d{3})["']""")


def test_every_used_code_is_registered():
    used: dict[str, str] = {}
    for base in ("backend/ttl", "extensions"):
        for p in (ROOT / base).rglob("*.py"):
            for m in CODE_RE.finditer(p.read_text(encoding="utf-8")):
                used.setdefault(m.group(1), str(p.relative_to(ROOT)))
    missing = {c: f for c, f in used.items() if c not in errors.CODES}
    assert not missing, missing
