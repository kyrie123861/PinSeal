python -m pinseal build-from-ir `
  --ir cases/case01_stm32g431_lqfp48/spec_ir.json `
  --truth cases/case01_stm32g431_lqfp48/ground_truth_pins.json `
  --out tmp/out_case01 --layers 2 --validate
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
python -m pinseal verify --eprj3 tmp/out_case01
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
