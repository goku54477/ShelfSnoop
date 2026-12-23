"""Strict Pydantic v2 contracts for products, recipes, guardrails, and DTC signals."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, field_validator


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class ExtractionTier(str, Enum):
    SHOPIFY_JSON = "tier_1a_shopify_json"
    SHOPIFY_PRODUCT_JSON = "tier_1a_shopify_product_json"
    CUSTOM_API_JSON = "tier_1a_custom_json"
    HTML_JSON_LD = "tier_1b_json_ld"
    HTML_HYDRATION = "tier_1b_hydration"
    HTML_META_TAGS = "tier_1b_meta_tags"
    BROWSER_NETWORK = "tier_2_browser_network"


class DriftStatus(str, Enum):
    OK = "ok"
    BLOCKED = "blocked"
    SCHEMA_DRIFT = "schema_drift"
    ANOMALY = "anomaly"
    EMPTY = "empty"


class VariantRecord(BaseModel):
    variant_id: str
    sku: Optional[str] = None
    title: str = "Default"
    price: float
    compare_at_price: Optional[float] = None
    available: bool = True

    @field_validator("price")
    @classmethod
    def price_must_be_positive(cls, v: float) -> float:
        if v <= 0:
            raise ValueError(f"price must be > 0, got {v}")
        return round(float(v), 2)

    @field_validator("compare_at_price")
    @classmethod
    def clean_compare_price(cls, v: Optional[float]) -> Optional[float]:
        if v is None:
            return None
        v_f = float(v)
        return round(v_f, 2) if v_f > 0 else None

    @property
    def discount_pct(self) -> float:
        if self.compare_at_price and self.compare_at_price > self.price:
            return round(((self.compare_at_price - self.price) / self.compare_at_price) * 100.0, 1)
        return 0.0


class ProductRecord(BaseModel):
    shop_id: str
    product_id: str
    handle: str
    title: str
    vendor: Optional[str] = None
    product_type: Optional[str] = None
    url: str
    currency: str = "USD"
    price: float
    compare_at_price: Optional[float] = None
    discount_pct: float = 0.0
    available: bool = True
    variants_total: int = 1
    variants_in_stock: int = 1
    variants: List[VariantRecord] = Field(default_factory=list)
    captured_at: str = Field(default_factory=utc_now_iso)

    @field_validator("title")
    @classmethod
    def title_non_empty(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("product title cannot be empty")
        return cleaned

    @field_validator("price")
    @classmethod
    def product_price_positive(cls, v: float) -> float:
        if v <= 0:
            raise ValueError(f"product price must be > 0, got {v}")
        return round(float(v), 2)


class FieldMapping(BaseModel):
    """Maps canonical fields to dotted paths or candidate keys inside a JSON item."""

    items_path: str = "products"
    product_id: str = "id"
    handle: str = "handle"
    title: str = "title"
    vendor: str = "vendor"
    product_type: str = "product_type"
    variants: str = "variants"
    variant_id: str = "id"
    variant_sku: str = "sku"
    variant_title: str = "title"
    price: str = "price"
    compare_at_price: str = "compare_at_price"
    available: str = "available"
    currency: str = "currency"


class SiteRecipe(BaseModel):
    shop_id: str
    name: str
    base_url: str
    version: int = 1
    tier: ExtractionTier = ExtractionTier.SHOPIFY_JSON
    endpoint_path: str = "/products.json"
    query_params: Dict[str, Any] = Field(default_factory=lambda: {"limit": 10})
    currency_hint: str = "USD"
    field_mapping: FieldMapping = Field(default_factory=FieldMapping)
    canary_urls: List[str] = Field(default_factory=list)
    last_verified_at: str = Field(default_factory=utc_now_iso)
    heal_history: List[Dict[str, Any]] = Field(default_factory=list)


class ValidationReport(BaseModel):
    status: DriftStatus
    valid_products: List[ProductRecord] = Field(default_factory=list)
    rejected_count: int = 0
    errors: List[str] = Field(default_factory=list)
    anomalies: List[str] = Field(default_factory=list)


class DiffSignal(BaseModel):
    shop_id: str
    signal_type: str  # PRICE_DROP, PRICE_INCREASE, PROMO_ALERT, COMPETITOR_OOS_OPPORTUNITY, RESTOCK, NEW_SKU
    severity: str  # HIGH, MEDIUM, LOW
    product_handle: str
    product_title: str
    summary: str
    details: Dict[str, Any] = Field(default_factory=dict)
    detected_at: str = Field(default_factory=utc_now_iso)


class LearnStoreError(RuntimeError):
    """Structured error raised when ShelfSnoop cannot learn a store recipe."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "missing_product_data",
        http_status: Optional[int] = None,
        suggestion: str = "",
        details: Optional[List[str]] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.suggestion = suggestion
        self.details = list(details or [])


class TrackRunResult(BaseModel):
    shop_id: str
    ok: bool
    status: DriftStatus
    tier_used: ExtractionTier
    recipe_version: int
    healed: bool = False
    heal_method: Optional[str] = None
    products_extracted: int = 0
    latency_ms: int = 0
    errors: List[str] = Field(default_factory=list)
    anomalies: List[str] = Field(default_factory=list)
    signals: List[DiffSignal] = Field(default_factory=list)
    sample_products: List[Dict[str, Any]] = Field(default_factory=list)
