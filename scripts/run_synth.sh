#!/usr/bin/env bash
# Synthesize torque_tracker with Yosys and verify the netlist has no latches.
#
# Environment overrides:
#   YOSYS  yosys binary (default: yosys on PATH)
#   PYTHON python interpreter (default: python3)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PY="${PYTHON:-python3}"
YOSYS="${YOSYS:-yosys}"

mkdir -p synth/build

echo "==> yosys synth -top torque_tracker"
"$YOSYS" -s synth/torque_tracker.ys 2>&1 | tee synth/build/yosys_cli.log

echo "==> latch / cell check on written JSON netlist"
"$PY" -I scripts/check_latch.py

echo "run_synth.sh: ALL DONE"
