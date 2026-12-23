"""Layer 3: Strict schema guardrails, silent 200 OK corruption checks, and drift classifier."""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from config import MAX_PRICE_DROP_RATIO
from http_client import HttpResponse
from models import DriftStatus, ProductRecord, ValidationReport


BLOCKED_SIGNATURES = (
    "cf-browser-verification",
    "just a moment...",
    "attention required! | cloudflare",
    "access denied",
    "px-captcha",
    "datadome",
)


def classify_access_issue(resp: Optional[HttpResponse]) -> Optional[Tuple[str, str]]:
    """Return (code, message) if the target blocked or rate-limited ShelfSnoop, else None."""
    if resp is None:
        return None
    if resp.status_code in (429, 503):
        return (
            "rate_limited",
            f"Rate-limited by storefront (HTTP {resp.status_code} at {resp.url}). Wait a minute and try again.",
        )
    if resp.status_code in (401, 403):
        return (
            "blocked",
            f"Blocked by storefront (HTTP {resp.status_code} at {resp.url}). ShelfSnoop respects site access rules and does not bypass blocks.",
        )
    low = resp.text[:4000].lower()
    if any(sig in low for sig in BLOCKED_SIGNATURES):
        return (
            "blocked",
            f"Blocked by bot/challenge protection at {resp.url}. ShelfSnoop respects site access rules and does not bypass challenges.",
        )
    return None


def is_blocked_response(resp: Optional[HttpResponse]) -> bool:
    return classify_access_issue(resp) is not None


def validate_extraction(
    resp: Optional[HttpResponse],
    products: List[ProductRecord],
    errors: List[str],
    previous_prices: Optional[Dict[str, float]] = None,
) -> ValidationReport:
    """Classify extraction outcome cleanly into OK, BLOCKED, SCHEMA_DRIFT, ANOMALY, or EMPTY."""
    access_issue = classify_access_issue(resp)
    if access_issue is not None:
        _, msg = access_issue
        return ValidationReport(
            status=DriftStatus.BLOCKED,
            errors=[msg] + errors,
        )

    if resp is not None and resp.status_code == 404:
        return ValidationReport(
            status=DriftStatus.SCHEMA_DRIFT,
            errors=[f"Endpoint moved or removed (HTTP 404 at {resp.url})"] + errors,
        )

    if not products:
        # HTTP 200 with zero valid products is classic silent schema drift or corruption
        status = DriftStatus.SCHEMA_DRIFT if errors else DriftStatus.EMPTY
        return ValidationReport(
            status=status,
            rejected_count=len(errors),
            errors=errors or ["Zero products extracted from response"],
        )

    anomalies: List[str] = []
    valid_products: List[ProductRecord] = []
    rejected = 0

    for p in products:
        if p.price <= 0 or not p.title.strip():
            rejected += 1
            errors.append(f"Corrupt record for '{p.handle}': invalid price/title")
            continue

        if previous_prices and p.handle in previous_prices:
            prev = previous_prices[p.handle]
            if prev > 0:
                drop_ratio = (prev - p.price) / prev
                if drop_ratio > MAX_PRICE_DROP_RATIO:
                    anomalies.append(
                        f"Suspicious price drop on '{p.handle}': {prev:.2f} -> {p.price:.2f} "
                        f"(-{drop_ratio * 100:.1f}%, exceeds guardrail {MAX_PRICE_DROP_RATIO * 100:.0f}%)"
                    )

        valid_products.append(p)

    if not valid_products:
        return ValidationReport(
            status=DriftStatus.ANOMALY,
            rejected_count=rejected,
            errors=errors,
            anomalies=anomalies or ["All extracted records failed sanity guardrails"],
        )

    return ValidationReport(
        status=DriftStatus.OK,
        valid_products=valid_products,
        rejected_count=rejected,
        errors=errors,
        anomalies=anomalies,
    )
