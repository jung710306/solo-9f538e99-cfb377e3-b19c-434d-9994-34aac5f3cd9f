"""Command-line entry: python3 -m app.synth_cli

Runs Yosys synthesis and reports latch/FF statistics; exits non-zero when
synthesis fails or any latch cell is inferred.
"""

from __future__ import annotations

import json
import sys

from .synth_runner import run_synthesis


def main() -> int:
    r = run_synthesis()
    print("=== torque_tracker Yosys synthesis ===")
    print("yosys:", r.get("yosys"))
    print("ok:", r["ok"], "| rc:", r["rc"], "| latch_free:", r["latch_free"])
    print("latch_cells:", r["latch_cells"])
    print("flip_flop_cells:", r["flip_flop_cells"])
    print("cell_counts:", json.dumps(r["cell_counts"], ensure_ascii=False))
    if r["errors"]:
        print("errors:", r["errors"])
    print("log:", r["artifacts"]["log"])
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
