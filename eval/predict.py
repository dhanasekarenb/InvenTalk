"""Run a base model (optionally + LoRA adapter) on a test file and save raw outputs.

Examples
  # base model, zero-shot (same prompt the fine-tuned model gets)
  uv run python eval/predict.py --model Qwen/Qwen3.5-2B --test data/test_phrasing.jsonl --out preds/base.jsonl
  # strong baseline: base model + business rules + 3 worked examples in the prompt
  uv run python eval/predict.py --model Qwen/Qwen3.5-2B --fewshot --test ... --out preds/base_fewshot.jsonl
  # fine-tuned adapter exported from AutoScientist
  uv run python eval/predict.py --model Qwen/Qwen3.5-2B --adapter exports/adapter --test ... --out preds/ft.jsonl
Use --4bit on small GPUs (e.g. 4 GB).
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import torch
from transformers import AutoModelForCausalLM, AutoTokenizer

RULES = """Business rules:
- Low stock: stock_levels.quantity <= products.reorder_level. Out of stock: quantity = 0.
- Dead stock: no OUT movement in the last 180 days. Stock value = quantity * unit_cost.
- Late PO: status = 'ordered' and expected_date < CURRENT_DATE. Financial year runs April to March.
- "Last N months" trends start at date_trunc('month', CURRENT_DATE) - (N-1) months, grouped by month.
- Days of stock left = current quantity / (OUT quantity of the last 30 days / 30). Turnover = 12-month OUT / current stock."""

SHOTS = [
    ("Which products are out of stock at Pune Central?",
     {"sql": "SELECT w.warehouse_name, p.sku, p.product_name FROM stock_levels s JOIN products p ON p.product_id = "
             "s.product_id JOIN warehouses w ON w.warehouse_id = s.warehouse_id WHERE s.quantity = 0 AND "
             "w.warehouse_name = 'Pune Central' ORDER BY w.warehouse_name, p.product_name",
      "chart": {"type": "table", "x": None, "y": None, "series": None}}),
    ("Stock value by warehouse",
     {"sql": "SELECT w.warehouse_name, SUM(s.quantity * p.unit_cost) AS stock_value FROM stock_levels s JOIN products "
             "p ON p.product_id = s.product_id JOIN warehouses w ON w.warehouse_id = s.warehouse_id GROUP BY "
             "w.warehouse_name ORDER BY stock_value DESC",
      "chart": {"type": "bar", "x": "warehouse_name", "y": "stock_value", "series": None}}),
    ("What is the profit on each product?", {"sql": None, "chart": None}),
]


def fewshot_prompt(prompt: str) -> str:
    head, question = prompt.rsplit("\n\nQuestion: ", 1)
    ex = "\n\n".join(f"Question: {q}\nAnswer: {json.dumps(a)}" for q, a in SHOTS)
    return f"{head}\n\n{RULES}\n\nExamples:\n{ex}\n\nQuestion: {question}"


def load(model_id: str, adapter: str | None, four_bit: bool):
    tok = AutoTokenizer.from_pretrained(model_id)
    kw = {"torch_dtype": torch.bfloat16, "device_map": "auto"}
    if four_bit:
        from transformers import BitsAndBytesConfig
        kw["quantization_config"] = BitsAndBytesConfig(load_in_4bit=True, bnb_4bit_compute_dtype=torch.bfloat16,
                                                       bnb_4bit_quant_type="nf4")
    model = AutoModelForCausalLM.from_pretrained(model_id, **kw)
    if adapter:
        from peft import PeftModel
        model = PeftModel.from_pretrained(model, adapter)
    model.eval()
    return tok, model


def chat_text(tok, prompt: str) -> str:
    msgs = [{"role": "user", "content": prompt}]
    try:
        return tok.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True, enable_thinking=False)
    except TypeError:
        return tok.apply_chat_template(msgs, tokenize=False, add_generation_prompt=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", required=True)
    ap.add_argument("--adapter")
    ap.add_argument("--test", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--fewshot", action="store_true")
    ap.add_argument("--4bit", dest="four_bit", action="store_true")
    ap.add_argument("--batch", type=int, default=8)
    ap.add_argument("--max-new", type=int, default=400)
    ap.add_argument("--limit", type=int)
    args = ap.parse_args()

    rows = [json.loads(l) for l in open(args.test)][: args.limit]
    tok, model = load(args.model, args.adapter, args.four_bit)
    tok.padding_side = "left"
    if tok.pad_token is None:
        tok.pad_token = tok.eos_token

    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w") as f:
        for i in range(0, len(rows), args.batch):
            batch = rows[i:i + args.batch]
            prompts = [fewshot_prompt(r["prompt"]) if args.fewshot else r["prompt"] for r in batch]
            enc = tok([chat_text(tok, p) for p in prompts], return_tensors="pt", padding=True).to(model.device)
            with torch.no_grad():
                gen = model.generate(**enc, max_new_tokens=args.max_new, do_sample=False,
                                     pad_token_id=tok.pad_token_id)
            for r, g in zip(batch, gen):
                text = tok.decode(g[enc["input_ids"].shape[1]:], skip_special_tokens=True)
                f.write(json.dumps({"question": r["question"], "output": text}) + "\n")
            f.flush()
            print(f"{min(i + args.batch, len(rows))}/{len(rows)}", flush=True)


if __name__ == "__main__":
    main()
