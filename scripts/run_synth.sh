#!/usr/bin/env bash
# Synthesize torque_tracker and reject_ctrl with Yosys and verify the
# netlists contain no latch cells.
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

echo "==> yosys synth -top reject_ctrl"
"$YOSYS" -s synth/reject_ctrl.ys 2>&1 | tee -a synth/build/yosys_cli.log

echo "==> latch / cell check on written JSON netlists"
"$PY" -I scripts/check_latch.py

echo "run_synth.sh: ALL DONE"
