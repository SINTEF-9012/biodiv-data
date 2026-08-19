#!/usr/bin/env bash
#
# Run evaporation.py for every ESA CCI Land Evaporation variable
# directory, producing one Trøndelag-clipped, time-averaged GeoTIFF per
# variable.
#
# Usage:
#   ./run_all_trondelag.sh [base_dir] [out_dir]
#
#   base_dir  Parent folder containing the per-variable subfolders
#             (default: data/cci-evaporation/yearly)
#   out_dir   Where to write the output GeoTIFFs
#             (default: output/trondelag)
#
# Continues past failures (e.g. a missing directory, or a variable name
# that doesn't match the NetCDF variable inside its files) and prints a
# summary of anything that didn't succeed, rather than aborting the whole
# run on the first problem.

set -uo pipefail

BASE_DIR="${1:-data/cci-evaporation/yearly}"
OUT_DIR="${2:-output/cci-evaporation/trondelag}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_SCRIPT="${SCRIPT_DIR}/evaporation.py"

VARS=(E Eb Ec Ei Ep Es Et Ew H S SMrz SMs)

if [[ ! -f "$PYTHON_SCRIPT" ]]; then
    echo "Error: could not find ${PYTHON_SCRIPT}.py next to this script (looked in ${SCRIPT_DIR})." >&2
    exit 1
fi

mkdir -p "$OUT_DIR"

FAILED=()
SKIPPED=()

for var in "${VARS[@]}"; do
    dir="${BASE_DIR%/}/${var}"
    echo "=== ${var}  (${dir}) ==="

    if [[ ! -d "$dir" ]]; then
        echo "  Skipping: directory not found."
        SKIPPED+=("$var")
        echo
        continue
    fi

    out_path="${OUT_DIR%/}/${var}_trondelag_mean.tif"

    if uv run "$PYTHON_SCRIPT" "$dir" --var "$var" -o "$out_path"; then
        echo "  -> wrote ${out_path}"
    else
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