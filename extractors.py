"""Multi-tier layout-independent extractors: Shopify/Custom JSON, JSON-LD, Hydration, and optional Browser."""

from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from http_client import HttpResponse, ResilientHttpClient
from models import ExtractionTier, FieldMapping, ProductRecord, SiteRecipe, VariantRecord


def resolve_dotted(obj: Any, path: str, default: Any = None) -> Any:
    """Resolve a dotted key path like 'pricing.current.amount' safely."""
    if obj is None or not path:
        return default
    if path == ".":
        return obj
    cur = obj
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list):
            try:
                cur = cur[int(part)]
            except (ValueError, IndexError):
                return default
        else:
            return default
    return cur


def coerce_price(value: Any) -> Optional[float]:
    """Parse numeric or string prices like '69.00', '£49.99', or {'amount': 49.99}."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        for k in ("amount", "value", "price", "cents"):
            if k in value:
                v = coerce_price(value[k])
                if v is not None:
                    return v / 100.0 if k == "cents" else v
        return None
    if isinstance(value, str):
        cleaned = re.sub(r"[^0-9.\-]", "", value.replace(",", ""))
        if not cleaned or cleaned in (".", "-"):
            return None
        try:
            return float(cleaned)
        except ValueError:
            return None
    return None


def coerce_bool(value: Any, default: bool = True) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value > 0
    if isinstance(value, str):
        low = value.strip().lower()
        if any(tok in low for tok in ("instock", "in_stock", "available", "true", "yes", "1")):
            return True
        if any(tok in low for tok in ("outofstock", "out_of_stock", "soldout", "false", "no", "0")):
            return False
    return default


def parse_json_payload_with_mapping(
    payload: Any,
    recipe: SiteRecipe,
) -> Tuple[List[ProductRecord], List[str]]:
    """Parse a JSON payload (Shopify or custom API) using recipe.field_mapping."""
    fm: FieldMapping = recipe.field_mapping
    raw_items = resolve_dotted(payload, fm.items_path)
    if isinstance(raw_items, dict):
        raw_items = [raw_items]
    elif raw_items is None and isinstance(payload, list):
        raw_items = payload
    elif raw_items is None and isinstance(payload, dict) and "product" in payload:
        raw_items = [payload["product"]]

    if not isinstance(raw_items, list) or not raw_items:
        return [], [f"No items found at path '{fm.items_path}'"]

    products: List[ProductRecord] = []
    errors: List[str] = []

    for idx, item in enumerate(raw_items):
        if not isinstance(item, dict):
            errors.append(f"Item {idx} is not a JSON object")
            continue

        try:
            raw_id = resolve_dotted(item, fm.product_id) or resolve_dotted(item, "handle") or str(idx)
            handle = str(resolve_dotted(item, fm.handle) or raw_id).strip()
            title = str(resolve_dotted(item, fm.title) or "").strip()
            vendor = resolve_dotted(item, fm.vendor)
            product_type = resolve_dotted(item, fm.product_type)
            currency = str(resolve_dotted(item, fm.currency) or recipe.currency_hint or "USD").upper()
            url = resolve_dotted(item, "url") or urljoin(recipe.base_url.rstrip("/") + "/", f"products/{handle}")

            raw_variants = resolve_dotted(item, fm.variants)
            variants: List[VariantRecord] = []

            if isinstance(raw_variants, list) and raw_variants:
                for v_idx, v in enumerate(raw_variants):
                    if not isinstance(v, dict):
                        continue
                    v_price = coerce_price(resolve_dotted(v, fm.price))
                    if v_price is None:
                        continue
                    v_cmp = coerce_price(resolve_dotted(v, fm.compare_at_price))
                    v_avail_raw = resolve_dotted(v, fm.available)
                    v_avail = coerce_bool(v_avail_raw, default=True)
                    variants.append(
                        VariantRecord(
                            variant_id=str(resolve_dotted(v, fm.variant_id) or f"{raw_id}-{v_idx}"),
                            sku=str(resolve_dotted(v, fm.variant_sku)) if resolve_dotted(v, fm.variant_sku) else None,
                            title=str(resolve_dotted(v, fm.variant_title) or "Default"),
                            price=v_price,
                            compare_at_price=v_cmp,
                            available=v_avail,
                        )
                    )

            if variants:
                # Primary price = lowest available variant price, or lowest overall
                avail_variants = [v for v in variants if v.available]
                ref = min(avail_variants or variants, key=lambda v: v.price)
                price = ref.price
                compare_at = ref.compare_at_price
                discount_pct = ref.discount_pct
                available = len(avail_variants) > 0
                variants_total = len(variants)
                variants_in_stock = len(avail_variants)
            else:
                direct_price = coerce_price(resolve_dotted(item, fm.price))
                if direct_price is None:
                    errors.append(f"Item '{handle}' missing valid price at '{fm.price}'")
                    continue
                compare_at = coerce_price(resolve_dotted(item, fm.compare_at_price))
                available = coerce_bool(resolve_dotted(item, fm.available), default=True)
                v_rec = VariantRecord(
                    variant_id=str(raw_id),
                    sku=str(resolve_dotted(item, fm.variant_sku)) if resolve_dotted(item, fm.variant_sku) else None,
                    title="Default",
                    price=direct_price,
                    compare_at_price=compare_at,
                    available=available,
                )
                variants = [v_rec]
                price = v_rec.price
                discount_pct = v_rec.discount_pct
                variants_total = 1
                variants_in_stock = 1 if available else 0

            products.append(
                ProductRecord(
                    shop_id=recipe.shop_id,
                    product_id=str(raw_id),
                    handle=handle,
                    title=title,
                    vendor=str(vendor) if vendor else None,
                    product_type=str(product_type) if product_type else None,
                    url=str(url),
                    currency=currency,
                    price=price,
                    compare_at_price=compare_at,
                    discount_pct=discount_pct,
                    available=available,
                    variants_total=variants_total,
                    variants_in_stock=variants_in_stock,
                    variants=variants,
                )
            )
        except Exception as exc:
            errors.append(f"Item {idx} validation error: {exc}")

    return products, errors


def _flatten_jsonld_objects(data: Any) -> List[Dict[str, Any]]:
    found: List[Dict[str, Any]] = []
    if isinstance(data, list):
        for elem in data:
            found.extend(_flatten_jsonld_objects(elem))
    elif isinstance(data, dict):
        if "@graph" in data and isinstance(data["@graph"], list):
            found.extend(_flatten_jsonld_objects(data["@graph"]))
        t = data.get("@type")
        types = t if isinstance(t, list) else [t]
        if any(str(x).lower() in ("product", "productgroup") for x in types if x):
            found.append(data)
        if "itemListElement" in data and isinstance(data["itemListElement"], list):
            for el in data["itemListElement"]:
                if isinstance(el, dict) and "item" in el:
                    found.extend(_flatten_jsonld_objects(el["item"]))
    return found


def extract_from_json_ld(html: str, page_url: str, recipe: SiteRecipe) -> Tuple[List[ProductRecord], List[str]]:
    """Tier 1B: Layout-proof extraction from <script type='application/ld+json'>."""
    soup = BeautifulSoup(html, "html.parser")
    scripts = soup.find_all("script", attrs={"type": re.compile(r"application/ld\+json", re.I)})
    products: List[ProductRecord] = []
    errors: List[str] = []

    for script in scripts:
        raw = script.string or script.get_text()
        if not raw or not raw.strip():
            continue
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            continue

        for obj in _flatten_jsonld_objects(parsed):
            try:
                title = str(obj.get("name") or "").strip()
                sku = str(obj.get("sku") or obj.get("productID") or "").strip() or None
                prod_url = str(obj.get("url") or page_url)
                handle = prod_url.rstrip("/").split("/")[-1].split("?")[0] or re.sub(r"\W+", "-", title.lower())
                brand = obj.get("brand")
                vendor = brand.get("name") if isinstance(brand, dict) else (str(brand) if brand else None)

                offers_raw = obj.get("offers") or obj.get("hasVariant") or []
                if isinstance(offers_raw, dict):
                    offers_list = offers_raw.get("offers") if isinstance(offers_raw.get("offers"), list) else [offers_raw]
                elif isinstance(offers_raw, list):
                    offers_list = offers_raw
                else:
                    offers_list = []

                variants: List[VariantRecord] = []
                currency = recipe.currency_hint or "USD"

                for idx, off in enumerate(offers_list):
                    if not isinstance(off, dict):
                        continue
                    # Support ProductGroup hasVariant nesting
                    inner_offer = off.get("offers") if isinstance(off.get("offers"), dict) else off
                    p_val = coerce_price(inner_offer.get("price") or inner_offer.get("lowPrice"))
                    if p_val is None:
                        continue
                    if inner_offer.get("priceCurrency"):
                        currency = str(inner_offer["priceCurrency"]).upper()
                    avail = coerce_bool(inner_offer.get("availability"), default=True)
                    v_title = str(off.get("name") or inner_offer.get("name") or f"Variant {idx + 1}")
                    v_sku = str(off.get("sku") or inner_offer.get("sku") or sku or f"{handle}-{idx}")
                    variants.append(
                        VariantRecord(
                            variant_id=v_sku,
                            sku=v_sku,
                            title=v_title,
                            price=p_val,
                            compare_at_price=coerce_price(inner_offer.get("highPrice")),
                            available=avail,
                        )
                    )

                if not variants:
                    errors.append(f"JSON-LD product '{title}' had no valid price offers")
                    continue

                avail_v = [v for v in variants if v.available]
                ref = min(avail_v or variants, key=lambda v: v.price)
                products.append(
                    ProductRecord(
                        shop_id=recipe.shop_id,
                        product_id=sku or handle,
                        handle=handle,
                        title=title,
                        vendor=vendor,
                        url=prod_url,
                        currency=currency,
                        price=ref.price,
                        compare_at_price=ref.compare_at_price,
                        discount_pct=ref.discount_pct,
                        available=len(avail_v) > 0,
                        variants_total=len(variants),
                        variants_in_stock=len(avail_v),
                        variants=variants,
                    )
                )
            except Exception as exc:
                errors.append(f"JSON-LD parse error: {exc}")

    return products, errors


def extract_from_hydration(html: str, page_url: str, recipe: SiteRecipe) -> Tuple[List[ProductRecord], List[str]]:
    """Tier 1B: Extract embedded __NEXT_DATA__ or Shopify product JSON hydration blobs."""
    soup = BeautifulSoup(html, "html.parser")
    next_script = soup.find("script", attrs={"id": "__NEXT_DATA__"})
    if next_script and (next_script.string or next_script.get_text()):
        try:
            blob = json.loads(next_script.string or next_script.get_text())
            page_props = resolve_dotted(blob, "props.pageProps", {})
            if isinstance(page_props, dict):
                for key in ("products", "product", "initialProducts", "collection"):
                    if key in page_props:
                        candidate = page_props[key]
                        temp_recipe = recipe.model_copy(
                            update={"field_mapping": FieldMapping(items_path=".")}
                        )
                        if isinstance(candidate, dict) and "products" in candidate:
                            candidate = candidate["products"]
                        prods, errs = parse_json_payload_with_mapping(candidate, temp_recipe)
                        if prods:
                            return prods, errs
        except Exception as exc:
            return [], [f"__NEXT_DATA__ parse error: {exc}"]
    return [], ["No supported hydration JSON found in HTML"]


def extract_via_browser_network(
    url: str,
    recipe: SiteRecipe,
) -> Tuple[List[ProductRecord], List[str]]:
    """Tier 2: Optional Playwright network-interception fallback (only invoked on blocks/JS-only sites)."""
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError:
        return [], ["Playwright not installed; Tier 2 browser fallback skipped (pip install playwright)"]

    captured_payloads: List[Any] = []
    html_content = ""

    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context()
            page = context.new_page()

            def _on_response(resp):
                ctype = resp.headers.get("content-type", "")
                if resp.status == 200 and "application/json" in ctype.lower():
                    try:
                        data = resp.json()
                        if isinstance(data, (dict, list)):
                            captured_payloads.append(data)
                    except Exception:
                        pass

            page.on("response", _on_response)
            page.goto(url, wait_until="networkidle", timeout=20000)
            html_content = page.content()
            browser.close()
    except Exception as exc:
        return [], [f"Tier 2 browser fallback error: {exc}"]

    for payload in captured_payloads:
        prods, _ = parse_json_payload_with_mapping(payload, recipe)
        if prods:
            return prods, []

    if html_content:
        prods, errs = extract_from_json_ld(html_content, url, recipe)
        if prods:
            return prods, errs

    return [], ["Tier 2 browser captured no valid product JSON or JSON-LD"]


def execute_recipe(
    recipe: SiteRecipe,
    http_client: ResilientHttpClient,
    target_urls: Optional[List[str]] = None,
) -> Tuple[Optional[HttpResponse], List[ProductRecord], List[str]]:
    """Run a single SiteRecipe against the live store."""
    base = recipe.base_url.rstrip("/")

    if recipe.tier in (ExtractionTier.SHOPIFY_JSON, ExtractionTier.CUSTOM_API_JSON):
        url = urljoin(base + "/", recipe.endpoint_path.lstrip("/"))
        resp = http_client.get(url, params=recipe.query_params)
        if resp.status_code != 200:
            return resp, [], [f"HTTP {resp.status_code} from {url}"]
        try:
            payload = resp.json()
        except Exception as exc:
            return resp, [], [f"Invalid JSON from {url}: {exc}"]
        products, errors = parse_json_payload_with_mapping(payload, recipe)
        return resp, products, errors

    if recipe.tier in (ExtractionTier.HTML_JSON_LD, ExtractionTier.HTML_HYDRATION):
        urls = target_urls or recipe.canary_urls or [urljoin(base + "/", recipe.endpoint_path.lstrip("/"))]
        all_products: List[ProductRecord] = []
        all_errors: List[str] = []
        last_resp: Optional[HttpResponse] = None
        for u in urls:
            resp = http_client.get(u)
            last_resp = resp
            if resp.status_code != 200:
                all_errors.append(f"HTTP {resp.status_code} from {u}")
                continue
            if recipe.tier == ExtractionTier.HTML_JSON_LD:
                prods, errs = extract_from_json_ld(resp.text, u, recipe)
            else:
                prods, errs = extract_from_hydration(resp.text, u, recipe)
            all_products.extend(prods)
            all_errors.extend(errs)
        return last_resp, all_products, all_errors

    if recipe.tier == ExtractionTier.BROWSER_NETWORK:
        u = (target_urls or recipe.canary_urls or [base])[0]
        prods, errs = extract_via_browser_network(u, recipe)
        return None, prods, errs

    return None, [], [f"Unsupported tier: {recipe.tier}"]
