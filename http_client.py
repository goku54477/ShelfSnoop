"""Hybrid HTTP client: prefers curl_cffi Chrome TLS impersonation, falls back cleanly to httpx."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Dict, Optional
from urllib.parse import urlparse

import httpx

from config import DEFAULT_USER_AGENT, HTTP_TIMEOUT_SECONDS, MIN_REQUEST_DELAY_SECONDS

try:
    from curl_cffi import requests as curl_requests  # type: ignore

    HAS_CURL_CFFI = True
except ImportError:
    curl_requests = None
    HAS_CURL_CFFI = False


@dataclass
class HttpResponse:
    url: str
    status_code: int
    text: str
    headers: Dict[str, str]
    backend: str
    latency_ms: int

    def json(self):
        import json

        return json.loads(self.text)


class ResilientHttpClient:
    """Rate-limited HTTP client with optional Chrome JA3/JA4 TLS impersonation."""

    def __init__(
        self,
        timeout: float = HTTP_TIMEOUT_SECONDS,
        min_delay: float = MIN_REQUEST_DELAY_SECONDS,
        proxy: Optional[str] = None,
        prefer_tls_impersonation: bool = True,
    ) -> None:
        self.timeout = timeout
        self.min_delay = min_delay
        self.proxy = proxy
        self.prefer_tls_impersonation = prefer_tls_impersonation and HAS_CURL_CFFI
        self._last_request_by_host: Dict[str, float] = {}

    def _throttle(self, url: str) -> None:
        host = urlparse(url).netloc
        now = time.monotonic()
        last = self._last_request_by_host.get(host)
        if last is not None:
            wait = self.min_delay - (now - last)
            if wait > 0:
                time.sleep(wait)
        self._last_request_by_host[host] = time.monotonic()

    def get(
        self,
        url: str,
        params: Optional[Dict[str, object]] = None,
        headers: Optional[Dict[str, str]] = None,
        cookies: Optional[Dict[str, str]] = None,
    ) -> HttpResponse:
        self._throttle(url)
        req_headers = {
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "application/json, text/html;q=0.9, */*;q=0.8",
            "Accept-Language": "en-GB,en;q=0.9",
        }
        if headers:
            req_headers.update(headers)

        t0 = time.monotonic()

        # Skip TLS impersonation for localhost/127.0.0.1 test servers
        host = urlparse(url).hostname or ""
        use_cffi = self.prefer_tls_impersonation and host not in ("127.0.0.1", "localhost")

        if use_cffi and curl_requests is not None:
            proxies = {"http": self.proxy, "https": self.proxy} if self.proxy else None
            resp = curl_requests.get(
                url,
                params=params,
                headers=req_headers,
                cookies=cookies,
                impersonate="chrome124",
                timeout=self.timeout,
                allow_redirects=True,
                proxies=proxies,
            )
            elapsed = int((time.monotonic() - t0) * 1000)
            return HttpResponse(
                url=str(resp.url),
                status_code=int(resp.status_code),
                text=resp.text,
                headers={k.lower(): v for k, v in resp.headers.items()},
                backend="curl_cffi:chrome124",
                latency_ms=elapsed,
            )

        client_kwargs = {"follow_redirects": True, "timeout": self.timeout}
        if self.proxy:
            client_kwargs["proxies"] = self.proxy

        with httpx.Client(**client_kwargs) as client:
            resp = client.get(url, params=params, headers=req_headers, cookies=cookies)
            elapsed = int((time.monotonic() - t0) * 1000)
            return HttpResponse(
                url=str(resp.url),
                status_code=resp.status_code,
                text=resp.text,
                headers={k.lower(): v for k, v in resp.headers.items()},
                backend="httpx",
                latency_ms=elapsed,
            )
