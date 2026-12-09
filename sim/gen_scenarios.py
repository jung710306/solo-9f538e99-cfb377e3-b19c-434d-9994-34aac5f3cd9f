#!/usr/bin/env python3
"""Generate packed vector memories + expected.json for the Verilog TB.

Usage: python3 sim/gen_scenarios.py [output_dir]
Default output: sim/build/scenarios
Pure standard library; safe to run with `python3 -I`.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.scenarios import write_vector_files  # noqa: E402


def main() -> int:
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "sim", "build", "scenarios")
    paths = write_vector_files(out)
    for sid, path in sorted(paths.items()):
        print(f"generated {sid:22s} -> {os.path.relpath(path, ROOT)}")
    print(f"expected reference -> {os.path.relpath(os.path.join(out, 'expected.json'), ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
