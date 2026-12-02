#!/bin/bash
#
# Download the ETH canopy height tiles that cover an area into input/canopy/.
# The tile list comes from canopy_tiles.py (tiles intersecting the boundary).
# Logs elapsed, remaining and estimated total time after each tile.
#
# Usage:
#   ./canopy_download_tiles.sh --trondelag
#   ./canopy_download_tiles.sh --norway

fmt() { printf '%dm%02ds' $(($1 / 60)) $(($1 % 60)); }
log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*"; }

case "${1:-}" in
    --trondelag | --norway) AREA_FLAG="$1" ;;
    *)
        echo "Usage: $0 --trondelag | --norway" >&2
        exit 1
        ;;
esac

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
tile_list=$(uv run "${SCRIPT_DIR}/canopy_tiles.py" "$AREA_FLAG") || exit 1
TILES=($tile_list)
TOTAL=${#TILES[@]}
log "${TOTAL} tile(s) to download for ${AREA_FLAG#--}"

TILE_DIR=input/canopy
mkdir -p "$TILE_DIR"
SECONDS=0
done_count=0
FAILED=()
for tile in "${TILES[@]}"; do
    fname=ETH_GlobalCanopyHeight_10m_2020_${tile}_Map.tif
    path="https://libdrive.ethz.ch/index.php/s/cO8or7iOe5dT2Rt/download?path=%2F3deg_cogs&files=${fname}"
    log "Downloading ${fname}"
    log "  from ${path}"
    if ! curl --fail --location --output "${TILE_DIR}/${fname}" "$path"; then
        log "  !! FAILED ${fname}"
        rm -f "${TILE_DIR}/${fname}"
        FAILED+=("$tile")
    fi
    done_count=$((done_count + 1))
    est_total=$((SECONDS * TOTAL / done_count))
    log "Tiles: ${done_count}/${TOTAL} done ($((TOTAL - done_count)) remaining)," \
        "elapsed $(fmt $SECONDS), remaining ~$(fmt $((est_total - SECONDS)))," \
        "total ~$(fmt $est_total)"
done

if [[ ${#FAILED[@]} -gt 0 ]]; then
    log "Failed: ${FAILED[*]}"
    exit 1
fi
