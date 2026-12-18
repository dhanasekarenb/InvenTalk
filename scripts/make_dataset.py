"""Generate question -> {sql, chart} training data for the inventory schema.

Every gold SQL is executed on the real PostgreSQL database before it is kept,
so every label is guaranteed to run.

Splits
  train            : train-only phrasings
  test_phrasing    : same analyses, phrasings never seen in training (held out per intent)
Unanswerable questions (no data for them in the schema) map to {"sql": null, "chart": null}.

Usage: uv run python scripts/make_dataset.py --train 4000 --test 500
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "db"))
from seed import CATALOG, DEFAULT_DSN, SUPPLIERS, WAREHOUSES  # noqa: E402

SCHEMA_TEXT = """categories(category_id PK, category_name)
products(product_id PK, sku, product_name, category_id FK->categories, unit, unit_cost, reorder_level, status: active|discontinued)
warehouses(warehouse_id PK, warehouse_name, city, warehouse_type: central|regional|store)
stock_levels(warehouse_id FK->warehouses, product_id FK->products, quantity, last_updated) PK(warehouse_id, product_id)
suppliers(supplier_id PK, supplier_name, country, lead_time_days)
purchase_orders(po_id PK, supplier_id FK->suppliers, warehouse_id FK->warehouses, product_id FK->products, quantity, unit_cost, order_date, expected_date, received_date, status: ordered|received|cancelled)
stock_movements(movement_id PK, product_id FK->products, warehouse_id FK->warehouses, txn_type: IN|OUT|ADJUST, quantity, txn_date, reference)"""

INSTRUCTION = (
    "You are an inventory analytics assistant for a PostgreSQL database. "
    "Reply with JSON only: {\"sql\": one PostgreSQL SELECT query, or null if the schema cannot answer the question, "
    "\"chart\": {\"type\": \"bar|line|pie|table|kpi\", \"x\": column or null, \"y\": column or null, "
    "\"series\": column or null}, or null}."
)


def build_prompt(question: str) -> str:
    return f"{INSTRUCTION}\n\nSchema:\n{SCHEMA_TEXT}\n\nQuestion: {question}"


# ------------------------------------------------------------------ SQL helpers
JOIN_SL = ("FROM stock_levels s JOIN products p ON p.product_id = s.product_id "
           "JOIN warehouses w ON w.warehouse_id = s.warehouse_id")
JOIN_CAT = " JOIN categories c ON c.category_id = p.category_id"
FY_START = "make_date(EXTRACT(YEAR FROM CURRENT_DATE - INTERVAL '3 months')::int, 4, 1)"
LAST_FY_START = "make_date(EXTRACT(YEAR FROM CURRENT_DATE - INTERVAL '3 months')::int - 1, 4, 1)"

WH_NAMES = [w[0] for w in WAREHOUSES]
CITIES = [w[1] for w in WAREHOUSES]
CATEGORIES = list(CATALOG)
SUPPLIER_NAMES = [s[0] for s in SUPPLIERS]
PRODUCTS = [p for ps in CATALOG.values() for p in ps]
WH_TYPES = ["central", "regional", "store"]


def chart(t, x=None, y=None, series=None):
    return {"type": t, "x": x, "y": y, "series": series}


@dataclass
class Example:
    intent: str
    question: str
    sql: str | None
    chart: dict | None


@dataclass
class Intent:
    name: str
    phrasings: list[str]                       # question templates, may use {slots}
    make: callable                             # (slots) -> (sql, chart)
    slots: callable = field(default=lambda r: {})
    weight: float = 1.0
    chart_override: bool = False               # allow "as a pie chart" style suffixes

    def split(self):
        n_test = 2 if len(self.phrasings) >= 5 else 1
        return self.phrasings[:-n_test], self.phrasings[-n_test:]


# ---- filter slot: none / warehouse / city / category / warehouse type
def filt(r, allowed=("none", "wh", "city", "cat", "type")):
    kind = r.choice(allowed)
    if kind == "wh":
        v = r.choice(WH_NAMES)
        return {"fk": kind, "fv": v, "where": f"w.warehouse_name = '{v}'", "txt": f"at {v}", "hi": f"{v} mein"}
    if kind == "city":
        v = r.choice(CITIES)
        return {"fk": kind, "fv": v, "where": f"w.city = '{v}'", "txt": f"in {v}", "hi": f"{v} mein"}
    if kind == "cat":
        v = r.choice(CATEGORIES)
        return {"fk": kind, "fv": v, "where": f"c.category_name = '{v}'", "txt": f"in the {v} category",
                "hi": f"{v} category mein"}
    if kind == "type":
        v = r.choice(WH_TYPES)
        return {"fk": kind, "fv": v, "where": f"w.warehouse_type = '{v}'", "txt": f"across {v} warehouses",
                "hi": f"{v} warehouses mein"}
    return {"fk": "none", "fv": None, "where": None, "txt": "", "hi": ""}


def where_and(base: str | None, extra: str | None) -> str:
    parts = [p for p in (base, extra) if p]
    return (" WHERE " + " AND ".join(parts)) if parts else ""


def needs_cat(s):
    return JOIN_CAT if s.get("fk") == "cat" else ""


def clean(q: str) -> str:
    return " ".join(q.replace(" ?", "?").replace(" ,", ",").split())


INTENTS: list[Intent] = []


def intent(name, phrasings, slots=lambda r: {}, weight=1.0, chart_override=False):
    def deco(fn):
        INTENTS.append(Intent(name, phrasings, fn, slots, weight, chart_override))
        return fn
    return deco


# ------------------------------------------------------------------ intents
@intent("low_stock", [
    "Which products are below their reorder level {txt}?",
    "Show low stock items {txt}",
    "List everything {txt} that has hit the reorder level",
    "What needs reordering {txt}?",
    "Low stock report {txt}, by warehouse",
    "Kaunse products {hi} reorder level se neeche hain?",
    "Give me the items {txt} where stock is at or under reorder level",
    "Which SKUs {txt} are running low?",
], slots=filt, weight=1.5)
def _(s):
    sql = (f"SELECT w.warehouse_name, p.sku, p.product_name, s.quantity, p.reorder_level {JOIN_SL}{needs_cat(s)}"
           f"{where_and('s.quantity <= p.reorder_level', s['where'])} ORDER BY w.warehouse_name, s.quantity")
    return sql, chart("table")


@intent("out_of_stock", [
    "Which products are out of stock {txt}?",
    "Show items with zero stock {txt}",
    "What has run out {txt}?",
    "List stock-outs {txt} right now",
    "Kya kya {hi} khatam ho gaya hai?",
    "Which SKUs {txt} have nothing left?",
    "Find products {txt} with quantity zero",
], slots=filt, weight=1.2)
def _(s):
    sql = (f"SELECT w.warehouse_name, p.sku, p.product_name {JOIN_SL}{needs_cat(s)}"
           f"{where_and('s.quantity = 0', s['where'])} ORDER BY w.warehouse_name, p.product_name")
    return sql, chart("table")


@intent("out_of_stock_count", [
    "How many items are out of stock {txt}?",
    "Count of stock-outs {txt}",
    "Number of products with zero quantity {txt}",
    "{hi} kitne items out of stock hain?",
    "How many stock-outs do we have {txt}?",
], slots=filt)
def _(s):
    sql = (f"SELECT COUNT(*) AS out_of_stock_items {JOIN_SL}{needs_cat(s)}"
           f"{where_and('s.quantity = 0', s['where'])}")
    return sql, chart("kpi", y="out_of_stock_items")


@intent("stock_value_by_warehouse", [
    "What is the total stock value per warehouse{ctxt}?",
    "Stock value by warehouse{ctxt}",
    "How much inventory value is sitting in each warehouse{ctxt}?",
    "Compare warehouses by stock value{ctxt}",
    "Har warehouse mein kitne ka stock hai{chi}?",
    "Break down inventory value across warehouses{ctxt}",
    "Which warehouse holds the most stock value{ctxt}?",
], slots=lambda r: filt(r, ("none", "none", "cat", "type")), weight=1.2, chart_override=True)
def _(s):
    sql = (f"SELECT w.warehouse_name, SUM(s.quantity * p.unit_cost) AS stock_value {JOIN_SL}{needs_cat(s)}"
           f"{where_and(None, s['where'])} GROUP BY w.warehouse_name ORDER BY stock_value DESC")
    return sql, chart("bar", "warehouse_name", "stock_value")


@intent("stock_value_by_category", [
    "What is the stock value per category {txt}?",
    "Inventory value by category {txt}",
    "How is our stock value split across categories {txt}?",
    "Category-wise stock value {txt}",
    "{hi} category wise stock ki value batao",
    "Which categories carry the most inventory value {txt}?",
    "Show stock value grouped by product category {txt}",
], slots=lambda r: filt(r, ("none", "none", "wh", "city", "type")), weight=1.2, chart_override=True)
def _(s):
    sql = (f"SELECT c.category_name, SUM(s.quantity * p.unit_cost) AS stock_value {JOIN_SL}{JOIN_CAT}"
           f"{where_and(None, s['where'])} GROUP BY c.category_name ORDER BY stock_value DESC")
    return sql, chart("bar", "category_name", "stock_value")


@intent("total_stock_value", [
    "What is our total stock value {txt}?",
    "How much is the inventory worth {txt}?",
    "Total value of stock on hand {txt}",
    "{hi} total kitne ka maal pada hai?",
    "Give me the overall inventory value {txt}",
    "What's the current stock value {txt}?",
], slots=filt)
def _(s):
    sql = (f"SELECT SUM(s.quantity * p.unit_cost) AS stock_value {JOIN_SL}{needs_cat(s)}"
           f"{where_and(None, s['where'])}")
    return sql, chart("kpi", y="stock_value")


DEAD_WHERE = ("NOT EXISTS (SELECT 1 FROM stock_movements m WHERE m.product_id = p.product_id "
              "AND m.txn_type = 'OUT' AND m.txn_date >= CURRENT_DATE - INTERVAL '180 days')")


@intent("dead_stock", [
    "Which products are dead stock and what are they worth?",
    "Show dead stock with its value",
    "List items that haven't moved in 6 months",
    "What stock is not selling at all?",
    "Dead stock kaunsa hai aur uski value kitni hai?",
    "Which products had no outward movement in the last 180 days?",
    "Find non-moving inventory and its value",
], weight=1.2)
def _(s):
    sql = ("SELECT p.sku, p.product_name, SUM(s.quantity) AS quantity, SUM(s.quantity * p.unit_cost) AS stock_value "
           f"FROM products p JOIN stock_levels s ON s.product_id = p.product_id WHERE {DEAD_WHERE} "
           "GROUP BY p.sku, p.product_name HAVING SUM(s.quantity) > 0 ORDER BY stock_value DESC")
    return sql, chart("bar", "product_name", "stock_value")


@intent("dead_stock_value", [
    "How much money is stuck in dead stock?",
    "Total value of dead stock",
    "What is the dead stock worth in total?",
    "Dead stock mein kitna paisa atka hai?",
    "Total value of non-moving stock?",
])
def _(s):
    sql = ("SELECT SUM(s.quantity * p.unit_cost) AS dead_stock_value "
           f"FROM products p JOIN stock_levels s ON s.product_id = p.product_id WHERE {DEAD_WHERE}")
    return sql, chart("kpi", y="dead_stock_value")


def top_slots(r):
    s = filt(r, ("none", "none", "wh", "cat", "city"))
    s.update(n=r.choice([5, 10, 10, 15, 20]), d=r.choice([7, 14, 30, 30, 60, 90]))
    return s


@intent("top_products_out", [
    "Top {n} products by quantity going out in the last {d} days {txt}",
    "What are the {n} fastest moving products {txt} over the past {d} days?",
    "Which {n} items {txt} sold the most in the last {d} days?",
    "Best {n} sellers {txt} by units, last {d} days",
    "Pichle {d} din mein {hi} sabse zyada bikne wale {n} products?",
    "Show the top {n} SKUs {txt} by outward quantity for the last {d} days",
    "Highest dispatched {n} products {txt} in {d} days",
], slots=top_slots, weight=1.5, chart_override=True)
def _(s):
    cond_ = f"m.txn_type = 'OUT' AND m.txn_date >= CURRENT_DATE - INTERVAL '{s['d']} days'"
    sql = ("SELECT p.product_name, SUM(m.quantity) AS qty_out FROM stock_movements m "
           "JOIN products p ON p.product_id = m.product_id JOIN warehouses w ON w.warehouse_id = m.warehouse_id"
           f"{needs_cat(s)}"
           f"{where_and(cond_, s['where'])}"
           f" GROUP BY p.product_name ORDER BY qty_out DESC LIMIT {s['n']}")
    return sql, chart("bar", "product_name", "qty_out")


def trend_slots(r):
    kind = r.choice(["none", "none", "wh", "cat", "prod"])
    m = r.choice([3, 6, 6, 12, 12])
    if kind == "prod":
        v = r.choice(PRODUCTS)
        return {"fk": "prod", "where": f"p.product_name = '{v}'", "txt": f"for {v}", "hi": f"{v} ka", "m": m}
    s = filt(r, (kind,))
    s["m"] = m
    return s


@intent("monthly_out_trend", [
    "How did monthly stock out change over the last {m} months {txt}?",
    "Monthly outward quantity trend {txt} for the last {m} months",
    "Show month by month consumption {txt}, last {m} months",
    "Plot stock going out per month {txt} over {m} months",
    "Pichle {m} mahine ka monthly stock out trend {hi} dikhao",
    "What does the monthly outflow look like {txt} in the past {m} months?",
    "Trend of units dispatched each month {txt}, last {m} months",
], slots=trend_slots, weight=1.4)
def _(s):
    join = (" JOIN products p ON p.product_id = m.product_id JOIN warehouses w ON w.warehouse_id = m.warehouse_id"
            if s["fk"] != "none" else "")
    if s["fk"] == "cat":
        join += JOIN_CAT
    cond_ = f"m.txn_type = 'OUT' AND m.txn_date >= date_trunc('month', CURRENT_DATE) - INTERVAL '{s['m'] - 1} months'"
    sql = ("SELECT date_trunc('month', m.txn_date)::date AS month, SUM(m.quantity) AS qty_out "
           f"FROM stock_movements m{join}"
           f"{where_and(cond_, s['where'])}"
           " GROUP BY 1 ORDER BY 1")
    return sql, chart("line", "month", "qty_out")


@intent("in_vs_out_monthly", [
    "Compare stock in vs stock out per month for the last {m} months",
    "Monthly inward and outward quantities, last {m} months",
    "Show IN and OUT movements by month over the past {m} months",
    "Pichle {m} mahine ka maal aaya vs gaya, month wise",
    "Inbound versus outbound units each month for {m} months",
], slots=lambda r: {"m": r.choice([3, 6, 12])})
def _(s):
    sql = ("SELECT date_trunc('month', m.txn_date)::date AS month, m.txn_type, SUM(m.quantity) AS quantity "
           "FROM stock_movements m WHERE m.txn_type IN ('IN', 'OUT') "
           f"AND m.txn_date >= date_trunc('month', CURRENT_DATE) - INTERVAL '{s['m'] - 1} months' "
           "GROUP BY 1, 2 ORDER BY 1, 2")
    return sql, chart("line", "month", "quantity", "txn_type")


def po_filter(r):
    kind = r.choice(["none", "none", "sup", "wh"])
    if kind == "sup":
        v = r.choice(SUPPLIER_NAMES)
        return {"fk": kind, "where": f"su.supplier_name = '{v}'", "txt": f"from {v}", "hi": f"{v} ke"}
    if kind == "wh":
        v = r.choice(WH_NAMES)
        return {"fk": kind, "where": f"w.warehouse_name = '{v}'", "txt": f"for {v}", "hi": f"{v} ke"}
    return {"fk": "none", "where": None, "txt": "", "hi": ""}


PO_JOIN = ("FROM purchase_orders po JOIN suppliers su ON su.supplier_id = po.supplier_id "
           "JOIN products p ON p.product_id = po.product_id JOIN warehouses w ON w.warehouse_id = po.warehouse_id")
LATE = "po.status = 'ordered' AND po.expected_date < CURRENT_DATE"


@intent("late_purchase_orders", [
    "Which purchase orders are late {txt}?",
    "Show overdue POs {txt}",
    "List purchase orders {txt} past their expected date",
    "Kaunse purchase orders {hi} late chal rahe hain?",
    "What deliveries {txt} are delayed?",
    "Pending POs {txt} that missed the expected date",
], slots=po_filter, weight=1.2)
def _(s):
    sql = ("SELECT po.po_id, su.supplier_name, p.product_name, w.warehouse_name, po.expected_date, "
           f"CURRENT_DATE - po.expected_date AS days_late {PO_JOIN}{where_and(LATE, s['where'])} "
           "ORDER BY days_late DESC")
    return sql, chart("table")


@intent("late_po_count", [
    "How many purchase orders are late {txt}?",
    "Count of overdue POs {txt}",
    "{hi} kitne POs late hain?",
    "Number of delayed purchase orders {txt}",
    "How many POs {txt} have missed their expected date?",
], slots=po_filter)
def _(s):
    sql = f"SELECT COUNT(*) AS late_pos {PO_JOIN}{where_and(LATE, s['where'])}"
    return sql, chart("kpi", y="late_pos")


@intent("supplier_lead_time", [
    "What is each supplier's average actual delivery time vs their promised lead time?",
    "Compare supplier lead times: promised versus actual",
    "How long do suppliers really take to deliver compared to what they promise?",
    "Supplier wise actual delivery days vs promised lead time",
    "Har supplier asal mein kitne din leta hai vs promised lead time?",
    "Average delivery days per supplier against promised lead time",
], chart_override=True)
def _(s):
    sql = ("SELECT su.supplier_name, su.lead_time_days AS promised_days, "
           "ROUND(AVG(po.received_date - po.order_date), 1) AS avg_actual_days "
           "FROM purchase_orders po JOIN suppliers su ON su.supplier_id = po.supplier_id "
           "WHERE po.status = 'received' GROUP BY su.supplier_name, su.lead_time_days ORDER BY avg_actual_days DESC")
    return sql, chart("bar", "supplier_name", "avg_actual_days")


@intent("slow_suppliers", [
    "Which suppliers deliver slower than their promised lead time?",
    "Suppliers that are late on average",
    "Who takes longer than promised to deliver?",
    "Kaunse suppliers promise se zyada time lete hain?",
    "List suppliers whose average delivery exceeds the promised lead time",
])
def _(s):
    sql = ("SELECT su.supplier_name, su.lead_time_days AS promised_days, "
           "ROUND(AVG(po.received_date - po.order_date), 1) AS avg_actual_days "
           "FROM purchase_orders po JOIN suppliers su ON su.supplier_id = po.supplier_id "
           "WHERE po.status = 'received' GROUP BY su.supplier_name, su.lead_time_days "
           "HAVING AVG(po.received_date - po.order_date) > su.lead_time_days ORDER BY avg_actual_days DESC")
    return sql, chart("bar", "supplier_name", "avg_actual_days")


def fy_slots(r):
    last = r.random() < 0.35
    s = po_filter(r) if r.random() < 0.3 else {"fk": "none", "where": None, "txt": "", "hi": ""}
    if s["fk"] == "sup":  # spend per supplier filtered to one supplier is odd; drop filter
        s = {"fk": "none", "where": None, "txt": "", "hi": ""}
    s.update(last=last, fy="last financial year" if last else "this financial year",
             fyh="pichle financial year" if last else "is financial year")
    return s


def fy_where(s):
    if s["last"]:
        return f"po.order_date >= {LAST_FY_START} AND po.order_date < {FY_START}"
    return f"po.order_date >= {FY_START}"


@intent("po_spend_by_supplier", [
    "How much did we spend on purchase orders per supplier {fy} {txt}?",
    "Supplier-wise purchase spend {fy} {txt}",
    "Total PO value by supplier for {fy} {txt}",
    "Which suppliers did we spend the most with {fy} {txt}?",
    "{fyh} mein har supplier pe kitna kharcha hua {hi}?",
    "Purchase spend per vendor {fy} {txt}",
    "Break down {fy} procurement spend by supplier {txt}",
], slots=fy_slots, weight=1.3, chart_override=True)
def _(s):
    cond_ = "po.status <> 'cancelled' AND " + fy_where(s)
    sql = ("SELECT su.supplier_name, SUM(po.quantity * po.unit_cost) AS spend "
           f"{PO_JOIN}{where_and(cond_, s['where'])} "
           "GROUP BY su.supplier_name ORDER BY spend DESC")
    return sql, chart("bar", "supplier_name", "spend")


@intent("po_spend_total", [
    "What is our total purchase spend {fy}?",
    "How much have we spent on purchase orders {fy}?",
    "Total procurement value {fy}",
    "{fyh} mein total purchase kitna hua?",
    "Overall PO spend for {fy}",
], slots=fy_slots)
def _(s):
    sql = ("SELECT SUM(po.quantity * po.unit_cost) AS spend FROM purchase_orders po "
           f"WHERE po.status <> 'cancelled' AND {fy_where(s)}")
    return sql, chart("kpi", y="spend")


def adj_slots(r):
    d = r.choice([None, None, 30, 90, 180, 365])
    return {"d": d, "dtxt": f" in the last {d} days" if d else "", "dhi": f"pichle {d} din mein " if d else ""}


def adj_where(s):
    w = "m.txn_type = 'ADJUST'"
    if s["d"]:
        w += f" AND m.txn_date >= CURRENT_DATE - INTERVAL '{s['d']} days'"
    return w


@intent("adjustments_by_warehouse", [
    "How many stock-count corrections does each warehouse have{dtxt}?",
    "Adjustments per warehouse{dtxt}",
    "Count ADJUST movements by warehouse{dtxt}",
    "{dhi}har warehouse mein kitne stock adjustments hue?",
    "Show stock correction counts per warehouse{dtxt}",
    "Warehouse-wise number of inventory adjustments{dtxt}",
], slots=adj_slots, chart_override=True)
def _(s):
    sql = ("SELECT w.warehouse_name, COUNT(*) AS adjustments FROM stock_movements m "
           f"JOIN warehouses w ON w.warehouse_id = m.warehouse_id WHERE {adj_where(s)} "
           "GROUP BY w.warehouse_name ORDER BY adjustments DESC")
    return sql, chart("bar", "warehouse_name", "adjustments")


@intent("most_adjustments_warehouse", [
    "Which warehouse has the most stock-count corrections{dtxt}?",
    "Which site had the highest number of adjustments{dtxt}?",
    "Where do we correct stock counts most often{dtxt}?",
    "{dhi}sabse zyada adjustments kis warehouse mein hue?",
    "Warehouse with the most ADJUST entries{dtxt}",
], slots=adj_slots)
def _(s):
    sql = ("SELECT w.warehouse_name, COUNT(*) AS adjustments FROM stock_movements m "
           f"JOIN warehouses w ON w.warehouse_id = m.warehouse_id WHERE {adj_where(s)} "
           "GROUP BY w.warehouse_name ORDER BY adjustments DESC LIMIT 1")
    return sql, chart("kpi", "warehouse_name", "adjustments")


@intent("discontinued_with_stock", [
    "Which discontinued products still have stock {txt}?",
    "Show discontinued items that are still lying in inventory {txt}",
    "List stock of discontinued SKUs {txt}",
    "Band ho chuke products jinka stock abhi bhi {hi} pada hai?",
    "Discontinued products with quantity left {txt}",
    "What discontinued stock do we still hold {txt}?",
], slots=lambda r: filt(r, ("none", "none", "wh", "city", "cat")))
def _(s):
    cond_ = "p.status = 'discontinued' AND s.quantity > 0"
    sql = (f"SELECT w.warehouse_name, p.sku, p.product_name, s.quantity {JOIN_SL}{needs_cat(s)}"
           f"{where_and(cond_, s['where'])} "
           "ORDER BY w.warehouse_name, s.quantity DESC")
    return sql, chart("table")


TURNOVER_CTE = ("WITH o AS (SELECT product_id, SUM(quantity) AS qty_out FROM stock_movements "
                "WHERE txn_type = 'OUT' AND txn_date >= CURRENT_DATE - INTERVAL '12 months' GROUP BY product_id), "
                "st AS (SELECT product_id, SUM(quantity) AS qty FROM stock_levels GROUP BY product_id) ")


@intent("stock_turnover", [
    "What is the stock turnover for the top {n} products?",
    "Top {n} products by inventory turnover",
    "Show the {n} products with the highest turnover ratio (12 month outflow / stock)",
    "Which {n} products turn over fastest?",
    "Product wise stock turnover batao, top {n}",
    "Inventory turns by product, highest {n}",
], slots=lambda r: {"n": r.choice([5, 10, 10, 20])}, chart_override=True)
def _(s):
    sql = (TURNOVER_CTE + "SELECT p.product_name, ROUND(COALESCE(o.qty_out, 0)::numeric / NULLIF(st.qty, 0), 2) "
           "AS turnover FROM products p JOIN st ON st.product_id = p.product_id "
           "LEFT JOIN o ON o.product_id = p.product_id ORDER BY turnover DESC NULLS LAST"
           f" LIMIT {s['n']}")
    return sql, chart("bar", "product_name", "turnover")


def cover_slots(r):
    kind = r.choice(["all", "all", "wh"])
    s = {"k": kind, "n": r.choice([10, 10, 15, 20]), "ctx": ""}
    if kind == "wh":
        s["wh"] = r.choice(WH_NAMES)
        s["ctx"] = f" at {s['wh']}"
    return s


@intent("days_of_cover", [
    "How many days of stock are left per product{ctx}?",
    "Days of cover by product{ctx}, using the last 30 days of usage",
    "Which products will run out first{ctx}?",
    "Kitne din ka stock bacha hai har product ka{ctx}?",
    "Estimate days until stock-out for each product{ctx}",
    "Stock runway per product{ctx} at current consumption",
], slots=cover_slots, weight=1.4)
def _(s):
    if s["k"] == "wh":
        wh = s["wh"]
        sql = ("WITH u AS (SELECT m.product_id, SUM(m.quantity) / 30.0 AS daily_use FROM stock_movements m "
               "JOIN warehouses w ON w.warehouse_id = m.warehouse_id WHERE m.txn_type = 'OUT' "
               f"AND m.txn_date >= CURRENT_DATE - INTERVAL '30 days' AND w.warehouse_name = '{wh}' GROUP BY m.product_id) "
               "SELECT p.product_name, s.quantity, ROUND(u.daily_use, 2) AS avg_daily_use, "
               "ROUND(s.quantity / u.daily_use, 1) AS days_left FROM stock_levels s "
               "JOIN warehouses w ON w.warehouse_id = s.warehouse_id JOIN products p ON p.product_id = s.product_id "
               f"JOIN u ON u.product_id = s.product_id WHERE w.warehouse_name = '{wh}' ORDER BY days_left")
        return sql, chart("bar", "product_name", "days_left")
    cond, limit = "", ""
    sql = ("WITH u AS (SELECT product_id, SUM(quantity) / 30.0 AS daily_use FROM stock_movements "
           "WHERE txn_type = 'OUT' AND txn_date >= CURRENT_DATE - INTERVAL '30 days' GROUP BY product_id), "
           "st AS (SELECT product_id, SUM(quantity) AS qty FROM stock_levels GROUP BY product_id) "
           "SELECT p.product_name, st.qty AS quantity, ROUND(u.daily_use, 2) AS avg_daily_use, "
           "ROUND(st.qty / u.daily_use, 1) AS days_left FROM products p JOIN st ON st.product_id = p.product_id "
           f"JOIN u ON u.product_id = p.product_id{cond} ORDER BY days_left{limit}")
    return sql, chart("bar", "product_name", "days_left")


@intent("running_out_within", [
    "Which products will run out in the next {days} days?",
    "What will stock out within {days} days at current usage?",
    "Items with less than {days} days of cover",
    "Agle {days} din mein kya khatam ho jayega?",
    "Products expected to run out within {days} days",
], slots=lambda r: {"days": r.choice([7, 10, 14, 15, 21, 30])}, weight=1.0)
def _(s):
    sql = ("WITH u AS (SELECT product_id, SUM(quantity) / 30.0 AS daily_use FROM stock_movements "
           "WHERE txn_type = 'OUT' AND txn_date >= CURRENT_DATE - INTERVAL '30 days' GROUP BY product_id), "
           "st AS (SELECT product_id, SUM(quantity) AS qty FROM stock_levels GROUP BY product_id) "
           "SELECT p.product_name, st.qty AS quantity, ROUND(u.daily_use, 2) AS avg_daily_use, "
           "ROUND(st.qty / u.daily_use, 1) AS days_left FROM products p JOIN st ON st.product_id = p.product_id "
           f"JOIN u ON u.product_id = p.product_id WHERE st.qty / u.daily_use <= {s['days']} ORDER BY days_left")
    return sql, chart("bar", "product_name", "days_left")


@intent("low_stock_by_category", [
    "Which category has the most low-stock products?",
    "Count of low stock items per category",
    "How many items are below reorder level in each category?",
    "Category wise low stock count dikhao",
    "Low-stock counts grouped by category",
    "Rank categories by number of items at or below reorder level",
], chart_override=True)
def _(s):
    sql = (f"SELECT c.category_name, COUNT(*) AS low_stock_items {JOIN_SL}{JOIN_CAT} "
           "WHERE s.quantity <= p.reorder_level GROUP BY c.category_name ORDER BY low_stock_items DESC")
    return sql, chart("bar", "category_name", "low_stock_items")


@intent("product_stock_by_warehouse", [
    "How much {prod} do we have in each warehouse?",
    "Stock of {prod} by warehouse",
    "Where is {prod} stocked and how many?",
    "{prod} ka stock har warehouse mein kitna hai?",
    "Show {prod} quantity across warehouses",
], slots=lambda r: {"prod": r.choice(PRODUCTS)}, chart_override=True)
def _(s):
    sql = (f"SELECT w.warehouse_name, s.quantity {JOIN_SL} WHERE p.product_name = '{s['prod']}' "
           "ORDER BY s.quantity DESC")
    return sql, chart("bar", "warehouse_name", "quantity")


@intent("products_per_category", [
    "How many products are in each category?",
    "Product count by category",
    "Number of SKUs per category",
    "Har category mein kitne products hain?",
    "Show how many items each category has",
], chart_override=True)
def _(s):
    sql = ("SELECT c.category_name, COUNT(*) AS products FROM products p "
           "JOIN categories c ON c.category_id = p.category_id GROUP BY c.category_name ORDER BY products DESC")
    return sql, chart("bar", "category_name", "products")


@intent("po_status_breakdown", [
    "How many purchase orders are in each status{fytxt}?",
    "PO status breakdown{fytxt}",
    "Split of purchase orders by status{fytxt}",
    "Purchase orders ka status wise count{fyhi}",
    "Count of ordered, received and cancelled POs{fytxt}",
], slots=lambda r: (lambda fy: {"fy": fy, "fytxt": " this financial year" if fy else "",
                                "fyhi": " is financial year" if fy else ""})(r.random() < 0.4),
   chart_override=True)
def _(s):
    where = f" WHERE po.order_date >= {FY_START}" if s["fy"] else ""
    sql = f"SELECT po.status, COUNT(*) AS po_count FROM purchase_orders po{where} GROUP BY po.status ORDER BY po_count DESC"
    return sql, chart("pie", "status", "po_count")


@intent("suppliers_by_country", [
    "How many suppliers do we have per country?",
    "Supplier count by country",
    "Where are our suppliers located?",
    "Country wise suppliers kitne hain?",
    "Number of vendors in each country",
], chart_override=True)
def _(s):
    sql = "SELECT su.country, COUNT(*) AS suppliers FROM suppliers su GROUP BY su.country ORDER BY suppliers DESC"
    return sql, chart("bar", "country", "suppliers")


@intent("open_po_value_by_supplier", [
    "What is the value of open purchase orders per supplier?",
    "Pending PO value by supplier",
    "How much is still on order with each supplier?",
    "Har supplier ke open POs ki value kitni hai?",
    "Outstanding order value per vendor",
], chart_override=True)
def _(s):
    sql = ("SELECT su.supplier_name, SUM(po.quantity * po.unit_cost) AS open_value FROM purchase_orders po "
           "JOIN suppliers su ON su.supplier_id = po.supplier_id WHERE po.status = 'ordered' "
           "GROUP BY su.supplier_name ORDER BY open_value DESC")
    return sql, chart("bar", "supplier_name", "open_value")


@intent("avg_cost_by_category", [
    "What is the average unit cost per category?",
    "Average product cost by category",
    "Mean unit cost for each category",
    "Category wise average unit cost batao",
    "Compare categories by average unit cost",
], chart_override=True)
def _(s):
    sql = ("SELECT c.category_name, ROUND(AVG(p.unit_cost), 2) AS avg_unit_cost FROM products p "
           "JOIN categories c ON c.category_id = p.category_id GROUP BY c.category_name ORDER BY avg_unit_cost DESC")
    return sql, chart("bar", "category_name", "avg_unit_cost")


@intent("stock_by_warehouse_type", [
    "How many units do we hold by warehouse type?",
    "Total quantity per warehouse type",
    "Stock units split across central, regional and store warehouses",
    "Warehouse type wise kitna stock hai?",
    "Units on hand grouped by warehouse type",
], chart_override=True)
def _(s):
    sql = ("SELECT w.warehouse_type, SUM(s.quantity) AS units FROM stock_levels s "
           "JOIN warehouses w ON w.warehouse_id = s.warehouse_id GROUP BY w.warehouse_type ORDER BY units DESC")
    return sql, chart("bar", "warehouse_type", "units")


UNANSWERABLE = [
    "What is our profit margin per product?", "What is the total revenue this month?",
    "Which customers bought the most last quarter?", "What is the selling price of {prod}?",
    "Who are our top 10 customers?", "Which salesperson sold the most?",
    "How much GST did we pay this year?", "What discounts did we give in November?",
    "Which employees work at {wh}?", "What is the customer rating of {prod}?",
    "How many website visitors did we get?", "What was our marketing spend last month?",
    "Which delivery partner is fastest?", "What is the shelf location of {prod} in {wh}?",
    "What is the expiry date of the {prod} stock?", "How many returns did customers make?",
    "Profit kitna hua is mahine?", "Sabse bada customer kaun hai?",
    "What is the gross margin by category?", "Which store has the highest footfall?",
    "How much did we earn from {prod} sales?", "What is the warehouse rent for {wh}?",
    "Show the batch numbers for {prod}", "Which customers have unpaid invoices?",
    "What is the weight of each shipment?", "How many staff are in {wh}?",
]
UNANSWERABLE_TEST = {"What is the gross margin by category?", "Which store has the highest footfall?",
                     "How much did we earn from {prod} sales?", "Show the batch numbers for {prod}",
                     "Which customers have unpaid invoices?", "Sabse bada customer kaun hai?"}

PREFIXES_Q = ["Please tell me: ", "Quick question: ", "Dashboard: ", "Hey, ", "Need this for the review: ",
              "Bhai, ", "For the ops meeting, ", "One thing - ", "Boss is asking: "]
PREFIXES_CMD = ["Pls ", "Dashboard: ", "Hey, ", "Bhai, ", "Quick one: ", "Please ", "For the ops meeting, ",
                "Need this for the review: "]

CHART_SUFFIX = [(" as a pie chart", "pie"), (" in a table", "table"), (" as a bar chart", "bar"),
                (" - show it as a pie chart", "pie"), (", table format please", "table")]


def render(r, it: Intent, template: str, slots: dict) -> Example:
    sql, ch = it.make(slots)
    fmt = dict(slots)
    fmt.setdefault("txt", "")
    fmt.setdefault("hi", "")
    # stock-value-by-warehouse style intents use ctxt/chi for their filter phrase
    fmt["ctxt"] = f" {fmt['txt']}" if fmt.get("txt") else ""
    fmt["chi"] = f" {fmt['hi']}" if fmt.get("hi") else ""
    q = template.format(**fmt)
    if it.chart_override and ch["type"] in ("bar", "pie") and r.random() < 0.2:
        suffix, t = r.choice(CHART_SUFFIX)
        q = q.rstrip("?") + suffix
        ch = dict(ch, type=t)
        if t == "table":
            ch = chart("table")
    if r.random() < 0.55:
        pre = r.choice(PREFIXES_Q if q.endswith("?") else PREFIXES_CMD)
        q = pre + q[0].lower() + q[1:]
    if r.random() < 0.08:
        q = q.lower()
    return Example(it.name, clean(q), " ".join(sql.split()), ch)


def unanswerable(r, test: bool) -> Example:
    pool = [u for u in UNANSWERABLE if (u in UNANSWERABLE_TEST) == test]
    q = r.choice(pool).format(prod=r.choice(PRODUCTS), wh=r.choice(WH_NAMES))
    return Example("unanswerable", clean(q), None, None)


def sample(r, n: int, test: bool) -> list[Example]:
    weights = [it.weight for it in INTENTS]
    out = []
    for _ in range(n):
        if r.random() < 0.06:
            out.append(unanswerable(r, test))
            continue
        it = r.choices(INTENTS, weights)[0]
        train_t, test_t = it.split()
        tmpl = r.choice(test_t if test else train_t)
        out.append(render(r, it, tmpl, it.slots(r)))
    return out


def validate(examples: list[Example], dsn: str, require_rows: bool) -> tuple[list[Example], dict]:
    kept, stats = [], {"failed": 0, "empty": 0}
    cache: dict[str, int] = {}
    with psycopg.connect(dsn, autocommit=True) as conn:
        for ex in examples:
            if ex.sql is None:
                kept.append(ex)
                continue
            if ex.sql not in cache:
                try:
                    with conn.cursor() as cur:
                        cur.execute(ex.sql)
                        cache[ex.sql] = len(cur.fetchall())
                except Exception as e:  # noqa: BLE001
                    print("SQL FAILED:", ex.intent, e, ex.sql[:200], file=sys.stderr)
                    cache[ex.sql] = -1
            n = cache[ex.sql]
            if n < 0:
                stats["failed"] += 1
            elif n == 0 and require_rows:
                stats["empty"] += 1
            else:
                kept.append(ex)
    return kept, stats


def completion(ex: Example) -> str:
    return json.dumps({"sql": ex.sql, "chart": ex.chart}, ensure_ascii=False)


def write(path: Path, rows: list[Example], split: str):
    with (path / f"{split}.jsonl").open("w", encoding="utf-8") as f:
        for ex in rows:
            f.write(json.dumps({"intent": ex.intent, "question": ex.question, "sql": ex.sql, "chart": ex.chart,
                                "prompt": build_prompt(ex.question), "completion": completion(ex)},
                               ensure_ascii=False) + "\n")
    with (path / f"{split}.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["prompt", "completion"])
        for ex in rows:
            w.writerow([build_prompt(ex.question), completion(ex)])


def dedupe(rows: list[Example], seen: set[str]) -> list[Example]:
    out = []
    for ex in rows:
        key = ex.question.lower()
        if key not in seen:
            seen.add(key)
            out.append(ex)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--train", type=int, default=4000)
    ap.add_argument("--test", type=int, default=500)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--dsn", default=DEFAULT_DSN)
    ap.add_argument("--out", default="data")
    args = ap.parse_args()
    r = random.Random(args.seed)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)

    seen: set[str] = set()
    train = dedupe(sample(r, int(args.train * 1.6), test=False), seen)
    test = dedupe(sample(r, int(args.test * 1.8), test=True), seen)
    train, s1 = validate(train, args.dsn, require_rows=False)
    test, s2 = validate(test, args.dsn, require_rows=True)
    train, test = train[: args.train], test[: args.test]

    write(out, train, "train")
    write(out, test, "test_phrasing")
    counts = {}
    for ex in train:
        counts[ex.intent] = counts.get(ex.intent, 0) + 1
    print(f"intents={len(INTENTS)} train={len(train)} test={len(test)} train_stats={s1} test_stats={s2}")
    print("train per intent:", dict(sorted(counts.items(), key=lambda kv: -kv[1])))
    for split in ("train", "test_phrasing"):
        h = hashlib.sha256((out / f"{split}.jsonl").read_bytes()).hexdigest()
        print(f"sha256 {split}.jsonl {h}")


if __name__ == "__main__":
    main()
