"""MCP Server for Claude / Claude Code integration (uses FastMCP if installed, else stdio JSON-RPC)."""

from __future__ import annotations

import json
import sys
from typing import Any, Dict, List, Optional

from engine import CompetitorIntelEngine

engine = CompetitorIntelEngine()


def learn_competitor_store(
    shop_id: str,
    base_url: str,
    name: Optional[str] = None,
    currency_hint: str = "USD",
    limit: int = 10,
) -> Dict[str, Any]:
    """Learn a layout-proof API/structured-data recipe for a Shopify or DTC competitor store."""
    recipe = engine.learn_store(
        shop_id=shop_id,
        base_url=base_url,
        name=name,
        currency_hint=currency_hint,
        limit=limit,
    )
    return recipe.model_dump()


def track_competitor(shop_id: str, auto_heal: bool = True) -> Dict[str, Any]:
    """Track a learned competitor store, validate guardrails, self-heal on drift, and return DTC signals."""
    return engine.track_store(shop_id=shop_id, auto_heal=auto_heal).model_dump()


def get_competitor_changes(shop_id: Optional[str] = None, limit: int = 20) -> List[Dict[str, Any]]:
    """Retrieve recent DTC operator signals (price drops, promos, competitor stockouts, new SKUs)."""
    return [s.model_dump() for s in engine.store.get_recent_signals(shop_id=shop_id, limit=limit)]


def check_recipe_health() -> List[Dict[str, Any]]:
    """Check extraction tier, recipe version, and self-healing audit history across all stores."""
    return engine.check_health()


def run_server() -> None:
    try:
        from mcp.server.fastmcp import FastMCP  # type: ignore

        mcp = FastMCP("shopify-competitor-intel")
        mcp.tool()(learn_competitor_store)
        mcp.tool()(track_competitor)
        mcp.tool()(get_competitor_changes)
        mcp.tool()(check_recipe_health)
        mcp.run()
        return
    except ImportError:
        pass

    # Lightweight zero-dependency MCP stdio JSON-RPC 2.0 fallback
    tools_meta = [
        {
            "name": "learn_competitor_store",
            "description": "Discover and save a layout-proof recipe for a Shopify or DTC store.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "shop_id": {"type": "string"},
                    "base_url": {"type": "string"},
                    "name": {"type": "string"},
                    "currency_hint": {"type": "string"},
                    "limit": {"type": "integer"},
                },
                "required": ["shop_id", "base_url"],
            },
        },
        {
            "name": "track_competitor",
            "description": "Track a learned store with guardrails, canary self-healing, and DTC diff signals.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "shop_id": {"type": "string"},
                    "auto_heal": {"type": "boolean"},
                },
                "required": ["shop_id"],
            },
        },
        {
            "name": "get_competitor_changes",
            "description": "Get recent DTC operator signals (price drops, promos, stockouts, new SKUs).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "shop_id": {"type": "string"},
                    "limit": {"type": "integer"},
                },
            },
        },
        {
            "name": "check_recipe_health",
            "description": "Audit extraction tier, version, and self-healing history for all stores.",
            "inputSchema": {"type": "object", "properties": {}},
        },
    ]
    dispatch = {
        "learn_competitor_store": learn_competitor_store,
        "track_competitor": track_competitor,
        "get_competitor_changes": get_competitor_changes,
        "check_recipe_health": check_recipe_health,
    }

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        req = json.loads(line)
        req_id = req.get("id")
        method = req.get("method")
        params = req.get("params") or {}

        if method == "initialize":
            result: Any = {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "shopify-competitor-intel", "version": "0.1.0"},
            }
        elif method == "tools/list":
            result = {"tools": tools_meta}
        elif method == "tools/call":
            fn = dispatch.get(params.get("name"))
            if fn is None:
                result = {"isError": True, "content": [{"type": "text", "text": "Unknown tool"}]}
            else:
                try:
                    out = fn(**(params.get("arguments") or {}))
                    result = {"content": [{"type": "text", "text": json.dumps(out, indent=2)}]}
                except Exception as exc:
                    result = {"isError": True, "content": [{"type": "text", "text": str(exc)}]}
        else:
            if req_id is None:
                continue
            result = {}

        if req_id is not None:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": req_id, "result": result}) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    run_server()
