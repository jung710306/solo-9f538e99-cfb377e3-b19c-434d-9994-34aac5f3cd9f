"""Command-line entry: python3 -m app.sim_cli

Runs the real Icarus Verilog suite and prints a concise report; exits non-zero
if any reference check fails.
"""

from __future__ import annotations

import json
import sys

from .sim_runner import run_simulation


def main() -> int:
    r = run_simulation()
    print("=== torque_tracker Icarus Verilog simulation ===")
    print("tools:", json.dumps(r.get("tools", {}), ensure_ascii=False))
    if r.get("compile", {}).get("rc") not in (0, None):
        print(r["compile"]["log"])
        return 2
    print("summary:", json.dumps(r["summary"], ensure_ascii=False))
    for s in r["scenarios"]:
        print(
            f"[{s['sid']}] pass={s['all_pass']} "
            f"reports={len(s['reports'])} max_latency={s.get('max_latency')}"
        )
        for c in s["checks"]:
            if not c["pass"]:
                print(f"  FAIL {c['name']}: {c['detail']}")
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
