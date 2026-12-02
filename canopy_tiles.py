#!/usr/bin/env python3
"""
Print the ETH canopy height tiles that cover an area, one name per line.

Tiles are 3x3 degrees, named after their south-west corner (``N63E009`` covers
63-66N, 9-12E). Only tiles that intersect the area's boundary are listed, so
open-ocean tiles are skipped. Log messages go to stderr; stdout holds only the
tile names, for use by ``canopy_download_tiles.sh``.

Usage:
    uv run canopy_tiles.py --trondelag
"""

import argparse
import logging
import math

import geopandas as gpd
from shapely.geometry import box

from boundary import add_area_argument, get_boundary

logger = logging.getLogger(__name__)

TILE_SIZE = 3  # degrees


def tile_name(lat: int, lon: int) -> str:
    """Name a tile after its south-west corner.

    Parameters
    ----------
    lat, lon : int
        Latitude and longitude of the south-west corner in degrees.

    Returns
    -------
    str
        For example ``"N63E009"``.
    """
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    return f"{ns}{abs(lat):02d}{ew}{abs(lon):03d}"


def tiles_for_boundary(boundary: gpd.GeoDataFrame) -> list[str]:
    """List the tiles that intersect a boundary.

    Parameters
    ----------
    boundary : geopandas.GeoDataFrame
        One-row boundary in EPSG:4326.

    Returns
    -------
    list of str
        Tile names, sorted south to north, then west to east.
    """
    geom = boundary.geometry.iloc[0]
    minx, miny, maxx, maxy = geom.bounds
    lat0 = math.floor(miny / TILE_SIZE) * TILE_SIZE
    lon0 = math.floor(minx / TILE_SIZE) * TILE_SIZE
    tiles = []
    for lat in range(lat0, math.ceil(maxy), TILE_SIZE):
        for lon in range(lon0, math.ceil(maxx), TILE_SIZE):
            if geom.intersects(box(lon, lat, lon + TILE_SIZE, lat + TILE_SIZE)):
                tiles.append(tile_name(lat, lon))
    return tiles


def main() -> None:
    """Print the tiles covering the chosen area."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    add_area_argument(parser)
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    tiles = tiles_for_boundary(get_boundary(args.area))
    logger.info("%d tile(s) cover %s", len(tiles), args.area)
    for tile in tiles:
        print(tile)


if __name__ == "__main__":
    main()
