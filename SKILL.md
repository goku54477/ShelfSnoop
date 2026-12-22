---
name: shopify-competitor-intel
description: Run layout-proof, self-healing Shopify & DTC competitor price, promo, and stockout intelligence briefs via MCP with strict guardrails.
---

# Shopify Competitor Margin & Stockout Brief

Use the `shopify-competitor-intel` MCP server to track competitor DTC stores without brittle CSS scrapers.

## Workflow
1. Call `check_recipe_health()` to inspect all learned stores, their active extraction tier, and any recent self-healing promotions.
2. For each tracked competitor (or any newly added Shopify URL via `learn_competitor_store`), call `track_competitor(shop_id=..., auto_heal=True)`.
3. Call `get_competitor_changes(limit=25)` to pull high-priority DTC operator signals.

## Operator Output Format
Summarize findings for a Shopify founder in 3 short blocks:
- **Ad-Spend & Margin Opportunities:** Highlight `COMPETITOR_OOS_OPPORTUNITY` and `PRICE_INCREASE` signals where the brand can push paid search/Meta spend or protect margin.
- **Promo & Price Threats:** Highlight `PRICE_DROP` and `PROMO_ALERT` (>15% off) with exact currency, old vs. new price, and discount depth.
- **Pipeline Health & Guardrails:** Report if any store self-healed (tier/version promotion) or triggered a `SCHEMA_DRIFT` / `ANOMALY` block so zero corrupt data enters downstream finance or ad-bid workflows.
