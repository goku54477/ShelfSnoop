"""End-to-end API flow verification: empty state -> learn -> run 1 -> run 2 -> trends & signals."""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

import api_server
from engine import CompetitorIntelEngine
from http_client import HttpResponse


class InMemoryMockHttp:
    """Deterministic in-memory mock HTTP client (no socket binding required)."""

    def __init__(self) -> None:
        self.price = "79.00"
        self.compare_at = "99.00"
        self.in_stock = True

    def get(self, url: str, params=None, headers=None, cookies=None) -> HttpResponse:
        if url.endswith("/products.json"):
            payload = {
                "products": [
                    {
                        "id": 101,
                        "handle": "merino-hoodie",
                        "title": "Merino Tech Hoodie",
                        "vendor": "DemoBrand",
                        "variants": [
                            {
                                "id": 201,
                                "sku": "MTH-M",
                                "title": "M",
                                "price": self.price,
                                "compare_at_price": self.compare_at,
                                "available": self.in_stock,
                            },
                            {
                                "id": 202,
                                "sku": "MTH-L",
                                "title": "L",
                                "price": self.price,
                                "compare_at_price": self.compare_at,
                                "available": self.in_stock,
                            },
                        ],
                    }
                ]
            }
            return HttpResponse(
                url=url,
                status_code=200,
                text=json.dumps(payload),
                headers={"content-type": "application/json"},
                backend="mock",
                latency_ms=12,
            )
        return HttpResponse(url=url, status_code=404, text="Not Found", headers={}, backend="mock", latency_ms=5)


def run_api_flow_test() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        eng = CompetitorIntelEngine(
            recipes_dir=Path(tmp) / "recipes",
            db_path=Path(tmp) / "snapshots.db",
            min_delay=0.0,
        )
        mock_http = InMemoryMockHttp()
        eng.http = mock_http
        api_server.engine = eng

        client = TestClient(api_server.app)

        # 1. Empty state check
        r0 = client.get("/api/overview")
        assert r0.status_code == 200
        d0 = r0.json()
        assert d0["stores"] == [] and d0["products"] == [] and d0["signals"] == []
        print("[OK] 1. Empty state verified (/api/overview returns empty arrays)")

        # 2. Add competitor (/api/learn)
        r_learn = client.post(
            "/api/learn",
            json={
                "shop_id": "demobrand",
                "base_url": "https://demobrand.example",
                "name": "Demo Brand UK",
                "currency_hint": "GBP",
            },
        )
        assert r_learn.status_code == 200
        assert r_learn.json()["tier"] == "tier_1a_shopify_json"
        print("[OK] 2. Add competitor verified (/api/learn saved v1 recipe)")

        # 3. Run #1 -> single snapshot (not enough for trend chart yet)
        r_run1 = client.post("/api/track/demobrand")
        assert r_run1.status_code == 200
        assert r_run1.json()["ok"] is True
        ov1 = client.get("/api/overview").json()
        assert len(ov1["products"]) == 1
        assert len(ov1["history"][0]["points"]) == 1
        assert any(s["signal_type"] == "PROMO_ALERT" for s in ov1["signals"])
        print("[OK] 3. Run #1 verified (1 snapshot stored, PROMO_ALERT detected, trend gated at <2 runs)")

        # 4. Run #2 after price drop + stockout -> trend chart unlocked + signals fired
        mock_http.price = "64.00"
        mock_http.in_stock = False
        r_run2 = client.post("/api/track/demobrand")
        assert r_run2.status_code == 200
        ov2 = client.get("/api/overview").json()
        assert len(ov2["history"][0]["points"]) == 2
        sig_types = {s["signal_type"] for s in ov2["signals"]}
        assert "PRICE_DROP" in sig_types and "COMPETITOR_OOS_OPPORTUNITY" in sig_types
        print(f"[OK] 4. Run #2 verified (2 trend points, signals={sorted(sig_types)})")

        # 5. Frontend HTML served cleanly
        r_html = client.get("/")
        assert r_html.status_code == 200
        assert "ShelfSnoop" in r_html.text
        print("[OK] 5. Frontend HTML served at / (200 OK)")


if __name__ == "__main__":
    run_api_flow_test()
    print("ALL API FLOW TESTS PASSED!")
