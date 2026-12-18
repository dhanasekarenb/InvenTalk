"""Hand-written test questions (not produced by the templates) with hand-written gold SQL.

Run this file to validate every gold query against Postgres and write eval/handwritten.jsonl.
"""

import json
import sys
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "db"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from seed import DEFAULT_DSN  # noqa: E402
from make_dataset import build_prompt  # noqa: E402

SL = ("FROM stock_levels s JOIN products p ON p.product_id = s.product_id "
      "JOIN warehouses w ON w.warehouse_id = s.warehouse_id")
CAT = " JOIN categories c ON c.category_id = p.category_id"
FY = "make_date(EXTRACT(YEAR FROM CURRENT_DATE - INTERVAL '3 months')::int, 4, 1)"


def ch(t, x=None, y=None, series=None):
    return {"type": t, "x": x, "y": y, "series": series}


CASES = [
    # --- natural rewordings of known analyses
    ("We keep running out of things in Chennai. What's at zero there right now?",
     f"SELECT w.warehouse_name, p.sku, p.product_name {SL} WHERE s.quantity = 0 AND w.city = 'Chennai'", ch("table")),
    ("Before I place orders tomorrow, which Groceries items are at or below the reorder point?",
     f"SELECT w.warehouse_name, p.sku, p.product_name, s.quantity, p.reorder_level {SL}{CAT} "
     "WHERE s.quantity <= p.reorder_level AND c.category_name = 'Groceries'", ch("table")),
    ("Roughly how much money is tied up in inventory across the whole company?",
     f"SELECT SUM(s.quantity * p.unit_cost) AS stock_value {SL}", ch("kpi", y="stock_value")),
    ("I need a chart of inventory value for each of our warehouses, biggest first.",
     f"SELECT w.warehouse_name, SUM(s.quantity * p.unit_cost) AS stock_value {SL} GROUP BY w.warehouse_name "
     "ORDER BY stock_value DESC", ch("bar", "warehouse_name", "stock_value")),
    ("Give me a pie of stock value by category for Delhi Regional",
     f"SELECT c.category_name, SUM(s.quantity * p.unit_cost) AS stock_value {SL}{CAT} "
     "WHERE w.warehouse_name = 'Delhi Regional' GROUP BY c.category_name ORDER BY stock_value DESC",
     ch("pie", "category_name", "stock_value")),
    ("What sold best last week? Just the top 5.",
     "SELECT p.product_name, SUM(m.quantity) AS qty_out FROM stock_movements m JOIN products p ON "
     "p.product_id = m.product_id WHERE m.txn_type = 'OUT' AND m.txn_date >= CURRENT_DATE - INTERVAL '7 days' "
     "GROUP BY p.product_name ORDER BY qty_out DESC LIMIT 5", ch("bar", "product_name", "qty_out")),
    ("Electronics: top 10 movers over the last quarter (90 days)",
     "SELECT p.product_name, SUM(m.quantity) AS qty_out FROM stock_movements m JOIN products p ON "
     f"p.product_id = m.product_id{CAT} WHERE m.txn_type = 'OUT' AND m.txn_date >= CURRENT_DATE - INTERVAL '90 days' "
     "AND c.category_name = 'Electronics' GROUP BY p.product_name ORDER BY qty_out DESC LIMIT 10",
     ch("bar", "product_name", "qty_out")),
    ("Line chart of how much Engine Oil 1L went out each month this past half year",
     "SELECT date_trunc('month', m.txn_date)::date AS month, SUM(m.quantity) AS qty_out FROM stock_movements m "
     "JOIN products p ON p.product_id = m.product_id WHERE m.txn_type = 'OUT' AND "
     "m.txn_date >= date_trunc('month', CURRENT_DATE) - INTERVAL '5 months' AND p.product_name = 'Engine Oil 1L' "
     "GROUP BY 1 ORDER BY 1", ch("line", "month", "qty_out")),
    ("Which suppliers owe us deliveries that are already overdue? List the POs.",
     "SELECT po.po_id, su.supplier_name, p.product_name, w.warehouse_name, po.expected_date, "
     "CURRENT_DATE - po.expected_date AS days_late FROM purchase_orders po JOIN suppliers su ON "
     "su.supplier_id = po.supplier_id JOIN products p ON p.product_id = po.product_id JOIN warehouses w ON "
     "w.warehouse_id = po.warehouse_id WHERE po.status = 'ordered' AND po.expected_date < CURRENT_DATE "
     "ORDER BY days_late DESC", ch("table")),
    ("Number of late POs going to Pune Central",
     "SELECT COUNT(*) AS late_pos FROM purchase_orders po JOIN warehouses w ON w.warehouse_id = po.warehouse_id "
     "WHERE po.status = 'ordered' AND po.expected_date < CURRENT_DATE AND w.warehouse_name = 'Pune Central'",
     ch("kpi", y="late_pos")),
    ("Are our vendors keeping their lead time promises? Show promised vs actual days for each.",
     "SELECT su.supplier_name, su.lead_time_days AS promised_days, ROUND(AVG(po.received_date - po.order_date), 1) "
     "AS avg_actual_days FROM purchase_orders po JOIN suppliers su ON su.supplier_id = po.supplier_id "
     "WHERE po.status = 'received' GROUP BY su.supplier_name, su.lead_time_days",
     ch("bar", "supplier_name", "avg_actual_days")),
    ("FY to date, what have we spent with each supplier?",
     "SELECT su.supplier_name, SUM(po.quantity * po.unit_cost) AS spend FROM purchase_orders po JOIN suppliers su "
     f"ON su.supplier_id = po.supplier_id WHERE po.status <> 'cancelled' AND po.order_date >= {FY} "
     "GROUP BY su.supplier_name ORDER BY spend DESC", ch("bar", "supplier_name", "spend")),
    ("Total procurement in the previous financial year (Apr-Mar)?",
     "SELECT SUM(po.quantity * po.unit_cost) AS spend FROM purchase_orders po WHERE po.status <> 'cancelled' "
     f"AND po.order_date >= make_date(EXTRACT(YEAR FROM CURRENT_DATE - INTERVAL '3 months')::int - 1, 4, 1) "
     f"AND po.order_date < {FY}", ch("kpi", y="spend")),
    ("Where are stock counts going wrong most often? Count corrections by warehouse.",
     "SELECT w.warehouse_name, COUNT(*) AS adjustments FROM stock_movements m JOIN warehouses w ON "
     "w.warehouse_id = m.warehouse_id WHERE m.txn_type = 'ADJUST' GROUP BY w.warehouse_name ORDER BY adjustments DESC",
     ch("bar", "warehouse_name", "adjustments")),
    ("We stopped selling some items. Is any of that discontinued stuff still sitting in Mumbai?",
     f"SELECT w.warehouse_name, p.sku, p.product_name, s.quantity {SL} WHERE p.status = 'discontinued' "
     "AND s.quantity > 0 AND w.city = 'Mumbai'", ch("table")),
    ("What's the value of stock that hasn't moved for six months, item by item?",
     "SELECT p.sku, p.product_name, SUM(s.quantity) AS quantity, SUM(s.quantity * p.unit_cost) AS stock_value "
     "FROM products p JOIN stock_levels s ON s.product_id = p.product_id WHERE NOT EXISTS (SELECT 1 FROM "
     "stock_movements m WHERE m.product_id = p.product_id AND m.txn_type = 'OUT' AND m.txn_date >= CURRENT_DATE - "
     "INTERVAL '180 days') GROUP BY p.sku, p.product_name HAVING SUM(s.quantity) > 0 ORDER BY stock_value DESC",
     ch("bar", "product_name", "stock_value")),
    ("At the current burn rate, what runs out in under 10 days?",
     "WITH u AS (SELECT product_id, SUM(quantity) / 30.0 AS daily_use FROM stock_movements WHERE txn_type = 'OUT' "
     "AND txn_date >= CURRENT_DATE - INTERVAL '30 days' GROUP BY product_id), st AS (SELECT product_id, "
     "SUM(quantity) AS qty FROM stock_levels GROUP BY product_id) SELECT p.product_name, st.qty AS quantity, "
     "ROUND(u.daily_use, 2) AS avg_daily_use, ROUND(st.qty / u.daily_use, 1) AS days_left FROM products p JOIN st ON "
     "st.product_id = p.product_id JOIN u ON u.product_id = p.product_id WHERE st.qty / u.daily_use <= 10 "
     "ORDER BY days_left", ch("bar", "product_name", "days_left")),
    ("Which 10 items have the best stock turns?",
     "WITH o AS (SELECT product_id, SUM(quantity) AS qty_out FROM stock_movements WHERE txn_type = 'OUT' AND "
     "txn_date >= CURRENT_DATE - INTERVAL '12 months' GROUP BY product_id), st AS (SELECT product_id, SUM(quantity) "
     "AS qty FROM stock_levels GROUP BY product_id) SELECT p.product_name, ROUND(COALESCE(o.qty_out, 0)::numeric / "
     "NULLIF(st.qty, 0), 2) AS turnover FROM products p JOIN st ON st.product_id = p.product_id LEFT JOIN o ON "
     "o.product_id = p.product_id ORDER BY turnover DESC NULLS LAST LIMIT 10", ch("bar", "product_name", "turnover")),
    ("Which product category is worst hit by low stock?",
     f"SELECT c.category_name, COUNT(*) AS low_stock_items {SL}{CAT} WHERE s.quantity <= p.reorder_level "
     "GROUP BY c.category_name ORDER BY low_stock_items DESC", ch("bar", "category_name", "low_stock_items")),
    ("Show me where all our Office Chair stock is",
     f"SELECT w.warehouse_name, s.quantity {SL} WHERE p.product_name = 'Office Chair' ORDER BY s.quantity DESC",
     ch("bar", "warehouse_name", "quantity")),
    ("How are our POs split between ordered, received and cancelled? Pie please.",
     "SELECT po.status, COUNT(*) AS po_count FROM purchase_orders po GROUP BY po.status ORDER BY po_count DESC",
     ch("pie", "status", "po_count")),
    ("Open order value sitting with each vendor right now",
     "SELECT su.supplier_name, SUM(po.quantity * po.unit_cost) AS open_value FROM purchase_orders po JOIN suppliers "
     "su ON su.supplier_id = po.supplier_id WHERE po.status = 'ordered' GROUP BY su.supplier_name "
     "ORDER BY open_value DESC", ch("bar", "supplier_name", "open_value")),
    # --- Hinglish
    ("Bengaluru warehouse mein kaunsa maal reorder level tak aa gaya hai?",
     f"SELECT w.warehouse_name, p.sku, p.product_name, s.quantity, p.reorder_level {SL} "
     "WHERE s.quantity <= p.reorder_level AND w.city = 'Bengaluru'", ch("table")),
    ("Store type warehouses mein total kitne ka stock pada hai?",
     f"SELECT SUM(s.quantity * p.unit_cost) AS stock_value {SL} WHERE w.warehouse_type = 'store'",
     ch("kpi", y="stock_value")),
    ("Pichle 3 mahine mein har mahine kitna maal bahar gaya?",
     "SELECT date_trunc('month', m.txn_date)::date AS month, SUM(m.quantity) AS qty_out FROM stock_movements m "
     "WHERE m.txn_type = 'OUT' AND m.txn_date >= date_trunc('month', CURRENT_DATE) - INTERVAL '2 months' "
     "GROUP BY 1 ORDER BY 1", ch("line", "month", "qty_out")),
    ("Hyderabad Store mein kitne items bilkul khatam hain?",
     f"SELECT COUNT(*) AS out_of_stock_items {SL} WHERE s.quantity = 0 AND w.warehouse_name = 'Hyderabad Store'",
     ch("kpi", y="out_of_stock_items")),
    # --- unanswerable (schema has no such data)
    ("What's our net profit on Basmati Rice 5kg this year?", None, None),
    ("Which customer ordered the most Office Chairs?", None, None),
    ("List the drivers who delivered to Jaipur Store last week", None, None),
    ("Kis product pe sabse zyada margin milta hai?", None, None),
]


def main():
    out = Path(__file__).parent / "handwritten.jsonl"
    with psycopg.connect(DEFAULT_DSN, autocommit=True) as conn, out.open("w") as f:
        for q, sql, c in CASES:
            if sql:
                sql = " ".join(sql.split())
                with conn.cursor() as cur:
                    cur.execute(sql)
                    n = len(cur.fetchall())
                assert n > 0, f"empty gold result: {q}"
            f.write(json.dumps({"intent": "handwritten", "question": q, "sql": sql, "chart": c,
                                "prompt": build_prompt(q),
                                "completion": json.dumps({"sql": sql, "chart": c})}) + "\n")
    print(f"wrote {len(CASES)} handwritten cases -> {out}")


if __name__ == "__main__":
    main()
