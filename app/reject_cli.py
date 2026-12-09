"""Command-line entry: python3 -m app.reject_cli

Runs the real Icarus Verilog suite for the reject controller and prints a
concise report; exits non-zero if any reference check fails.
"""

from __future__ import annotations

import sys

from .reject_runner import run_reject_simulation


def main() -> int:
    r = run_reject_simulation(suite=True)
    print("=== reject_ctrl Icarus Verilog simulation ===")
    if r.get("compile", {}).get("rc") not in (0, None):
        print(r["compile"]["log"])
        return 2
    print("summary:", r["summary"])
    for run in r["runs"]:
        s = run.get("summary", {})
        print(
            f"[{run['sid']}] pass={run['all_pass']} cycles={run.get('n_cycles')} "
            f"grants={s.get('grants')} rejects={s.get('rejects')} "
            f"max_stall={s.get('max_stall_run')} "
            f"valve_min_gap={s.get('valve_min_gap')}"
        )
        for c in run["checks"]:
            if not c["pass"]:
                print(f"  FAIL {c['name']}: {c['detail']}")
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
