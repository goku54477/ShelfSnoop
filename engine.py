"""Unified CompetitorIntelEngine orchestrating Learn -> Track -> Validate -> Self-Heal -> Diff."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urljoin

from config import DB_PATH, RECIPES_DIR
from extractors import execute_recipe
from guardrails import validate_extraction
from healer import attempt_self_heal, infer_mapping_deterministically, verify_canary_recipe
from http_client import ResilientHttpClient
from models import (
    DriftStatus,
    ExtractionTier,
    FieldMapping,
    SiteRecipe,
    TrackRunResult,
    utc_now_iso,
)
from storage import RecipeRegistry, SnapshotStore, compute_dtc_signals


class CompetitorIntelEngine:
    """5-layer layout-proof, self-healing Shopify & DTC competitor intelligence engine."""

    def __init__(
        self,
        recipes_dir: Path = RECIPES_DIR,
        db_path: Path = DB_PATH,
        proxy: Optional[str] = None,
        min_delay: float = 0.2,
    ) -> None:
        self.registry = RecipeRegistry(recipes_dir)
        self.store = SnapshotStore(db_path)
        self.http = ResilientHttpClient(proxy=proxy, min_delay=min_delay)

    def learn_store(
        self,
        shop_id: str,
        base_url: str,
        name: Optional[str] = None,
        currency_hint: str = "USD",
        canary_urls: Optional[List[str]] = None,
        limit: int = 10,
    ) -> SiteRecipe:
        """Layer 0: Discover the cleanest layout-proof extraction tier and save a verified recipe."""
        clean_base = base_url.rstrip("/")
        display_name = name or shop_id

        # Candidate discovery order: Shopify native JSON -> Custom JSON -> JSON-LD -> Hydration
        probes = [
            (ExtractionTier.SHOPIFY_JSON, "/products.json", {"limit": limit}),
            (ExtractionTier.SHOPIFY_JSON, "/collections/all/products.json", {"limit": limit}),
            (ExtractionTier.CUSTOM_API_JSON, "/api/products", {}),
        ]

        for tier, ep, qparams in probes:
            probe_url = urljoin(clean_base + "/", ep.lstrip("/"))
            resp = self.http.get(probe_url, params=qparams)
            if resp.status_code == 200:
                fm = FieldMapping()
                try:
                    inferred = infer_mapping_deterministically(resp.json())
                    if inferred is not None:
                        fm = inferred
                except Exception:
                    pass
                candidate = SiteRecipe(
                    shop_id=shop_id,
                    name=display_name,
                    base_url=clean_base,
                    version=1,
                    tier=tier,
                    endpoint_path=ep,
                    query_params=qparams,
                    currency_hint=currency_hint,
                    field_mapping=fm,
                    canary_urls=canary_urls or [clean_base],
                )
                ok, products, _ = verify_canary_recipe(candidate, self.http)
                if ok:
                    # Enrich canary URLs with real discovered product URLs for future HTML/JSON-LD healing
                    discovered_urls = [p.url for p in products[:3] if p.url]
                    if discovered_urls and not canary_urls:
                        candidate = candidate.model_copy(update={"canary_urls": discovered_urls})
                    self.registry.save(candidate)
                    return candidate

        # Fallback to layout-proof HTML JSON-LD or __NEXT_DATA__ hydration
        targets = canary_urls or [clean_base]
        for tier in (ExtractionTier.HTML_JSON_LD, ExtractionTier.HTML_HYDRATION):
            candidate = SiteRecipe(
                shop_id=shop_id,
                name=display_name,
                base_url=clean_base,
                version=1,
                tier=tier,
                endpoint_path="/",
                query_params={},
                currency_hint=currency_hint,
                canary_urls=targets,
            )
            ok, _, _ = verify_canary_recipe(candidate, self.http)
            if ok:
                self.registry.save(candidate)
                return candidate

        raise RuntimeError(
            f"Could not learn a verified layout-proof recipe for {shop_id} ({clean_base}). "
            "Provide product canary_urls or enable Playwright Tier 2."
        )

    def track_store(self, shop_id: str, auto_heal: bool = True) -> TrackRunResult:
        """Execute Layer 1 -> Layer 3 Guardrails -> Layer 4 Canary Self-Heal -> SQLite Diff."""
        t0 = time.monotonic()
        recipe = self.registry.load(shop_id)
        if recipe is None:
            raise ValueError(f"No recipe found for shop_id='{shop_id}'. Run learn_store() first.")

        previous = self.store.get_latest_by_shop(shop_id)
        prev_prices = {h: float(row["price"]) for h, row in previous.items()}

        resp, products, errors = execute_recipe(recipe, self.http)
        report = validate_extraction(resp, products, errors, previous_prices=prev_prices)

        healed = False
        heal_method: Optional[str] = None
        active_recipe = recipe

        # Layer 4: Self-Heal only on SCHEMA_DRIFT, BLOCKED, or EMPTY (never blindly overwrite on ANOMALY)
        if report.status != DriftStatus.OK and auto_heal:
            raw_text = resp.text if resp is not None else None
            promoted, healed_products, method = attempt_self_heal(
                recipe,
                self.http,
                last_resp_text=raw_text,
                reason=f"{report.status.value}: {'; '.join(report.errors[:2])}",
            )
            if promoted is not None and healed_products:
                self.registry.save(promoted)
                active_recipe = promoted
                healed = True
                heal_method = method
                # Re-validate healed products against previous prices
                report = validate_extraction(None, healed_products, [], previous_prices=prev_prices)

        signals = []
        if report.status == DriftStatus.OK and report.valid_products:
            signals = compute_dtc_signals(shop_id, previous, report.valid_products)
            self.store.save_snapshots(report.valid_products)
            self.store.save_signals(signals)

        latency_ms = int((time.monotonic() - t0) * 1000)
        return TrackRunResult(
            shop_id=shop_id,
            ok=report.status == DriftStatus.OK,
            status=report.status,
            tier_used=active_recipe.tier,
            recipe_version=active_recipe.version,
            healed=healed,
            heal_method=heal_method,
            products_extracted=len(report.valid_products),
            latency_ms=latency_ms,
            errors=report.errors,
            anomalies=report.anomalies,
            signals=signals,
            sample_products=[
                {
                    "handle": p.handle,
                    "title": p.title,
                    "price": p.price,
                    "compare_at_price": p.compare_at_price,
                    "discount_pct": p.discount_pct,
                    "currency": p.currency,
                    "available": p.available,
                    "variants_in_stock": f"{p.variants_in_stock}/{p.variants_total}",
                }
                for p in report.valid_products[:5]
            ],
        )

    def check_health(self) -> List[Dict]:
        """Return health & self-heal audit status across all learned competitor recipes."""
        out = []
        for r in self.registry.list_all():
            out.append(
                {
                    "shop_id": r.shop_id,
                    "name": r.name,
                    "base_url": r.base_url,
                    "version": r.version,
                    "tier": r.tier.value,
                    "endpoint": r.endpoint_path,
                    "heal_count": len(r.heal_history),
                    "last_verified_at": r.last_verified_at,
                }
            )
        return out
