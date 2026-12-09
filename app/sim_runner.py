"""Icarus Verilog simulation runner + trace checker for the FastAPI service.

Runs the real toolchain (iverilog + vvp) against rtl/torque_tracker.v and
sim/tb_torque_tracker.v, parses the cycle-accurate trace written by the
testbench and checks every report against the independent Python reference
model in app/scenarios.py.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .scenarios import Scenario, build_all

PROJECT_ROOT = Path(__file__).resolve().parents[1]
RTL = PROJECT_ROOT / "rtl" / "torque_tracker.v"
TB = PROJECT_ROOT / "sim" / "tb_torque_tracker.v"
BUILD = PROJECT_ROOT / "sim" / "build"
SCEN_DIR = BUILD / "scenarios"
TRACE_DIR = BUILD / "traces"
SIM_BIN = BUILD / "torque_sim"


def _tool(name: str, env_var: str) -> str:
    exe = os.environ.get(env_var) or shutil.which(name)
    if exe:
        return exe
    # Local sandbox convenience: micromamba env created alongside the repo.
    fallback = Path("/home/node/tools/eda/bin") / name
    if fallback.exists():
        return str(fallback)
    raise FileNotFoundError(
        f"{name} not found on PATH (set {env_var} or install iverilog/yosys)"
    )


def tool_versions() -> Dict[str, str]:
    out: Dict[str, str] = {}
    try:
        iv = _tool("iverilog", "IVERILOG_BIN")
        r = subprocess.run([iv, "-V"], capture_output=True, text=True, timeout=30)
        out["iverilog"] = (r.stdout or r.stderr).splitlines()[0].strip()
    except Exception as exc:  # pragma: no cover
        out["iverilog"] = f"unavailable: {exc}"
    try:
        ys = _tool("yosys", "YOSYS_BIN")
        r = subprocess.run([ys, "--version"], capture_output=True, text=True, timeout=30)
        out["yosys"] = (r.stdout or r.stderr).splitlines()[0].strip()
    except Exception as exc:  # pragma: no cover
        out["yosys"] = f"unavailable: {exc}"
    return out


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
    proc = subprocess.run(cmd, capture_output=True, text=True, cwd=str(PROJECT_ROOT),
                          timeout=180)
    log = proc.stdout + proc.stderr
    return proc.returncode, log


def parse_trace(path: Path) -> Tuple[List[dict], Optional[int], str]:
    cycles: List[dict] = []
    done_cycles: Optional[int] = None
    tail: List[str] = []
    with open(path, "r", encoding="ascii", errors="replace") as fh:
        for line in fh:
            parts = line.split()
            if not parts:
                continue
            if parts[0] == "C" and len(parts) >= 14:
                (
                    _, row, tick, rst, pv, pt, pb, av, at,
                    rv, rt, rb, rh, ov,
                ) = parts[:14]
                cycles.append(
                    {
                        "row": int(row),
                        "tick": int(tick),
                        "rst": int(rst),
                        "pos_valid": int(pv),
                        "pos_tick": int(pt),
                        "pos_bottle": int(pb),
                        "alm_valid": int(av),
                        "alm_tick": int(at),
                        "rep_valid": int(rv),
                        "rep_tick": int(rt),
                        "rep_bottle": int(rb),
                        "rep_has": int(rh),
                        "overflow": int(ov),
                    }
                )
            elif parts[0] == "DONE":
                for tok in parts[1:]:
                    if tok.startswith("cycles="):
                        done_cycles = int(tok.split("=", 1)[1])
            else:
                tail.append(line.rstrip())
    return cycles, done_cycles, "\n".join(tail)


def check_scenario(sc: Scenario, cycles: List[dict]) -> dict:
    checks: List[dict] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"name": name, "pass": bool(ok), "detail": detail})

    reports = [c for c in cycles if c["rep_valid"] == 1]
    discarded_occs = {e.occ for e in sc.discarded_alarms}
    expected = [
        e for e in sc.expected_reports() if e["occ"] not in discarded_occs
    ]

    add(
        "trace_complete",
        len(cycles) == sc.ncyc,
        f"trace_rows={len(cycles)} expected_cycles={sc.ncyc}",
    )
    add(
        "report_count",
        len(reports) == len(expected),
        f"actual_reports={len(reports)} expected_reports={len(expected)}",
    )
    add(
        "no_overflow",
        all(c["overflow"] == 0 for c in cycles),
        "alm_overflow sticky status never asserted"
        if all(c["overflow"] == 0 for c in cycles)
        else "alm_overflow asserted",
    )

    # Discarded alarms (reset) must never appear as reports.
    discarded_ticks = {e.tick for e in sc.discarded_alarms}
    stray = [r["rep_tick"] for r in reports if r["rep_tick"] in discarded_ticks]
    add(
        "reset_discards_pending",
        not stray,
        "discarded ticks reported: " + ",".join(str(x) for x in stray)
        if stray
        else f"no report for discarded ticks {sorted(discarded_ticks)}",
    )

    report_items: List[dict] = []
    mismatches: List[str] = []
    max_latency = 0
    for idx, exp in enumerate(expected):
        if idx < len(reports):
            r = reports[idx]
            lat = r["row"] - exp["occ"]
            max_latency = max(max_latency, lat)
            tick_ok = r["rep_tick"] == exp["tick"]
            has_ok = r["rep_has"] == (1 if exp["has"] else 0)
            bottle_ok = (r["rep_bottle"] == exp["bottle"]) if exp["has"] else (
                r["rep_bottle"] == 0
            )
            lat_ok = 0 <= lat <= 4
            ok = tick_ok and has_ok and bottle_ok and lat_ok
            if not ok:
                mismatches.append(
                    f"#{idx} occ={exp['occ']} tick={exp['tick']} "
                    f"exp(b={exp['bottle']},has={exp['has']}) "
                    f"got(row={r['row']},tick={r['rep_tick']},"
                    f"b={r['rep_bottle']},has={r['rep_has']},lat={lat})"
                )
            report_items.append(
                {
                    "seq": idx,
                    "occ_row": exp["occ"],
                    "occ_tick": exp["tick"],
                    "expected_bottle": exp["bottle"],
                    "expected_has": exp["has"],
                    "report_row": r["row"],
                    "report_tick": r["rep_tick"],
                    "report_bottle": r["rep_bottle"],
                    "report_has": bool(r["rep_has"]),
                    "latency_cycles": lat,
                    "match": ok,
                }
            )
        else:
            mismatches.append(f"#{idx} missing report for tick={exp['tick']}")
            report_items.append(
                {
                    "seq": idx,
                    "occ_row": exp["occ"],
                    "occ_tick": exp["tick"],
                    "expected_bottle": exp["bottle"],
                    "expected_has": exp["has"],
                    "report_row": None,
                    "report_tick": None,
                    "report_bottle": None,
                    "report_has": None,
                    "latency_cycles": None,
                    "match": False,
                }
            )

    add(
        "reports_match_reference",
        not mismatches and len(reports) == len(expected),
        "; ".join(mismatches) if mismatches else
        f"all {len(expected)} reports match tick/bottle/order and latency<=4",
    )
    add(
        "latency_within_4",
        max_latency <= 4 and all(
            (it["latency_cycles"] is None or 0 <= it["latency_cycles"] <= 4)
            for it in report_items
        ),
        f"max_measured_latency={max_latency} cycles",
    )

    # Exact spot checks (the mandated sample timing is locked here).
    by_tick = {it["occ_tick"]: it for it in report_items if it["report_tick"] is not None}
    spot_results = []
    for sp in sc.spot_checks:
        it = by_tick.get(sp["tick"])
        ok = (
            it is not None
            and it["report_row"] == sp["row"]
            and it["latency_cycles"] == sp["latency"]
            and it["report_has"] == sp["has"]
            and (
                (sp["bottle"] is None and it["report_bottle"] == 0)
                or (sp["bottle"] is not None and it["report_bottle"] == sp["bottle"])
            )
        )
        detail = (
            f"tick={sp['tick']} row={it['report_row'] if it else None} "
            f"lat={it['latency_cycles'] if it else None} "
            f"bottle={it['report_bottle'] if it else None} "
            f"has={it['report_has'] if it else None}"
        )
        spot_results.append({"name": f"spot_tick_{sp['tick']}", "pass": ok, "detail": detail})
        checks.append(
            {"name": f"spot_check_tick_{sp['tick']}", "pass": ok,
             "detail": f"expected row={sp['row']} lat={sp['latency']} "
                       f"bottle={sp['bottle']} has={sp['has']} | {detail}"}
        )

    all_pass = all(c["pass"] for c in checks)
    return {
        "sid": sc.sid,
        "title": sc.title,
        "description": sc.description,
        "ncyc": sc.ncyc,
        "cycles": cycles,
        "reports": report_items,
        "max_latency": max_latency,
        "checks": checks,
        "all_pass": all_pass,
        "spot_checks": spot_results,
    }


def run_simulation(selected: Optional[List[str]] = None, keep_vcd: bool = True) -> dict:
    started = time.time()
    BUILD.mkdir(parents=True, exist_ok=True)
    SCEN_DIR.mkdir(parents=True, exist_ok=True)
    TRACE_DIR.mkdir(parents=True, exist_ok=True)

    scenarios = build_all()
    if selected:
        unknown = [s for s in selected if s not in scenarios]
        if unknown:
            return {"ok": False, "error": f"unknown scenarios: {unknown}",
                    "available": sorted(scenarios)}
        todo = {k: scenarios[k] for k in selected}
    else:
        todo = scenarios

    # Emit vector memories.
    for sid, sc in todo.items():
        mem_path = SCEN_DIR / f"{sid}.mem"
        with open(mem_path, "w", encoding="ascii") as fh:
            for w in sc.words:
                fh.write(f"{w:09X}\n")

    compile_rc, compile_log = compile_sim()
    result: Dict[str, object] = {
        "ok": compile_rc == 0,
        "elapsed_s": 0.0,
        "trace_convention": (
            "Cycle row p is rising-edge index p; vector word p (tick=p&0xff) "
            "is sampled by the DUT at edge p. The trace monitor reads the "
            "registered report outputs in the active region of edge p, so a "
            "report decided while sampling row d is first observed with "
            "rep_valid=1 on row d+1. latency_cycles = report_row - occurrence "
            "row; the contract is 0..4."
        ),
        "tools": tool_versions(),
        "compile": {"rc": compile_rc, "log": compile_log[-4000:]},
        "scenarios": [],
        "summary": {},
    }
    if compile_rc != 0:
        result["error"] = "iverilog compilation failed"
        result["elapsed_s"] = round(time.time() - started, 3)
        return result

    vvp = str(Path(_tool("iverilog", "IVERILOG_BIN")).parent / "vvp")
    if not Path(vvp).exists():
        vvp = shutil.which("vvp") or "vvp"

    scenario_results = []
    sim_stdout: List[str] = []
    for sid, sc in todo.items():
        trace_path = TRACE_DIR / f"{sid}.txt"
        vcd_path = TRACE_DIR / f"{sid}.vcd"
        cmd = [
            vvp,
            str(SIM_BIN),
            f"+VEC={SCEN_DIR / (sid + '.mem')}",
            f"+TRACE={trace_path}",
            f"+N={sc.ncyc}",
        ]
        if keep_vcd:
            cmd.append(f"+VCD={vcd_path}")
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              cwd=str(PROJECT_ROOT), timeout=180)
        sim_stdout.append(f"[{sid}] rc={proc.returncode}\n{proc.stdout}{proc.stderr}")
        if proc.returncode != 0 or not trace_path.exists():
            scenario_results.append(
                {
                    "sid": sid,
                    "title": sc.title,
                    "description": sc.description,
                    "ncyc": sc.ncyc,
                    "cycles": [],
                    "reports": [],
                    "max_latency": None,
                    "checks": [
                        {"name": "vvp_run", "pass": False,
                         "detail": (proc.stdout + proc.stderr)[-2000:]}
                    ],
                    "all_pass": False,
                    "spot_checks": [],
                    "sim_stdout": (proc.stdout + proc.stderr)[-2000:],
                }
            )
            continue
        cycles, done_cycles, tb_tail = parse_trace(trace_path)
        checked = check_scenario(sc, cycles)
        checked["done_cycles"] = done_cycles
        checked["sim_stdout"] = (proc.stdout + proc.stderr)[-2000:]
        scenario_results.append(checked)

    total_checks = sum(len(s["checks"]) for s in scenario_results)
    passed_checks = sum(1 for s in scenario_results for c in s["checks"] if c["pass"])
    total_reports = sum(len(s["reports"]) for s in scenario_results)
    max_lat = max(
        (r["latency_cycles"] or 0)
        for s in scenario_results for r in s["reports"]
    )
    all_pass = all(s["all_pass"] for s in scenario_results)
    result["scenarios"] = scenario_results
    result["summary"] = {
        "scenarios": len(scenario_results),
        "reports": total_reports,
        "checks_total": total_checks,
        "checks_passed": passed_checks,
        "checks_failed": total_checks - passed_checks,
        "max_latency_cycles": max_lat,
        "all_pass": all_pass,
    }
    result["sim_stdout"] = "\n".join(sim_stdout)[-4000:]
    result["elapsed_s"] = round(time.time() - started, 3)
    result["ok"] = all_pass
    return result


def vcd_path(sid: str) -> Path:
    return TRACE_DIR / f"{sid}.vcd"
