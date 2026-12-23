"""Tests for honest User-Agent, sitemap/link discovery, single-product endpoints, meta tags, and access errors."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

import api_server
from config import DEFAULT_USER_AGENT
from engine import CompetitorIntelEngine
from models import DriftStatus, ExtractionTier, LearnStoreError


class FixtureState:
    def __init__(self) -> None:
        self.mode = "sitemap_jsonld"
        self.requests: list[str] = []


def make_handler(state: FixtureState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def _send(self, code: int, body: str, content_type: str) -> None:
            raw = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):  # noqa: N802
            path = self.path.split("?")[0]
            state.requests.append(path)
            origin = f"http://127.0.0.1:{self.server.server_port}"

            if state.mode == "blocked_403":
                self._send(403, "<html><body>Access denied</body></html>", "text/html")
                return
            if state.mode == "rate_limited_429":
                self._send(429, "Too Many Requests", "text/plain")
                return
            if state.mode == "empty_404":
                self._send(404, "Not Found", "text/plain")
                return

            if state.mode == "sitemap_jsonld":
                if path == "/sitemap_products_1.xml":
                    xml = (
                        '<?xml version="1.0" encoding="UTF-8"?>'
                        '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                        f"<url><loc>{origin}/products/merino-hoodie</loc></url>"
                        "</urlset>"
                    )
                    self._send(200, xml, "application/xml")
                    return
                if path == "/products/merino-hoodie":
                    jsonld = {
                        "@context": "https://schema.org",
                        "@type": "Product",
                        "name": "Merino Tech Hoodie",
                        "sku": "MTH-1",
                        "url": f"{origin}/products/merino-hoodie",
                        "offers": {
                            "@type": "Offer",
                            "price": "74.00",
                            "priceCurrency": "GBP",
                            "availability": "https://schema.org/InStock",
                        },
                    }
                    html = f"<html><head><script type='application/ld+json'>{json.dumps(jsonld)}</script></head><body></body></html>"
                    self._send(200, html, "text/html")
                    return
                self._send(404, "Not Found", "text/plain")
                return

            if state.mode == "homepage_meta":
                if path == "/":
                    html = '<html><body><a href="/products/trail-bottle">Trail Bottle</a></body></html>'
                    self._send(200, html, "text/html")
                    return
                if path == "/products/trail-bottle":
                    html = (
                        "<html><head>"
                        '<meta property="og:title" content="Trail Insulated Bottle" />'
                        '<meta property="product:price:amount" content="49.50" />'
                        '<meta property="product:price:currency" content="EUR" />'
                        '<meta property="product:availability" content="in stock" />'
                        "</head><body></body></html>"
                    )
                    self._send(200, html, "text/html")
                    return
                self._send(404, "Not Found", "text/plain")
                return

            if state.mode == "direct_product_json":
                if path == "/products/trail-cap.json":
                    payload = {
                        "product": {
                            "id": 901,
                            "handle": "trail-cap",
                            "title": "Trail Run Cap",
                            "vendor": "MockRun",
                            "variants": [
                                {"id": 902, "sku": "TRC-OS", "title": "OS", "price": "32.00", "available": True}
                            ],
                        }
                    }
                    self._send(200, json.dumps(payload), "application/json")
                    return
                self._send(404, "Not Found", "text/plain")
                return

            if state.mode == "direct_product_js":
                if path == "/products/merino-tee.js":
                    payload = {
                        "id": 910,
                        "handle": "merino-tee",
                        "title": "Merino Base Tee",
                        "vendor": "MockWool",
                        "variants": [
                            {
                                "id": 911,
                                "sku": "MBT-M",
                                "title": "M",
                                "price": 7900,
                                "compare_at_price": 9900,
                                "available": True,
                            }
                        ],
                    }
                    self._send(200, json.dumps(payload), "application/json")
                    return
                self._send(404, "Not Found", "text/plain")
                return

            self._send(404, "Not Found", "text/plain")

    return Handler


def run_tests() -> None:
    # 1. Honest User-Agent
    assert "ShelfSnoop/" in DEFAULT_USER_AGENT
    assert "Google-Agent" not in DEFAULT_USER_AGENT
    print(f"[OK] 1. Honest User-Agent verified: {DEFAULT_USER_AGENT}")

    state = FixtureState()
    server = HTTPServer(("127.0.0.1", 0), make_handler(state))
    origin = f"http://127.0.0.1:{server.server_port}"
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()

    try:
        with tempfile.TemporaryDirectory() as tmp:
            eng = CompetitorIntelEngine(
                recipes_dir=Path(tmp) / "recipes",
                db_path=Path(tmp) / "snapshots.db",
                min_delay=0.0,
            )
            api_server.engine = eng
            client = TestClient(api_server.app)

            # 2. Catalog 404 -> Sitemap discovery -> JSON-LD fallback
            state.mode = "sitemap_jsonld"
            state.requests.clear()
            r = eng.learn_store("sm_shop", origin, name="Sitemap Shop", currency_hint="GBP")
            assert r.tier == ExtractionTier.HTML_JSON_LD
            tr = eng.track_store("sm_shop")
            assert tr.ok and tr.sample_products[0]["price"] == 74.0
            print("[OK] 2. Sitemap discovery -> JSON-LD fallback verified (GBP 74.0)")

            # 3. Catalog 404 -> Homepage link discovery -> Product meta tags fallback
            state.mode = "homepage_meta"
            state.requests.clear()
            r_meta = eng.learn_store("meta_shop", origin, name="Meta Shop", currency_hint="EUR")
            assert r_meta.tier == ExtractionTier.HTML_META_TAGS
            tr_meta = eng.track_store("meta_shop")
            assert tr_meta.ok and tr_meta.sample_products[0]["price"] == 49.5
            assert tr_meta.sample_products[0]["currency"] == "EUR"
            print("[OK] 3. Homepage link discovery -> Product meta tags fallback verified (EUR 49.5)")

            # 4. Direct product URL -> Shopify /products/<handle>.json
            state.mode = "direct_product_json"
            r_pj = eng.learn_store("pj_shop", f"{origin}/products/trail-cap", name="PJ Shop", currency_hint="USD")
            assert r_pj.tier == ExtractionTier.SHOPIFY_PRODUCT_JSON
            assert r_pj.endpoint_path == "/products/trail-cap.json"
            tr_pj = eng.track_store("pj_shop")
            assert tr_pj.ok and tr_pj.sample_products[0]["price"] == 32.0
            print("[OK] 4. Direct product URL -> /products/<handle>.json verified (USD 32.0)")

            # 5. Direct product URL -> Shopify /products/<handle>.js (cents conversion)
            state.mode = "direct_product_js"
            r_js = eng.learn_store("js_shop", f"{origin}/products/merino-tee", name="JS Shop", currency_hint="GBP")
            assert r_js.tier == ExtractionTier.SHOPIFY_PRODUCT_JSON
            assert r_js.endpoint_path == "/products/merino-tee.js"
            tr_js = eng.track_store("js_shop")
            assert tr_js.ok and tr_js.sample_products[0]["price"] == 79.0
            assert tr_js.sample_products[0]["compare_at_price"] == 99.0
            print("[OK] 5. Direct product URL -> /products/<handle>.js cents conversion verified (79.0 / was 99.0)")

            # 6. Block (403) stops immediately — no bypass, no fallback probes, API returns 403
            state.mode = "blocked_403"
            state.requests.clear()
            resp_403 = client.post(
                "/api/learn",
                json={"shop_id": "blk", "base_url": origin, "name": "Blocked Shop", "currency_hint": "USD"},
            )
            assert resp_403.status_code == 403
            assert resp_403.json()["code"] == "blocked"
            assert len(state.requests) == 1, f"Expected 1 request on 403, got {state.requests}"
            print("[OK] 6. HTTP 403 blocked stops immediately after 1 request (API 403, code=blocked)")

            # 7. Rate limit (429) stops immediately — API returns 429
            state.mode = "rate_limited_429"
            state.requests.clear()
            resp_429 = client.post(
                "/api/learn",
                json={"shop_id": "rl", "base_url": origin, "name": "Rate Limited Shop", "currency_hint": "USD"},
            )
            assert resp_429.status_code == 429
            assert resp_429.json()["code"] == "rate_limited"
            assert len(state.requests) == 1, f"Expected 1 request on 429, got {state.requests}"
            print("[OK] 7. HTTP 429 rate-limit stops immediately after 1 request (API 429, code=rate_limited)")

            # 8. Missing product data returns HTTP 422 with direct-product-URL suggestion
            state.mode = "empty_404"
            resp_422 = client.post(
                "/api/learn",
                json={"shop_id": "nodata", "base_url": origin, "name": "No Data Shop", "currency_hint": "USD"},
            )
            assert resp_422.status_code == 422
            body_422 = resp_422.json()
            assert body_422["code"] == "missing_product_data"
            assert "product page url" in body_422["suggestion"].lower()
            print("[OK] 8. Missing product data returns HTTP 422 with direct product URL hint")

            # 9. Failed track on blocked store preserves last good snapshot & emits zero false alerts
            state.mode = "blocked_403"
            state.requests.clear()
            tr_blk = eng.track_store("pj_shop", auto_heal=True)
            assert not tr_blk.ok and tr_blk.status == DriftStatus.BLOCKED
            assert tr_blk.healed is False
            assert tr_blk.signals == []
            assert len(state.requests) == 1, f"Expected 1 request on blocked track, got {state.requests}"
            latest = eng.store.get_latest_by_shop("pj_shop")
            assert latest["trail-cap"]["price"] == 32.0
            print("[OK] 9. Blocked track stops in 1 request, preserves snapshot (32.0), zero false alerts")
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    run_tests()
    print("ALL DISCOVERY & ERROR TESTS PASSED!")
