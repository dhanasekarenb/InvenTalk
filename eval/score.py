"""Score model predictions by *executing* them on PostgreSQL.

A prediction is correct (exec_match) when its SQL returns the same rows as the gold SQL.
Column names and column order are ignored, and extra predicted columns are allowed:
every gold column must be found among the predicted columns with the same values, row for row.
Unanswerable questions are correct only when the model returns "sql": null.

Usage:
  uv run python eval/score.py --test data/test_phrasing.jsonl --pred preds/base_test_phrasing.jsonl
Predictions file: one JSON per line with keys "question" and "output" (raw model text).
"""

from __future__ import annotations

import argparse
import itertools
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "db"))
from seed import DEFAULT_DSN  # noqa: E402


def parse_output(text: str):
    """Extract the first JSON object from the model's text. Returns dict or None."""
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start = text.find("{")
    if start < 0:
        return None
    depth, in_str, esc = 0, False, False
    for i in range(start, len(text)):
        c = text[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                try:
                    obj = json.loads(text[start:i + 1])
                    return obj if isinstance(obj, dict) else None
                except json.JSONDecodeError:
                    return None
    return None


def norm(v):
    if v is None:
        return None
    if isinstance(v, (Decimal, float, int)) and not isinstance(v, bool):
        return round(float(v), 1)
    if isinstance(v, datetime):
        return v.date().isoformat() if v.time() == datetime.min.time() else v.isoformat()
    if isinstance(v, date):
        return v.isoformat()
    return str(v).strip()


def run(conn, sql: str):
    with conn.cursor() as cur:
        cur.execute("BEGIN READ ONLY")
        try:
            cur.execute("SET LOCAL statement_timeout = '8s'")
            cur.execute(sql)
            rows = cur.fetchall()
        finally:
            cur.execute("ROLLBACK")
    return [tuple(norm(v) for v in r) for r in rows]


def same_result(gold, pred) -> bool:
    if len(gold) != len(pred):
        return False
    if not gold:
        return True
    k, m = len(gold[0]), len(pred[0])
    if m < k:
        return False
    key = lambda col: sorted(col, key=lambda x: (x is None, str(x)))  # noqa: E731
    gcols = [key([r[j] for r in gold]) for j in range(k)]
    pcols = [key([r[j] for r in pred]) for j in range(m)]
    cands = [[i for i in range(m) if pcols[i] == gcols[j]] for j in range(k)]
    if any(not c for c in cands):
        return False
    gold_rows = Counter(gold)
    for combo in itertools.islice(itertools.product(*cands), 2000):
        if len(set(combo)) != k:
            continue
        if Counter(tuple(r[i] for i in combo) for r in pred) == gold_rows:
            return True
    return False


def score(test_rows, preds, dsn):
    by_q = {p["question"]: p for p in preds}
    res = []
    with psycopg.connect(dsn, autocommit=True) as conn:
        gold_cache = {}
        for t in test_rows:
            p = by_q.get(t["question"])
            out = parse_output(p["output"]) if p else None
            r = {"question": t["question"], "intent": t["intent"], "json_valid": out is not None,
                 "exec_match": False, "chart_type": False, "abstain_ok": None, "sql_error": None}
            gold_sql = t["sql"]
            pred_sql = out.get("sql") if out else None
            if out:
                pc, gc = out.get("chart"), t["chart"]
                r["chart_type"] = (pc is None and gc is None) or (
                    isinstance(pc, dict) and isinstance(gc, dict) and pc.get("type") == gc.get("type"))
            if gold_sql is None:
                r["abstain_ok"] = out is not None and pred_sql is None
                r["exec_match"] = r["abstain_ok"]
            elif isinstance(pred_sql, str) and pred_sql.strip():
                if gold_sql not in gold_cache:
                    gold_cache[gold_sql] = run(conn, gold_sql)
                try:
                    r["exec_match"] = same_result(gold_cache[gold_sql], run(conn, pred_sql))
                except Exception as e:  # noqa: BLE001
                    r["sql_error"] = str(e).split("\n")[0][:200]
            res.append(r)
    return res


def summarize(res):
    n = len(res)
    ans = [r for r in res if r["abstain_ok"] is None]
    una = [r for r in res if r["abstain_ok"] is not None]
    s = {
        "n": n,
        "exec_match": sum(r["exec_match"] for r in res) / n,
        "exec_match_answerable": sum(r["exec_match"] for r in ans) / max(1, len(ans)),
        "json_valid": sum(r["json_valid"] for r in res) / n,
        "chart_type": sum(r["chart_type"] for r in res) / n,
        "sql_error_rate": sum(r["sql_error"] is not None for r in ans) / max(1, len(ans)),
        "abstain_correct": sum(r["abstain_ok"] for r in una) / max(1, len(una)) if una else None,
    }
    per = defaultdict(list)
    for r in res:
        per[r["intent"]].append(r["exec_match"])
    s["per_intent"] = {k: round(sum(v) / len(v), 3) for k, v in sorted(per.items())}
    return s


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--test", required=True)
    ap.add_argument("--pred", required=True)
    ap.add_argument("--dsn", default=DEFAULT_DSN)
    ap.add_argument("--out", help="write per-question results jsonl here")
    args = ap.parse_args()
    test_rows = [json.loads(l) for l in open(args.test)]
    preds = [json.loads(l) for l in open(args.pred)]
    res = score(test_rows, preds, args.dsn)
    if args.out:
        with open(args.out, "w") as f:
            for r in res:
                f.write(json.dumps(r) + "\n")
    print(json.dumps(summarize(res), indent=2))


if __name__ == "__main__":
    main()
