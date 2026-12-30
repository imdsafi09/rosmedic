#!/bin/bash
# Repair lab cases from a frozen copy of the code, so work can go on meanwhile.
#   lab_repair.sh lab.py|heldout.py [folder with the rosmedic source to test] [ids]
set -e
here=$(cd "$(dirname "$0")/.." && pwd)
snap=$(mktemp -d /root/rm_snap.XXXX)
cp -r "${2:-$here/src}" "$snap/src"
cp -r "$here/tests" "$snap/tests"
cd "$snap"
python3 "tests/ros/$1" repair - --jobs "${JOBS:-2}" --fast ${3:+--only "$3"}
