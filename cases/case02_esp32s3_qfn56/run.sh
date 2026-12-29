#!/usr/bin/env bash
set -euo pipefail
python -m pinseal build-from-ir \
  --ir cases/case02_esp32s3_qfn56/spec_ir.json \
  --out tmp/out_case02 --layers 2 --validate
python -m pinseal verify --eprj3 tmp/out_case02
