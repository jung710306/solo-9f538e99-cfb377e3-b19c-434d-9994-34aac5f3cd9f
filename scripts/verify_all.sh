#!/usr/bin/env bash
# Full pre-delivery verification: Icarus simulation suite + Yosys synthesis.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

bash scripts/run_sim.sh
bash scripts/run_synth.sh

echo
echo "============================================================"
echo " verify_all: simulation + synthesis both completed"
echo "============================================================"
