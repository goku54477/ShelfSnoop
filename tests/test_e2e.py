"""End-to-end test suite: Live Shopify DTC stores + Breakage & Canary Self-Healing Simulator."""

from __future__ import annotations

import json
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Dict

# Ensure project root is importable
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config import DEFAULT_COMPETITORS
from engine import CompetitorIntelEngine
from models import DriftStatus, ExtractionTier


class MutableStoreState:
    """Controls a local mock Shopify/DTC store to simulate real-world breakages."""

    def __init__(self) -> None:
        self.mode = "shopify_v1"
        self.html_layout_version = 1
        self.price_hoodie = "79.00"
        self.hoodie_in_stock = True
        self.include_new_sku = False


def make_handler(state: MutableStoreState):
    class MockShopHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return  # Keep test output clean

        def _send(self, code: int, body: str, content_type: str) -> None:
            raw = body.encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):  # noqa: N802
            path = self.path.split("?")[0]

            # Endpoint 1: Standard Shopify /products.json
            if path == "/products.json":
                if state.mode == "shopify_v1":
                    products = [
                        {
                            "id": 1001,
                            "handle": "merino-hoodie",
                            "title": "Merino Tech Hoodie",
                            "vendor": "MockDTC",
                            "product_type": "Apparel",
                            "variants": [
                                {
                                    "id": 2001,
                                    "sku": "MTH-M",
                                    "title": "M",
                                    "price": state.price_hoodie,
                                    "compare_at_price": "99.00",
                                    "available": state.hoodie_in_stock,
                                },
                                {
                                    "id": 2002,
                                    "sku": "MTH-L",
                                    "title": "L",
                                    "price": state.price_hoodie,
                                    "compare_at_price": "99.00",
                                    "available": state.hoodie_in_stock,
                                },
                            ],
                        }
                    ]
                    if state.include_new_sku:
                        products.append(
                            {
                                "id": 1002,
                                "handle": "ultralight-cap",
                                "title": "Ultralight Run Cap",
                                "vendor": "MockDTC",
                                "variants": [
                                    {"id": 2003, "sku": "URC-OS", "title": "One Size", "price": "32.00", "available": True}
                                ],
                            }
                        )
                    self._send(200, json.dumps({"products": products}), "application/json")
                    return

                if state.mode == "schema_mutated":
                    # Backend renamed every key: products->catalog, title->product_name, price->unit_amount, available->in_stock_flag
                    payload = {
                        "catalog": [
                            {
                                "productId": 1001,
                                "slug": "merino-hoodie",
                                "product_name": "Merino Tech Hoodie",
                                "brand": "MockDTC",
                                "skus": [
                                    {
                                        "sku_id": 2001,
                                        "code": "MTH-M",
                                        "size": "M",
                                        "unit_amount": "64.00",
                                        "original_price": "99.00",
                                        "in_stock_flag": True,
                                    }
                                ],
                            }
                        ]
                    }
                    self._send(200, json.dumps(payload), "application/json")
                    return

                if state.mode == "silent_corruption":
                    # HTTP 200 OK but price silently corrupted to 0.00!
                    payload = {
                        "products": [
                            {
                                "id": 1001,
                                "handle": "merino-hoodie",
                                "title": "Merino Tech Hoodie",
                                "variants": [{"id": 2001, "price": "0.00", "available": True}],
                            }
                        ]
                    }
                    self._send(200, json.dumps(payload), "application/json")
                    return

                if state.mode == "endpoint_removed":
                    self._send(404, "Not Found", "text/plain")
                    return

            # Endpoint 2: Product HTML page with JSON-LD (completely changes CSS classes on redesign)
            if path in ("/", "/products/merino-hoodie"):
                if state.mode == "silent_corruption":
                    self._send(200, "<html><body>Empty page</body></html>", "text/html")
                    return
                css_wrapper = (
                    '<div class="old-grid-v1"><span class="old-price">£79</span></div>'
                    if state.html_layout_version == 1
                    else '<section data-v2="redesigned-tailwind-theme"><p class="new-badge">Redesigned UI</p></section>'
                )
                jsonld = {
                    "@context": "https://schema.org",
                    "@type": "Product",
                    "name": "Merino Tech Hoodie",
                    "sku": "MTH-M",
                    "brand": {"@type": "Brand", "name": "MockDTC"},
                    "url": f"http://127.0.0.1:{self.server.server_port}/products/merino-hoodie",
                    "offers": {
                        "@type": "Offer",
                        "price": "74.00",
                        "priceCurrency": "GBP",
                        "availability": "https://schema.org/InStock",
                    },
                }
                html = (
                    f"<html><head><script type='application/ld+json'>{json.dumps(jsonld)}</script></head>"
                    f"<body>{css_wrapper}</body></html>"
                )
                self._send(200, html, "text/html")
                return

            self._send(404, "Not Found", "text/plain")

    return MockShopHandler


def run_mock_resilience_tests() -> Dict[str, str]:
    results: Dict[str, str] = {}
    state = MutableStoreState()
    server = HTTPServer(("127.0.0.1", 0), make_handler(state))
    port = server.server_port
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        with tempfile.TemporaryDirectory() as tmp:
            engine = CompetitorIntelEngine(
                recipes_dir=Path(tmp) / "recipes",
                db_path=Path(tmp) / "snapshots.db",
                min_delay=0.0,
            )
            base_url = f"http://127.0.0.1:{port}"

            # 1. Learn + Initial Track
            recipe = engine.learn_store("mock_dtc", base_url, name="Mock DTC", currency_hint="GBP")
            assert recipe.tier == ExtractionTier.SHOPIFY_JSON
            r1 = engine.track_store("mock_dtc")
            assert r1.ok and r1.products_extracted == 1 and r1.recipe_version == 1
            results["1_learn_and_replay"] = f"PASS (tier={r1.tier_used.value}, products={r1.products_extracted})"

            # 2. Complete HTML/CSS Redesign -> Zero breakage
            state.html_layout_version = 2
            r2 = engine.track_store("mock_dtc")
            assert r2.ok and not r2.healed and r2.recipe_version == 1
            results["2_html_css_redesign_immunity"] = "PASS (zero breakage, no heal needed, v1 intact)"

            # 3. DTC Operator Diffing (price drop + stockout + new SKU)
            state.price_hoodie = "65.00"
            state.hoodie_in_stock = False
            state.include_new_sku = True
            r3 = engine.track_store("mock_dtc")
            sig_types = {s.signal_type for s in r3.signals}
            assert "PRICE_DROP" in sig_types
            assert "COMPETITOR_OOS_OPPORTUNITY" in sig_types
            assert "NEW_SKU" in sig_types
            results["3_dtc_operator_signals"] = f"PASS (detected {sorted(sig_types)})"

            # 4. Backend JSON Schema Mutation -> Zero-LLM Deterministic Self-Heal + Canary Gate
            state.mode = "schema_mutated"
            r4 = engine.track_store("mock_dtc")
            assert r4.ok and r4.healed and r4.heal_method == "deterministic_schema_remap"
            assert r4.recipe_version == 2
            assert r4.sample_products[0]["price"] == 64.0
            results["4_schema_drift_deterministic_heal"] = (
                f"PASS (auto-healed via {r4.heal_method} -> v{r4.recipe_version}, price=64.0)"
            )

            # 5. Endpoint 404 Removal -> Auto-Heal Waterfall to Layout-Proof JSON-LD + Canary Gate
            state.mode = "endpoint_removed"
            r5 = engine.track_store("mock_dtc")
            assert r5.ok and r5.healed and r5.tier_used == ExtractionTier.HTML_JSON_LD
            assert r5.recipe_version == 3
            assert r5.sample_products[0]["price"] == 74.0
            results["5_endpoint_404_jsonld_heal"] = (
                f"PASS (auto-healed to {r5.tier_used.value} -> v{r5.recipe_version}, price=74.0)"
            )

            # 6. Silent 200 OK Corruption (price=0.00) -> Guardrail Blocks DB Pollution & Rollback Holds
            # Reset recipe back to Shopify JSON first to test silent 200 corruption on API
            state.mode = "shopify_v1"
            engine.learn_store("mock_corrupt", base_url, name="Mock Corrupt", currency_hint="GBP")
            r_base = engine.track_store("mock_corrupt")
            assert r_base.ok
            state.mode = "silent_corruption"
            r6 = engine.track_store("mock_corrupt")
            assert not r6.ok
            assert r6.status in (DriftStatus.SCHEMA_DRIFT, DriftStatus.ANOMALY)
            assert r6.recipe_version == 1  # Canary gate refused to promote broken recipe!
            # Verify SQLite still holds clean previous price, not 0.00
            latest = engine.store.get_latest_by_shop("mock_corrupt")
            assert latest["merino-hoodie"]["price"] == 65.0
            results["6_silent_200_corruption_guardrail"] = (
                f"PASS (blocked corrupt data, status={r6.status.value}, v1 preserved, DB price intact=65.0)"
            )
    finally:
        server.shutdown()

    return results


def run_live_shopify_tests() -> Dict[str, str]:
    results: Dict[str, str] = {}
    with tempfile.TemporaryDirectory() as tmp:
        engine = CompetitorIntelEngine(
            recipes_dir=Path(tmp) / "recipes",
            db_path=Path(tmp) / "snapshots.db",
            min_delay=0.25,
        )
        for comp in DEFAULT_COMPETITORS:
            shop_id = comp["shop_id"]
            recipe = engine.learn_store(
                shop_id=shop_id,
                base_url=comp["base_url"],
                name=comp["name"],
                currency_hint=comp["currency_hint"],
                limit=5,
            )
            res = engine.track_store(shop_id)
            assert res.ok and res.products_extracted >= 1, f"Live test failed for {shop_id}: {res.errors}"
            sample = res.sample_products[0]
            results[f"live_{shop_id}"] = (
                f"PASS ({recipe.tier.value}, {res.products_extracted} products, {res.latency_ms}ms, "
                f"sample='{sample['title']}' @ {sample['currency']} {sample['price']})"
            )
    return results


if __name__ == "__main__":
    print("=== Running Mock Breakage & Self-Healing E2E Tests ===")
    mock_res = run_mock_resilience_tests()
    for k, v in mock_res.items():
        print(f"  [OK] {k}: {v}")

    print("\n=== Running Live UK/IE/Global Shopify DTC Store Tests ===")
    live_res = run_live_shopify_tests()
    for k, v in live_res.items():
        print(f"  [OK] {k}: {v}")

    print("\nALL E2E TESTS PASSED!")
