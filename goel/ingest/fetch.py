"""
Polite HTTP fetch helper for ingest adapters that talk to a real source
over the network.

Every adapter that hits the network goes through PoliteFetcher rather than
calling urllib/requests directly. It's what separates "a tool that respects
a site's terms and a site's server" from "a scraper that gets Goel's IP
banned and this project a bad name" — most of the sources this project
cares about are small nonprofits, volunteer projects, or government sites
with modest infrastructure, not big tech APIs built to absorb bot traffic.

Three rules, enforced in code rather than left as a comment someone can
skip under deadline pressure:

1. Only hosts explicitly listed in ALLOWED_HOSTS may be fetched at all.
   Adding one means opening this file and writing down *why* it's
   permitted (confirmed terms of use, an API meant for this, a signed
   data-sharing agreement) — that paper trail is the point. Nothing gets
   added here on a guess; see the one entry below for what "confirmed"
   actually means in practice.
2. robots.txt is fetched once per host and checked before every request.
   A disallowed path raises RobotsDisallowed instead of being fetched.
3. A minimum delay is enforced between requests to the same host.

Uses only the standard library (urllib) so the project doesn't take on an
HTTP client dependency just for this.
"""

from __future__ import annotations

import hashlib
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

# Hostname -> short note on why it's permitted. See the module docstring
# for what adding an entry here means and commits you to.
ALLOWED_HOSTS: dict[str, str] = {
    "datacatalog.cookcountyil.gov": (
        "Public Socrata open-data portal run by Cook County, IL — a "
        "government API published specifically for programmatic reuse of "
        "public records, the same purpose this project serves. Confirmed "
        "with a real fetch on 2026-11-30 (the repo owner pasted a live "
        "response; see goel/ingest/cook_county.py). Only the Unidentified "
        "Persons dataset (config/sources.json's cook_county_me_unidentified) "
        "is enabled so far — the Unclaimed Persons one is still an "
        "unverified template."
    ),
    "data.oregon.gov": (
        "Public Socrata open-data portal run by the State of Oregon — "
        "same basis as Cook County above. Confirmed with a real fetch on "
        "2026-11-30 (a direct request from this session, which turned "
        "out to have genuine network access) against the 'Missing Person "
        "View (updated)' dataset; see goel/ingest/oregon.py."
    ),
    "oag.ca.gov": (
        "California Department of Justice — Missing and Unidentified "
        "Persons program. NOT a JSON API: a server-rendered state "
        "government site, so this is an explicit exception to "
        "goel/ingest/open_feed.py's 'no page-scraping' default — made for "
        "this source because robots.txt (checked 2026-11-30) explicitly "
        "permits /missing/*, this is official content published for "
        "exactly the purpose this project serves, and the project "
        "respects this host's own stated 'Crawl-delay: 10' (see "
        "goel/ingest/ca_doj.py's CA_DOJ_MIN_DELAY_SECONDS, used instead "
        "of the project-wide 5-second default). Found and verified "
        "directly by the repo owner (oag.ca.gov/missing/search and "
        "/missing/featured-unidentified-persons), not via a catalog "
        "search."
    ),
    "coroner.saccounty.gov": (
        "Sacramento County (CA) Coroner's 'Unidentified Deceased "
        "Persons' page. NOT a JSON API: a server-rendered county "
        "government site, so this is another explicit exception to "
        "goel/ingest/open_feed.py's 'no page-scraping' default, made "
        "for the same reasons as oag.ca.gov above — official public "
        "content published for exactly this project's purpose. This "
        "host has no robots.txt at all (checked 2026-12-01: a 404, not "
        "a disallow), so standard crawler convention is 'no "
        "restrictions stated' rather than 'deny everything'; "
        "goel/ingest/sacramento.py still applies a polite delay between "
        "requests even though none is stated. Confirmed with real "
        "fetches on 2026-12-01 (43 case detail pages, consistent "
        "labeled-field format); see tests/fixtures/sacramento/."
    ),
    "www.ocsheriff.gov": (
        "Orange County (CA) Sheriff-Coroner's 'Unidentified Dead' pages "
        "(John Does / Jane Does). NOT a JSON API: a server-rendered county "
        "government site, same exception and reasoning as "
        "coroner.saccounty.gov above. robots.txt (checked 2026-12-02) is "
        "the standard Drupal default and does not disallow this path; no "
        "crawl-delay is stated, so goel/ingest/orange_county.py uses "
        "PoliteFetcher's project-wide default delay. Confirmed with real "
        "fetches on 2026-12-02 (44 cases across the two listing pages, "
        "consistent labeled-field format once label-case variation is "
        "handled — see that module's docstring); see "
        "tests/fixtures/orange_county/. Detail-page links on these "
        "listings also resolve on the bare 'ocsheriff.gov' host and under "
        "a legacy URL path prefix the site hasn't fully retired — this "
        "adapter normalizes everything to this host before fetching, so "
        "only this one entry is needed."
    ),
    "www.smcgov.org": (
        "San Mateo County (CA) Coroner's 'Unidentified Persons' pages "
        "(John Doe / Jane Doe). NOT a JSON API: a server-rendered county "
        "government site, same exception and reasoning as "
        "www.ocsheriff.gov above. robots.txt (checked 2026-12-03) is the "
        "standard Drupal default, explicitly states 'Crawl-delay: 10' "
        "(respected via goel/ingest/san_mateo.py's SMC_MIN_DELAY_SECONDS), "
        "and does not disallow /coroner/*. Confirmed with real fetches "
        "on 2026-12-03 (25 cases across the two listing pages — 22 John "
        "Does, 3 Jane Does — each with exactly one stable detail URL, "
        "unlike ocsheriff.gov's duplicate-URL quirk); see "
        "tests/fixtures/san_mateo/."
    ),
}

#: Identifies this project and gives a real place to complain if a host
#: operator wants Goel's traffic to stop.
DEFAULT_USER_AGENT = (
    "GoelBot/0.1 (+https://github.com/mxrtin-beep/goel; "
    "missing/unidentified-person record aggregation for human-reviewed "
    "identity-match leads; polite, rate-limited, robots.txt-respecting)"
)

DEFAULT_MIN_DELAY_SECONDS = 5.0


class HostNotAllowed(Exception):
    """Raised when a URL's host isn't in ALLOWED_HOSTS."""


class RobotsDisallowed(Exception):
    """Raised when robots.txt disallows fetching this URL for our UA."""


class FetchError(Exception):
    """Raised after retries are exhausted on a transient failure. Carries
    http_status when the failure was an HTTP error response (None for a
    network-level failure)."""

    def __init__(self, message: str, http_status: int | None = None):
        super().__init__(message)
        self.http_status = http_status


@dataclass
class PoliteFetcher:
    user_agent: str = DEFAULT_USER_AGENT
    min_delay_seconds: float = DEFAULT_MIN_DELAY_SECONDS
    timeout_seconds: float = 20.0
    max_retries: int = 2
    cache_dir: Path | None = None
    allowed_hosts: dict[str, str] = field(default_factory=lambda: dict(ALLOWED_HOSTS))

    _robots_cache: dict[str, RobotFileParser] = field(default_factory=dict, repr=False)
    _last_request_at: dict[str, float] = field(default_factory=dict, repr=False)

    def get(self, url: str) -> bytes:
        """Fetch a URL, enforcing host allowlisting, robots.txt, rate
        limiting, an on-disk cache (if cache_dir is set), and retries with
        backoff on transient (network/5xx) errors. Raises HostNotAllowed or
        RobotsDisallowed rather than fetching when either check fails —
        these are not retryable conditions."""
        host = urlparse(url).netloc
        self._check_allowed(url, host)
        self._check_robots(url, host)

        cached = self._read_cache(url)
        if cached is not None:
            return cached

        self._respect_rate_limit(host)
        body = self._fetch_with_retries(url)
        self._write_cache(url, body)
        return body

    # -- allowlist -----------------------------------------------------

    def _check_allowed(self, url: str, host: str) -> None:
        if host not in self.allowed_hosts:
            raise HostNotAllowed(
                f"{host!r} is not in ALLOWED_HOSTS for {url!r}. Add it to "
                "goel/ingest/fetch.py with a note on why it's permitted "
                "before fetching from a new source."
            )

    # -- robots.txt ------------------------------------------------------

    def _check_robots(self, url: str, host: str) -> None:
        parser = self._robots_cache.get(host)
        if parser is None:
            parser = RobotFileParser()
            robots_url = f"{urlparse(url).scheme}://{host}/robots.txt"
            try:
                body = self._fetch_with_retries(robots_url)
                parser.parse(body.decode("utf-8", errors="replace").splitlines())
            except FetchError as e:
                if e.http_status is not None and e.http_status < 500:
                    # No robots.txt at all (404) or another 4xx: standard
                    # crawler convention is "no restrictions stated", not
                    # "deny everything". parse([]) = allow all.
                    parser.parse([])
                else:
                    # 5xx, or unreachable over the network: can't tell
                    # what's wanted. Fail closed rather than guess.
                    parser.parse(["User-agent: *", "Disallow: /"])
            self._robots_cache[host] = parser

        if not parser.can_fetch(self.user_agent, url):
            raise RobotsDisallowed(f"robots.txt disallows fetching {url!r} for {self.user_agent!r}")

    # -- rate limiting -----------------------------------------------------

    def _respect_rate_limit(self, host: str) -> None:
        last = self._last_request_at.get(host)
        if last is not None:
            elapsed = time.monotonic() - last
            remaining = self.min_delay_seconds - elapsed
            if remaining > 0:
                time.sleep(remaining)
        self._last_request_at[host] = time.monotonic()

    # -- actual request + retries -----------------------------------------

    def _fetch_with_retries(self, url: str) -> bytes:
        attempt = 0
        while True:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": self.user_agent})
                with urllib.request.urlopen(req, timeout=self.timeout_seconds) as resp:
                    return resp.read()
            except urllib.error.HTTPError as e:
                # 4xx is not a "try again" situation — could be a block.
                if e.code < 500 or attempt >= self.max_retries:
                    raise FetchError(f"HTTP {e.code} fetching {url!r}", http_status=e.code) from e
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt >= self.max_retries:
                    raise FetchError(f"failed to fetch {url!r}: {e}") from e
            attempt += 1
            time.sleep(2 ** attempt)

    # -- on-disk cache (optional) ------------------------------------------

    def _cache_path(self, url: str) -> Path | None:
        if self.cache_dir is None:
            return None
        digest = hashlib.sha256(url.encode()).hexdigest()
        return self.cache_dir / f"{digest}.bin"

    def _read_cache(self, url: str) -> bytes | None:
        path = self._cache_path(url)
        if path is not None and path.exists():
            return path.read_bytes()
        return None

    def _write_cache(self, url: str, body: bytes) -> None:
        path = self._cache_path(url)
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(body)
