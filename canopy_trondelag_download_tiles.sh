#!/bin/bash
mkdir -p canopy_tiles
for tile in N60E006 N60E009 N60E012 N63E006 N63E009 N63E012; do
# for tile in N60E006; do
    fname=ETH_GlobalCanopyHeight_10m_2020_${tile}_Map.tif
    path="https://libdrive.ethz.ch/index.php/s/cO8or7iOe5dT2Rt/download?path=%2F3deg_cogs&files=${fname}"
    echo $path
    # wget --directory-prefix --output-document ./canopy_tiles/$fname $path
    curl --location --output ./canopy_tiles/$fname $path
done
