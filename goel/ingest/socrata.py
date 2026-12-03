"""
Shared pagination for Socrata-backed adapters (Cook County, Oregon, and
any future one). Socrata caps a query with no explicit $limit at 1000
rows — found the hard way: Oregon's 1154-row dataset silently came back
as exactly 1000 on the first real run. $limit/$offset paging fixes it
for datasets of this project's current scale (low thousands); revisit
with a smarter approach (a $where on a last-modified column, say) if a
source ever grows past a few page sizes.
"""

from __future__ import annotations

import json


def fetch_all_rows(fetcher, base_url: str, page_size: int = 5000) -> list[dict]:
    sep = "&" if "?" in base_url else "?"
    rows: list[dict] = []
    offset = 0
    while True:
        page = json.loads(fetcher.get(f"{base_url}{sep}$limit={page_size}&$offset={offset}"))
        rows.extend(page)
        if len(page) < page_size:
            return rows
        offset += page_size
