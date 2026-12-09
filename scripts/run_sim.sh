#!/usr/bin/env bash
# Run the Icarus Verilog simulation suite + independent reference checks
# for both modules: torque_tracker (alarm->bottle) and reject_ctrl.
#
# Environment overrides:
#   PYTHON   python interpreter (default: python3)
#   IVERILOG iverilog binary   (default: iverilog on PATH)
#   VVP      vvp binary        (default: vvp on PATH)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PY="${PYTHON:-python3}"
IVL="${IVERILOG:-iverilog}"
VVP="${VVP:-vvp}"

mkdir -p sim/build/scenarios sim/build/reject_scenarios sim/build/traces

echo "==> [1/6] generate torque_tracker vector scenarios + expected reference"
"$PY" -I sim/gen_scenarios.py

echo "==> [2/6] compile torque_tracker RTL + testbench with Icarus Verilog"
"$IVL" -g2012 -Wall -o sim/build/torque_sim \
  rtl/torque_tracker.v sim/tb_torque_tracker.v

echo "==> [3/6] simulate each torque_tracker scenario (VCD + trace)"
for sid in wrap_tie_late3 continuous_fullrate delayed_streams reset_discard continuous_delayed; do
  case "$sid" in
    wrap_tie_late3)      n=280 ;;
    continuous_fullrate) n=130 ;;
    delayed_streams)    n=190 ;;
    reset_discard)      n=100 ;;
    continuous_delayed) n=170 ;;
    *) echo "unknown scenario $sid" >&2; exit 1 ;;
  esac
  echo "    vvp $sid (N=$n)"
  "$VVP" sim/build/torque_sim \
    +VEC="sim/build/scenarios/${sid}.mem" \
    +TRACE="sim/build/traces/${sid}.txt" \
    +VCD="sim/build/traces/${sid}.vcd" \
    +N="$n"
done

echo "==> [4/6] check torque_tracker traces against the reference model"
"$PY" -I sim/check_traces.py

echo "==> [5/6] reject_ctrl: generate vectors, compile, simulate all scenarios"
"$PY" -I sim/gen_reject_scenarios.py
"$IVL" -g2012 -Wall -o sim/build/reject_sim \
  rtl/reject_ctrl.v sim/tb_reject_ctrl.v
for sid in demo good_flow valve_spacing same_number late_records wrap_reset stall_hold fuzz_a fuzz_b; do
  case "$sid" in
    demo)          n=70 ;;
    good_flow)     n=44 ;;
    valve_spacing) n=44 ;;
    same_number)   n=36 ;;
    late_records)  n=90 ;;
    wrap_reset)    n=290 ;;
    stall_hold)    n=64 ;;
    fuzz_a)        n=400 ;;
    fuzz_b)        n=400 ;;
    *) echo "unknown scenario $sid" >&2; exit 1 ;;
  esac
  echo "    vvp reject:$sid (N=$n)"
  "$VVP" sim/build/reject_sim \
    +VEC="sim/build/reject_scenarios/${sid}.mem" \
    +TRACE="sim/build/traces/reject_${sid}.txt" \
    +VCD="sim/build/traces/reject_${sid}.vcd" \
    +N="$n"
done

echo "==> [6/6] check reject_ctrl traces against the reference model"
"$PY" -I sim/check_reject_traces.py

echo "run_sim.sh: ALL DONE"
