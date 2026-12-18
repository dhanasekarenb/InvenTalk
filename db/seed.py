"""Fill the inventory schema with realistic synthetic data (fully fake, seeded).

Dates are anchored to the day the script runs, so SQL that uses CURRENT_DATE
("last 30 days", "this financial year") always finds data.

Usage: uv run python db/seed.py [--dsn postgresql://...] [--seed 42]
"""

from __future__ import annotations

import argparse
import os
import random
from datetime import date, datetime, timedelta
from pathlib import Path

import psycopg

DEFAULT_DSN = os.environ.get("INVSQL_DSN", "postgresql://postgres:invsql@127.0.0.1:5433/inventory")

CATALOG = {
    "Electronics": ["USB-C Cable 1m", "USB-C Cable 2m", "HDMI Cable", "Wireless Mouse", "Keyboard",
                    "Power Bank 10000mAh", "LED Bulb 9W", "LED Tube Light", "Extension Board",
                    "Bluetooth Speaker", "Earphones", "Phone Charger 20W", "Smart Plug", "Webcam HD"],
    "Stationery": ["A4 Paper Ream", "Ball Pen Blue", "Gel Pen Black", "Notebook 200pg", "Stapler",
                   "Stapler Pins", "Marker Set", "Sticky Notes", "File Folder", "Whiteboard Marker",
                   "Calculator", "Glue Stick"],
    "Hardware": ["Hammer", "Screwdriver Set", "Drill Bit Set", "Wall Plugs", "Wood Screws 1in",
                 "Measuring Tape 5m", "Spanner Set", "Pliers", "Padlock", "Door Hinge", "PVC Pipe 1in",
                 "Electrical Tape"],
    "Groceries": ["Basmati Rice 5kg", "Toor Dal 1kg", "Sunflower Oil 1L", "Atta 10kg", "Sugar 1kg",
                  "Tea Powder 500g", "Coffee 200g", "Salt 1kg", "Poha 1kg", "Biscuits Pack",
                  "Instant Noodles", "Turmeric 200g"],
    "Personal Care": ["Bath Soap", "Shampoo 340ml", "Toothpaste 150g", "Toothbrush", "Hand Wash 250ml",
                      "Face Wash", "Hair Oil 200ml", "Deodorant", "Sanitizer 500ml", "Shaving Cream"],
    "Cleaning": ["Floor Cleaner 1L", "Dish Wash Liquid", "Detergent 1kg", "Toilet Cleaner", "Glass Cleaner",
                 "Garbage Bags", "Mop", "Broom", "Scrub Pad", "Microfiber Cloth"],
    "Packaging": ["Corrugated Box Small", "Corrugated Box Large", "Bubble Wrap Roll", "Packing Tape",
                  "Stretch Film", "Zip Lock Bags", "Courier Bags", "Labels Roll"],
    "Kitchenware": ["Steel Plate", "Steel Glass", "Pressure Cooker 3L", "Non-stick Tawa", "Kadai",
                    "Knife Set", "Chopping Board", "Water Bottle 1L", "Lunch Box", "Thermos Flask"],
    "Furniture": ["Office Chair", "Plastic Chair", "Study Table", "Bookshelf", "Filing Cabinet",
                  "Shoe Rack"],
    "Medical Supplies": ["Face Mask Box", "Surgical Gloves", "First Aid Kit", "Thermometer",
                         "Bandage Roll", "Cotton Roll", "Antiseptic Liquid", "BP Monitor"],
    "Apparel": ["Cotton T-Shirt", "Work Gloves", "Safety Shoes", "Rain Coat", "Cap", "Socks Pack",
                "Uniform Shirt"],
    "Auto Parts": ["Engine Oil 1L", "Brake Pad Set", "Air Filter", "Spark Plug", "Wiper Blade",
                   "Car Battery", "Coolant 1L", "Headlight Bulb"],
}
COST_RANGE = {
    "Electronics": (80, 2500), "Stationery": (10, 600), "Hardware": (20, 1500), "Groceries": (20, 700),
    "Personal Care": (30, 400), "Cleaning": (25, 350), "Packaging": (5, 900), "Kitchenware": (60, 2200),
    "Furniture": (700, 9000), "Medical Supplies": (40, 2500), "Apparel": (80, 1800),
    "Auto Parts": (120, 6500),
}
UNITS = {"Groceries": "pack", "Packaging": "roll", "Cleaning": "pcs"}

WAREHOUSES = [
    ("Pune Central", "Pune", "central"),
    ("Mumbai Regional", "Mumbai", "regional"),
    ("Delhi Regional", "Delhi", "regional"),
    ("Bengaluru Regional", "Bengaluru", "regional"),
    ("Kolkata Regional", "Kolkata", "regional"),
    ("Chennai Store", "Chennai", "store"),
    ("Hyderabad Store", "Hyderabad", "store"),
    ("Ahmedabad Store", "Ahmedabad", "store"),
    ("Jaipur Store", "Jaipur", "store"),
]

SUPPLIERS = [
    ("Shree Ganesh Traders", "India", 5), ("Om Sai Distributors", "India", 7),
    ("Bharat Industrial Supply", "India", 10), ("Krishna Wholesale", "India", 4),
    ("Patel Brothers Trading", "India", 6), ("Sunrise Enterprises", "India", 8),
    ("Deccan Packaging Co", "India", 9), ("Metro Hardware Mart", "India", 5),
    ("Lotus Consumer Goods", "India", 6), ("Annapurna Foods", "India", 3),
    ("Kaveri Medical Supplies", "India", 7), ("Royal Auto Components", "India", 12),
    ("Shenzhen Bright Electronics", "China", 25), ("Ningbo Homeware Ltd", "China", 30),
    ("Saigon Textile Export", "Vietnam", 21), ("Rhein Tools GmbH", "Germany", 35),
    ("Lakeside Office Supply", "USA", 28), ("Colombo Spice Traders", "Sri Lanka", 14),
    ("Dhaka Garments Ltd", "Bangladesh", 18), ("Gulf Packaging LLC", "UAE", 16),
]


def build(seed: int):
    r = random.Random(seed)
    today = date.today()
    now = datetime.combine(today, datetime.min.time()) + timedelta(hours=9)

    categories = list(CATALOG)
    products = []  # (sku, name, category_id, unit, unit_cost, reorder_level, status)
    for ci, cat in enumerate(categories, start=1):
        for name in CATALOG[cat]:
            lo, hi = COST_RANGE[cat]
            cost = round(r.uniform(lo, hi), 2)
            status = "discontinued" if r.random() < 0.08 else "active"
            sku = f"{cat[:3].upper()}-{len(products) + 1001}"
            products.append((sku, name, ci, UNITS.get(cat, "pcs"), cost, r.choice([5, 10, 15, 20, 25, 30, 40, 50]), status))

    n_prod, n_wh = len(products), len(WAREHOUSES)
    # supplier per category (1-3 suppliers each)
    cat_suppliers = {ci: r.sample(range(1, len(SUPPLIERS) + 1), r.randint(1, 3)) for ci in range(1, len(categories) + 1)}

    # which product is stocked where; demand profile per product
    stocked = {}
    demand = {}
    dead = set(r.sample(range(1, n_prod + 1), max(6, n_prod // 12)))
    for pid in range(1, n_prod + 1):
        whs = r.sample(range(1, n_wh + 1), r.randint(2, n_wh))
        stocked[pid] = whs
        demand[pid] = r.choice([0.2, 0.5, 1, 2, 3, 5, 8])  # mean units OUT per day per warehouse

    stock_levels, movements, pos = [], [], []
    for pid in range(1, n_prod + 1):
        reorder = products[pid - 1][5]
        discontinued = products[pid - 1][6] == "discontinued"
        for wid in stocked[pid]:
            x = r.random()
            if x < 0.08:
                qty = 0
            elif x < 0.25:
                qty = r.randint(1, reorder)
            else:
                qty = r.randint(reorder + 1, reorder * 12 + 20)
            if discontinued and r.random() < 0.5:
                qty = r.choice([0, r.randint(1, 40)])
            stock_levels.append((wid, pid, qty, now - timedelta(days=r.randint(0, 20), hours=r.randint(0, 12))))

            # OUT movements over ~540 days, ~weekly batches
            last_out = today - timedelta(days=r.randint(200, 500)) if pid in dead else today
            d = today - timedelta(days=540)
            while d <= last_out:
                q = max(1, int(r.gauss(demand[pid] * 7, demand[pid] * 2 + 1)))
                ts = datetime.combine(d, datetime.min.time()) + timedelta(hours=r.randint(8, 20), minutes=r.randint(0, 59))
                movements.append((pid, wid, "OUT", q, ts, f"SO-{r.randint(100000, 999999)}"))
                d += timedelta(days=r.randint(3, 11))
            # occasional stock-count corrections
            for _ in range(r.choice([0, 0, 1, 1, 2, 3])):
                d2 = today - timedelta(days=r.randint(0, 520))
                ts = datetime.combine(d2, datetime.min.time()) + timedelta(hours=r.randint(9, 18))
                movements.append((pid, wid, "ADJUST", r.choice([-1, 1]) * r.randint(1, 15), ts, "STOCK-COUNT"))

            # purchase orders
            for _ in range(r.randint(1, 6)):
                sid = r.choice(cat_suppliers[products[pid - 1][2]])
                lead = SUPPLIERS[sid - 1][2]
                od = today - timedelta(days=r.randint(0, 540))
                ed = od + timedelta(days=lead)
                unit_cost = round(products[pid - 1][4] * r.uniform(0.85, 1.05), 2)
                qty = r.randint(1, 12) * max(5, reorder)
                if ed < today - timedelta(days=3) and r.random() < 0.88:
                    status = "received"
                    rd = od + timedelta(days=max(1, lead + r.randint(-2, 9)))
                    if rd > today:
                        rd = today
                elif r.random() < 0.12:
                    status, rd = "cancelled", None
                else:
                    status, rd = "ordered", None
                pos.append([sid, wid, pid, qty, unit_cost, od, ed, rd, status])

    # IN movements for received POs (reference = PO number); po_id assigned in insert order
    for i, (sid, wid, pid, qty, uc, od, ed, rd, status) in enumerate(pos, start=1):
        if status == "received":
            ts = datetime.combine(rd, datetime.min.time()) + timedelta(hours=r.randint(9, 18))
            movements.append((pid, wid, "IN", qty, ts, f"PO-{i}"))

    return categories, products, stock_levels, pos, movements


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dsn", default=DEFAULT_DSN)
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()

    categories, products, stock_levels, pos, movements = build(args.seed)
    schema = (Path(__file__).parent / "schema.sql").read_text()
    with psycopg.connect(args.dsn) as conn, conn.cursor() as cur:
        cur.execute(schema)
        with cur.copy("COPY categories (category_name) FROM STDIN") as cp:
            for c in categories:
                cp.write_row((c,))
        with cur.copy("COPY products (sku, product_name, category_id, unit, unit_cost, reorder_level, status) FROM STDIN") as cp:
            for p in products:
                cp.write_row(p)
        with cur.copy("COPY warehouses (warehouse_name, city, warehouse_type) FROM STDIN") as cp:
            for w in WAREHOUSES:
                cp.write_row(w)
        with cur.copy("COPY suppliers (supplier_name, country, lead_time_days) FROM STDIN") as cp:
            for s in SUPPLIERS:
                cp.write_row(s)
        with cur.copy("COPY stock_levels (warehouse_id, product_id, quantity, last_updated) FROM STDIN") as cp:
            for s in stock_levels:
                cp.write_row(s)
        with cur.copy("COPY purchase_orders (supplier_id, warehouse_id, product_id, quantity, unit_cost, order_date, expected_date, received_date, status) FROM STDIN") as cp:
            for p in pos:
                cp.write_row(p)
        with cur.copy("COPY stock_movements (product_id, warehouse_id, txn_type, quantity, txn_date, reference) FROM STDIN") as cp:
            for m in sorted(movements, key=lambda m: m[4]):
                cp.write_row(m)
        conn.commit()
    print(f"categories={len(categories)} products={len(products)} warehouses={len(WAREHOUSES)} "
          f"suppliers={len(SUPPLIERS)} stock_levels={len(stock_levels)} purchase_orders={len(pos)} "
          f"movements={len(movements)}")


if __name__ == "__main__":
    main()
