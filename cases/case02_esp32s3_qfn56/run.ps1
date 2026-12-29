python -m pinseal build-from-ir `
  --ir cases/case02_esp32s3_qfn56/spec_ir.json `
  --out tmp/out_case02 --layers 2 --validate
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
python -m pinseal verify --eprj3 tmp/out_case02
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
