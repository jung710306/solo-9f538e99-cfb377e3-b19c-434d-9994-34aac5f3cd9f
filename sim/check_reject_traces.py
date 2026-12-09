#!/usr/bin/env python3
"""Checks sim/build/traces/reject_<sid>.txt against the reference model.

Exit code 0 only if every scenario's measured trace matches the reference
model row by row and every spec-level property check passes.
Pure stdlib + app.reject_model / app.reject_scenarios.
"""

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from app.reject_runner import check_trace, parse_trace  # noqa: E402
from app.reject_scenarios import build_all  # noqa: E402


def main() -> int:
    trace_dir = os.path.join(ROOT, "sim", "build", "traces")
    all_ok = True
    for sid, sc in build_all().items():
        path = os.path.join(trace_dir, f"reject_{sid}.txt")
        if not os.path.exists(path):
            print(f"[{sid}] MISSING trace {path}")
            all_ok = False
            continue
        cycles, _done = parse_trace(path)
        res = check_trace(sc.rows, cycles, sc.spot_checks)
        status = "PASS" if res["all_pass"] else "FAIL"
        s = res["summary"]
        print(
            f"[{sid}] {status} cycles={len(cycles)}/{sc.ncyc} "
            f"grants={s.get('grants')} rejects={s.get('rejects')} "
            f"max_stall={s.get('max_stall_run')}"
        )
        for chk in res["checks"]:
            if not chk["pass"]:
                all_ok = False
                print(f"    FAIL {chk['name']}: {chk['detail']}")
    print("REJECT SIM CHECK:", "ALL PASS" if all_ok else "FAILURES")
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
