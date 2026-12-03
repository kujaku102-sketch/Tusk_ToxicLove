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


# Tusk の番号帯：1XX-5XX は共通（Tusk_core が決める）、6XX-9XX は製品固有。0XX-1XX の共通コードは Tusk_core のものだけ使う
COMMON_CODES = {"F000", "F042", "F182", "M000", "M021", "M040", "M180"}


def test_ttl_specific_codes_are_in_product_band():
    bad = [c for c in errors.CODES if c not in COMMON_CODES and not 600 <= int(c[1:]) <= 999]
    assert not bad, f"TTL 固有コードは 6XX-9XX に置く: {bad}"


def test_spec_08_matches_codes():
    spec = (ROOT / "docs" / "spec" / "08_error_codes.md").read_text(encoding="utf-8")
    in_table = set(re.findall(r"^\|\s*`([FM]\d{3})`\s*\|", spec, flags=re.M))
    specific = {c for c in errors.CODES if c not in COMMON_CODES}
    assert specific - in_table == set(), f"08 の表に無い: {sorted(specific - in_table)}"
    assert {c for c in in_table if c not in COMMON_CODES} - specific == set(), f"CODES に無い: {sorted(in_table - specific - COMMON_CODES)}"
