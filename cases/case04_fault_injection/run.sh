#!/usr/bin/env bash
set -u

assert_no_dirty_eda() {
  local dir="$1"
  local label="$2"
  local dirty
  dirty=$(find "$dir" -type f \( -name '*.eprj3' -o -name '*.esch2' -o -name '*.epcb2' -o -name '*.ecfg' \) 2>/dev/null | wc -l)
  if [ "$dirty" -ne 0 ]; then
    echo "ASSERTION FAILED: $label 期望 0 脏 EDA 文件，实际 $dirty" >&2
    exit 1
  fi
  echo "$label -> 0 dirty EDA files OK"
}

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
assert_no_dirty_eda tmp/out_fault01 "Fault 1"
expect_exit 2 "Fault 2 (V3 power/truth conflict)" \
  python -m pinseal build-from-ir --ir cases/case04_fault_injection/fault_02_power_truth_conflict.json --truth cases/case04_fault_injection/fault_02_truth.json --out tmp/out_fault02
assert_no_dirty_eda tmp/out_fault02 "Fault 2"
expect_exit 2 "Fault 3 (V5 solder bridge)" \
  python -m pinseal build-from-ir --ir cases/case04_fault_injection/fault_03_solder_bridge_violation.json --out tmp/out_fault03
assert_no_dirty_eda tmp/out_fault03 "Fault 3"
expect_exit 3 "L2 Soft Halt (pending_review.json)" \
  python -m pinseal build-from-ir --ir cases/case01_stm32g431_lqfp48/spec_ir.json --truth cases/case04_fault_injection/l2_soft_halt_truth.json --out tmp/out_l2_pause --layers 2
assert_no_dirty_eda tmp/out_l2_pause "L2 pause"
expect_exit 0 "L2 Resolved Build" \
  python -m pinseal build-from-ir --ir cases/case01_stm32g431_lqfp48/spec_ir.json --truth cases/case04_fault_injection/l2_soft_halt_truth.json --resolve cases/case04_fault_injection/l2_adjudications.json --out tmp/out_l2_resolved --layers 2

echo "All Case 04 assertions PASSED!"
