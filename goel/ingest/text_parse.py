"""
Small, shared text-parsing helpers for ingest adapters whose source data
packs facts into government-form-style strings rather than clean typed
fields — "5' 11''" for height, "M"/"F"/"U" for sex, that kind of thing.
Pulled out here once two adapters (Cook County, Oregon) needed the same
logic, rather than copy-pasted per adapter.

Each function is defensive: bad or unexpected input returns None/"unknown"
rather than raising, because one source record with a typo shouldn't be
able to take down an adapter's entire run (see goel/ingest/cook_county.py
and oregon.py for the per-record skip-on-error pattern this complements).
"""

from __future__ import annotations

import re

_SEX_MAP = {"m": "male", "male": "male", "f": "female", "female": "female"}

# Government pages routinely use typographic punctuation ( '4’”
# style quotes, en/em dashes) rather than plain ASCII — normalize both
# before any parsing below sees them, rather than special-casing each
# source's choice of character.
_QUOTE_NORMALIZE = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"'})
_DASH_NORMALIZE = str.maketrans({"–": "-", "—": "-"})


def normalize_sex(value: str | None) -> str:
    """Map a source's sex spelling/abbreviation to our enum's values,
    defaulting anything unrecognized ("U", "X", "Unk", a typo, a future
    abbreviation we haven't seen) to "unknown" rather than raising."""
    if not value:
        return "unknown"
    return _SEX_MAP.get(value.strip().lower(), "unknown")


def parse_feet_inches(token: str | None) -> int | None:
    """"5'4", "5' 11''", or "4’3”" (typographic quotes) -> total
    inches. None if unparseable."""
    if not token:
        return None
    token = token.translate(_QUOTE_NORMALIZE)
    m = re.match(r"\s*(\d+)\s*'\s*(\d+)", token)
    if not m:
        return None
    feet, inches = int(m.group(1)), int(m.group(2))
    return feet * 12 + inches


def parse_int_range(value: str | None) -> tuple[int | None, int | None]:
    """"45-60" or "45 – 60" (en dash) -> (45, 60); "50" -> (50, 50);
    blank/unparseable -> (None, None)."""
    if not value:
        return None, None
    value = value.translate(_DASH_NORMALIZE).strip()
    if "-" in value:
        lo, hi = value.split("-", 1)
        try:
            return int(lo.strip()), int(hi.strip())
        except ValueError:
            return None, None
    try:
        n = int(value)
        return n, n
    except ValueError:
        return None, None


def parse_mdy_date(value: str | None) -> str | None:
    """US-style "MM/DD/YYYY" -> ISO "YYYY-MM-DD". None if unparseable."""
    if not value:
        return None
    m = re.match(r"\s*(\d{1,2})/(\d{1,2})/(\d{4})\s*$", value)
    if not m:
        return None
    month, day, year = (int(g) for g in m.groups())
    try:
        import datetime

        return datetime.date(year, month, day).isoformat()
    except ValueError:
        return None
