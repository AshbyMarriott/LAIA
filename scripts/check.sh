#!/usr/bin/env bash
# Run every baseline check and compare with scripts/check_baseline.json. See scripts/check.py.
exec "$(dirname "$0")/../.venv/bin/python" "$(dirname "$0")/check.py" "$@"
