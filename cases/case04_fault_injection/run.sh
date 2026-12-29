#!/usr/bin/env bash
set -u

expect_exit() {
  local expected="$1"
  local label="$2"
  shift 2
  "$@"
  local actual=$?
  echo "$label -> ExitCode=$actual (expected=$expected)"
  if [ "$actual" -ne "$expected" ]; then
    echo "ASSERTION FAILED: $label expected ExitCode=$expected, got $actual" >&2
    exit 1
  fi
}

expect_exit 2 "Fault 1 (V2 missing/duplicate)" \
  python -m pinseal build-from-ir --ir cases/case04_fault_injection/fault_01_missing_dup_pin.json --out tmp/out_fault01
expect_exit 2 "Fault 2 (V3 power/truth conflict)" \
  python -m pinseal build-from-ir --ir cases/case04_fault_injection/fault_02_power_truth_conflict.json --truth cases/case04_fault_injection/fault_02_truth.json --out tmp/out_fault02
expect_exit 2 "Fault 3 (V5 solder bridge)" \
  python -m pinseal build-from-ir --ir cases/case04_fault_injection/fault_03_solder_bridge_violation.json --out tmp/out_fault03
expect_exit 3 "L2 Soft Halt (pending_review.json)" \
  python -m pinseal build-from-ir --ir cases/case01_stm32g431_lqfp48/spec_ir.json --truth cases/case04_fault_injection/l2_soft_halt_truth.json --out tmp/out_l2_pause
expect_exit 0 "L2 Resolved Build" \
  python -m pinseal build-from-ir --ir cases/case01_stm32g431_lqfp48/spec_ir.json --truth cases/case04_fault_injection/l2_soft_halt_truth.json --resolve cases/case04_fault_injection/l2_adjudications.json --out tmp/out_l2_resolved --layers 2

echo "All Case 04 assertions PASSED!"
