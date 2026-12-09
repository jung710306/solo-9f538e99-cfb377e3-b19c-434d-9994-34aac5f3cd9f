#!/usr/bin/env bash
# Run the Icarus Verilog simulation suite + independent reference checks.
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

mkdir -p sim/build/scenarios sim/build/traces

echo "==> [1/4] generate vector scenarios + expected reference"
"$PY" -I sim/gen_scenarios.py

echo "==> [2/4] compile RTL + testbench with Icarus Verilog"
"$IVL" -g2012 -Wall -o sim/build/torque_sim \
  rtl/torque_tracker.v sim/tb_torque_tracker.v

echo "==> [3/4] simulate each scenario (VCD + trace)"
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

echo "==> [4/4] check measured traces against the reference model"
"$PY" -I sim/check_traces.py

echo "run_sim.sh: ALL DONE"
