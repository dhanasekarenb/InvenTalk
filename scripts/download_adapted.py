"""Download the Adaption-processed (adapted) dataset as JSONL.

API key: env ADAPTION_API_KEY, or the file ~/.config/adaption/key (never commit it).
Usage: uv run python scripts/download_adapted.py [DATASET_ID] [OUT]
"""
import os
import sys
from pathlib import Path

from adaption import Adaption

DEFAULT_ID = "60a2348b-6287-43ce-b7de-ddeb3040bb6d"  # inventory-analyst-sql-chart


def api_key() -> str:
    key = os.environ.get("ADAPTION_API_KEY")
    if not key:
        f = Path.home() / ".config/adaption/key"
        if f.exists():
            key = f.read_text().strip()
    if not key:
        sys.exit("Set ADAPTION_API_KEY or write the key to ~/.config/adaption/key")
    return key


def main() -> None:
    ds_id = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_ID
    out = Path(sys.argv[2] if len(sys.argv) > 2 else "exports/adapted.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    client = Adaption(api_key=api_key())
    resp = client.datasets.download(ds_id, file_format="jsonl")
    resp.write_to_file(out)
    n = sum(1 for _ in out.open())
    print(f"wrote {out} ({n} rows)")


if __name__ == "__main__":
    main()
