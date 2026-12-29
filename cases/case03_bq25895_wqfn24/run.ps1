python -m pinseal build-from-ir `
  --ir cases/case03_bq25895_wqfn24/spec_ir.json `
  --out tmp/out_case03 --layers 2 --validate
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
python -m pinseal verify --eprj3 tmp/out_case03
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
