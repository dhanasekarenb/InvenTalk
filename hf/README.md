---
license: apache-2.0
base_model: Qwen/Qwen3.5-2B
library_name: peft
pipeline_tag: text-generation
language:
  - en
  - hi
tags:
  - text-to-sql
  - postgresql
  - inventory
  - hinglish
  - lora
  - adaption
  - autoscientist
datasets:
  - synthetic
---

# InvenTalk: Qwen3.5-2B LoRA for inventory text-to-SQL (English + Hinglish)

InvenTalk turns a question about an inventory database into **one PostgreSQL `SELECT` query and a chart spec**, as JSON:

```json
{"sql": "SELECT w.warehouse_name, SUM(s.quantity * p.unit_cost) AS stock_value FROM ...", "chart": {"type": "bar", "x": "warehouse_name", "y": "stock_value", "series": null}}
```

When the database can't answer a question, for example "what is our profit?" (there are no sales prices in the schema), it returns `{"sql": null, "chart": null}` instead of inventing a column.

A small runtime ([GitHub](https://github.com/dhanasekarenb/InvenTalk)) checks the SQL, runs it read-only, draws the chart and writes the explanation **from the returned rows**. So every number shown to the user comes from the database, not from the model.

Built for the HackCulture × Adaption **Adaptive Intelligence Challenge** (track: *Build, Customize & Release Your Model*). The data was checked with **Adaption Adaptive Data** and **Visualize**, and the model was trained with **Adaption AutoScientist**.

## Results

Execution accuracy: the predicted SQL is run on the database and its rows are compared with the rows of the gold SQL. Column names and order are ignored, extra columns are allowed, and numbers are rounded to 1 decimal. Both test sets were frozen and hashed before training.

| Model | Prompt | Held-out phrasings (500) | Hand-written (30) | SQL errors (500 / 30) | Valid JSON (500) | Right chart type (500) | Correct "can't answer" (500 / 30) |
|---|---|---|---|---|---|---|---|
| Qwen3.5-2B (untuned) | plain | 13.4% | 10.0% | 42% / 46% | 89.4% | 32.8% | 0 / 0 |
| Qwen3.5-2B (untuned) | + business rules + 3 examples | 18.8% | 13.3% | 30% / 23% | 83.4% | 38.2% | 0 / 0 |
| **InvenTalk (this adapter)** | plain | **63.0%** | **63.3%** | **12% / 8%** | **99.2%** | **89.4%** | 2 of 14 / 1 of 4 |

- **Held-out phrasings (500)**: the same 31 question types as training, with phrasing templates never seen in training.
- **Hand-written (30)**: written by hand, not from templates, including Hinglish and 4 unanswerable questions.
- Evaluation ran in 4-bit (NF4) on a 4 GB laptop GPU with greedy decoding.

## How to use

```python
import json, torch
from transformers import AutoTokenizer, AutoModelForCausalLM
from peft import PeftModel

tok = AutoTokenizer.from_pretrained("Qwen/Qwen3.5-2B")
model = AutoModelForCausalLM.from_pretrained("Qwen/Qwen3.5-2B", torch_dtype=torch.bfloat16, device_map="auto")
model = PeftModel.from_pretrained(model, "DhanasekarenBalasubramanian/InvenTalk-Qwen3.5-2B-LoRA")

prompt = open("prompt_template.txt").read().replace("{question}", "kaunse purchase orders late chal rahe hain?")
text = tok.apply_chat_template([{"role": "user", "content": prompt}], tokenize=False,
                               add_generation_prompt=True, enable_thinking=False)
ids = tok(text, return_tensors="pt").to(model.device)
out = model.generate(**ids, max_new_tokens=300, do_sample=False)
print(json.loads(tok.decode(out[0][ids.input_ids.shape[1]:], skip_special_tokens=True)))
```

The prompt must contain the schema and instruction the model was trained with; see `prompt_template.txt` in this repo. The full demo (question → SQL → chart PNG → explanation) is `scripts/ask.py` on GitHub.

## Training

| | |
|---|---|
| Base model | Qwen/Qwen3.5-2B (Apache-2.0) |
| Method | LoRA SFT via **Adaption AutoScientist** (instruction tuning, loss on completions only) |
| LoRA | r 16, alpha 32, dropout 0, on q/k/v/o/gate/up/down projections |
| Optimiser | lr 2e-4, cosine schedule, warmup 3%, weight decay 0.01, 2 epochs (44 steps) |
| Hardware | 1× H100 80GB (Adaption), about 23 min |
| Loss | train 0.57 → 0.003; validation 0.050 → 0.004 |
| AutoScientist win rate vs base | **97.6%**, above the 70% target after 1 of 3 iterations |

### Data

3,286 synthetic training rows: 31 inventory analytics intents plus 102 unanswerable questions, in English and Hinglish. The schema has 7 tables: categories, products, warehouses, stock_levels, suppliers, purchase_orders, stock_movements. The data is seeded and realistic: 117 products, 9 Indian warehouses, 20 suppliers, about 50k stock movements. Every gold query was executed against the database before it was kept.

Business rules in the labels:
- low stock is `quantity <= reorder_level`
- dead stock is no OUT movement in 180 days
- the financial year runs April–March
- a late PO has status `ordered` and is past its expected date
- spend excludes cancelled POs

**Use of Adaption Adaptive Data.** The dataset graded **A (9/10)**. An Expand run graded **C (6.7/10)**. Our execution audit found the reason: every expanded row used an invented schema, so we rejected it. A clean run with deduplication only, and no expansion, is what AutoScientist trained on. Visualize/Measure insight charts were used to check the coverage of themes, the language mix and the time periods.

## Limitations

- Trained on **one schema**. Other schemas need new data; the generator on GitHub is schema-driven.
- The data is synthetic. Real databases have messier names, nulls and duplicates.
- Questions outside the 31 intents, such as multi-step "why" questions or forecasting, are weaker. The hand-written test set measures this.
- **Refusing unanswerable questions is still weak**: 2 of 14 on the held-out set and 1 of 4 hand-written, against 0 for the base model. Only 3% of the training rows were unanswerable; more of them is the obvious next step.
- Some intents score low on held-out phrasings: dead stock 0%, total PO spend 0% (the financial-year boundary), stock turnover 0%, days of cover 18%, "running out within N days" 15%. Per-intent scores are in `results/` on GitHub.
- Always run generated SQL with a read-only database user. The reference runtime also allows only a single `SELECT`/`WITH` statement in a READ ONLY transaction with a timeout.

## License

Adapter: Apache-2.0, the same as the base model. Code on GitHub: MIT.
