#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
python -m pip check
for suite in foundation wp01 wp02 wp03 wp05; do
  log=$(python -m unittest discover -s "tests/v2/$suite" -v 2>&1) || { echo "$log"; exit 1; }
  echo "$log"
  if grep -Eq '^Ran 0 tests|^OK .*skipped=' <<< "$log"; then exit 1; fi
done
python -m tests.v2.foundation.sumo_smoke
cd frontend
npm test
npm run build
