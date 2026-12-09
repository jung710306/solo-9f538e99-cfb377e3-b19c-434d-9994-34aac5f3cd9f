#!/usr/bin/env python3
"""Verify synth/build/torque_tracker_stat.json contains no latch cells."""

import json
import os
import sys
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JSON_PATH = os.path.join(ROOT, "synth", "build", "torque_tracker_stat.json")


def main() -> int:
    if not os.path.exists(JSON_PATH):
        print(f"missing {JSON_PATH}; run yosys first")
        return 2
    with open(JSON_PATH, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    mod = data["modules"]["torque_tracker"]
    counts = Counter(v.get("type", "?") for v in mod.get("cells", {}).values())
    latches = sorted(t for t in counts if "LATCH" in t.upper())
    dff = sum(n for t, n in counts.items() if "DFF" in t)
    print("cell counts:")
    for t, n in sorted(counts.items()):
        print(f"  {n:5d}  {t}")
    print(f"flip-flop cells: {dff}")
    print(f"latch cells: {latches if latches else 'none'}")
    if latches:
        print("LATCH CHECK: FAIL")
        return 1
    print("LATCH CHECK: PASS (synthesis netlist is sequential-only)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
