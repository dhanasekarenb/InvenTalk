# InvenTalk: ask your inventory database in plain English or Hinglish

InvenTalk is a small open model that turns a question about an inventory database into **one PostgreSQL `SELECT` query and a chart spec**. A thin runtime then runs the query read-only and draws the chart. It also writes the explanation **from the returned rows**, so the numbers in the answer always come from the database, not from the model.

When the database can't answer a question, for example "what is our profit?" or "who is our biggest customer?" (there are no sales prices or customers in the schema), the model returns `{"sql": null}` instead of inventing a column.

> Built for the HackCulture × Adaption **Adaptive Intelligence Challenge** (track: *Build, Customize & Release Your Model*).
> Dataset built and checked locally, graded and analysed with **Adaption Adaptive Data + Visualize**, trained with **Adaption AutoScientist**.

```
Q: Bhai, trend of units dispatched each month in the Cleaning category, last 12 months
SQL: SELECT date_trunc('month', m.txn_date)::date AS month, SUM(m.quantity) AS qty_out FROM stock_movements m ...
Chart: {"type": "line", "x": "month", "y": "qty_out"}
=> Qty out went from 3,566 in Jan 2026 to 1,902 in Dec 2026 (-47%). Peak: 3,690 in Nov 2026.
   Note: Dec 2026 is still in progress, so its value is partial.
```

**Weights:** [Hugging Face](https://huggingface.co/DhanasekarenBalasubramanian/InvenTalk-Qwen3.5-2B-LoRA) · [Kaggle Models](https://www.kaggle.com/models/dhanasekarenb/inventalk)

<p><img src="docs/img/2_results.png" width="49%"> <img src="docs/img/1_demo.png" width="49%"></p>

## Why this problem

Inventory dashboards show a fixed set of charts. Store and warehouse managers ask follow-up questions all day ("kaunse purchase orders late chal rahe hain?", "dead stock value by category") and wait for someone to write SQL. A general LLM can write SQL, but on our schema it:

- makes up columns (`price`, `customer_id`) that don't exist,
- gets business definitions wrong (dead stock, financial year April–March, late PO),
- never says "I can't answer that from this data".

A small model fine-tuned on one schema family can run on a laptop GPU next to the database. It only needs to be right about one thing: **this schema and these business rules**.

## Results

All numbers are **execution accuracy**: the predicted SQL is run against the real database and its rows are compared with the rows of the gold SQL. Column names and order don't matter, extra columns are allowed, and numbers are rounded to 1 decimal. Both test sets were frozen and hashed **before any training** ([eval/FROZEN_TEST_SHA256.txt](eval/FROZEN_TEST_SHA256.txt)).

| Model | Prompt | Held-out phrasings (500) | Hand-written (30) | SQL errors (500 / 30) | Valid JSON (500) | Right chart type (500) | Correct "can't answer" (500 / 30) |
|---|---|---|---|---|---|---|---|
| Qwen3.5-2B (untuned) | plain | 13.4% | 10.0% | 42% / 46% | 89.4% | 32.8% | 0 / 0 |
| Qwen3.5-2B (untuned) | + business rules + 3 examples | 18.8% | 13.3% | 30% / 23% | 83.4% | 38.2% | 0 / 0 |
| **InvenTalk (Qwen3.5-2B + LoRA, AutoScientist)** | plain | **63.0%** | **63.3%** | **12% / 8%** | **99.2%** | **89.4%** | 2 of 14 / 1 of 4 |

- **Held-out phrasings**: the same 31 question types as training, but with phrasing templates that never appear in training.
- **Hand-written**: 30 questions written by hand, not from any template, including Hinglish and 4 unanswerable ones.

Per-intent scores and every model output are in [results/](results/).

## How it works

```
question ──► InvenTalk model ──► {"sql": "...", "chart": {...}}  or  {"sql": null}
                                        │
                     safety check: single SELECT / WITH only
                                        │
             PostgreSQL, READ ONLY transaction, 8 s timeout
                                        │
                 rows ──► chart PNG  +  explanation computed from the rows
```

The model never writes the explanation, so it cannot state a number that isn't in the result.

## Data

| Split | Rows | Notes |
|---|---|---|
| Train | 3,286 | 31 question types + unanswerable questions (102 rows), English and Hinglish |
| Test, held-out phrasings | 500 | phrasing templates reserved from training |
| Test, hand-written | 30 | written by hand, 4 unanswerable |

How it was built ([scripts/make_dataset.py](scripts/make_dataset.py)):

1. **Schema.** A standard 7-table inventory schema: categories, products, warehouses, stock_levels, suppliers, purchase_orders, stock_movements ([db/schema.sql](db/schema.sql)).
2. **Realistic synthetic data** ([db/seed.py](db/seed.py), seed 42). It has 117 products, 9 Indian warehouses, 20 suppliers, about 2,300 purchase orders and about 50,000 stock movements. Dates are anchored to the build date, so "last 30 days" always has data.
3. **31 analytics intents.** Each has several English and Hinglish phrasings, slot values drawn from the real data (warehouses, cities, categories, suppliers) and a gold SQL template with a chart spec.
4. **Every gold query was executed.** No training row has failing SQL, and test rows must return at least one row.
5. **Unanswerable questions**, such as profit, customers, employees or prices, are labelled `{"sql": null, "chart": null}`.

Business rules baked into the labels:
- **Low stock**: `quantity <= reorder_level`.
- **Dead stock**: no OUT movement in 180 days, with stock still held.
- **Financial year**: April–March.
- **Late PO**: status `ordered` and `expected_date < CURRENT_DATE`.
- **Spend** excludes cancelled POs.
- **Days of cover** = stock ÷ (30-day OUT ÷ 30).

## Use of Adaption tools

| Tool | What we did | Outcome |
|---|---|---|
| **Adaptive Data: evaluate** | Uploaded the 3,286-row dataset | Grade **A, 9/10** (data-analysis-visualization domain) |
| **Adaptive Data: Expand + enhance** | Ran Expand (same task, 1,500 rows) with the House Special recipe | Grade dropped to **C, 6.7/10**. We audited all 4,786 rows ([docs/adaption_expand_audit.md](docs/adaption_expand_audit.md)): every expanded row used an invented schema (`products.price`, `purchase_orders.total_amount`, …) and 302 rewritten answers were wrapped in code fences. **Rejected.** |
| **Adaptive Data: clean run** | Re-uploaded the verified rows, only Prompt Deduplication, no expansion | The dataset AutoScientist trained on |
| **Visualize / Measure** | Insight charts on question themes, language mix (English vs Hinglish), time periods, SQL-vs-null share | Used to check coverage and balance |
| **AutoScientist (Tiny)** | Instruction tuning, Qwen3.5-2B, LoRA r16/α32, lr 2e-4, 2 epochs, on the *original* completion column, 0 extra general-domain rows (run `5f4b1e04`, 1× H100, ~23 min) | Win rate **97.6%** vs base (target 70%) after 1 of 3 iterations; validation loss 0.050 → 0.004. The released adapter |

The lesson: for a task where every answer can be **executed and checked**, synthetic expansion has to pass the same execution check. Adaption's own score caught the drop (A → C), and our execution audit explained why.

## Quick start

```bash
# 1. database (Docker)
docker run -d --name invsql-pg -e POSTGRES_PASSWORD=invsql -e POSTGRES_DB=inventory -p 5433:5432 postgres:18-alpine
uv sync
uv run python db/seed.py                       # creates schema + synthetic data

# 2. ask questions (downloads the base model + adapter)
uv run python scripts/ask.py --model Qwen/Qwen3.5-2B --adapter DhanasekarenBalasubramanian/InvenTalk-Qwen3.5-2B-LoRA --4bit \
  "Stock value by warehouse" "kaunse purchase orders late chal rahe hain?" "What is our profit?"
```

Point it at your own database with `INVSQL_DSN=postgresql://...`. It works on the same schema; other schemas need re-training.

## Reproduce

```bash
uv run python db/seed.py                                   # database
uv run python scripts/make_dataset.py                      # data/train.jsonl, data/test_phrasing.jsonl (+ hashes)
uv run python eval/handwritten.py                          # eval/handwritten.jsonl
sha256sum -c <(grep -v '^#' eval/FROZEN_TEST_SHA256.txt | grep test)   # test sets unchanged
bash scripts/run_baselines.sh Qwen/Qwen3.5-2B              # untuned baselines
uv run python scripts/fetch_adapter.py --tgz <adaption-download>.tgz   # or --experiment <id>; fixes key names
bash scripts/run_finetuned.sh Qwen/Qwen3.5-2B exports/adapter   # fine-tuned predictions + scores in results/
```

The AutoScientist export names LoRA modules `model.language_model.layers.*`, while `AutoModelForCausalLM` uses `model.layers.*`. PEFT skips keys it can't match, so an unfixed adapter silently behaves like the base model. `fetch_adapter.py` renames them, and the released adapter already has the fix.

Hardware used: one laptop RTX 3050 (4 GB) for evaluation in 4-bit. Training ran on Adaption AutoScientist.

## Limitations

- Trained on **one schema**. A different schema needs new data, although the generator is schema-driven and quick to adapt.
- The data is synthetic. Real data has messier names, and nulls and duplicates the generator doesn't produce.
- Questions outside the 31 intents (multi-step "why" questions, forecasting) are weaker. The hand-written set measures this honestly.
- **Refusing unanswerable questions is still weak**: 2 of 14 held-out and 1 of 4 hand-written, against 0 for the base model. Only 3% of the training rows are unanswerable; adding more is the next step.
- Weakest intents on held-out phrasings: dead stock (0%), total PO spend for a financial year (0%), stock turnover (0%), "running out within N days" (15%) and days of cover (18%).
- The safety check allows only single `SELECT`/`WITH` statements in a read-only transaction. Still, run it with a read-only database user.

## License

Code: MIT. Model adapter: Apache-2.0 (same as the Qwen3.5 base model).
