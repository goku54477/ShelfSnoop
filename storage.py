"""SQLite snapshot store, versioned Recipe Registry, and DTC Operator Diff Engine."""

from __future__ import annotations

from contextlib import contextmanager
import json
import sqlite3
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from config import DB_PATH, RECIPES_DIR
from models import DiffSignal, ProductRecord, SiteRecipe


class RecipeRegistry:
    """Stores versioned SiteRecipes as readable JSON files."""

    def __init__(self, recipes_dir: Path = RECIPES_DIR) -> None:
        self.recipes_dir = Path(recipes_dir)
        self.recipes_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, shop_id: str) -> Path:
        safe = "".join(c for c in shop_id.lower() if c.isalnum() or c in ("-", "_"))
        return self.recipes_dir / f"{safe}.json"

    def save(self, recipe: SiteRecipe) -> Path:
        p = self._path(recipe.shop_id)
        p.write_text(recipe.model_dump_json(indent=2), encoding="utf-8")
        return p

    def load(self, shop_id: str) -> Optional[SiteRecipe]:
        p = self._path(shop_id)
        if not p.exists():
            return None
        return SiteRecipe.model_validate_json(p.read_text(encoding="utf-8"))

    def list_all(self) -> List[SiteRecipe]:
        recipes: List[SiteRecipe] = []
        for p in sorted(self.recipes_dir.glob("*.json")):
            try:
                recipes.append(SiteRecipe.model_validate_json(p.read_text(encoding="utf-8")))
            except Exception:
                continue
        return recipes


class SnapshotStore:
    """SQLite store for historical product snapshots and DTC operator diff signals."""

    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS snapshots (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    shop_id TEXT NOT NULL,
                    handle TEXT NOT NULL,
                    title TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    price REAL NOT NULL,
                    compare_at_price REAL,
                    discount_pct REAL NOT NULL,
                    available INTEGER NOT NULL,
                    variants_total INTEGER NOT NULL,
                    variants_in_stock INTEGER NOT NULL,
                    variants_json TEXT NOT NULL,
                    captured_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_snapshots_shop_handle
                    ON snapshots(shop_id, handle, id DESC);

                CREATE TABLE IF NOT EXISTS signals (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    shop_id TEXT NOT NULL,
                    signal_type TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    product_handle TEXT NOT NULL,
                    product_title TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    details_json TEXT NOT NULL,
                    detected_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_signals_shop
                    ON signals(shop_id, id DESC);
                """
            )

    def get_latest_by_shop(self, shop_id: str) -> Dict[str, Dict[str, Any]]:
        """Return the latest stored snapshot per product handle for a shop."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT s.*
                FROM snapshots s
                INNER JOIN (
                    SELECT handle, MAX(id) AS max_id
                    FROM snapshots
                    WHERE shop_id = ?
                    GROUP BY handle
                ) latest ON s.id = latest.max_id
                """,
                (shop_id,),
            ).fetchall()
        return {row["handle"]: dict(row) for row in rows}

    def get_all_latest_products(self, shop_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return latest product records (including parsed variants) across all or one shop."""
        with self._connect() as conn:
            if shop_id:
                rows = conn.execute(
                    """
                    SELECT s.*
                    FROM snapshots s
                    INNER JOIN (
                        SELECT shop_id, handle, MAX(id) AS max_id
                        FROM snapshots
                        WHERE shop_id = ?
                        GROUP BY shop_id, handle
                    ) latest ON s.id = latest.max_id
                    ORDER BY s.captured_at DESC, s.title ASC
                    """,
                    (shop_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT s.*
                    FROM snapshots s
                    INNER JOIN (
                        SELECT shop_id, handle, MAX(id) AS max_id
                        FROM snapshots
                        GROUP BY shop_id, handle
                    ) latest ON s.id = latest.max_id
                    ORDER BY s.captured_at DESC, s.title ASC
                    """
                ).fetchall()

        out: List[Dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["available"] = bool(item["available"])
            try:
                item["variants"] = json.loads(item.pop("variants_json", "[]"))
            except Exception:
                item["variants"] = []
            out.append(item)
        return out

    def get_price_history(
        self,
        shop_id: Optional[str] = None,
        handle: Optional[str] = None,
        limit_per_series: int = 30,
    ) -> List[Dict[str, Any]]:
        """Return chronological snapshot points for trend charts."""
        clauses = []
        params: List[Any] = []
        if shop_id:
            clauses.append("shop_id = ?")
            params.append(shop_id)
        if handle:
            clauses.append("handle = ?")
            params.append(handle)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT shop_id, handle, title, currency, price, compare_at_price,
                       discount_pct, available, variants_in_stock, variants_total, captured_at
                FROM snapshots
                {where}
                ORDER BY id ASC
                """,
                params,
            ).fetchall()

        series: Dict[str, Dict[str, Any]] = {}
        for r in rows:
            key = f"{r['shop_id']}::{r['handle']}"
            if key not in series:
                series[key] = {
                    "shop_id": r["shop_id"],
                    "handle": r["handle"],
                    "title": r["title"],
                    "currency": r["currency"],
                    "points": [],
                }
            series[key]["points"].append(
                {
                    "price": float(r["price"]),
                    "compare_at_price": float(r["compare_at_price"]) if r["compare_at_price"] is not None else None,
                    "discount_pct": float(r["discount_pct"]),
                    "available": bool(r["available"]),
                    "variants_in_stock": int(r["variants_in_stock"]),
                    "variants_total": int(r["variants_total"]),
                    "captured_at": r["captured_at"],
                }
            )

        result = []
        for s in series.values():
            s["points"] = s["points"][-limit_per_series:]
            result.append(s)
        return result

    def save_snapshots(self, products: List[ProductRecord]) -> None:
        if not products:
            return
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO snapshots (
                    shop_id, handle, title, currency, price, compare_at_price,
                    discount_pct, available, variants_total, variants_in_stock,
                    variants_json, captured_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        p.shop_id,
                        p.handle,
                        p.title,
                        p.currency,
                        p.price,
                        p.compare_at_price,
                        p.discount_pct,
                        1 if p.available else 0,
                        p.variants_total,
                        p.variants_in_stock,
                        json.dumps([v.model_dump() for v in p.variants]),
                        p.captured_at,
                    )
                    for p in products
                ],
            )

    def save_signals(self, signals: List[DiffSignal]) -> None:
        if not signals:
            return
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO signals (
                    shop_id, signal_type, severity, product_handle,
                    product_title, summary, details_json, detected_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        s.shop_id,
                        s.signal_type,
                        s.severity,
                        s.product_handle,
                        s.product_title,
                        s.summary,
                        json.dumps(s.details),
                        s.detected_at,
                    )
                    for s in signals
                ],
            )

    def get_recent_signals(self, shop_id: Optional[str] = None, limit: int = 50) -> List[DiffSignal]:
        with self._connect() as conn:
            if shop_id:
                rows = conn.execute(
                    "SELECT * FROM signals WHERE shop_id = ? ORDER BY id DESC LIMIT ?",
                    (shop_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM signals ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [
            DiffSignal(
                shop_id=r["shop_id"],
                signal_type=r["signal_type"],
                severity=r["severity"],
                product_handle=r["product_handle"],
                product_title=r["product_title"],
                summary=r["summary"],
                details=json.loads(r["details_json"]),
                detected_at=r["detected_at"],
            )
            for r in rows
        ]


def compute_dtc_signals(
    shop_id: str,
    previous: Dict[str, Dict],
    current: List[ProductRecord],
) -> List[DiffSignal]:
    """Generate StoreHero-relevant DTC operator signals (price drops, promos, stockouts, new SKUs)."""
    signals: List[DiffSignal] = []
    if not previous:
        for p in current:
            if p.discount_pct >= 15.0:
                signals.append(
                    DiffSignal(
                        shop_id=shop_id,
                        signal_type="PROMO_ALERT",
                        severity="MEDIUM",
                        product_handle=p.handle,
                        product_title=p.title,
                        summary=(
                            f"Active promo on '{p.title}': {p.currency} {p.price:.2f} "
                            f"(was {p.compare_at_price:.2f}, -{p.discount_pct:.1f}%)."
                        ),
                        details={
                            "price": p.price,
                            "compare_at_price": p.compare_at_price,
                            "discount_pct": p.discount_pct,
                            "currency": p.currency,
                        },
                    )
                )
        return signals

    for p in current:
        prev = previous.get(p.handle)
        if prev is None:
            signals.append(
                DiffSignal(
                    shop_id=shop_id,
                    signal_type="NEW_SKU",
                    severity="LOW",
                    product_handle=p.handle,
                    product_title=p.title,
                    summary=f"New competitor SKU launched: '{p.title}' at {p.currency} {p.price:.2f}.",
                    details={"price": p.price, "currency": p.currency, "available": p.available},
                )
            )
            continue

        old_price = float(prev["price"])
        if p.price < old_price - 0.01:
            drop_pct = round(((old_price - p.price) / old_price) * 100.0, 1)
            signals.append(
                DiffSignal(
                    shop_id=shop_id,
                    signal_type="PRICE_DROP",
                    severity="HIGH" if drop_pct >= 10.0 else "MEDIUM",
                    product_handle=p.handle,
                    product_title=p.title,
                    summary=(
                        f"Competitor cut price on '{p.title}' by {drop_pct:.1f}% "
                        f"({p.currency} {old_price:.2f} -> {p.price:.2f}). Review margin & ad bids."
                    ),
                    details={"old_price": old_price, "new_price": p.price, "drop_pct": drop_pct},
                )
            )
        elif p.price > old_price + 0.01:
            inc_pct = round(((p.price - old_price) / old_price) * 100.0, 1)
            signals.append(
                DiffSignal(
                    shop_id=shop_id,
                    signal_type="PRICE_INCREASE",
                    severity="LOW",
                    product_handle=p.handle,
                    product_title=p.title,
                    summary=(
                        f"Competitor raised price on '{p.title}' by {inc_pct:.1f}% "
                        f"({p.currency} {old_price:.2f} -> {p.price:.2f}). Margin headroom opportunity."
                    ),
                    details={"old_price": old_price, "new_price": p.price, "increase_pct": inc_pct},
                )
            )

        old_avail = bool(prev["available"])
        old_in_stock = int(prev["variants_in_stock"])
        if old_avail and not p.available:
            signals.append(
                DiffSignal(
                    shop_id=shop_id,
                    signal_type="COMPETITOR_OOS_OPPORTUNITY",
                    severity="HIGH",
                    product_handle=p.handle,
                    product_title=p.title,
                    summary=(
                        f"Competitor WENT OUT OF STOCK on '{p.title}' (0/{p.variants_total} variants). "
                        "Consider pushing paid search / Meta spend on your competing SKU."
                    ),
                    details={"variants_total": p.variants_total, "variants_in_stock": 0},
                )
            )
        elif p.available and p.variants_in_stock < old_in_stock:
            lost = old_in_stock - p.variants_in_stock
            signals.append(
                DiffSignal(
                    shop_id=shop_id,
                    signal_type="VARIANT_STOCKOUT",
                    severity="MEDIUM",
                    product_handle=p.handle,
                    product_title=p.title,
                    summary=(
                        f"'{p.title}' lost {lost} variant(s) to stockout "
                        f"({old_in_stock} -> {p.variants_in_stock}/{p.variants_total} in stock)."
                    ),
                    details={
                        "old_variants_in_stock": old_in_stock,
                        "new_variants_in_stock": p.variants_in_stock,
                        "variants_total": p.variants_total,
                    },
                )
            )
        elif not old_avail and p.available:
            signals.append(
                DiffSignal(
                    shop_id=shop_id,
                    signal_type="RESTOCK",
                    severity="LOW",
                    product_handle=p.handle,
                    product_title=p.title,
                    summary=f"Competitor restocked '{p.title}' ({p.variants_in_stock}/{p.variants_total} variants live).",
                    details={"variants_in_stock": p.variants_in_stock, "variants_total": p.variants_total},
                )
            )

    return signals
