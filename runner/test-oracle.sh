#!/bin/sh
# Regression tests for the contract oracle. Every candidate they run is trusted, hand-written test code.
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
exec python3 -I "$root/test-run-contract.py"
