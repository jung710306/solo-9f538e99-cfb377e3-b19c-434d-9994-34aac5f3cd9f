#!/usr/bin/env python3
"""Verify the Yosys JSON netlists contain no latch cells.

Checks every module's stat JSON under synth/build/ (torque_tracker and
reject_ctrl).  Exit code 0 only if all netlists are latch-free.
"""

import json
import os
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BUILD = os.path.join(ROOT, "synth", "build")
MODULES = ["torque_tracker", "reject_ctrl"]


def check_one(top: str) -> int:
    json_path = os.path.join(BUILD, f"{top}_stat.json")
    if not os.path.exists(json_path):
        print(f"[{top}] missing {json_path}; run yosys first")
        return 2
    with open(json_path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    mod = data["modules"][top]
    counts = Counter(v.get("type", "?") for v in mod.get("cells", {}).values())
    latches = sorted(t for t in counts if "LATCH" in t.upper())
    dff = sum(n for t, n in counts.items() if "DFF" in t)
    print(f"[{top}] cell counts:")
    for t, n in sorted(counts.items()):
        print(f"  {n:5d}  {t}")
    print(f"[{top}] flip-flop cells: {dff}")
    print(f"[{top}] latch cells: {latches if latches else 'none'}")
    if latches:
        print(f"[{top}] LATCH CHECK: FAIL")
        return 1
    print(f"[{top}] LATCH CHECK: PASS (synthesis netlist is sequential-only)")
    return 0


def main() -> int:
    rc = 0
    for top in MODULES:
        rc |= check_one(top)
    if rc == 0:
        print("ALL MODULES LATCH-FREE")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
