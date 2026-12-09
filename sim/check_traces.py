#!/usr/bin/env python3
"""Checks sim/build/traces/<sid>.txt against the reference scenarios.

Exit code 0 only if every scenario's reports match the independent model and
the latency/order/reset checks pass.  Pure stdlib + app.scenarios.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.scenarios import build_all  # noqa: E402
from app.sim_runner import check_scenario, parse_trace  # noqa: E402


def main() -> int:
    trace_dir = os.path.join(ROOT, "sim", "build", "traces")
    all_ok = True
    total_reports = 0
    for sid, sc in build_all().items():
        path = os.path.join(trace_dir, f"{sid}.txt")
        if not os.path.exists(path):
            print(f"[{sid}] MISSING trace {path}")
            all_ok = False
            continue
        cycles, done_cycles, _tail = parse_trace(path)
        res = check_scenario(sc, cycles)
        total_reports += len(res["reports"])
        status = "PASS" if res["all_pass"] else "FAIL"
        print(
            f"[{sid}] {status} cycles={len(cycles)}/{sc.ncyc} "
            f"reports={len(res['reports'])} max_latency={res['max_latency']}"
        )
        for chk in res["checks"]:
            if not chk["pass"]:
                all_ok = False
                print(f"    FAIL {chk['name']}: {chk['detail']}")
        for rep in res["reports"]:
            if not rep["match"]:
                all_ok = False
                print(f"    MISMATCH {rep}")
    print(f"total reports checked: {total_reports}")
    print("SIM CHECK:", "ALL PASS" if all_ok else "FAILURES")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
