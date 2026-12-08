"""Time one `entry/eval.sh` run of the guard entry on one Modal H100.

The run uses the pinned vLLM 0.34.0 image, so `--offline-vllm` loads LiquidAI/LFM3-1.7B
in process. The entry folder is mounted at `/root/entry`, the two gold sets at
`/root/data/`, and the tuned checkpoint is read from the `halo-entry-smoke` volume at
`/mnt/halo`. The function returns the GPU name, the wall time, an upper-bound cost at
5.75 USD per hour, the parsed `summary.json`, and the exit code.

  python -m modal_eval_timing --tuned /mnt/halo/curve/.../merged --max-rows 32 --skip-base --seeds 0
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import modal

HERE = Path(__file__).resolve().parent
ENTRY = HERE.parent
VLLM_IMAGE = "vllm/vllm-openai@sha256:20fdb089454afbb324efa4110a2c025ff7b27cc1a086e07aa580b18df8ad1ce1"  # v0.34.0
VOL = "/mnt/halo"
RATE = 5.75  # USD per hour, one H100, an upper bound
TIMEOUT = 600  # seconds, a hard cap well under the 1.50 USD budget
OUT_DIR = "/tmp/eval-out"
DEFAULT_TUNED = "/mnt/halo/curve/t39f-point3-20261207T2122/lr1e-4-e2/merged"


def _repo_root():
    """The checkout that holds `data/processed/curve`, found from this file upward."""
    for parent in HERE.parents:
        if (parent / "data/processed/curve/val-gold.jsonl").is_file():
            return parent
    return HERE.parents[3] if len(HERE.parents) > 3 else ENTRY


ROOT = _repo_root()
GOLD = ROOT / "data/processed/curve"

app = modal.App("halo-eval-timing")
volume = modal.Volume.from_name("halo-entry-smoke", create_if_missing=False, version=2)
image = (
    modal.Image.from_registry(VLLM_IMAGE, add_python="3.12")
    .entrypoint([])
    .env({"HF_HOME": f"{VOL}/hf", "HF_HUB_DISABLE_TELEMETRY": "1", "VLLM_CACHE_ROOT": f"{VOL}/vllm"})
)
if modal.is_local():
    image = image.add_local_dir(str(ENTRY), "/root/entry", ignore=["**/__pycache__", "**/*.pyc"])
    for name in ("val-gold.jsonl", "valr-gold.jsonl"):
        path = GOLD / name
        if not path.is_file():
            raise FileNotFoundError(f"{path} is missing: the eval sets must exist before the image is built")
        image = image.add_local_file(str(path), f"/root/data/{name}")


def _log(line: str):
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def _worker_python():
    try:
        first = Path(shutil.which("vllm")).read_text().splitlines()[0]
        if first.startswith("#!"):
            return first[2:].strip()
    except (OSError, TypeError, IndexError, UnicodeDecodeError):
        pass
    return "python3"


def _python_path():
    """Put the vLLM interpreter first in PATH, with a `python` shim, so eval.sh uses it."""
    vllm_python = _worker_python()
    shim = Path("/tmp/bin")
    shim.mkdir(parents=True, exist_ok=True)
    link = shim / "python"
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(vllm_python)
    os.environ["PATH"] = f"{shim}:{Path(vllm_python).parent}:{os.environ.get('PATH', '')}"
    return vllm_python


def run_eval_timing(tuned_model: str, max_rows: int | None, skip_base: bool, seeds: str):
    vllm_python = _python_path()
    gpu = subprocess.run(
        ["nvidia-smi", "--query-gpu=name,memory.total", "--format=csv,noheader"],
        capture_output=True,
        text=True,
    ).stdout.strip()

    cmd = [
        "bash",
        "/root/entry/eval.sh",
        "--tuned",
        tuned_model,
        "--eval-data",
        "/root/data/val-gold.jsonl",
        "--valr-data",
        "/root/data/valr-gold.jsonl",
        "--seeds",
        seeds,
        "--out-dir",
        OUT_DIR,
        "--offline-vllm",
    ]
    if max_rows:
        cmd += ["--max-rows", str(max_rows)]
    if skip_base:
        cmd.append("--skip-base")

    _log(f"python: {vllm_python}")
    _log(f"gpu: {gpu}")
    _log("run: " + " ".join(cmd))

    t0 = time.perf_counter()
    returncode = subprocess.run(cmd, text=True).returncode
    wall_seconds = time.perf_counter() - t0

    summary = None
    summary_path = Path(OUT_DIR) / "summary.json"
    if summary_path.is_file():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))

    result = {
        "gpu": gpu,
        "wall_seconds": round(wall_seconds, 1),
        "cost_usd": round(wall_seconds * RATE / 3600.0, 4),
        "summary": summary,
        "returncode": returncode,
    }
    _log("result: " + json.dumps(result, sort_keys=True))
    return result


eval_fn = app.function(
    name="eval-timing", image=image, gpu="H100", cpu=8, memory=32768, timeout=TIMEOUT, volumes={VOL: volume}
)(run_eval_timing)


def main():
    ap = argparse.ArgumentParser(description="Time entry/eval.sh on one Modal H100.")
    ap.add_argument("--tuned", default=DEFAULT_TUNED, help="Volume path of the merged tuned checkpoint")
    ap.add_argument("--max-rows", type=int, default=None, help="limit to the first N rows (smoke runs)")
    ap.add_argument("--skip-base", action="store_true", help="score the tuned model only")
    ap.add_argument("--seeds", default="0", help='space-separated seeds, for example "0 1 2"')
    ap.add_argument("--out", type=Path, default=None, help="local JSON path for the returned result")
    a = ap.parse_args()

    with modal.enable_output(), app.run():
        result = eval_fn.remote(a.tuned, a.max_rows, a.skip_base, a.seeds)

    text = json.dumps(result, indent=2, sort_keys=True) + "\n"
    sys.stdout.write(text)
    sys.stdout.flush()
    if a.out:
        a.out.parent.mkdir(parents=True, exist_ok=True)
        a.out.write_text(text, encoding="utf-8")
    if result["returncode"] != 0:
        raise SystemExit(f"eval.sh failed: returncode {result['returncode']}")


if __name__ == "__main__":
    main()
