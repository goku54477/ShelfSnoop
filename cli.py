"""Command-line interface for Shopify & DTC Self-Healing Competitor Intelligence."""

from __future__ import annotations

import argparse
import json
import sys

from config import DEFAULT_COMPETITORS
from engine import CompetitorIntelEngine


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="shopify-intel",
        description="Layout-proof, self-healing Shopify & DTC competitor intelligence CLI.",
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_learn = sub.add_parser("learn", help="Discover and save a verified layout-proof recipe for a store.")
    p_learn.add_argument("shop_id", help="Short ID, e.g. gympluscoffee")
    p_learn.add_argument("base_url", help="Store URL, e.g. https://gympluscoffee.com")
    p_learn.add_argument("--name", default=None)
    p_learn.add_argument("--currency", default="USD")
    p_learn.add_argument("--limit", type=int, default=10)

    p_track = sub.add_parser("track", help="Run a competitor tracking pass with guardrails & self-healing.")
    p_track.add_argument("shop_id", help="Learned shop ID")
    p_track.add_argument("--no-heal", action="store_true", help="Disable automatic self-healing")

    p_diff = sub.add_parser("diff", help="Show recent DTC operator signals (price drops, promos, stockouts).")
    p_diff.add_argument("--shop", default=None)
    p_diff.add_argument("--limit", type=int, default=20)

    sub.add_parser("health", help="Inspect all learned recipes, tiers, and self-heal history.")
    sub.add_parser("demo", help="Learn & track the 3 preset live Shopify DTC stores (Gym+Coffee, Grind, Allbirds).")

    args = parser.parse_args()
    engine = CompetitorIntelEngine()

    if args.cmd == "learn":
        recipe = engine.learn_store(
            shop_id=args.shop_id,
            base_url=args.base_url,
            name=args.name,
            currency_hint=args.currency,
            limit=args.limit,
        )
        print(recipe.model_dump_json(indent=2))

    elif args.cmd == "track":
        result = engine.track_store(args.shop_id, auto_heal=not args.no_heal)
        print(result.model_dump_json(indent=2))
        sys.exit(0 if result.ok else 1)

    elif args.cmd == "diff":
        signals = engine.store.get_recent_signals(shop_id=args.shop, limit=args.limit)
        print(json.dumps([s.model_dump() for s in signals], indent=2))

    elif args.cmd == "health":
        print(json.dumps(engine.check_health(), indent=2))

    elif args.cmd == "demo":
        summary = []
        for comp in DEFAULT_COMPETITORS:
            recipe = engine.learn_store(
                shop_id=comp["shop_id"],
                base_url=comp["base_url"],
                name=comp["name"],
                currency_hint=comp["currency_hint"],
                limit=5,
            )
            res = engine.track_store(comp["shop_id"])
            summary.append(
                {
                    "shop_id": comp["shop_id"],
                    "name": comp["name"],
                    "tier": recipe.tier.value,
                    "ok": res.ok,
                    "products_extracted": res.products_extracted,
                    "latency_ms": res.latency_ms,
                    "signals_count": len(res.signals),
                    "sample": res.sample_products[:2],
                }
            )
        print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
