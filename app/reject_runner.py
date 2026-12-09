"""Icarus Verilog simulation runner + trace checker for reject_ctrl.

Runs the real toolchain (iverilog + vvp) against rtl/reject_ctrl.v and
sim/tb_reject_ctrl.v, parses the cycle-accurate trace written by the
testbench and checks every row against the independent Python reference
model in app/reject_model.py, plus spec-level properties evaluated on the
measured trace itself (valve spacing, request/grant relationship, reset
behaviour, grant-count discharge timing).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .reject_model import SLOTS, VALVE_GAP, run_model
from .reject_scenarios import (
    Scenario,
    build_all,
    pack_rows,
    validate_rows,
    word_to_hex,
)
from .sim_runner import _tool

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RTL = PROJECT_ROOT / "rtl" / "reject_ctrl.v"
TB = PROJECT_ROOT / "sim" / "tb_reject_ctrl.v"
BUILD = PROJECT_ROOT / "sim" / "build"
SCEN_DIR = BUILD / "reject_scenarios"
TRACE_DIR = BUILD / "traces"
SIM_BIN = BUILD / "reject_sim"

OUT_KEYS = (
    "step_grant",
    "disch_valid",
    "disch_bottle",
    "rej_valid",
    "rej_bottle",
    "pend_overflow",
)


def compile_sim() -> Tuple[int, str]:
    BUILD.mkdir(parents=True, exist_ok=True)
    iverilog = _tool("iverilog", "IVERILOG_BIN")
    cmd = [
        iverilog,
        "-g2012",
        "-Wall",
        "-o",
        str(SIM_BIN),
        str(RTL),
        str(TB),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          cwd=str(PROJECT_ROOT), timeout=180)
    return proc.returncode, proc.stdout + proc.stderr


def parse_trace(path: Path) -> Tuple[List[dict], Optional[int]]:
    cycles: List[dict] = []
    done_cycles: Optional[int] = None
    with open(path, "r", encoding="ascii", errors="replace") as fh:
        for line in fh:
            parts = line.split()
            if not parts:
                continue
            if parts[0] == "C" and len(parts) >= 16:
                (
                    _, row, tick, rst, req, pv, pt, pb, av, at,
                    grant, dv, db, rv, rb, ovf,
                ) = parts[:16]
                cycles.append(
                    {
                        "row": int(row),
                        "tick": int(tick),
                        "rst": int(rst),
                        "step_req": int(req),
                        "pos_valid": int(pv),
                        "pos_tick": int(pt),
                        "pos_bottle": int(pb),
                        "alm_valid": int(av),
                        "alm_tick": int(at),
                        "step_grant": int(grant),
                        "disch_valid": int(dv),
                        "disch_bottle": int(db),
                        "rej_valid": int(rv),
                        "rej_bottle": int(rb),
                        "pend_overflow": int(ovf),
                    }
                )
            elif parts[0] == "DONE":
                for tok in parts[1:]:
                    if tok.startswith("cycles="):
                        done_cycles = int(tok.split("=", 1)[1])
    return cycles, done_cycles


# ---------------------------------------------------------------------------
# Reference + property checks
# ---------------------------------------------------------------------------
def check_trace(rows: List[dict], measured: List[dict],
                spot_checks: Optional[List[dict]] = None) -> dict:
    """Check the measured DUT trace against the reference model and the
    spec-level properties.  ``rows`` are the input cycles, ``measured`` the
    parsed DUT trace rows."""
    expected, dbgs = run_model(rows)
    n = len(rows)
    checks: List[dict] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "pass": bool(ok), "detail": detail})

    add("trace_complete",
        len(measured) == n,
        f"trace_rows={len(measured)} expected_cycles={n}")

    # ---- 1. row-by-row equivalence with the reference model --------------
    mismatches: List[str] = []
    for p in range(min(n, len(measured))):
        m = measured[p]
        e = expected[p]
        for k in OUT_KEYS:
            if m[k] != e[k]:
                mismatches.append(
                    f"row {p}: {k} measured={m[k]} expected={e[k]}"
                )
                break
    add(
        "reference_match",
        not mismatches and len(measured) == n,
        f"all {n} rows x {len(OUT_KEYS)} outputs match the reference model"
        if not mismatches
        else "; ".join(mismatches[:8]) + (" ..." if len(mismatches) > 8 else ""),
    )
    if mismatches:
        checks.append({
            "name": "mismatch_rows",
            "pass": False,
            "detail": "\n".join(mismatches[:40]),
        })

    # ---- 2. grant only under request, never during reset (measured) ------
    bad_grant = [
        p for p in range(len(measured))
        if measured[p]["step_grant"]
        and (not rows[p]["step_req"] or rows[p]["rst"])
    ]
    add("grant_only_when_requested", not bad_grant,
        "grant without request or during reset at rows "
        + ",".join(map(str, bad_grant[:10])) if bad_grant else
        "every grant row had step_req=1 and rst=0")

    # ---- 3. no discharge/reject activity during reset (measured) ---------
    rst_rows = [p for p in range(len(measured)) if rows[p]["rst"]]
    rst_act = [
        p for p in rst_rows
        if measured[p]["disch_valid"] or measured[p]["rej_valid"]
        or measured[p]["step_grant"]
    ]
    add("reset_silence", not rst_act,
        "activity during reset rows " + ",".join(map(str, rst_act[:10]))
        if rst_act else f"no grant/discharge/reject on {len(rst_rows)} reset rows")

    # ---- 4. air-valve spacing >= 3 cycles (measured) ---------------------
    rej_rows = [p for p in range(len(measured)) if measured[p]["rej_valid"]]
    gaps = [b - a for a, b in zip(rej_rows, rej_rows[1:])]
    min_gap = min(gaps) if gaps else None
    add(
        "valve_spacing",
        all(g >= VALVE_GAP for g in gaps),
        f"{len(rej_rows)} rejects, min gap "
        f"{min_gap if min_gap is not None else 'n/a'} (contract >= {VALVE_GAP})",
    )

    # ---- 5. same bottle rejected once; rejects only on alarmed bottles ---
    # Reference bookkeeping: attributions mark exactly the bad entries.
    bad_entries = sorted(
        {d["attr_target"] for d in dbgs if d.get("attr_target") is not None}
    )
    # Non-reset epochs as inclusive (start, end) row segments.
    segs: List[Tuple[int, int]] = []
    cur = 0
    for p in range(n):
        if rows[p]["rst"]:
            if cur <= p - 1:
                segs.append((cur, p - 1))
            cur = p + 1
    if cur < n:
        segs.append((cur, n - 1))

    def seg_of(row: int) -> Optional[int]:
        for i, (s, e) in enumerate(segs):
            if s <= row <= e:
                return i
        return None

    # Grant rows per epoch segment.
    seg_grants: List[List[int]] = [
        [p for p in range(s, e + 1) if expected[p]["step_grant"]]
        for s, e in segs
    ]
    # entry_ext -> (entry row, epoch, grant index inside the epoch)
    entry_info: Dict[int, Tuple[int, int, int]] = {}
    for si, (s, e) in enumerate(segs):
        for gi, p in enumerate(seg_grants[si]):
            entry_info[dbgs[p]["entry_ext"]] = (p, si, gi)
    # occurrence-ext -> bottle number (from the position records)
    occ_bottle: Dict[int, int] = {}
    for p in range(n):
        if rows[p]["pos_valid"]:
            occ = p - ((p - rows[p]["pos_tick"]) % 256)
            if 0 <= occ < n:
                occ_bottle[dbgs[occ]["now_ext"]] = rows[p]["pos_bottle"]

    once_ok = True
    detail_once = []
    expected_rej_rows: List[int] = []
    for ext in bad_entries:
        info = entry_info.get(ext)
        if info is None:
            once_ok = False
            detail_once.append(f"bad entry ext={ext} has no entry row")
            continue
        _erow, si, gi = info
        disch_idx = gi + SLOTS
        if disch_idx >= len(seg_grants[si]):
            continue  # cleared by reset or still in flight at trace end
        r = seg_grants[si][disch_idx]
        expected_rej_rows.append(r)
        hits = [p for p in rej_rows if p == r]
        bottle = occ_bottle.get(ext)
        if len(hits) != 1:
            once_ok = False
            detail_once.append(
                f"bad entry ext={ext} rejected {len(hits)} times at row {r}"
            )
        elif bottle is not None and measured[r]["rej_bottle"] != bottle:
            once_ok = False
            detail_once.append(
                f"row {r}: rej_bottle={measured[r]['rej_bottle']} "
                f"expected {bottle}"
            )
    add("reject_once_per_bad_bottle", once_ok,
        f"all {len(expected_rej_rows)} discharged alarmed bottles rejected "
        "exactly once at their discharge beat (cleared/in-flight ones never)"
        if once_ok else "; ".join(detail_once[:6]))

    # every measured reject corresponds to an alarmed bottle's discharge
    stray = [p for p in rej_rows if p not in set(expected_rej_rows)]
    add("no_unalarmed_reject", not stray,
        "valve fired for an unalarmed bottle at rows "
        + ",".join(map(str, stray[:10])) if stray else
        "every reject matches an alarmed bottle's discharge beat")

    # ---- 6. good bottles / empty slots never wait (reference property) ---
    good_wait = [
        p for p in range(n)
        if rows[p]["step_req"] and not rows[p]["rst"]
        and not dbgs[p]["slot7_bad"] and not expected[p]["step_grant"]
    ]
    add("good_or_empty_granted_immediately", not good_wait,
        "good/empty slot waited at rows " + ",".join(map(str, good_wait[:10]))
        if good_wait else "every good bottle / empty slot was granted on the "
        "request beat")

    # ---- 7. bad bottle waits at most 2 beats under continuous request ----
    stall_runs: List[List[int]] = []
    run: List[int] = []
    for p in range(n):
        if (rows[p]["step_req"] and not rows[p]["rst"]
                and not expected[p]["step_grant"]):
            run.append(p)
        else:
            if run:
                stall_runs.append(run)
                run = []
    if run:
        stall_runs.append(run)
    max_stall = max((len(r) for r in stall_runs), default=0)
    stall_bad_ok = all(dbgs[p]["slot7_bad"] for r in stall_runs for p in r)
    add(
        "bad_bottle_wait_le_2",
        max_stall <= 2 and stall_bad_ok,
        f"{len(stall_runs)} stall run(s), longest {max_stall} beat(s), "
        f"all caused by a bad bottle at the port: {stall_bad_ok}",
    )

    # ---- 8. discharge exactly 8 grants after entry (reference timing) ----
    timing_bad: List[str] = []
    for si, (s, e) in enumerate(segs):
        grants = seg_grants[si]
        for gi, p in enumerate(grants):
            if expected[p]["disch_valid"]:
                ext = dbgs[p]["slot7_ext"]
                info = entry_info.get(ext)
                if info is None or info[1] != si or info[2] + SLOTS != gi:
                    timing_bad.append(f"row {p} ext={ext}")
    add("discharge_8_grants_after_entry", not timing_bad,
        "every discharge happened exactly 8 granted steps after its entry"
        if not timing_bad else "; ".join(timing_bad[:6]))

    # ---- 9. no pending-alarm overflow (measured) --------------------------
    ovf_rows = [p for p in range(len(measured)) if measured[p]["pend_overflow"]]
    add("no_overflow", not ovf_rows,
        "pend_overflow asserted at rows " + ",".join(map(str, ovf_rows[:10]))
        if ovf_rows else "pend_overflow never asserted")

    # ---- 10. directed spot checks (measured) ------------------------------
    for sp in spot_checks or []:
        r = sp["row"]
        what = sp["check"]
        if r >= len(measured):
            add(f"spot_row_{r}_{what}", False, f"row {r} beyond trace")
            continue
        key = {"grant": "step_grant", "disch_bottle": "disch_bottle",
               "rej_valid": "rej_valid", "rej_bottle": "rej_bottle",
               "disch_valid": "disch_valid"}.get(what, what)
        got = measured[r][key]
        ok = got == sp["value"]
        add(f"spot_row_{r}_{what}", ok,
            f"row {r} {what}: expected {sp['value']}, measured {got}")

    # ---- warnings: records the contract says may be dropped ---------------
    warnings: List[str] = []
    for p in range(n):
        d = dbgs[p]
        if d["rst_discard"]:
            warnings.append(f"row {p}: record(s) discarded by reset")
        if d["pos_drop"]:
            warnings.append(
                f"row {p}: position record tick={rows[p]['pos_tick']} matched "
                "no turntable entry (ignored)"
            )
        if d["alm_drop"]:
            warnings.append(
                f"row {p}: alarm found no occupied bottle to attribute to "
                "(ignored)"
            )
    for d in dbgs:
        if (d.get("attr_target") is not None
                and d["attr_ext"] - d["attr_target"] > 3):
            warnings.append(
                f"alarm attributed beyond its bottle's 3-beat window "
                f"(occ ext={d['attr_ext']}, entry ext={d['attr_target']})"
            )

    # ---- summary -----------------------------------------------------------
    grants = sum(1 for p in range(len(measured)) if measured[p]["step_grant"])
    dischs = sum(1 for p in range(len(measured)) if measured[p]["disch_valid"])
    all_pass = all(c["pass"] for c in checks)
    summary = {
        "cycles": n,
        "grants": grants,
        "stall_rows": sum(len(r) for r in stall_runs),
        "max_stall_run": max_stall,
        "discharges": dischs,
        "rejects": len(rej_rows),
        "reject_rows": rej_rows,
        "valve_min_gap": min_gap,
        "alarmed_bottles": len(bad_entries),
        "all_pass": all_pass,
    }
    return {"checks": checks, "warnings": warnings, "summary": summary,
            "all_pass": all_pass}


# ---------------------------------------------------------------------------
# Simulation driver
# ---------------------------------------------------------------------------
def run_reject_simulation(
    rows: Optional[List[dict]] = None,
    scenario: Optional[str] = None,
    keep_vcd: bool = False,
    suite: bool = False,
) -> dict:
    """Run the reject-controller simulation.

    * ``suite=True``  -> run every built-in scenario;
    * ``scenario=sid`` -> run one built-in scenario;
    * ``rows=[...]``  -> run custom cycles (validated against the contract);
    * all None        -> run the built-in ``demo`` scenario.
    """
    started = time.time()
    BUILD.mkdir(parents=True, exist_ok=True)
    SCEN_DIR.mkdir(parents=True, exist_ok=True)
    TRACE_DIR.mkdir(parents=True, exist_ok=True)

    scenarios = build_all()
    jobs: List[Tuple[str, List[dict], Optional[List[dict]]]] = []
    if suite:
        for sid, sc in scenarios.items():
            jobs.append((sid, sc.rows, sc.spot_checks))
    elif scenario is not None:
        if scenario not in scenarios:
            return {"ok": False,
                    "error": f"unknown scenario '{scenario}'",
                    "available": sorted(scenarios)}
        sc = scenarios[scenario]
        jobs.append((sc.sid, sc.rows, sc.spot_checks))
    elif rows is not None:
        violations = validate_rows(rows)
        if violations:
            return {"ok": False, "error": "stimulus violates the interface "
                    "contract", "violations": violations}
        jobs.append(("custom", rows, None))
    else:
        sc = scenarios["demo"]
        jobs.append((sc.sid, sc.rows, sc.spot_checks))

    compile_rc, compile_log = compile_sim()
    result: Dict[str, object] = {
        "ok": compile_rc == 0,
        "elapsed_s": 0.0,
        "trace_convention": (
            "Row p is rising-edge index p; the DUT samples input word p at "
            "edge p (tick = p & 0xFF). Outputs are Mealy: the "
            "grant/discharge/reject decision made with row p's inputs is "
            "reported on trace row p itself."
        ),
        "compile": {"rc": compile_rc, "log": compile_log[-4000:]},
        "runs": [],
    }
    if compile_rc != 0:
        result["error"] = "iverilog compilation failed"
        result["elapsed_s"] = round(time.time() - started, 3)
        return result

    vvp = str(Path(_tool("iverilog", "IVERILOG_BIN")).parent / "vvp")
    if not Path(vvp).exists():
        vvp = shutil.which("vvp") or "vvp"

    runs: List[dict] = []
    for sid, job_rows, spot in jobs:
        n = len(job_rows)
        mem_path = SCEN_DIR / f"{sid}.mem"
        with open(mem_path, "w", encoding="ascii") as fh:
            for w in pack_rows(job_rows):
                fh.write(word_to_hex(w) + "\n")
        trace_path = TRACE_DIR / f"reject_{sid}.txt"
        vcd_path = TRACE_DIR / f"reject_{sid}.vcd"
        cmd = [vvp, str(SIM_BIN), f"+VEC={mem_path}",
               f"+TRACE={trace_path}", f"+N={n}"]
        if keep_vcd:
            cmd.append(f"+VCD={vcd_path}")
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              cwd=str(PROJECT_ROOT), timeout=300)
        if proc.returncode != 0 or not trace_path.exists():
            runs.append({
                "sid": sid, "ok": False, "cycles": [],
                "checks": [{"name": "vvp_run", "pass": False,
                            "detail": (proc.stdout + proc.stderr)[-2000:]}],
                "warnings": [], "summary": {}, "all_pass": False,
            })
            continue
        measured, done_cycles = parse_trace(trace_path)
        checked = check_trace(job_rows, measured, spot)
        runs.append({
            "sid": sid,
            "ok": checked["all_pass"],
            "n_cycles": n,
            "cycles": measured,
            "checks": checked["checks"],
            "warnings": checked["warnings"],
            "summary": checked["summary"],
            "all_pass": checked["all_pass"],
            "done_cycles": done_cycles,
            "sim_stdout": (proc.stdout + proc.stderr)[-1500:],
        })

    result["runs"] = runs
    result["ok"] = all(r["all_pass"] for r in runs)
    result["summary"] = {
        "runs": len(runs),
        "checks_total": sum(len(r["checks"]) for r in runs),
        "checks_passed": sum(
            1 for r in runs for c in r["checks"] if c["pass"]
        ),
        "all_pass": result["ok"],
    }
    result["elapsed_s"] = round(time.time() - started, 3)
    return result
