"""Time each pipeline step end to end (each run as its own process, like a user would).

Usage:  python tests/time_pipeline.py
Output: out/eval/timing.csv
"""
from __future__ import annotations

import csv
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STEPS = [("1 reader", "src/reader.py"), ("2 items", "src/items.py"), ("3 linker", "src/linker.py"),
         ("4 checks", "src/checks.py"), ("5 report", "src/report.py")]


def main() -> None:
    rows = []
    for step, script in STEPS:
        start = time.perf_counter()
        subprocess.run([sys.executable, script], cwd=ROOT, check=True, capture_output=True)
        seconds = round(time.perf_counter() - start, 1)
        rows.append({"step": step, "seconds": seconds})
        print(f"{step:10} {seconds:7.1f} s", flush=True)
    rows.append({"step": "total", "seconds": round(sum(r["seconds"] for r in rows), 1)})
    print(f"{'total':10} {rows[-1]['seconds']:7.1f} s")
    (ROOT / "out/eval").mkdir(parents=True, exist_ok=True)
    with open(ROOT / "out/eval/timing.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=["step", "seconds"])
        w.writeheader()
        w.writerows(rows)


if __name__ == "__main__":
    main()
