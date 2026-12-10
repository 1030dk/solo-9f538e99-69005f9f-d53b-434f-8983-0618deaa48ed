#!/usr/bin/env bash
# Thin wrapper around scripts/selfcheck.py so the self-test can be invoked as
#   scripts/selfcheck.sh [--output-dir DIR] [--keep] [--no-build] ...
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
exec python3 "$ROOT/scripts/selfcheck.py" "$@"
