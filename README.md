# ShelfSnoop — Self-Healing Shopify & DTC Competitor Intelligence

[![Python](https://img.shields.io/badge/Python-3.12%2B-green.svg)](https://python.org)
[![FastAPI](https://img.shields.io/badge/Backend-FastAPI-009688.svg)](https://fastapi.tiangolo.com)
[![Pydantic](https://img.shields.io/badge/Validation-Pydantic%20v2-E92063.svg)](https://docs.pydantic.dev)
[![License](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**ShelfSnoop** is a layout-proof, canary-gated competitor intelligence engine and dashboard built for Shopify and DTC brands. Instead of brittle CSS selectors that break whenever a storefront redesigns its theme, it learns and replays each store's **underlying data layers** (Shopify JSON, custom JSON APIs, `application/ld+json`, and hydration blobs), validates every run with strict Pydantic v2 guardrails, and uses a **zero-LLM deterministic self-healer** (with an optional Anthropic/OpenAI fallback) gated by canary verification before promoting a new recipe version.

---

## Demo

https://github.com/user-attachments/assets/bfcbc8c0-2fb4-4544-968a-7ede6271b739

*What the walkthrough shows (and which parts are live vs. fixture vs. simulator):*
- **Live data (`Allbirds`, `https://www.allbirds.com`)**: Clean empty state connected to local FastAPI + fresh SQLite DB, adding Allbirds (`Run #1`, 12 SKUs via `/products.json`, trend chart gated at 1 snapshot), running `Run Analysis` again (`Run #2`, 24 snapshots, SVG pricing trend unlocked), dashboard filters, Catalog & History search/variant view, and Recipe Health (`tier_1a_shopify_json`, `v1`).
- **UI simulator (`Self-Healing Lab`)**: Clearly labeled as a **client-side simulator** inside the Developer & System tab — clicking its buttons logs demo messages in memory and does not modify SQLite or backend recipes.
- **Local test fixture (`http://127.0.0.1:<port>`)**: Controlled mock store first learned as `tier_1a_shopify_json` (`v1`, `GBP 79.00`), then switched so `/products.json` returns **HTTP 404** while `/products/merino-hoodie` serves `application/ld+json` (`GBP 74.00`). Clicking **Analyze** triggers the real backend healer, falls back to `tier_1b_json_ld`, passes the canary gate, promotes the recipe `v1 → v2`, records `PRICE_DROP`, and updates the pricing trend and Recipe Health table.

---

## How It Fits Together

```mermaid
flowchart LR
    UI["frontend/index.html\n(ShelfSnoop Web UI)"]
    API["api_server.py\n(FastAPI REST + Static HTML)"]
    CLI["cli.py / mcp_server.py\n(CLI & MCP Interfaces)"]
    ENG["engine.py\n(CompetitorIntelEngine)"]
    HTTP["http_client.py\n(httpx + optional curl_cffi)"]
    EXT["extractors.py\n(JSON / JSON-LD / Hydration / Browser)"]
    GRD["guardrails.py + models.py\n(Pydantic v2 + Drift Classifier)"]
    HEAL["healer.py\n(Zero-LLM Remap + Canary Gate)"]
    DB["storage.py\n(SQLite + Recipe Registry + Diff Engine)"]

    UI --> API
    API --> ENG
    CLI --> ENG
    ENG --> HTTP --> EXT --> GRD
    GRD -->|Drift / 404| HEAL -->|Canary PASS| DB
    GRD -->|OK| DB
```

| File | Responsibility |
| :--- | :--- |
| `frontend/index.html` | Single-file **ShelfSnoop** dashboard (3 tabs: **Dashboard**, **Catalog & History**, **Developer & System**), wired to `/api/*` with `ENABLE_LIVE_API = true`. |
| `api_server.py` | FastAPI server serving `frontend/index.html` at `/` and endpoints `/api/overview`, `/api/health`, `/api/products`, `/api/history/{shop_id}`, `/api/learn`, `/api/track/{shop_id}`, `/api/track-all`, `/api/demo`, `/api/signals`, and `/api/recipes/{shop_id}`. |
| `engine.py` | Orchestrates **Learn → Track → Validate → Self-Heal → Diff** via `CompetitorIntelEngine`. |
| `http_client.py` | Rate-limited HTTP client preferring `curl_cffi` Chrome TLS impersonation when installed, with clean `httpx` fallback. |
| `extractors.py` | Tier 1A (`/products.json`, custom JSON API), Tier 1B (`application/ld+json`, `__NEXT_DATA__`), and optional Tier 2 Playwright network interception. |
| `guardrails.py` & `models.py` | Pydantic v2 contracts (`price > 0`, non-empty title), block/challenge detection, 404 drift classification, and >55% drop anomaly flags. |
| `healer.py` | Zero-LLM deterministic synonym/structure remapper, optional LLM fallback (only if `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` is set), alternate endpoint/tier waterfall, and **canary verification gate**. |
| `storage.py` | JSON `RecipeRegistry`, SQLite `SnapshotStore` (with Windows-safe `@contextmanager` connection closing), price history queries, and DTC signal diffing (`PRICE_DROP`, `PRICE_INCREASE`, `PROMO_ALERT`, `COMPETITOR_OOS_OPPORTUNITY`, `VARIANT_STOCKOUT`, `RESTOCK`, `NEW_SKU`). |
| `cli.py` | CLI commands: `learn`, `track`, `diff`, `health`, `demo`. |
| `mcp_server.py` | MCP server (FastMCP if installed, built-in stdio JSON-RPC fallback otherwise). |
| `tests/test_api_flow.py` | FastAPI `TestClient` flow test (empty state → learn → Run #1 → Run #2 → trends/signals → `/` HTML). |
| `tests/test_e2e.py` | Local mock breakage/self-heal resilience suite + live Shopify preset store checks. |

---

## Setup From a Fresh Clone

### Windows (PowerShell)
```powershell
git clone https://github.com/goku54477/ShelfSnoop.git
cd ShelfSnoop

py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### Linux / macOS
```bash
git clone https://github.com/goku54477/ShelfSnoop.git
cd ShelfSnoop

python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

### Run the Web Dashboard
```powershell
# Windows (PowerShell) — zero-LLM deterministic mode, disposable DB optional
$env:OPENAI_API_KEY=''; $env:ANTHROPIC_API_KEY=''; $env:SCI_DATA_DIR="$env:TEMP\shelfsnoop-data"
.\.venv\Scripts\python.exe api_server.py
```
```bash
# Linux / macOS
OPENAI_API_KEY='' ANTHROPIC_API_KEY='' SCI_DATA_DIR=/tmp/shelfsnoop-data .venv/bin/python api_server.py
```
Open **http://127.0.0.1:8000**.

> **Environment variables:**
> - `SCI_DATA_DIR` — folder for `recipes/` and `snapshots.db` (defaults to `./data`).
> - `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` — optional; enables LLM semantic remapping in `healer.py`. Clear both to force strictly zero-LLM deterministic healing.

### Run the CLI
```powershell
$env:OPENAI_API_KEY=''; $env:ANTHROPIC_API_KEY=''
.\.venv\Scripts\python.exe cli.py learn allbirds https://www.allbirds.com --currency USD --limit 5
.\.venv\Scripts\python.exe cli.py track allbirds --no-heal
.\.venv\Scripts\python.exe cli.py diff --shop allbirds
.\.venv\Scripts\python.exe cli.py health
```

---

## Reproduce the Tests

```powershell
# 1. FastAPI end-to-end flow test (in-memory mock HTTP, temp DB)
$env:SCI_DATA_DIR="$env:TEMP\shelfsnoop-api-test"; $env:OPENAI_API_KEY=''; $env:ANTHROPIC_API_KEY=''
.\.venv\Scripts\python.exe tests/test_api_flow.py

# 2. Local breakage & self-healing resilience suite (localhost mock server only)
$env:OPENAI_API_KEY=''; $env:ANTHROPIC_API_KEY=''
.\.venv\Scripts\python.exe -c "import json, tests.test_e2e as t; print(json.dumps(t.run_mock_resilience_tests(), indent=2))"

# 3. Optional: run the full test_e2e.py (includes live requests to Gym+Coffee, Grind, Allbirds)
$env:OPENAI_API_KEY=''; $env:ANTHROPIC_API_KEY=''
.\.venv\Scripts\python.exe tests/test_e2e.py
```

---

## Verified Capabilities

- **Windows compatibility fixes**: `fastapi>=0.110.0` and `uvicorn>=0.29.0` included in `requirements.txt`, and `SnapshotStore._connect()` uses `@contextmanager` to close SQLite connections cleanly (fixing `PermissionError: [WinError 32]` during temp-dir cleanup).
- **Local automated suites**:
  - `tests/test_api_flow.py`: **5/5 passing** (empty state, `/api/learn`, Run #1 promo alert + 1-snapshot trend gate, Run #2 price drop + OOS opportunity + 2-snapshot trend, `/` HTML check).
  - `tests/test_e2e.py:run_mock_resilience_tests()`: **6/6 passing** (learn/replay, HTML/CSS redesign immunity, DTC diff signals, deterministic schema drift remap `v1 → v2`, HTTP 404 → JSON-LD fallback `v2 → v3`, silent HTTP 200 `price=0.00` guardrail block).
- **Live public Shopify smoke tests (`httpx`, no API keys, `/products.json?limit=1`)**:
  - **Gym+Coffee** (`gympluscoffee.com`): HTTP `200`, valid product title, normalized price, variant availability (`6/6`).
  - **Grind** (`grind.co.uk`): HTTP `200`, valid product title, normalized price, variant availability (`1/1`).
  - **Allbirds** (`www.allbirds.com`): HTTP `200`, valid product title, normalized price, variant availability (`1/13`); also verified live through the web UI across 2 consecutive runs (`12 → 24` snapshots, SVG trend rendered, Catalog search & filters working).
- **Real backend 404 → JSON-LD fallback in live UI**: Verified against a controlled local mock store where `/products.json` switches to HTTP 404 while `/products/merino-hoodie` serves `application/ld+json` (`GBP 74.00`); ShelfSnoop promoted `v1 → v2`, switched tier to `tier_1b_json_ld`, fired `PRICE_DROP`, and updated both the Pricing trend chart and Recipe Health table.

---

## Known Limitations

- **Shopify `/products.json` omits `currency` and `url`**: On tested live stores, product URLs are constructed from `handle` and currency falls back to the configured `currency_hint` (`EUR`, `GBP`, `USD`).
- **Self-Healing Lab in the UI is a simulator**: The 4 buttons in **Developer & System → Self-Healing Lab** update only the in-memory UI state/log box and do not execute backend healing or modify SQLite/recipes.
- **Silent `ok: false` handling in frontend**: `frontend/index.html` checks HTTP `res.ok` on `/api/track` rather than the JSON payload's `ok` boolean, so a guardrail-blocked run returned with HTTP `200` can still display a completion toast.
- **Eager initialization on import**: `api_server.py` instantiates `CompetitorIntelEngine()` at module import time, which creates `./data/` (empty `recipes/` and `snapshots.db`) if `SCI_DATA_DIR` is not set before importing `api_server`.
- **Minor SVG chart clipping**: In narrow viewports or flat 2-point charts, the leftmost/rightmost x-axis date labels inside the Pricing trend SVG can clip slightly at the chart edges, and long SKU titles wrap in the dropdown.
- **Non-blocking `StarletteDeprecationWarning`**: `tests/test_api_flow.py` logs a deprecation notice under newer Starlette/FastAPI versions about `httpx` vs `httpx2` in `TestClient`.

---

## Still Untested

- **Optional packages not installed or exercised**: `curl_cffi` TLS/JA4 impersonation, Playwright Tier 2 browser network interception (`tier_2_browser_network`), and `fastmcp` (via `mcp`).
- **MCP server**: `mcp_server.py` stdio JSON-RPC server was not executed end-to-end.
- **Live HTML fallback tiers**: `tier_1b_json_ld` and `tier_1b_hydration` (`__NEXT_DATA__`) were not tested against live headless/non-Shopify storefronts (all 3 preset stores succeeded on `/products.json`).
- **LLM semantic remapping**: Intentionally disabled during testing (`OPENAI_API_KEY` and `ANTHROPIC_API_KEY` cleared).
- **Full `cli.py demo` batch**: Individual preset stores were smoke-tested with `limit=1` and Allbirds with `limit=12`, but running all 3 sequentially with `limit=5` and `auto_heal=True` via `cli.py demo` was not executed.

---

## License

Licensed under the [MIT License](LICENSE).
