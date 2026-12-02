#!/usr/bin/env bash
#
# Run evaporation.py for every ESA CCI Land Evaporation variable, producing one
# time-averaged GeoTIFF per variable on the common grid. Reads from
# input/evaporation/yearly/<var>, writes to output/evaporation_<area>/.
#
# Usage:
#   ./evaporation.sh --trondelag | --norway [--resolution 100|1000]
#
# All arguments are passed on to evaporation.py, which validates them.
# Continues past failures (e.g. a missing directory, or a variable name that
# doesn't match the NetCDF variable inside its files) and prints a summary of
# anything that didn't succeed, rather than aborting on the first problem.

set -uo pipefail

if [[ $# -eq 0 ]]; then
    echo "Usage: $0 --trondelag | --norway [--resolution 100|1000]" >&2
    exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_SCRIPT="${SCRIPT_DIR}/evaporation.py"
BASE_DIR="input/evaporation/yearly"

VARS=(E Eb Ec Ei Ep Es Et Ew H S SMrz SMs)

FAILED=()
SKIPPED=()

for var in "${VARS[@]}"; do
    dir="${BASE_DIR}/${var}"
    echo "=== ${var}  (${dir}) ==="

    if [[ ! -d "$dir" ]]; then
        echo "  Skipping: directory not found."
        SKIPPED+=("$var")
        echo
        continue
    fi

    if ! uv run "$PYTHON_SCRIPT" "$@" --var "$var"; then
        echo "  !! FAILED for ${var}"
        FAILED+=("$var")
    fi
    echo
done

echo "=== Summary ==="
echo "Succeeded: $(( ${#VARS[@]} - ${#FAILED[@]} - ${#SKIPPED[@]} )) / ${#VARS[@]}"
if [[ ${#SKIPPED[@]} -gt 0 ]]; then
    echo "Skipped (directory not found): ${SKIPPED[*]}"
fi
if [[ ${#FAILED[@]} -gt 0 ]]; then
    echo "Failed: ${FAILED[*]}"
    exit 1
fi
