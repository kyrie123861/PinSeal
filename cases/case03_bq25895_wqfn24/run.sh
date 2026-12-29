#!/usr/bin/env bash
set -euo pipefail
python -m pinseal build-from-ir \
  --ir cases/case03_bq25895_wqfn24/spec_ir.json \
  --out tmp/out_case03 --layers 2 --validate
python -m pinseal verify --eprj3 tmp/out_case03
