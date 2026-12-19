"""InvenTalk demo: ask a question about the inventory database in English or Hinglish.

The model writes one PostgreSQL SELECT and a chart spec. This script then
  1. checks the SQL is a single read-only SELECT,
  2. runs it in a READ ONLY transaction with an 8 s timeout,
  3. draws the chart (PNG) from the real rows,
  4. writes the explanation from the real rows, never from the model's text.
If the model answers {"sql": null}, the question is outside the schema and nothing is run.

Examples
  uv run python scripts/ask.py --model Qwen/Qwen3.5-2B --adapter exports/adapter --4bit "Stock value by warehouse"
  uv run python scripts/ask.py --model Qwen/Qwen3.5-2B --adapter exports/adapter --4bit   # interactive
  # no model, replay a JSON answer (useful for testing the SQL/chart/explain path)
  uv run python scripts/ask.py --answer '{"sql": "SELECT 1 AS x", "chart": {"type": "kpi", "y": "x"}}' "test"
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "db"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "eval"))
from seed import DEFAULT_DSN  # noqa: E402
from make_dataset import build_prompt  # noqa: E402
from score import parse_output  # noqa: E402

FORBIDDEN = re.compile(r"\b(insert|update|delete|drop|alter|create|truncate|grant|revoke|copy|call|do|vacuum|"
                       r"comment|merge|lock|set|reset|listen|notify|prepare|execute)\b", re.I)


# ------------------------------------------------------------------ safety
def check_sql(sql: str) -> str | None:
    """Return an error message if the SQL is not a single read-only SELECT/WITH query."""
    s = re.sub(r"'(?:[^']|'')*'", "''", sql)  # ignore string literals
    s = s.strip().rstrip(";").strip()
    if ";" in s:
        return "more than one statement"
    if not re.match(r"^(select|with)\b", s, re.I):
        return "not a SELECT query"
    if FORBIDDEN.search(s):
        return "contains a write or session command"
    return None


def run_sql(dsn: str, sql: str):
    with psycopg.connect(dsn, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("BEGIN READ ONLY")
        try:
            cur.execute("SET LOCAL statement_timeout = '8s'")
            cur.execute(sql)
            cols = [d.name for d in cur.description]
            rows = cur.fetchall()
        finally:
            cur.execute("ROLLBACK")
    return cols, rows


# ------------------------------------------------------------------ formatting
def num(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float, Decimal)):
        return float(v)
    return None


def fmt(v) -> str:
    if v is None:
        return "-"
    n = num(v)
    if n is not None:
        if abs(n) >= 1e7:
            return f"{n / 1e7:,.2f} crore"
        if abs(n) >= 1e5:
            return f"{n / 1e5:,.2f} lakh"
        return f"{n:,.0f}" if n == int(n) else f"{n:,.1f}"
    if isinstance(v, (date, datetime)):
        return v.strftime("%b %Y") if isinstance(v, datetime) or v.day == 1 else v.isoformat()
    return str(v)


def pick(cols, rows, want, numeric):
    """Column index for `want`, falling back to the first (non-)numeric column."""
    if want in cols:
        return cols.index(want)
    for i, _ in enumerate(cols):
        is_num = bool(rows) and num(rows[0][i]) is not None
        if is_num == numeric:
            return i
    return None


def table_text(cols, rows, limit=15) -> str:
    shown = [[fmt(v) for v in r] for r in rows[:limit]]
    widths = [max(len(c), *(len(r[i]) for r in shown)) if shown else len(c) for i, c in enumerate(cols)]
    line = lambda vals: "  ".join(v.ljust(w) for v, w in zip(vals, widths))  # noqa: E731
    out = [line(cols), line(["-" * w for w in widths])] + [line(r) for r in shown]
    if len(rows) > limit:
        out.append(f"... {len(rows) - limit} more rows")
    return "\n".join(out)


# ------------------------------------------------------------------ explanation (from data only)
def explain(chart: dict | None, cols, rows) -> str:
    if not rows:
        return "No rows match this question."
    kind = (chart or {}).get("type") or "table"
    if kind == "kpi" or (len(rows) == 1 and len(cols) == 1):
        y = pick(cols, rows, (chart or {}).get("y"), True)
        y = 0 if y is None else y
        return f"{cols[y].replace('_', ' ').capitalize()}: {fmt(rows[0][y])}."
    if kind == "table":  # a list, not an aggregate: don't sum ids or dates
        return f"{len(rows)} row{'s' if len(rows) != 1 else ''} returned."
    x = pick(cols, rows, (chart or {}).get("x"), False)
    y = pick(cols, rows, (chart or {}).get("y"), True)
    if x is None or y is None or (chart or {}).get("series"):
        return f"{len(rows)} rows returned."
    vals = [(r[x], num(r[y])) for r in rows if num(r[y]) is not None]
    if not vals:
        return f"{len(rows)} rows returned."
    ylab = cols[y].replace("_", " ")
    if kind == "line":
        first, last = vals[0], vals[-1]
        hi = max(vals, key=lambda t: t[1])
        change = "" if not first[1] else f" ({(last[1] - first[1]) / abs(first[1]) * 100:+.0f}%)"
        msg = (f"{ylab.capitalize()} went from {fmt(first[1])} in {fmt(first[0])} to {fmt(last[1])} in "
               f"{fmt(last[0])}{change}. Peak: {fmt(hi[1])} in {fmt(hi[0])}.")
        lx, today = last[0], date.today()
        if isinstance(lx, (date, datetime)) and (lx.year, lx.month) == (today.year, today.month):
            msg += f" Note: {fmt(lx)} is still in progress, so its value is partial."
        return msg
    additive = not re.search(r"avg|average|mean|pct|percent|rate|ratio|share|days|turnover|cover", cols[y], re.I)
    total = sum(v for _, v in vals)
    top = max(vals, key=lambda t: t[1])
    low = min(vals, key=lambda t: t[1])
    share = f", {top[1] / total * 100:.0f}% of the total" if additive and total and kind == "pie" else ""
    msg = f"{len(vals)} groups" + (f", total {ylab} {fmt(total)}" if additive else "")
    msg += f". Highest {ylab}: {fmt(top[0])} ({fmt(top[1])}{share})."
    if len(vals) > 1:
        msg += f" Lowest: {fmt(low[0])} ({fmt(low[1])})."
    return msg


# ------------------------------------------------------------------ chart
def draw(chart: dict | None, cols, rows, question: str, out: Path) -> Path | None:
    kind = (chart or {}).get("type")
    if not rows or kind in (None, "table", "kpi"):
        return None
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    x = pick(cols, rows, chart.get("x"), False)
    y = pick(cols, rows, chart.get("y"), True)
    if x is None or y is None:
        return None
    s = cols.index(chart["series"]) if chart.get("series") in cols else None
    fig, ax = plt.subplots(figsize=(9, 4.8))
    if s is not None:
        groups: dict = {}
        for r in rows:
            groups.setdefault(fmt(r[s]), []).append((fmt(r[x]), num(r[y]) or 0))
        for name, pts in groups.items():
            xs, ys = zip(*pts)
            ax.plot(xs, ys, marker="o", label=name) if kind == "line" else ax.bar(xs, ys, label=name, alpha=0.8)
        ax.legend(fontsize=8)
    else:
        xs = [fmt(r[x]) for r in rows]
        ys = [num(r[y]) or 0 for r in rows]
        if kind == "pie":
            ax.pie(ys, labels=xs, autopct="%1.0f%%", textprops={"fontsize": 8})
            ax.axis("equal")
        elif kind == "line":
            ax.plot(xs, ys, marker="o")
        else:
            ax.bar(xs, ys)
    if kind != "pie":
        ax.set_xlabel(cols[x])
        ax.set_ylabel(cols[y])
        ax.tick_params(axis="x", labelrotation=45, labelsize=8)
    ax.set_title(question[:90])
    fig.tight_layout()
    out.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(out, dpi=120)
    plt.close(fig)
    return out


# ------------------------------------------------------------------ model
class Model:
    def __init__(self, model_id: str, adapter: str | None, four_bit: bool):
        from predict import chat_text, load  # eval/predict.py
        self.chat_text = chat_text
        self.tok, self.model = load(model_id, adapter, four_bit)

    def __call__(self, question: str) -> str:
        import torch
        enc = self.tok(self.chat_text(self.tok, build_prompt(question)), return_tensors="pt").to(self.model.device)
        with torch.no_grad():
            g = self.model.generate(**enc, max_new_tokens=400, do_sample=False)
        return self.tok.decode(g[0][enc["input_ids"].shape[1]:], skip_special_tokens=True)


def answer(question: str, raw: str, dsn: str, out_dir: Path, idx: int) -> dict:
    obj = parse_output(raw)
    res = {"question": question, "model_output": raw}
    if obj is None:
        res["error"] = "model did not return valid JSON"
        return res
    sql, chart = obj.get("sql"), obj.get("chart")
    res.update(sql=sql, chart=chart)
    if sql is None:
        res["explanation"] = ("This question can't be answered from the inventory database "
                              "(it has no data for it), so no query was run.")
        return res
    err = check_sql(sql)
    if err:
        res["error"] = f"refused: {err}"
        return res
    try:
        cols, rows = run_sql(dsn, sql)
    except psycopg.Error as e:
        res["error"] = f"SQL error: {str(e).strip().splitlines()[0]}"
        return res
    res["columns"], res["row_count"] = cols, len(rows)
    res["table"] = table_text(cols, rows)
    res["explanation"] = explain(chart, cols, rows)
    slug = re.sub(r"[^a-z0-9]+", "_", question.lower()).strip("_")[:50] or f"q{idx}"
    png = draw(chart, cols, rows, question, out_dir / f"{slug}.png")
    res["chart_png"] = str(png) if png else None
    return res


def show(res: dict) -> None:
    print(f"\nQ: {res['question']}")
    if res.get("sql"):
        print(f"SQL: {res['sql']}")
    if res.get("chart"):
        print(f"Chart: {json.dumps(res['chart'])}")
    if res.get("error"):
        print(f"!! {res['error']}")
        return
    if res.get("table"):
        print(res["table"])
    print(f"=> {res['explanation']}")
    if res.get("chart_png"):
        print(f"[chart saved: {res['chart_png']}]")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("questions", nargs="*")
    ap.add_argument("--model", default="Qwen/Qwen3.5-2B")
    ap.add_argument("--adapter")
    ap.add_argument("--4bit", dest="four_bit", action="store_true")
    ap.add_argument("--answer", help="skip the model and use this JSON answer (testing)")
    ap.add_argument("--dsn", default=os.environ.get("INVSQL_DSN", DEFAULT_DSN))
    ap.add_argument("--out-dir", default="charts")
    ap.add_argument("--json", action="store_true", help="print results as JSON lines")
    args = ap.parse_args()

    model = None if args.answer else Model(args.model, args.adapter, args.four_bit)
    qs = args.questions or iter(lambda: input("\nAsk (empty to quit)> ").strip(), "")
    for i, q in enumerate(qs, 1):
        raw = args.answer if args.answer else model(q)
        res = answer(q, raw, args.dsn, Path(args.out_dir), i)
        print(json.dumps(res, default=str)) if args.json else show(res)


if __name__ == "__main__":
    main()
