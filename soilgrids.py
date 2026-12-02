#!/usr/bin/env python3
"""
Put SoilGrids layers on the common EPSG:25833 grid for Trøndelag or Norway.

SoilGrids (https://soilgrids.org) publishes its rasters as Cloud-Optimized GeoTIFFs
mosaicked into VRT files under https://files.isric.org/soilgrids/latest/data/.
Rather than downloading the (huge) global rasters, this script opens the remote VRT
via GDAL's /vsicurl/ virtual file system and warps it block by block onto the grid
(see grid.py), so only the tiles covering the chosen area are transferred.
SoilGrids is ~250 m, so 10 m output is not offered. With --native, layers are
only clipped, keeping SoilGrids' own Homolosine projection and 250 m pixels.

Usage examples:
    # Default: mean topsoil pH (0-5 cm) at 1000 m
    uv run soilgrids.py --trondelag

    # Several variables/depths at once, at 100 m
    uv run soilgrids.py --norway --resolution 100 --variable phh2o clay --depth 0-5cm

    # No reprojection: native Homolosine grid, clipped to the area
    uv run soilgrids.py --trondelag --native

SoilGrids variable codes (see https://docs.isric.org/globaldata/soilgrids/SoilGrids_faqs_01.html#sec-faq2):
    bdod   bulk density
    cec    cation exchange capacity
    cfvo   coarse fragments volume
    clay   clay content
    nitrogen
    ocd    organic carbon density
    ocs    organic carbon stock (0-30cm only)
    phh2o  pH in H2O
    sand
    silt
    soc    soil organic carbon

Depths: 0-5cm, 5-15cm, 15-30cm, 30-60cm, 60-100cm, 100-200cm (ocs is 0-30cm only)
Stats:  mean, uncertainty (Q0.05/Q0.5/Q0.95 also exist for some products)
"""

import argparse
import logging
import os
import time

import geopandas as gpd
import rasterio

from boundary import add_area_argument, get_boundary
from grid import Grid, add_resolution_argument, make_grid, resolution_tag, write_output
from paths import output_dir
from progress import log_progress

logger = logging.getLogger(__name__)

# GDAL tuning for faster/more reliable remote COG/VRT reads over /vsicurl/.
os.environ.setdefault("GDAL_DISABLE_READDIR_ON_OPEN", "EMPTY_DIR")
os.environ.setdefault("CPL_VSIL_CURL_ALLOWED_EXTENSIONS", ".tif,.vrt")
os.environ.setdefault("VSI_CACHE", "TRUE")
os.environ.setdefault("VSI_CACHE_SIZE", "200000000")  # ~200MB
os.environ.setdefault("GDAL_HTTP_MULTIPLEX", "YES")
os.environ.setdefault("GDAL_HTTP_VERSION", "2")
# Retry transient network failures (timeouts, dropped connections, server hiccups)
# instead of failing on the first blip - reads over /vsicurl/ can involve hundreds
# of range requests for a county-sized clip.
os.environ.setdefault("GDAL_HTTP_MAX_RETRY", "5")
os.environ.setdefault("GDAL_HTTP_RETRY_DELAY", "2")
os.environ.setdefault("GDAL_HTTP_TIMEOUT", "60")
os.environ.setdefault(
    "CPL_CURL_VERBOSE", "NO"
)  # set to "YES" for very detailed curl debug output

SOILGRIDS_BASE = "https://files.isric.org/soilgrids/latest/data"
SOURCE_RESOLUTION = 250  # metres
MAX_ATTEMPTS = 3


def warp_soilgrids_layer(
    variable: str,
    depth: str,
    stat: str,
    area: str,
    boundary_wgs84: gpd.GeoDataFrame,
    grid: Grid | None,
    tag: str,
    out_dir: str,
) -> str:
    """Warp one remote SoilGrids layer onto the grid and write a GeoTIFF.

    Parameters
    ----------
    variable : str
        SoilGrids variable code, e.g. ``"phh2o"``.
    depth : str
        Depth interval, e.g. ``"0-5cm"``.
    stat : str
        Statistic, e.g. ``"mean"`` or ``"uncertainty"``.
    area : str
        Area key used in the file name, e.g. ``"trondelag"``.
    boundary_wgs84 : geopandas.GeoDataFrame
        Area boundary in EPSG:4326.
    grid : Grid or None
        Output grid, or None to clip without reprojecting.
    tag : str
        Resolution part of the file name, e.g. ``"1000m"`` or ``"native"``.
    out_dir : str
        Output folder; created if missing.

    Returns
    -------
    str
        Path of the written GeoTIFF.

    Raises
    ------
    Exception
        If the remote read fails ``MAX_ATTEMPTS`` times.
    """
    vrt_url = f"{SOILGRIDS_BASE}/{variable}/{variable}_{depth}_{stat}.vrt"
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, f"{variable}_{depth}_{stat}_{area}_{tag}.tif")

    logger.info("Opening remote layer: %s", vrt_url)
    for attempt in range(1, MAX_ATTEMPTS):
        try:
            with rasterio.open(f"/vsicurl/{vrt_url}") as src:
                return write_output(
                    src, out_path, grid, boundary_wgs84, SOURCE_RESOLUTION
                )
        except rasterio.errors.RasterioIOError as exc:
            logger.warning(
                "Attempt %d/%d failed (%s); retrying", attempt, MAX_ATTEMPTS, exc
            )
            time.sleep(3 * attempt)
    # Last attempt: let any error propagate.
    with rasterio.open(f"/vsicurl/{vrt_url}") as src:
        return write_output(src, out_path, grid, boundary_wgs84, SOURCE_RESOLUTION)


def main() -> None:
    """Warp the requested SoilGrids layers onto the grid of the chosen area."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    add_area_argument(parser)
    add_resolution_argument(parser, allowed=(100, 1000))
    parser.add_argument(
        "--variable",
        nargs="+",
        default=["phh2o"],
        help="One or more SoilGrids variable codes",
    )
    parser.add_argument(
        "--depth", nargs="+", default=["0-5cm"], help="One or more depth intervals"
    )
    parser.add_argument(
        "--stat", default="mean", help="Statistic: mean, uncertainty, etc."
    )
    parser.add_argument(
        "--out-dir",
        default=None,
        help="Output directory (default: output/soilgrids_<area>)",
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    out_dir = args.out_dir or output_dir("soilgrids", args.area)
    boundary = get_boundary(args.area)
    grid = None if args.native else make_grid(boundary, args.resolution)

    outputs = []
    total = len(args.variable) * len(args.depth)
    done = 0
    start = time.monotonic()
    for variable in args.variable:
        for depth in args.depth:
            try:
                out_path = warp_soilgrids_layer(
                    variable=variable,
                    depth=depth,
                    stat=args.stat,
                    area=args.area,
                    boundary_wgs84=boundary,
                    grid=grid,
                    tag=resolution_tag(args),
                    out_dir=out_dir,
                )
                outputs.append(out_path)
            except Exception:
                logger.exception("FAILED for %s %s %s", variable, depth, args.stat)
            done += 1
            log_progress(logger, "Layers", done, total, start)

    logger.info("Done. %d file(s) written", len(outputs))
    for p in outputs:
        logger.info("  %s", p)


if __name__ == "__main__":
    main()
