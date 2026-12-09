#!/usr/bin/env python3
"""Generate packed vector memories for the reject_ctrl Verilog TB.

Usage: python3 sim/gen_reject_scenarios.py [output_dir]
Default output: sim/build/reject_scenarios
Pure standard library; safe to run with `python3 -I`.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.reject_scenarios import build_all, pack_rows, word_to_hex  # noqa: E402


def main() -> int:
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
        ROOT, "sim", "build", "reject_scenarios"
    )
    os.makedirs(out, exist_ok=True)
    for sid, sc in build_all().items():
        path = os.path.join(out, f"{sid}.mem")
        with open(path, "w", encoding="ascii") as fh:
            for w in pack_rows(sc.rows):
                fh.write(word_to_hex(w) + "\n")
        print(f"generated {sid:16s} -> {os.path.relpath(path, ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
