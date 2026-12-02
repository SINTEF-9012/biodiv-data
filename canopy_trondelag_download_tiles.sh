#!/bin/bash
#
# Download the ETH canopy height tiles that cover Trøndelag into canopy_tiles/.
# Logs elapsed, remaining and estimated total time after each tile.

fmt() { printf '%dm%02ds' $(($1 / 60)) $(($1 % 60)); }
log() { echo "$(date '+%Y-%m-%d %H:%M:%S') $*"; }

TILES=(N60E006 N60E009 N60E012 N63E006 N63E009 N63E012)
TOTAL=${#TILES[@]}

mkdir -p canopy_tiles
SECONDS=0
done_count=0
for tile in "${TILES[@]}"; do
    fname=ETH_GlobalCanopyHeight_10m_2020_${tile}_Map.tif
    path="https://libdrive.ethz.ch/index.php/s/cO8or7iOe5dT2Rt/download?path=%2F3deg_cogs&files=${fname}"
    log "Downloading ${fname}"
    log "  from ${path}"
    curl --location --output ./canopy_tiles/$fname $path
    done_count=$((done_count + 1))
    est_total=$((SECONDS * TOTAL / done_count))
    log "Tiles: ${done_count}/${TOTAL} done ($((TOTAL - done_count)) remaining)," \
        "elapsed $(fmt $SECONDS), remaining ~$(fmt $((est_total - SECONDS)))," \
        "total ~$(fmt $est_total)"
done
