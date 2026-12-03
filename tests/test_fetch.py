import urllib.error
from unittest.mock import patch

import pytest

from goel.ingest.fetch import ALLOWED_HOSTS, FetchError, HostNotAllowed, PoliteFetcher, RobotsDisallowed


class _FakeResponse:
    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _urlopen_map(mapping):
    """mapping: url -> bytes, or an Exception instance to raise. URLs not
    present raise a 404 HTTPError, matching real-world 'no robots.txt'."""

    def fake_urlopen(req, timeout=None):
        url = req.full_url
        result = mapping.get(url)
        if result is None:
            raise urllib.error.HTTPError(url, 404, "not found", {}, None)
        if isinstance(result, Exception):
            raise result
        return _FakeResponse(result)

    return fake_urlopen


@pytest.fixture(autouse=True)
def no_real_sleep():
    with patch("time.sleep") as sleep_mock:
        yield sleep_mock


def test_allowed_hosts_entries_all_carry_a_written_reason():
    # Nothing gets added to ALLOWED_HOSTS without a note on why it's
    # permitted — see fetch.py's module docstring. A host not in here
    # can't be fetched at all (test_host_not_allowed_raises below).
    assert ALLOWED_HOSTS, "expected at least the verified Cook County entry"
    for host, reason in ALLOWED_HOSTS.items():
        assert isinstance(reason, str) and len(reason) > 20, f"{host} has no real justification"


def test_host_not_allowed_raises_without_any_network_call():
    fetcher = PoliteFetcher(allowed_hosts={})
    with pytest.raises(HostNotAllowed):
        fetcher.get("https://example.com/data.json")


def test_fetch_succeeds_when_allowed_and_robots_permits():
    mapping = {
        "https://example.com/robots.txt": b"User-agent: *\nAllow: /\n",
        "https://example.com/data.json": b'{"ok": true}',
    }
    with patch("urllib.request.urlopen", side_effect=_urlopen_map(mapping)):
        fetcher = PoliteFetcher(allowed_hosts={"example.com": "test"}, min_delay_seconds=0)
        body = fetcher.get("https://example.com/data.json")
    assert body == b'{"ok": true}'


def test_robots_disallow_blocks_fetch():
    mapping = {"https://example.com/robots.txt": b"User-agent: *\nDisallow: /data\n"}
    with patch("urllib.request.urlopen", side_effect=_urlopen_map(mapping)):
        fetcher = PoliteFetcher(allowed_hosts={"example.com": "test"}, min_delay_seconds=0)
        with pytest.raises(RobotsDisallowed):
            fetcher.get("https://example.com/data.json")


def test_missing_robots_txt_404_means_allow_all():
    # robots.txt absent from the mapping -> fake_urlopen's 404 fallback.
    mapping = {"https://example.com/data.json": b'{"ok": true}'}
    with patch("urllib.request.urlopen", side_effect=_urlopen_map(mapping)):
        fetcher = PoliteFetcher(allowed_hosts={"example.com": "test"}, min_delay_seconds=0)
        body = fetcher.get("https://example.com/data.json")
    assert body == b'{"ok": true}'


def test_robots_txt_server_error_fails_closed():
    mapping = {
        "https://example.com/robots.txt": urllib.error.HTTPError(
            "https://example.com/robots.txt", 500, "err", {}, None
        ),
        "https://example.com/data.json": b'{"ok": true}',
    }
    with patch("urllib.request.urlopen", side_effect=_urlopen_map(mapping)):
        fetcher = PoliteFetcher(allowed_hosts={"example.com": "test"}, min_delay_seconds=0, max_retries=0)
        with pytest.raises(RobotsDisallowed):
            fetcher.get("https://example.com/data.json")


def test_cache_dir_avoids_refetching_same_url(tmp_path):
    mapping = {
        "https://example.com/robots.txt": b"",
        "https://example.com/a": b"A",
    }
    call_count = {"n": 0}
    inner = _urlopen_map(mapping)

    def counting_urlopen(req, timeout=None):
        call_count["n"] += 1
        return inner(req, timeout=timeout)

    with patch("urllib.request.urlopen", side_effect=counting_urlopen):
        fetcher = PoliteFetcher(allowed_hosts={"example.com": "test"}, cache_dir=tmp_path, min_delay_seconds=0)
        first = fetcher.get("https://example.com/a")
        second = fetcher.get("https://example.com/a")

    assert first == second == b"A"
    # robots.txt fetched once (in-memory cache), "a" fetched once then served from disk
    assert call_count["n"] == 2


def test_transient_failure_is_retried_then_succeeds():
    calls = {"a": 0}

    def flaky_urlopen(req, timeout=None):
        if req.full_url.endswith("robots.txt"):
            return _FakeResponse(b"")
        calls["a"] += 1
        if calls["a"] < 2:
            raise urllib.error.URLError("temporary")
        return _FakeResponse(b"A")

    with patch("urllib.request.urlopen", side_effect=flaky_urlopen):
        fetcher = PoliteFetcher(allowed_hosts={"example.com": "test"}, max_retries=2, min_delay_seconds=0)
        body = fetcher.get("https://example.com/a")
    assert body == b"A"
    assert calls["a"] == 2


def test_retries_exhausted_raises_fetch_error():
    def always_fail(req, timeout=None):
        if req.full_url.endswith("robots.txt"):
            return _FakeResponse(b"")
        raise urllib.error.URLError("down")

    with patch("urllib.request.urlopen", side_effect=always_fail):
        fetcher = PoliteFetcher(allowed_hosts={"example.com": "test"}, max_retries=1, min_delay_seconds=0)
        with pytest.raises(FetchError):
            fetcher.get("https://example.com/a")


def test_4xx_is_not_retried():
    calls = {"a": 0}

    def bad_request(req, timeout=None):
        if req.full_url.endswith("robots.txt"):
            return _FakeResponse(b"")
        calls["a"] += 1
        raise urllib.error.HTTPError(req.full_url, 403, "forbidden", {}, None)

    with patch("urllib.request.urlopen", side_effect=bad_request):
        fetcher = PoliteFetcher(allowed_hosts={"example.com": "test"}, max_retries=3, min_delay_seconds=0)
        with pytest.raises(FetchError):
            fetcher.get("https://example.com/a")
    assert calls["a"] == 1  # no retry burned on a 403


def test_rate_limit_sleeps_for_remaining_delay_between_same_host_requests():
    mapping = {
        "https://example.com/robots.txt": b"",
        "https://example.com/a": b"A",
        "https://example.com/b": b"B",
    }
    clock = iter([0.0, 1.0, 1.0])
    with patch("urllib.request.urlopen", side_effect=_urlopen_map(mapping)), \
            patch("time.sleep") as sleep_mock, \
            patch("time.monotonic", side_effect=lambda: next(clock)):
        fetcher = PoliteFetcher(allowed_hosts={"example.com": "test"}, min_delay_seconds=5.0)
        fetcher.get("https://example.com/a")
        fetcher.get("https://example.com/b")

    sleep_mock.assert_called_once_with(4.0)
