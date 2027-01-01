function Assert-ExitCode([int]$Expected, [string]$Label) {
  $actual = $LASTEXITCODE
  Write-Host "$Label -> ExitCode=$actual (expected=$Expected)"
  if ($actual -ne $Expected) {
    Write-Error "ASSERTION FAILED: $Label expected ExitCode=$Expected, got $actual"
    exit 1
  }
}

Write-Host "=== Fault 1: Missing/Duplicate Pin (expect Exit 2) ==="
python -m pinseal build-from-ir --ir cases/case04_fault_injection/fault_01_missing_dup_pin.json --out tmp/out_fault01
Assert-ExitCode 2 "Fault 1 (V2 missing/duplicate)"

Write-Host "=== Fault 2: Power/Truth Conflict (expect Exit 2) ==="
python -m pinseal build-from-ir --ir cases/case04_fault_injection/fault_02_power_truth_conflict.json --truth cases/case04_fault_injection/fault_02_truth.json --out tmp/out_fault02
Assert-ExitCode 2 "Fault 2 (V3 power/truth conflict)"

Write-Host "=== Fault 3: Solder Bridge < 0.10mm (expect Exit 2) ==="
python -m pinseal build-from-ir --ir cases/case04_fault_injection/fault_03_solder_bridge_violation.json --out tmp/out_fault03
Assert-ExitCode 2 "Fault 3 (V5 solder bridge)"

Write-Host "=== Step 4a: L2 Soft Halt Pause (expect Exit 3) ==="
python -m pinseal build-from-ir --ir cases/case01_stm32g431_lqfp48/spec_ir.json --truth cases/case04_fault_injection/l2_soft_halt_truth.json --out tmp/out_l2_pause --layers 2
Assert-ExitCode 3 "L2 Soft Halt (pending_review.json)"

Write-Host "=== Step 4b: L2 Human Adjudication Resolve (expect Exit 0) ==="
python -m pinseal build-from-ir --ir cases/case01_stm32g431_lqfp48/spec_ir.json --truth cases/case04_fault_injection/l2_soft_halt_truth.json --resolve cases/case04_fault_injection/l2_adjudications.json --out tmp/out_l2_resolved --layers 2
Assert-ExitCode 0 "L2 Resolved Build"

Write-Host "All Case 04 assertions PASSED!"
