#!/usr/bin/env python3
"""
Put local ETH Global Canopy Height (10m, 2020) tiles on the common grid.

Use this once the tiles covering the area are in ``input/canopy/`` (see
canopy_download_tiles.sh). The tiles are indexed in a small GDAL VRT in
``work/canopy/`` and warped block by block onto the EPSG:25833 grid (see
grid.py), so memory use stays bounded even for mainland Norway at 10 m.
Coarser grids hold the mean canopy height of each pixel. With --native, the
mosaic is only clipped, keeping the tiles' EPSG:4326 grid (1/12000 degree).

Usage:
    uv run canopy_local.py --trondelag
    uv run canopy_local.py --norway --resolution 100
    uv run canopy_local.py --trondelag --native
"""

import argparse
import glob
import logging
import os
from xml.sax.saxutils import escape

import numpy as np
import rasterio

from boundary import add_area_argument, get_boundary
from grid import add_resolution_argument, make_grid, resolution_tag, write_output
from paths import input_dir, output_dir, work_dir

logger = logging.getLogger(__name__)

SOURCE_RESOLUTION = 10  # metres

# Accept the usual raster tile extensions
TILE_GLOB_PATTERNS = ("*.tif", "*.tiff", "*.TIF", "*.TIFF")

# NumPy dtype name -> GDAL VRT data type
GDAL_TYPES = {
    "uint8": "Byte",
    "int16": "Int16",
    "uint16": "UInt16",
    "int32": "Int32",
    "float32": "Float32",
}


def find_tiles(folder: str) -> list[str]:
    """Find GeoTIFF tiles in a folder.

    Parameters
    ----------
    folder : str
        Folder holding the downloaded tiles.

    Returns
    -------
    list of str
        Sorted, de-duplicated paths ending in ``.tif`` or ``.tiff`` (any case).

    Raises
    ------
    RuntimeError
        If no tile is found.
    """
    tiles = []
    for pattern in TILE_GLOB_PATTERNS:
        tiles.extend(glob.glob(os.path.join(folder, pattern)))
    tiles = sorted(set(tiles))
    if not tiles:
        raise RuntimeError(
            f"No .tif/.tiff files found in {folder!r}. "
            "Check the path and that the tiles have been downloaded there."
        )
    return tiles


def build_tile_vrt(tile_paths: list[str], vrt_path: str) -> str:
    """Write a GDAL VRT that mosaics tiles sharing one CRS and pixel grid.

    Parameters
    ----------
    tile_paths : list of str
        Paths of the tiles. They must share CRS, resolution, data type and
        nodata, and sit on a common pixel grid (true for the ETH tiles).
    vrt_path : str
        Path of the VRT to write.

    Returns
    -------
    str
        ``vrt_path``.

    Raises
    ------
    ValueError
        If the tiles don't share CRS, resolution, data type or nodata.
    """
    tiles = []
    for path in tile_paths:
        with rasterio.open(path) as src:
            tiles.append(
                {
                    "path": os.path.abspath(path),
                    "bounds": src.bounds,
                    "width": src.width,
                    "height": src.height,
                    "key": (src.res, src.crs, src.dtypes[0], src.nodata),
                }
            )
    (resx, resy), crs, dtype, nodata = tiles[0]["key"]
    for tile in tiles[1:]:
        if tile["key"] != tiles[0]["key"]:
            raise ValueError(f"Tile {tile['path']} differs from {tiles[0]['path']}")

    left = min(t["bounds"].left for t in tiles)
    top = max(t["bounds"].top for t in tiles)
    right = max(t["bounds"].right for t in tiles)
    bottom = min(t["bounds"].bottom for t in tiles)
    width = round((right - left) / resx)
    height = round((top - bottom) / resy)

    sources = []
    for t in tiles:
        xoff = round((t["bounds"].left - left) / resx)
        yoff = round((top - t["bounds"].top) / resy)
        w, h = t["width"], t["height"]
        sources.append(
            "    <SimpleSource>\n"
            f'      <SourceFilename relativeToVRT="0">{escape(t["path"])}'
            "</SourceFilename>\n"
            "      <SourceBand>1</SourceBand>\n"
            f'      <SrcRect xOff="0" yOff="0" xSize="{w}" ySize="{h}"/>\n'
            f'      <DstRect xOff="{xoff}" yOff="{yoff}" xSize="{w}" ySize="{h}"/>\n'
            "    </SimpleSource>\n"
        )
    gdal_type = GDAL_TYPES[np.dtype(dtype).name]
    xml = (
        f'<VRTDataset rasterXSize="{width}" rasterYSize="{height}">\n'
        f"  <SRS>{escape(crs.to_wkt())}</SRS>\n"
        f"  <GeoTransform>{left!r}, {resx!r}, 0, {top!r}, 0, {-resy!r}</GeoTransform>\n"
        f'  <VRTRasterBand dataType="{gdal_type}" band="1">\n'
        f"    <NoDataValue>{nodata}</NoDataValue>\n"
        + "".join(sources)
        + "  </VRTRasterBand>\n</VRTDataset>\n"
    )
    with open(vrt_path, "w") as f:
        f.write(xml)
    logger.info(
        "Wrote tile index %s (%d tiles, %d x %d pixels)",
        vrt_path,
        len(tiles),
        width,
        height,
    )
    return vrt_path


def main() -> None:
    """Warp local canopy height tiles onto the grid of the chosen area."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    add_area_argument(parser)
    add_resolution_argument(parser)
    parser.add_argument(
        "--tile-dir",
        default=input_dir("canopy"),
        help="Folder containing the downloaded canopy height GeoTIFF tiles "
        "(default: %(default)s)",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        help="Output GeoTIFF path "
        "(default: output/canopy_<area>/canopy_height_<area>_<res>m|native.tif)",
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    output = args.output or os.path.join(
        output_dir("canopy", args.area),
        f"canopy_height_{args.area}_{resolution_tag(args)}.tif",
    )
    out_dir = os.path.dirname(output)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    os.makedirs(work_dir("canopy"), exist_ok=True)

    logger.info("Looking for tiles in %r", args.tile_dir)
    tile_paths = find_tiles(args.tile_dir)
    logger.info("Found %d tile(s)", len(tile_paths))
    vrt_path = build_tile_vrt(
        tile_paths, os.path.join(work_dir("canopy"), "canopy_tiles.vrt")
    )

    boundary = get_boundary(args.area)
    grid = None if args.native else make_grid(boundary, args.resolution)
    with rasterio.open(vrt_path) as src:
        write_output(src, output, grid, boundary, SOURCE_RESOLUTION)

    logger.info("Done. Wrote %s", output)


if __name__ == "__main__":
    main()
