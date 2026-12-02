"""Small throttled HTTP client with persistent HTTPS keep-alive (stdlib only).

Features:
* identifiable User-Agent
* thread-safe slot-based rate limiter (sleeps outside the lock)
* per-thread persistent HTTP/1.1 keep-alive connections (avoids a full TCP+TLS
  handshake to datta.ir on every request)
* retries with exponential backoff on 429 / 5xx / network errors
* honours ``Retry-After`` when the server sends it
"""
from __future__ import annotations

import gzip
import http.client
import json
import random
import ssl
import threading
import time
import urllib.parse

USER_AGENT = "datta-crawler/1.0 (+https://github.com/afdJASHQWDQ/datta)"


class HttpError(RuntimeError):
    """Raised when a request fails after all retries."""


class HttpClient:
    def __init__(
        self,
        base_url: str = "https://datta.ir",
        user_agent: str = USER_AGENT,
        delay: float = 0.25,
        timeout: float = 60.0,
        retries: int = 4,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        parsed = urllib.parse.urlsplit(self.base_url)
        self._scheme = parsed.scheme or "https"
        self._host = parsed.netloc
        self.user_agent = user_agent
        self.delay = delay
        self.timeout = timeout
        self.retries = retries
        self._lock = threading.Lock()
        self._next_slot = 0.0
        self.request_count = 0
        self._local = threading.local()
        self._ssl_ctx = ssl.create_default_context() if self._scheme == "https" else None

    # ------------------------------------------------------------------
    def _throttle(self) -> None:
        """Reserve the next request slot across threads and sleep outside lock."""
        with self._lock:
            now = time.monotonic()
            scheduled = max(now, self._next_slot)
            self._next_slot = scheduled + self.delay
            self.request_count += 1
            wait = scheduled - now
        if wait > 0:
            time.sleep(wait)

    def _get_conn(self, scheme: str, host: str) -> http.client.HTTPConnection:
        conns: dict[tuple[str, str], http.client.HTTPConnection] = getattr(
            self._local, "conns", None
        ) or {}
        self._local.conns = conns
        key = (scheme, host)
        conn = conns.get(key)
        if conn is None:
            if scheme == "https":
                ctx = self._ssl_ctx or ssl.create_default_context()
                conn = http.client.HTTPSConnection(host, timeout=self.timeout, context=ctx)
            else:
                conn = http.client.HTTPConnection(host, timeout=self.timeout)
            conns[key] = conn
        return conn

    def _drop_conn(self, scheme: str, host: str) -> None:
        conns: dict[tuple[str, str], http.client.HTTPConnection] | None = getattr(
            self._local, "conns", None
        )
        if not conns:
            return
        conn = conns.pop((scheme, host), None)
        if conn is not None:
            try:
                conn.close()
            except OSError:
                pass

    def get_bytes(self, url: str) -> bytes:
        """GET *url* with persistent keep-alive and retries."""
        parsed = urllib.parse.urlsplit(url)
        scheme = parsed.scheme or self._scheme
        host = parsed.netloc or self._host
        target = parsed.path or "/"
        if parsed.query:
            target += "?" + parsed.query

        headers = {
            "User-Agent": self.user_agent,
            "Accept": "application/json, text/html, */*",
            "Accept-Language": "fa-IR,fa;q=0.9",
            "Accept-Encoding": "gzip",
            "Connection": "keep-alive",
        }

        last_exc: Exception | None = None
        for attempt in range(self.retries + 1):
            self._throttle()
            conn = self._get_conn(scheme, host)
            try:
                conn.request("GET", target, headers=headers)
                resp = conn.getresponse()
                body = resp.read()
                status = resp.status
                retry_after = resp.getheader("Retry-After")
                encoding = (resp.getheader("Content-Encoding") or "").lower()

                if status == 200:
                    if encoding == "gzip":
                        body = gzip.decompress(body)
                    return body

                if status not in (429, 500, 502, 503, 504) or attempt == self.retries:
                    raise HttpError(f"HTTP {status} for {url}")
                last_exc = HttpError(f"HTTP {status} for {url}")
                if status >= 500:
                    self._drop_conn(scheme, host)
                self._sleep_before_retry(attempt, retry_after)
            except HttpError:
                raise
            except (http.client.HTTPException, TimeoutError, OSError, ssl.SSLError) as exc:
                last_exc = exc
                self._drop_conn(scheme, host)
                if attempt == self.retries:
                    raise HttpError(f"request failed for {url}: {exc}") from exc
                self._sleep_before_retry(attempt, None)
        raise HttpError(f"request failed for {url}: {last_exc}")

    def _sleep_before_retry(self, attempt: int, retry_after: str | None) -> None:
        if retry_after:
            try:
                time.sleep(min(float(retry_after), 120.0) + random.uniform(0, 2.0))
                return
            except ValueError:
                pass
        # exponential backoff with jitter (avoids shards retrying in lockstep)
        time.sleep(min(2.0**attempt, 30.0) + random.uniform(0, 0.75 * (attempt + 1)))

    def get_json(self, path: str, params: dict | None = None) -> dict:
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        body = self.get_bytes(url)
        try:
            return json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            snippet = body[:200].decode("utf-8", errors="replace")
            raise HttpError(f"non-JSON response for {url}: {exc}; body starts: {snippet!r}") from exc
