#!/usr/bin/env bash
# Baselines for the untuned base model on both frozen test sets.
set -e
M=${1:-Qwen/Qwen3.5-2B}
TAG=$(basename "$M")
for T in eval/handwritten.jsonl data/test_phrasing.jsonl; do
  N=$(basename "$T" .jsonl)
  uv run python eval/predict.py --model "$M" --4bit --batch 8 --test "$T" --out "preds/${TAG}_base_${N}.jsonl"
  uv run python eval/predict.py --model "$M" --4bit --batch 8 --fewshot --test "$T" --out "preds/${TAG}_fewshot_${N}.jsonl"
done
