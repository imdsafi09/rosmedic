#!/bin/bash
# Run the unit tests from a copy on the Linux disk: test_wsl.sh [pytest arguments]
here=$(cd "$(dirname "$0")/.." && pwd); snap=$(mktemp -d /tmp/rm_unit.XXXX)
cp -r "$here/src" "$here/tests" "$here/pyproject.toml" "$snap/"; cd "$snap" && python3 -m pytest -q -p no:cacheprovider "$@"; code=$?; rm -rf "$snap"; exit $code
