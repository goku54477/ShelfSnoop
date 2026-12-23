"""Layer 4: Zero-LLM deterministic self-healer + optional LLM semantic remapper + Canary Gate."""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

import httpx

from extractors import coerce_price, execute_recipe, parse_json_payload_with_mapping
from guardrails import is_blocked_response, validate_extraction
from http_client import ResilientHttpClient
from models import (
    DriftStatus,
    ExtractionTier,
    FieldMapping,
    ProductRecord,
    SiteRecipe,
    utc_now_iso,
)

# Deterministic synonym dictionary for zero-LLM schema healing
FIELD_SYNONYMS: Dict[str, Tuple[str, ...]] = {
    "items_path": ("products", "items", "catalog", "data.products", "data.items", "results", "entries", "records"),
    "product_id": ("id", "product_id", "productId", "uid", "sku_id", "item_id"),
    "handle": ("handle", "slug", "url_key", "permalink", "code", "id"),
    "title": ("title", "name", "product_name", "productTitle", "display_name", "label"),
    "vendor": ("vendor", "brand", "manufacturer", "maker"),
    "product_type": ("product_type", "category", "type", "collection"),
    "variants": ("variants", "skus", "options", "editions", "offers", "children"),
    "variant_id": ("id", "variant_id", "variantId", "sku_id", "sku"),
    "variant_sku": ("sku", "code", "item_code", "part_number"),
    "variant_title": ("title", "name", "option1", "label", "size"),
    "price": (
        "price",
        "unit_amount",
        "current_price",
        "sale_price",
        "offer_price",
        "final_price",
        "amount",
        "pricing.current",
        "pricing.amount",
        "price_amount",
    ),
    "compare_at_price": (
        "compare_at_price",
        "original_price",
        "list_price",
        "msrp",
        "was_price",
        "rrp",
        "regular_price",
        "pricing.original",
    ),
    "available": (
        "available",
        "in_stock",
        "in_stock_flag",
        "inStock",
        "is_available",
        "purchasable",
        "stock_status",
        "availability",
    ),
    "currency": ("currency", "price_currency", "currency_code", "currencyCode"),
}


def _find_matching_key(sample: Dict[str, Any], candidates: Tuple[str, ...]) -> Optional[str]:
    """Match exact key or case-insensitive/nested key from candidate synonyms."""
    # 1. Exact top-level or dotted match
    for cand in candidates:
        if "." in cand:
            parts = cand.split(".")
            cur: Any = sample
            ok = True
            for p in parts:
                if isinstance(cur, dict) and p in cur:
                    cur = cur[p]
                else:
                    ok = False
                    break
            if ok and cur is not None:
                return cand
        elif cand in sample and sample[cand] is not None:
            return cand

    # 2. Case-insensitive top-level match
    lower_map = {k.lower(): k for k in sample.keys()}
    for cand in candidates:
        if "." not in cand and cand.lower() in lower_map:
            return lower_map[cand.lower()]

    # 3. Substring heuristic for renamed keys (e.g. 'retail_price_gbp' -> price)
    for k, val in sample.items():
        lk = k.lower()
        for cand in candidates:
            if "." not in cand and len(cand) >= 4 and cand.lower() in lk and val is not None:
                return k
    return None


def infer_mapping_deterministically(payload: Any) -> Optional[FieldMapping]:
    """Zero-LLM structural & synonym inference of JSON FieldMapping."""
    items_path = "."
    raw_items: Optional[List[Any]] = None

    if isinstance(payload, list) and payload and isinstance(payload[0], dict):
        items_path = "."
        raw_items = payload
    elif isinstance(payload, dict):
        # Try known container paths first
        for cand in FIELD_SYNONYMS["items_path"]:
            cur: Any = payload
            ok = True
            for p in cand.split("."):
                if isinstance(cur, dict) and p in cur:
                    cur = cur[p]
                else:
                    ok = False
                    break
            if ok and isinstance(cur, list) and cur and isinstance(cur[0], dict):
                items_path = cand
                raw_items = cur
                break
        # Fallback: first non-empty list of dicts in top-level keys
        if raw_items is None:
            for k, v in payload.items():
                if isinstance(v, list) and v and isinstance(v[0], dict):
                    items_path = k
                    raw_items = v
                    break

    if not raw_items:
        return None

    sample_item = raw_items[0]
    variants_key = _find_matching_key(sample_item, FIELD_SYNONYMS["variants"])
    sample_variant = (
        sample_item[variants_key][0]
        if variants_key
        and isinstance(sample_item.get(variants_key), list)
        and sample_item[variants_key]
        and isinstance(sample_item[variants_key][0], dict)
        else sample_item
    )

    price_key = _find_matching_key(sample_variant, FIELD_SYNONYMS["price"])
    if price_key is None:
        # Fallback: find first numeric-looking field in variant whose value > 0
        for k, v in sample_variant.items():
            if any(bad in k.lower() for bad in ("id", "qty", "count", "weight", "gram", "index", "pos")):
                continue
            pv = coerce_price(v)
            if pv is not None and pv > 0:
                price_key = k
                break

    title_key = _find_matching_key(sample_item, FIELD_SYNONYMS["title"])
    if not price_key or not title_key:
        return None

    return FieldMapping(
        items_path=items_path,
        product_id=_find_matching_key(sample_item, FIELD_SYNONYMS["product_id"]) or "id",
        handle=_find_matching_key(sample_item, FIELD_SYNONYMS["handle"]) or title_key,
        title=title_key,
        vendor=_find_matching_key(sample_item, FIELD_SYNONYMS["vendor"]) or "vendor",
        product_type=_find_matching_key(sample_item, FIELD_SYNONYMS["product_type"]) or "product_type",
        variants=variants_key or "variants",
        variant_id=_find_matching_key(sample_variant, FIELD_SYNONYMS["variant_id"]) or "id",
        variant_sku=_find_matching_key(sample_variant, FIELD_SYNONYMS["variant_sku"]) or "sku",
        variant_title=_find_matching_key(sample_variant, FIELD_SYNONYMS["variant_title"]) or "title",
        price=price_key,
        compare_at_price=_find_matching_key(sample_variant, FIELD_SYNONYMS["compare_at_price"]) or "compare_at_price",
        available=_find_matching_key(sample_variant, FIELD_SYNONYMS["available"]) or "available",
        currency=_find_matching_key(sample_item, FIELD_SYNONYMS["currency"]) or "currency",
    )


def infer_mapping_with_optional_llm(payload: Any) -> Optional[FieldMapping]:
    """Optional LLM semantic field remapper (only runs if ANTHROPIC_API_KEY or OPENAI_API_KEY is set)."""
    anthropic_key = os.environ.get("ANTHROPIC_API_KEY")
    openai_key = os.environ.get("OPENAI_API_KEY")
    if not anthropic_key and not openai_key:
        return None

    sample_json = json.dumps(payload, default=str)[:3500]
    prompt = (
        "You are a JSON schema mapper for an e-commerce competitor tracker. "
        "Given this sample JSON payload from a store API, return ONLY a valid JSON object matching these keys: "
        '{"items_path","product_id","handle","title","vendor","product_type","variants",'
        '"variant_id","variant_sku","variant_title","price","compare_at_price","available","currency"}. '
        "Use dotted paths if nested. No markdown fences or prose.\n\n"
        f"SAMPLE:\n{sample_json}"
    )

    try:
        if anthropic_key:
            resp = httpx.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": anthropic_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": os.environ.get("SCI_ANTHROPIC_MODEL", "claude-haiku-4-5-20251001"),
                    "max_tokens": 400,
                    "messages": [{"role": "user", "content": prompt}],
                },
                timeout=15.0,
            )
            resp.raise_for_status()
            text = resp.json()["content"][0]["text"].strip()
        else:
            resp = httpx.post(
                "https://api.openai.com/v1/chat/completions",
                headers={
                    "Authorization": f"Bearer {openai_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "model": os.environ.get("SCI_OPENAI_MODEL", "gpt-4o-mini"),
                    "temperature": 0,
                    "messages": [{"role": "user", "content": prompt}],
                },
                timeout=15.0,
            )
            resp.raise_for_status()
            text = resp.json()["choices"][0]["message"]["content"].strip()

        # Strip optional code fences if model included them
        if text.startswith("```"):
            text = text.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
        mapping_dict = json.loads(text)
        return FieldMapping(**mapping_dict)
    except Exception:
        return None


def verify_canary_recipe(
    candidate: SiteRecipe,
    http_client: ResilientHttpClient,
) -> Tuple[bool, List[ProductRecord], List[str]]:
    """Canary Gate: Replay candidate recipe before promoting it to production."""
    resp, products, errors = execute_recipe(candidate, http_client)
    report = validate_extraction(resp, products, errors)
    if report.status == DriftStatus.OK and len(report.valid_products) >= 1:
        return True, report.valid_products, []
    return False, [], report.errors + report.anomalies


def attempt_self_heal(
    recipe: SiteRecipe,
    http_client: ResilientHttpClient,
    last_resp_text: Optional[str] = None,
    reason: str = "drift",
) -> Tuple[Optional[SiteRecipe], List[ProductRecord], Optional[str]]:
    """
    Canary-gated self-healing waterfall:
      1. Deterministic JSON field remapping on current endpoint (zero LLM)
      2. Optional LLM semantic field remapping (only if API key configured)
      3. Alternate endpoint / tier discovery (Shopify JSON -> Custom API -> JSON-LD -> Hydration -> Browser)
    Only returns a promoted recipe if Canary Replay passes strict validation.
    """
    candidates: List[Tuple[str, SiteRecipe]] = []

    # Step 1 & 2: If current endpoint returned JSON with drifted field names, remap fields first
    if last_resp_text:
        try:
            payload = json.loads(last_resp_text)
        except Exception:
            payload = None

        if payload is not None:
            det_mapping = infer_mapping_deterministically(payload)
            if det_mapping is not None:
                candidates.append(
                    (
                        "deterministic_schema_remap",
                        recipe.model_copy(
                            update={
                                "version": recipe.version + 1,
                                "field_mapping": det_mapping,
                                "last_verified_at": utc_now_iso(),
                            }
                        ),
                    )
                )

            llm_mapping = infer_mapping_with_optional_llm(payload)
            if llm_mapping is not None:
                candidates.append(
                    (
                        "llm_semantic_remap",
                        recipe.model_copy(
                            update={
                                "version": recipe.version + 1,
                                "field_mapping": llm_mapping,
                                "last_verified_at": utc_now_iso(),
                            }
                        ),
                    )
                )

    # Step 3: Probe alternate layout-proof endpoints and tiers
    base = recipe.base_url.rstrip("/")
    alt_endpoints = [
        (ExtractionTier.SHOPIFY_JSON, "/products.json", {"limit": 10}, "fallback_shopify_products_json"),
        (ExtractionTier.SHOPIFY_JSON, "/collections/all/products.json", {"limit": 10}, "fallback_shopify_collection_json"),
        (ExtractionTier.CUSTOM_API_JSON, "/api/products", {}, "fallback_custom_api_products"),
        (ExtractionTier.CUSTOM_API_JSON, "/api/v2/catalog", {}, "fallback_custom_api_v2"),
    ]
    for tier, ep, qparams, label in alt_endpoints:
        if tier == recipe.tier and ep == recipe.endpoint_path:
            continue
        # Quick probe to allow deterministic schema remap on alternate JSON endpoints too
        url = urljoin(base + "/", ep.lstrip("/"))
        probe = http_client.get(url, params=qparams)
        if is_blocked_response(probe):
            # Respect access rules / rate limits — do not probe alternate endpoints on block
            return None, [], None
        if probe.status_code == 200:
            fm = FieldMapping()
            try:
                inferred = infer_mapping_deterministically(probe.json())
                if inferred is not None:
                    fm = inferred
            except Exception:
                pass
            candidates.append(
                (
                    label,
                    recipe.model_copy(
                        update={
                            "version": recipe.version + 1,
                            "tier": tier,
                            "endpoint_path": ep,
                            "query_params": qparams,
                            "field_mapping": fm,
                            "last_verified_at": utc_now_iso(),
                        }
                    ),
                )
            )

    # Step 4: Layout-proof HTML fallbacks (JSON-LD, __NEXT_DATA__ hydration, OpenGraph/product meta tags)
    html_targets = recipe.canary_urls or [base]
    for tier, label in (
        (ExtractionTier.HTML_JSON_LD, "fallback_html_json_ld"),
        (ExtractionTier.HTML_HYDRATION, "fallback_html_hydration"),
        (ExtractionTier.HTML_META_TAGS, "fallback_html_meta_tags"),
    ):
        candidates.append(
            (
                label,
                recipe.model_copy(
                    update={
                        "version": recipe.version + 1,
                        "tier": tier,
                        "endpoint_path": "/",
                        "query_params": {},
                        "canary_urls": html_targets,
                        "last_verified_at": utc_now_iso(),
                    }
                ),
            )
        )

    # Step 5: Tier 2 Browser network interception (only if Playwright installed)
    candidates.append(
        (
            "fallback_tier2_browser_network",
            recipe.model_copy(
                update={
                    "version": recipe.version + 1,
                    "tier": ExtractionTier.BROWSER_NETWORK,
                    "canary_urls": html_targets,
                    "last_verified_at": utc_now_iso(),
                }
            ),
        )
    )

    # Canary Gate: test each candidate in priority order, promote ONLY on verified pass
    for method_name, candidate in candidates:
        ok, products, _ = verify_canary_recipe(candidate, http_client)
        if ok:
            history = list(recipe.heal_history)
            history.append(
                {
                    "timestamp": utc_now_iso(),
                    "from_version": recipe.version,
                    "to_version": candidate.version,
                    "reason": reason,
                    "method": method_name,
                    "new_tier": candidate.tier.value,
                    "new_endpoint": candidate.endpoint_path,
                    "canary_products_verified": len(products),
                }
            )
            promoted = candidate.model_copy(update={"heal_history": history})
            return promoted, products, method_name

    return None, [], None
