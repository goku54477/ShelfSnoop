"""Configuration and default live Shopify DTC competitor presets."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.environ.get("SCI_DATA_DIR", str(BASE_DIR / "data")))
RECIPES_DIR = DATA_DIR / "recipes"
DB_PATH = DATA_DIR / "snapshots.db"

# Default User-Agent (respects standard crawler etiquette; override via env if needed)
DEFAULT_USER_AGENT = os.environ.get(
    "SCI_USER_AGENT",
    "Mozilla/5.0 (compatible; Google-Agent; +https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)",
)

# Guardrail thresholds
MAX_PRICE_DROP_RATIO = float(os.environ.get("SCI_MAX_PRICE_DROP_RATIO", "0.55"))
HTTP_TIMEOUT_SECONDS = float(os.environ.get("SCI_HTTP_TIMEOUT", "12.0"))
MIN_REQUEST_DELAY_SECONDS = float(os.environ.get("SCI_MIN_DELAY", "0.35"))

# Default public UK/Ireland & global Shopify DTC stores for instant live testing
DEFAULT_COMPETITORS = [
    {
        "shop_id": "gympluscoffee",
        "name": "Gym+Coffee (Ireland DTC Activewear)",
        "base_url": "https://gympluscoffee.com",
        "currency_hint": "EUR",
    },
    {
        "shop_id": "grind",
        "name": "Grind (UK DTC Coffee)",
        "base_url": "https://grind.co.uk",
        "currency_hint": "GBP",
    },
    {
        "shop_id": "allbirds",
        "name": "Allbirds (Global DTC Footwear)",
        "base_url": "https://www.allbirds.com",
        "currency_hint": "USD",
    },
]
