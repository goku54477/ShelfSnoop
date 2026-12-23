"""Unified CompetitorIntelEngine orchestrating Learn -> Track -> Validate -> Self-Heal -> Diff."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Dict, List, Optional
from urllib.parse import urljoin

from config import DB_PATH, RECIPES_DIR
from extractors import (
    discover_product_urls,
    execute_recipe,
    extract_from_hydration,
    extract_from_json_ld,
    extract_from_meta_tags,
    parse_input_url,
    parse_json_payload_with_mapping,
    parse_shopify_product_js,
)
from guardrails import classify_access_issue, validate_extraction
from healer import attempt_self_heal, infer_mapping_deterministically, verify_canary_recipe
from http_client import ResilientHttpClient
from models import (
    DriftStatus,
    ExtractionTier,
    FieldMapping,
    LearnStoreError,
    SiteRecipe,
    TrackRunResult,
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

    def _raise_if_access_issue(self, resp, tried: List[str]) -> None:
        issue = classify_access_issue(resp)
        if issue is not None:
            code, message = issue
            suggestion = (
                "Wait a minute and try again later."
                if code == "rate_limited"
                else "ShelfSnoop does not bypass access blocks or bot challenges. Try a different public storefront."
            )
            raise LearnStoreError(
                message,
                code=code,
                http_status=resp.status_code if resp is not None else None,
                suggestion=suggestion,
                details=tried,
            )

    def _try_single_product_json(
        self,
        shop_id: str,
        display_name: str,
        origin: str,
        handle: str,
        product_url: str,
        currency_hint: str,
        tried: List[str],
    ) -> Optional[SiteRecipe]:
        """Try Shopify single-product /products/<handle>.json and /products/<handle>.js endpoints."""
        for ep in (f"/products/{handle}.json", f"/products/{handle}.js"):
            url = urljoin(origin + "/", ep.lstrip("/"))
            try:
                resp = self.http.get(url)
            except Exception as exc:
                tried.append(f"{ep} -> network error: {exc}")
                continue
            self._raise_if_access_issue(resp, tried)
            tried.append(f"{ep} -> HTTP {resp.status_code}")
            if resp.status_code != 200:
                continue
            try:
                payload = resp.json()
            except Exception:
                continue
            candidate = SiteRecipe(
                shop_id=shop_id,
                name=display_name,
                base_url=origin,
                version=1,
                tier=ExtractionTier.SHOPIFY_PRODUCT_JSON,
                endpoint_path=ep,
                query_params={},
                currency_hint=currency_hint,
                field_mapping=FieldMapping(items_path="product"),
                canary_urls=[product_url],
            )
            if ep.endswith(".js"):
                products, errors = parse_shopify_product_js(payload, url, candidate)
            else:
                products, errors = parse_json_payload_with_mapping(payload, candidate)
            report = validate_extraction(resp, products, errors)
            if report.status == DriftStatus.OK and report.valid_products:
                self.registry.save(candidate)
                return candidate
        return None

    def _try_html_fallbacks_for_urls(
        self,
        shop_id: str,
        display_name: str,
        origin: str,
        urls: List[str],
        currency_hint: str,
        tried: List[str],
    ) -> Optional[SiteRecipe]:
        """Fetch each HTML URL once and try JSON-LD -> Hydration -> Product Meta Tags."""
        for u in urls:
            try:
                resp = self.http.get(u)
            except Exception as exc:
                tried.append(f"{u} -> network error: {exc}")
                continue
            self._raise_if_access_issue(resp, tried)
            tried.append(f"{u} -> HTTP {resp.status_code}")
            if resp.status_code != 200:
                continue

            for tier, extractor in (
                (ExtractionTier.HTML_JSON_LD, extract_from_json_ld),
                (ExtractionTier.HTML_HYDRATION, extract_from_hydration),
                (ExtractionTier.HTML_META_TAGS, extract_from_meta_tags),
            ):
                candidate = SiteRecipe(
                    shop_id=shop_id,
                    name=display_name,
                    base_url=origin,
                    version=1,
                    tier=tier,
                    endpoint_path="/",
                    query_params={},
                    currency_hint=currency_hint,
                    canary_urls=[u],
                )
                prods, errs = extractor(resp.text, u, candidate)
                report = validate_extraction(resp, prods, errs)
                if report.status == DriftStatus.OK and report.valid_products:
                    self.registry.save(candidate)
                    return candidate
        return None

    def learn_store(
        self,
        shop_id: str,
        base_url: str,
        name: Optional[str] = None,
        currency_hint: str = "USD",
        canary_urls: Optional[List[str]] = None,
        limit: int = 10,
    ) -> SiteRecipe:
        """Layer 0: Discover the cleanest layout-proof extraction tier for a storefront or direct product URL."""
        origin, direct_product_url, direct_handle = parse_input_url(base_url)
        if not origin:
            raise LearnStoreError(
                "Please enter a valid http(s) storefront or product URL.",
                code="missing_product_data",
                suggestion="Example: https://www.allbirds.com or https://store.com/products/product-handle",
            )
        display_name = name or shop_id
        tried: List[str] = []

        # Path A: User pasted a direct product URL (/products/<handle>)
        if direct_product_url and direct_handle:
            recipe = self._try_single_product_json(
                shop_id, display_name, origin, direct_handle, direct_product_url, currency_hint, tried
            )
            if recipe is not None:
                return recipe

            recipe = self._try_html_fallbacks_for_urls(
                shop_id, display_name, origin, [direct_product_url], currency_hint, tried
            )
            if recipe is not None:
                return recipe

            raise LearnStoreError(
                f"No public product data found at {direct_product_url}.",
                code="missing_product_data",
                suggestion="Confirm the product URL is publicly accessible (no login required) and includes structured data (Shopify JSON, JSON-LD, or product meta tags).",
                details=tried,
            )

        # Path B: User pasted a storefront root URL
        probes = [
            (ExtractionTier.SHOPIFY_JSON, "/products.json", {"limit": limit}),
            (ExtractionTier.SHOPIFY_JSON, "/collections/all/products.json", {"limit": limit}),
            (ExtractionTier.CUSTOM_API_JSON, "/api/products", {}),
        ]
        last_network_error: Optional[str] = None
        for tier, ep, qparams in probes:
            probe_url = urljoin(origin + "/", ep.lstrip("/"))
            try:
                resp = self.http.get(probe_url, params=qparams)
            except Exception as exc:
                last_network_error = f"{type(exc).__name__}: {exc}"
                tried.append(f"{ep} -> network error: {exc}")
                continue
            self._raise_if_access_issue(resp, tried)
            tried.append(f"{ep} -> HTTP {resp.status_code}")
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
                    base_url=origin,
                    version=1,
                    tier=tier,
                    endpoint_path=ep,
                    query_params=qparams,
                    currency_hint=currency_hint,
                    field_mapping=fm,
                    canary_urls=canary_urls or [origin],
                )
                ok, products, _ = verify_canary_recipe(candidate, self.http)
                if ok:
                    discovered_urls = [p.url for p in products[:3] if p.url]
                    if discovered_urls and not canary_urls:
                        candidate = candidate.model_copy(update={"canary_urls": discovered_urls})
                    self.registry.save(candidate)
                    return candidate

        # Path C: Catalog feed missing — discover product pages via sitemaps or storefront links
        targets: List[str] = list(canary_urls) if canary_urls else []
        if not targets:
            try:
                discovered, disc_resp = discover_product_urls(origin, self.http, max_urls=3)
            except Exception as exc:
                last_network_error = f"{type(exc).__name__}: {exc}"
                discovered, disc_resp = [], None
            self._raise_if_access_issue(disc_resp, tried)
            if discovered:
                tried.append(f"sitemap/links discovered {len(discovered)} product URL(s)")
                targets = discovered
            else:
                tried.append("sitemap/links -> no product URLs found")

        # Try single-product JSON (.json / .js) on first discovered product URL
        for u in targets[:2]:
            _, p_url, p_handle = parse_input_url(u)
            if p_url and p_handle:
                recipe = self._try_single_product_json(
                    shop_id, display_name, origin, p_handle, p_url, currency_hint, tried
                )
                if recipe is not None:
                    return recipe

        # Try HTML structured-data fallbacks on discovered product pages (or homepage if none found)
        html_targets = targets or [origin]
        recipe = self._try_html_fallbacks_for_urls(
            shop_id, display_name, origin, html_targets, currency_hint, tried
        )
        if recipe is not None:
            return recipe

        if last_network_error and all("network error" in t for t in tried):
            raise LearnStoreError(
                f"Could not reach {origin} ({last_network_error}).",
                code="network_error",
                suggestion="Check the URL spelling and confirm the storefront is online.",
                details=tried,
            )

        suggestion = (
            "Try pasting a direct product page URL (for example, https://store.com/products/product-name)."
            if not targets
            else "The discovered product pages lacked readable Shopify JSON, JSON-LD, or product meta tags. Try pasting a specific in-stock product URL."
        )
        raise LearnStoreError(
            f"Could not find public product data for {shop_id} ({origin}).",
            code="missing_product_data",
            suggestion=suggestion,
            details=tried,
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

        # Layer 4: Self-Heal only on SCHEMA_DRIFT or EMPTY.
        # NEVER bypass BLOCKED/rate-limit responses, and NEVER blindly overwrite on ANOMALY.
        if report.status in (DriftStatus.SCHEMA_DRIFT, DriftStatus.EMPTY) and auto_heal:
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
