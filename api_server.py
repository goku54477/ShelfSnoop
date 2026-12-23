"""FastAPI server wiring the minimal Shopify Polaris frontend directly to CompetitorIntelEngine."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel

from config import DEFAULT_COMPETITORS
from engine import CompetitorIntelEngine
from models import LearnStoreError

ROOT = Path(__file__).resolve().parent
FRONTEND_HTML = ROOT / "frontend" / "index.html"

app = FastAPI(title="ShelfSnoop — Shopify Competitor Intel API", version="0.2.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

engine = CompetitorIntelEngine()


class LearnStoreRequest(BaseModel):
    shop_id: str
    base_url: str
    name: Optional[str] = None
    currency_hint: str = "USD"
    limit: int = 12


@app.get("/", response_class=HTMLResponse)
def serve_dashboard():
    if FRONTEND_HTML.exists():
        return FRONTEND_HTML.read_text(encoding="utf-8")
    return "<h1>ShelfSnoop API Running</h1><p>Frontend file not found at frontend/index.html</p>"


@app.get("/api/overview")
def get_overview() -> Dict[str, Any]:
    """Single hydration endpoint returning real stores, latest products, signals, and history."""
    stores = engine.check_health()
    products = engine.store.get_all_latest_products()
    signals = [s.model_dump() for s in engine.store.get_recent_signals(limit=50)]
    history = engine.store.get_price_history()
    recipes = {r.shop_id: r.model_dump() for r in engine.registry.list_all()}
    return {
        "mode": "live",
        "stores": stores,
        "products": products,
        "signals": signals,
        "history": history,
        "recipes": recipes,
    }


@app.get("/api/health")
def get_health():
    return {"stores": engine.check_health()}


@app.get("/api/products")
def get_products(shop_id: Optional[str] = None):
    return {"products": engine.store.get_all_latest_products(shop_id=shop_id)}


@app.get("/api/history/{shop_id}")
def get_history(shop_id: str, handle: Optional[str] = None):
    return {"series": engine.store.get_price_history(shop_id=shop_id, handle=handle)}


@app.post("/api/learn")
def learn_store(req: LearnStoreRequest):
    try:
        recipe = engine.learn_store(
            shop_id=req.shop_id,
            base_url=req.base_url,
            name=req.name,
            currency_hint=req.currency_hint,
            limit=req.limit,
        )
        return recipe.model_dump()
    except LearnStoreError as exc:
        status_map = {
            "blocked": 403,
            "rate_limited": 429,
            "missing_product_data": 422,
            "network_error": 502,
        }
        return JSONResponse(
            status_code=status_map.get(exc.code, 400),
            content={
                "detail": str(exc),
                "code": exc.code,
                "http_status": exc.http_status,
                "suggestion": exc.suggestion,
                "details": exc.details,
            },
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/track/{shop_id}")
def track_store(shop_id: str, auto_heal: bool = True):
    try:
        return engine.track_store(shop_id=shop_id, auto_heal=auto_heal).model_dump()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/track-all")
def track_all_stores(auto_heal: bool = True):
    runs: List[Dict[str, Any]] = []
    errors: List[Dict[str, str]] = []
    for r in engine.registry.list_all():
        try:
            runs.append(engine.track_store(shop_id=r.shop_id, auto_heal=auto_heal).model_dump())
        except Exception as exc:
            errors.append({"shop_id": r.shop_id, "error": str(exc)})
    return {"runs": runs, "errors": errors}


@app.post("/api/demo")
def run_preset_live_stores():
    """Learn and track the 3 preset live Shopify DTC stores (Gym+Coffee, Grind, Allbirds)."""
    results = []
    for comp in DEFAULT_COMPETITORS:
        engine.learn_store(
            shop_id=comp["shop_id"],
            base_url=comp["base_url"],
            name=comp["name"],
            currency_hint=comp["currency_hint"],
            limit=5,
        )
        results.append(engine.track_store(comp["shop_id"]).model_dump())
    return {"runs": results}


@app.get("/api/signals")
def get_signals(shop_id: Optional[str] = None, limit: int = 50):
    return {"signals": [s.model_dump() for s in engine.store.get_recent_signals(shop_id=shop_id, limit=limit)]}


@app.get("/api/recipes/{shop_id}")
def get_recipe(shop_id: str):
    recipe = engine.registry.load(shop_id)
    if recipe is None:
        raise HTTPException(status_code=404, detail=f"Recipe '{shop_id}' not found")
    return recipe.model_dump()


if __name__ == "__main__":
    import os
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
