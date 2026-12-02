#!/usr/bin/env bash
#
# Run evaporation.py for every ESA CCI Land Evaporation variable
# directory, producing one area-clipped, time-averaged GeoTIFF per variable.
#
# Usage:
#   ./evaporation.sh --trondelag | --norway [base_dir] [out_dir]
#
#   base_dir  Parent folder containing the per-variable subfolders
#             (default: data/cci-evaporation/yearly)
#   out_dir   Where to write the output GeoTIFFs
#             (default: output/cci-evaporation/<area>)
#
# Continues past failures (e.g. a missing directory, or a variable name
# that doesn't match the NetCDF variable inside its files) and prints a
# summary of anything that didn't succeed, rather than aborting the whole
# run on the first problem.

set -uo pipefail

case "${1:-}" in
    --trondelag | --norway) AREA_FLAG="$1" ;;
    *)
        echo "Usage: $0 --trondelag | --norway [base_dir] [out_dir]" >&2
        exit 1
        ;;
esac
AREA="${AREA_FLAG#--}"

BASE_DIR="${2:-data/cci-evaporation/yearly}"
OUT_DIR="${3:-output/cci-evaporation/${AREA}}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PYTHON_SCRIPT="${SCRIPT_DIR}/evaporation.py"

VARS=(E Eb Ec Ei Ep Es Et Ew H S SMrz SMs)

if [[ ! -f "$PYTHON_SCRIPT" ]]; then
    echo "Error: could not find ${PYTHON_SCRIPT}." >&2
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

    out_path="${OUT_DIR%/}/${var}_${AREA}_mean.tif"

    if uv run "$PYTHON_SCRIPT" "$AREA_FLAG" --input-dir "$dir" --var "$var" -o "$out_path"; then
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