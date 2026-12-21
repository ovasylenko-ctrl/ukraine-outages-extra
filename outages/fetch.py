"""HTTP access for sources: only the source's own hosts, HTTPS only, bounded size and time.

Everything a source returns is untrusted. We poll rarely, one request at a time, with an
honest User-Agent, and never imitate a browser or work around bot protection (Cloudflare,
Imperva, captchas): if an operator blocks us, that source is down.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests

USER_AGENT = "ukraine-outages-extra/1.0 (+https://github.com/ovasylenko-ctrl/ukraine-outages-extra)"
MAX_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 3
TIMEOUT = (10, 30)  # connect, read (seconds)
RETRY_AFTER = 10  # one retry after a network error or 5xx
#: Never contacted, whatever a source declares: domains of the aggressor state.
FORBIDDEN_SUFFIXES = (".ru", ".su", ".xn--p1ai", ".рф")


class FetchError(Exception):
    """A source did not answer usably (network, HTTP status, size)."""


class FormatError(FetchError):
    """A source answered with something that is not the format we know."""


@dataclass(frozen=True)
class Response:
    url: str
    status: int
    body: bytes
    encoding: str | None = None

    def text(self) -> str:
        return self.body.decode(self.encoding or "utf-8", errors="replace")

    def json(self) -> Any:
        try:
            return json.loads(self.body)
        except ValueError as e:
            raise FormatError(f"{self.url}: not JSON") from e


class Fetcher:
    """GETs limited to ``hosts`` over https:443."""

    def __init__(self, hosts: frozenset[str], session: requests.Session | None = None) -> None:
        self.hosts = hosts
        self.session = session or new_session()

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        return (
            parts.scheme == "https"
            and parts.port in (None, 443)
            and host in self.hosts
            and not host.endswith(FORBIDDEN_SUFFIXES)
        )

    def get(self, url: str, *, headers: dict[str, str] | None = None, params: dict | None = None) -> Response:
        for attempt in (1, 2):
            try:
                return self._get(url, headers, params)
            except _Retryable as e:
                if attempt == 2:
                    raise FetchError(str(e)) from None
                time.sleep(RETRY_AFTER)
        raise AssertionError("unreachable")

    def _get(self, url: str, headers: dict[str, str] | None, params: dict | None) -> Response:
        for _ in range(MAX_REDIRECTS + 1):
            if not self.allowed(url):
                raise FetchError(f"{url}: host not allowed for this source")
            try:
                resp = self.session.get(
                    url, headers=headers, params=params, timeout=TIMEOUT, allow_redirects=False, stream=True
                )
            except requests.RequestException as e:
                raise _Retryable(f"GET {url}: {type(e).__name__}") from None
            with resp:
                if resp.status_code in (301, 302, 303, 307, 308):
                    url = urljoin(resp.url, resp.headers.get("Location", ""))
                    params = None
                    continue
                if resp.status_code >= 500:
                    raise _Retryable(f"GET {url}: HTTP {resp.status_code}")
                if resp.status_code != 200:
                    raise FetchError(f"GET {url}: HTTP {resp.status_code}")
                body = bytearray()
                for chunk in resp.iter_content(64 * 1024):
                    body += chunk
                    if len(body) > MAX_BYTES:
                        raise FetchError(f"GET {url}: body over {MAX_BYTES} bytes")
                return Response(resp.url, resp.status_code, bytes(body), resp.encoding)
        raise FetchError(f"GET {url}: too many redirects")


class _Retryable(Exception):
    pass


def new_session() -> requests.Session:
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    session.trust_env = True  # honour HTTPS_PROXY where the runner sets one
    return session
