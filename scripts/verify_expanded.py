"""Verify rows produced by Adaption's Expand step before training on them.

Each generated row is put in one bucket:
  kept_known_sql   : SQL is identical to a verified gold query (a new wording of a known analysis)
  kept_novel_sql   : new SQL that runs on Postgres, returns rows, uses only schema columns,
                     and whose chart columns exist in the result
  kept_null        : "sql": null for a question that asks about data the schema does not have
  dropped_*        : bad JSON, wrong keys, SQL error, empty result, bad chart, test-set leak, ...
The prompt of every kept row is rebuilt with our exact template, so training prompts match inference.

Usage: uv run python scripts/verify_expanded.py exports/expanded.jsonl --out data/train_verified.jsonl
Accepts .jsonl, .json, .csv or .parquet with prompt/completion columns.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from collections import Counter
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "db"))
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "eval"))
from make_dataset import build_prompt  # noqa: E402
from score import parse_output  # noqa: E402
from seed import DEFAULT_DSN  # noqa: E402

CHART_TYPES = {"bar", "line", "pie", "table", "kpi"}
OUT_OF_SCHEMA = re.compile(r"profit|margin|revenue|sales? price|selling price|customer|employee|staff|salary|gst|"
                           r"discount|rating|footfall|invoice|marketing|rent|driver|batch|expiry|earn|kamai|"
                           r"munafa|grahak|delivery partner|website|visitor|return", re.I)


def load_rows(path: Path):
    if path.suffix == ".parquet":
        import pandas as pd
        return pd.read_parquet(path).to_dict("records")
    if path.suffix == ".csv":
        csv.field_size_limit(10**9)
        return list(csv.DictReader(path.open(encoding="utf-8")))
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".json" and text.lstrip().startswith("["):
        return json.loads(text)
    return [json.loads(l) for l in text.splitlines() if l.strip()]


def pick(row: dict, *names):
    for n in names:
        for k, v in row.items():
            if k.lower() == n and v is not None:
                return v
    return None


def norm_sql(s: str) -> str:
    return " ".join(s.strip().rstrip(";").split()).lower()


def run(conn, sql: str):
    with conn.cursor() as cur:
        cur.execute("BEGIN READ ONLY")
        try:
            cur.execute("SET LOCAL statement_timeout = '8s'")
            cur.execute(sql)
            cols = [d.name for d in cur.description] if cur.description else []
            rows = cur.fetchall()
        finally:
            cur.execute("ROLLBACK")
    return cols, rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("expanded")
    ap.add_argument("--out", default="data/train_verified.jsonl")
    ap.add_argument("--original", default="data/train.jsonl")
    ap.add_argument("--dsn", default=DEFAULT_DSN)
    ap.add_argument("--no-novel", action="store_true", help="drop new SQL even if it executes")
    args = ap.parse_args()

    original = [json.loads(l) for l in open(ROOT / args.original)]
    gold_sql = {norm_sql(r["sql"]) for r in original if r["sql"]}
    seen_q = {r["question"].strip().lower() for r in original}
    test_q = set()
    for t in (ROOT / "data/test_phrasing.jsonl", ROOT / "eval/handwritten.jsonl"):
        test_q |= {json.loads(l)["question"].strip().lower() for l in open(t)}
    test_sql = {norm_sql(json.loads(l)["sql"]) for l in open(ROOT / "eval/handwritten.jsonl")
                if json.loads(l)["sql"]}

    stats, kept, dropped_examples = Counter(), [], {}
    with psycopg.connect(args.dsn, autocommit=True) as conn:
        for row in load_rows(Path(args.expanded)):
            prompt = str(pick(row, "prompt", "question", "input") or "")
            comp = pick(row, "completion", "response", "output", "answer")
            q = prompt.rsplit("Question:", 1)[-1].strip() if "Question:" in prompt else prompt.strip()

            def drop(reason):
                stats[f"dropped_{reason}"] += 1
                dropped_examples.setdefault(reason, (q[:120], str(comp)[:160]))

            if not q or len(q) > 400:
                drop("bad_question"); continue
            if q.lower() in seen_q:
                stats["duplicate_of_original"] += 1; continue
            if q.lower() in test_q:
                drop("test_leak"); continue
            out = comp if isinstance(comp, dict) else parse_output(str(comp or ""))
            if out is None or set(out) != {"sql", "chart"}:
                drop("bad_json"); continue
            sql, chart = out["sql"], out["chart"]
            if sql is None:
                if chart is None and OUT_OF_SCHEMA.search(q):
                    bucket = "kept_null"
                else:
                    drop("unverifiable_null"); continue
            else:
                if not isinstance(sql, str) or not re.match(r"^\s*(select|with)\b", sql, re.I):
                    drop("not_select"); continue
                if norm_sql(sql) in test_sql:
                    drop("test_sql_leak"); continue
                if not isinstance(chart, dict) or chart.get("type") not in CHART_TYPES or \
                        set(chart) != {"type", "x", "y", "series"}:
                    drop("bad_chart"); continue
                try:
                    cols, rows = run(conn, sql)
                except Exception:  # noqa: BLE001
                    drop("sql_error"); continue
                if not rows:
                    drop("empty_result"); continue
                if any(chart.get(k) and chart[k] not in cols for k in ("x", "y", "series")):
                    drop("chart_column_missing"); continue
                if norm_sql(sql) in gold_sql:
                    bucket = "kept_known_sql"
                elif args.no_novel:
                    drop("novel_sql_excluded"); continue
                else:
                    bucket = "kept_novel_sql"
            stats[bucket] += 1
            seen_q.add(q.lower())
            sql_clean = " ".join(sql.split()) if sql else None
            kept.append({"intent": f"expanded:{bucket}", "question": q, "sql": sql_clean, "chart": chart,
                         "prompt": build_prompt(q),
                         "completion": json.dumps({"sql": sql_clean, "chart": chart}, ensure_ascii=False)})

    final = original + kept
    out = ROOT / args.out
    with out.open("w", encoding="utf-8") as f:
        for r in final:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    with out.with_name(out.stem + "_upload.jsonl").open("w", encoding="utf-8") as f:
        for r in final:
            f.write(json.dumps({"prompt": r["prompt"], "completion": r["completion"]}, ensure_ascii=False) + "\n")
    total = sum(v for k, v in stats.items())
    print(json.dumps({"generated_rows_seen": total, **dict(sorted(stats.items())),
                      "original_rows": len(original), "final_rows": len(final)}, indent=2))
    print("example per drop reason:")
    for k, v in dropped_examples.items():
        print(f"  {k}: Q={v[0]!r}  A={v[1]!r}")


if __name__ == "__main__":
    main()
