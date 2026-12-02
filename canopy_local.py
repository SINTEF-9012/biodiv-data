#!/usr/bin/env python3
"""
Mosaic local ETH Global Canopy Height (10m, 2020) tiles and clip to an area.

Use this once you've manually downloaded the individual COG tiles you need
(e.g. from the libdrive share) into a folder — this script does everything
else locally: mosaic -> clip -> reproject. No repeated remote range-requests,
so none of the rate-limiting/slowness from the VRT approach applies.

Usage:
    uv run canopy_local.py --trondelag
    uv run canopy_local.py --norway --tile-dir input/canopy -o canopy_norway.tif
"""

import argparse
import glob
import logging
import os

import geopandas as gpd
import rasterio
from rasterio.mask import mask
from rasterio.merge import merge
from rasterio.warp import Resampling, calculate_default_transform, reproject

from boundary import AREAS, add_area_argument, get_boundary
from paths import input_dir, output_dir, work_dir
from progress import heartbeat

logger = logging.getLogger(__name__)

OUTPUT_CRS = "EPSG:25833"  # ETRS89 / UTM zone 33N — Norway standard

# Accept the usual raster tile extensions
TILE_GLOB_PATTERNS = ("*.tif", "*.tiff", "*.TIF", "*.TIFF")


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


def mosaic_tiles_to_file(
    tile_paths: list[str],
    bounds_native: tuple[float, float, float, float],
    tmp_mosaic_path: str,
) -> str:
    """Merge local tiles within a bounding box and write the result to disk.

    Writing via ``merge(dst_path=...)`` makes rasterio do a windowed read per
    source tile instead of loading each full tile into memory, which matters
    since the tiles are large.

    Parameters
    ----------
    tile_paths : list of str
        Paths of the tiles to merge.
    bounds_native : tuple of float
        ``(minx, miny, maxx, maxy)`` in the tiles' own CRS.
    tmp_mosaic_path : str
        Path of the mosaic GeoTIFF to write.

    Returns
    -------
    str
        ``tmp_mosaic_path``.
    """
    srcs = [rasterio.open(p) for p in tile_paths]
    try:
        merge(
            srcs,
            bounds=bounds_native,
            dst_path=tmp_mosaic_path,
            dst_kwds={"compress": "deflate", "predictor": 2},
        )
    finally:
        for s in srcs:
            s.close()
    return tmp_mosaic_path


def clip_and_reproject(
    tmp_mosaic_path: str,
    boundary_native: gpd.GeoDataFrame,
    out_path: str,
    tmp_dir: str,
) -> str:
    """Clip the mosaic to the boundary and reproject it to ``OUTPUT_CRS``.

    Parameters
    ----------
    tmp_mosaic_path : str
        Path of the mosaic GeoTIFF.
    boundary_native : geopandas.GeoDataFrame
        Area boundary in the mosaic's CRS.
    out_path : str
        Path of the output GeoTIFF.
    tmp_dir : str
        Folder for the temporary GeoTIFF; created if missing.

    Returns
    -------
    str
        ``out_path``.
    """
    geoms = [boundary_native.geometry.iloc[0].__geo_interface__]

    os.makedirs(tmp_dir, exist_ok=True)
    name = os.path.basename(out_path).removesuffix(".tif")
    tmp_clipped_path = os.path.join(tmp_dir, f"{name}_clipped_tmp.tif")
    with rasterio.open(tmp_mosaic_path) as src:
        clipped, clipped_transform = mask(
            src, geoms, crop=True, filled=True, nodata=src.nodata
        )
        clipped_meta = src.meta.copy()
        clipped_meta.update(
            {
                "height": clipped.shape[1],
                "width": clipped.shape[2],
                "transform": clipped_transform,
            }
        )
    with rasterio.open(tmp_clipped_path, "w", **clipped_meta) as dst:
        dst.write(clipped)

    # Reproject the clipped result to the target CRS
    with rasterio.open(tmp_clipped_path) as tmp_src:
        transform, width, height = calculate_default_transform(
            tmp_src.crs, OUTPUT_CRS, tmp_src.width, tmp_src.height, *tmp_src.bounds
        )
        out_meta = tmp_src.meta.copy()
        out_meta.update(
            {
                "crs": OUTPUT_CRS,
                "transform": transform,
                "width": width,
                "height": height,
                "compress": "deflate",
                "predictor": 2,
            }
        )
        with rasterio.open(out_path, "w", **out_meta) as dst:
            for band_idx in range(1, tmp_src.count + 1):
                reproject(
                    source=rasterio.band(tmp_src, band_idx),
                    destination=rasterio.band(dst, band_idx),
                    src_transform=tmp_src.transform,
                    src_crs=tmp_src.crs,
                    dst_transform=transform,
                    dst_crs=OUTPUT_CRS,
                    resampling=Resampling.bilinear,
                )

    os.remove(tmp_clipped_path)
    return out_path


def main() -> None:
    """Mosaic local canopy height tiles, clip to an area and reproject."""
    parser = argparse.ArgumentParser(description=__doc__)
    add_area_argument(parser)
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
        "(default: output/canopy_<area>/canopy_height_<area>_10m.tif)",
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    output = args.output or os.path.join(
        output_dir("canopy", args.area), f"canopy_height_{args.area}_10m.tif"
    )
    tmp_dir = work_dir("canopy")
    os.makedirs(tmp_dir, exist_ok=True)
    out_dir = os.path.dirname(output)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    logger.info("Looking for tiles in %r", args.tile_dir)
    tile_paths = find_tiles(args.tile_dir)
    logger.info("Found %d tile(s)", len(tile_paths))
    for p in tile_paths:
        logger.info("  %s", p)

    boundary = get_boundary(args.area)

    with rasterio.open(tile_paths[0]) as first_tile:
        tile_crs = first_tile.crs
    boundary_native = boundary.to_crs(tile_crs)
    bounds_native = tuple(boundary_native.total_bounds)  # (minx, miny, maxx, maxy)

    name = os.path.basename(output).removesuffix(".tif")
    tmp_mosaic_path = os.path.join(tmp_dir, f"{name}_mosaic_tmp.tif")
    logger.info("Mosaicking tiles to the area's bounding box (streamed to disk)")
    with heartbeat(logger, "Mosaic"):
        mosaic_tiles_to_file(tile_paths, bounds_native, tmp_mosaic_path)

    logger.info("Clipping to %s and reprojecting to %s", AREAS[args.area], OUTPUT_CRS)
    with heartbeat(logger, "Clip + reproject"):
        result_path = clip_and_reproject(
            tmp_mosaic_path, boundary_native, output, tmp_dir
        )
    os.remove(tmp_mosaic_path)

    logger.info("Done. Wrote %s", result_path)


if __name__ == "__main__":
    main()
