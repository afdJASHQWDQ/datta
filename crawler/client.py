"""Small throttled HTTP client (stdlib only).

Features:
* identifiable User-Agent
* global minimum interval between requests (politeness / rate limiting)
* retries with exponential backoff on 429 / 5xx / network errors
* honours ``Retry-After`` when the server sends it
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = "datta-crawler/1.0 (+https://github.com/afdJASHQWDQ/datta)"


class HttpError(RuntimeError):
    """Raised when a request fails after all retries."""


class HttpClient:
    def __init__(
        self,
        base_url: str = "https://datta.ir",
        user_agent: str = USER_AGENT,
        delay: float = 0.4,
        timeout: float = 60.0,
        retries: int = 4,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.user_agent = user_agent
        self.delay = delay
        self.timeout = timeout
        self.retries = retries
        self._lock = threading.Lock()
        self._last_request = 0.0
        self.request_count = 0

    # ------------------------------------------------------------------
    def _throttle(self) -> None:
        """Enforce the minimum interval between requests (across threads)."""
        with self._lock:
            now = time.monotonic()
            wait = self.delay - (now - self._last_request)
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.monotonic()
            self.request_count += 1

    def get_bytes(self, url: str) -> bytes:
        """GET *url* with retries. Returns the raw response body."""
        last_exc: Exception | None = None
        for attempt in range(self.retries + 1):
            self._throttle()
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": self.user_agent,
                    "Accept": "application/json, text/html, */*",
                    "Accept-Language": "fa-IR,fa;q=0.9",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return resp.read()
            except urllib.error.HTTPError as exc:
                last_exc = exc
                if exc.code not in (429, 500, 502, 503, 504) or attempt == self.retries:
                    raise HttpError(f"HTTP {exc.code} for {url}") from exc
                self._sleep_before_retry(attempt, exc.headers.get("Retry-After"))
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                last_exc = exc
                if attempt == self.retries:
                    raise HttpError(f"request failed for {url}: {exc}") from exc
                self._sleep_before_retry(attempt, None)
        raise HttpError(f"request failed for {url}: {last_exc}")

    def _sleep_before_retry(self, attempt: int, retry_after: str | None) -> None:
        if retry_after:
            try:
                time.sleep(min(float(retry_after), 60.0))
                return
            except ValueError:
                pass
        time.sleep(min(2.0**attempt, 30.0))

    def get_json(self, path: str, params: dict | None = None) -> dict:
        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        body = self.get_bytes(url)
        return json.loads(body.decode("utf-8"))
