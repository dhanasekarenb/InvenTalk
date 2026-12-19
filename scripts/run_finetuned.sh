#!/usr/bin/env bash
# Fine-tuned (AutoScientist LoRA) model on both frozen test sets, then score.
# Get the adapter first: uv run python scripts/fetch_adapter.py --tgz <download>.tgz
set -e
M=${1:-Qwen/Qwen3.5-2B}
A=${2:-exports/adapter}
TAG=$(basename "$M")
for T in eval/handwritten.jsonl data/test_phrasing.jsonl; do
  N=$(basename "$T" .jsonl)
  uv run python eval/predict.py --model "$M" --adapter "$A" --4bit --batch 8 --test "$T" --out "preds/${TAG}_ft_${N}.jsonl"
  uv run python eval/score.py --test "$T" --pred "preds/${TAG}_ft_${N}.jsonl" --out "results/${TAG}_ft_${N}.rows.jsonl" > "results/${TAG}_ft_${N}.json"
done
