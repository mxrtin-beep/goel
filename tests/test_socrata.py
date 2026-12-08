from goel.ingest.socrata import fetch_all_rows


class _PagedFetcher:
    """Serves `all_rows` in pages of `page_size`, as Socrata's
    $limit/$offset would, so fetch_all_rows's loop can be tested without
    a real network call."""

    def __init__(self, all_rows, page_size):
        self.all_rows = all_rows
        self.page_size = page_size
        self.calls = []

    def get(self, url):
        self.calls.append(url)
        offset = int(url.split("$offset=")[1].split("&")[0])
        page = self.all_rows[offset : offset + self.page_size]
        import json

        return json.dumps(page).encode()


def test_fetches_all_rows_across_multiple_pages():
    all_rows = [{"id": i} for i in range(1154)]
    fetcher = _PagedFetcher(all_rows, page_size=500)
    rows = fetch_all_rows(fetcher, "https://example.com/resource.json", page_size=500)
    assert len(rows) == 1154
    assert [r["id"] for r in rows] == list(range(1154))
    assert len(fetcher.calls) == 3  # 500 + 500 + 154


def test_stops_after_a_short_final_page():
    all_rows = [{"id": i} for i in range(7)]
    fetcher = _PagedFetcher(all_rows, page_size=10)
    rows = fetch_all_rows(fetcher, "https://example.com/resource.json", page_size=10)
    assert len(rows) == 7
    assert len(fetcher.calls) == 1


def test_empty_dataset_returns_empty_list_in_one_call():
    fetcher = _PagedFetcher([], page_size=10)
    rows = fetch_all_rows(fetcher, "https://example.com/resource.json", page_size=10)
    assert rows == []
    assert len(fetcher.calls) == 1


def test_appends_params_correctly_whether_url_already_has_a_query_string():
    fetcher = _PagedFetcher([{"id": 1}], page_size=10)
    fetch_all_rows(fetcher, "https://example.com/resource.json?%24select=id", page_size=10)
    assert "&$limit=10&$offset=0" in fetcher.calls[0]

    fetcher2 = _PagedFetcher([{"id": 1}], page_size=10)
    fetch_all_rows(fetcher2, "https://example.com/resource.json", page_size=10)
    assert "?$limit=10&$offset=0" in fetcher2.calls[0]
