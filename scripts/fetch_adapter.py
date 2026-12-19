"""Fetch the AutoScientist LoRA adapter and make it loadable by PEFT on top of Qwen/Qwen3.5-2B.

Either downloads it with the Adaption SDK (key from ADAPTION_API_KEY or ~/.config/adaption/key)
or takes a .tgz you downloaded from the Adaption UI.

  uv run python scripts/fetch_adapter.py --experiment 5f4b1e04-5baa-422f-80d7-73aeac608ea3
  uv run python scripts/fetch_adapter.py --tgz ~/Downloads/adapter.tgz

Writes exports/adapter/ (adapter_config.json + adapter_model.safetensors).
Some Qwen3.5 exports name modules `model.language_model.layers.*` (the multimodal wrapper);
AutoModelForCausalLM uses `model.layers.*`. Keys are rewritten so PEFT does not silently skip them.
"""
import argparse
import json
import os
import shutil
import sys
import subprocess
from pathlib import Path

from safetensors.torch import load_file, save_file

OUT = Path("exports/adapter")


def api_key() -> str:
    key = os.environ.get("ADAPTION_API_KEY")
    f = Path.home() / ".config/adaption/key"
    if not key and f.exists():
        key = f.read_text().strip()
    if not key:
        sys.exit("Set ADAPTION_API_KEY or write the key to ~/.config/adaption/key (or pass --tgz)")
    return key


def download(exp_id: str) -> Path:
    from adaption import Adaption
    dst = Path("exports") / f"{exp_id}.tgz"
    resp = Adaption(api_key=api_key()).autoscientist.download(exp_id)
    resp.write_to_file(dst)
    return dst


def extract(tgz: Path) -> Path:
    raw = Path("exports/raw")
    shutil.rmtree(raw, ignore_errors=True)
    raw.mkdir(parents=True)
    # Adaption serves a zstd-compressed tar despite the .tgz name; system tar auto-detects.
    subprocess.run(["tar", "xf", str(tgz), "-C", str(raw), "--no-same-owner"], check=True)
    cfgs = list(raw.rglob("adapter_config.json"))
    if not cfgs:
        sys.exit(f"no adapter_config.json in {tgz}; contents: {[str(p) for p in raw.rglob('*')][:30]}")
    return cfgs[0].parent


def fix(src: Path) -> None:
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True)
    for p in src.iterdir():
        if p.is_file() and p.name != "adapter_model.safetensors":
            shutil.copy(p, OUT / p.name)
    w = load_file(src / "adapter_model.safetensors")
    fixed = {k.replace("model.language_model.layers.", "model.layers.")
              .replace(".language_model.layers.", ".layers."): v for k, v in w.items()}
    renamed = sum(a != b for a, b in zip(w, fixed))
    save_file(fixed, OUT / "adapter_model.safetensors")
    cfg = json.loads((OUT / "adapter_config.json").read_text())
    print(f"base={cfg.get('base_model_name_or_path')} r={cfg.get('r')} alpha={cfg.get('lora_alpha')} "
          f"targets={cfg.get('target_modules')}")
    print(f"{len(w)} tensors, {renamed} renamed; sample key: {next(iter(fixed))}")
    print(f"wrote {OUT}")


def main() -> None:
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--experiment")
    g.add_argument("--tgz", type=Path)
    a = ap.parse_args()
    tgz = a.tgz or download(a.experiment)
    fix(extract(tgz))


if __name__ == "__main__":
    main()
