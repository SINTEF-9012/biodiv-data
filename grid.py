"""Common EPSG:25833 output grid at 10, 100 or 1000 m, shared by all scripts.

For a given area and resolution, the grid is the area's bounding box in
EPSG:25833, extended outward to whole multiples of the resolution. Every
dataset written for the same area and resolution therefore has the same size,
pixel positions and corners, so the files can be stacked directly.
"""

import argparse
import logging
import math
import time
from dataclasses import dataclass

import geopandas as gpd
import numpy as np
import rasterio
from affine import Affine
from rasterio.enums import Resampling
from rasterio.features import geometry_mask
from rasterio.io import DatasetReader
from rasterio.vrt import WarpedVRT
from rasterio.windows import Window

from progress import format_duration, log_progress

logger = logging.getLogger(__name__)

GRID_CRS = "EPSG:25833"  # ETRS89 / UTM zone 33N, standard for Norway
RESOLUTIONS = (10, 100, 1000)  # metres
DEFAULT_RESOLUTION = 1000
BLOCK_SIZE = 4096  # output pixels per side processed at a time
LOG_INTERVAL = 30.0  # seconds between progress messages


@dataclass(frozen=True)
class Grid:
    """Output grid in ``GRID_CRS``.

    Attributes
    ----------
    transform : affine.Affine
        Transform of the top-left pixel corner.
    width, height : int
        Grid size in pixels.
    resolution : int
        Pixel size in metres.
    """

    transform: Affine
    width: int
    height: int
    resolution: int


def add_resolution_argument(
    parser: argparse.ArgumentParser, allowed: tuple[int, ...] = RESOLUTIONS
) -> None:
    """Add the ``--resolution`` flag (stored as ``args.resolution``).

    Parameters
    ----------
    parser : argparse.ArgumentParser
        Parser to add the flag to.
    allowed : tuple of int, optional
        Resolutions this script accepts, in metres. Default is all of
        ``RESOLUTIONS``; coarse datasets leave out 10 m.
    """
    parser.add_argument(
        "--resolution",
        type=int,
        choices=allowed,
        default=DEFAULT_RESOLUTION,
        help="Output pixel size in metres on the EPSG:25833 grid "
        "(default: %(default)s)",
    )


def make_grid(boundary_wgs84: gpd.GeoDataFrame, resolution: int) -> Grid:
    """Build the output grid covering a boundary.

    Parameters
    ----------
    boundary_wgs84 : geopandas.GeoDataFrame
        Area boundary in EPSG:4326.
    resolution : int
        Pixel size in metres.

    Returns
    -------
    Grid
        Grid whose corners are whole multiples of ``resolution``.
    """
    minx, miny, maxx, maxy = boundary_wgs84.to_crs(GRID_CRS).total_bounds
    x0 = math.floor(minx / resolution) * resolution
    y0 = math.floor(miny / resolution) * resolution
    x1 = math.ceil(maxx / resolution) * resolution
    y1 = math.ceil(maxy / resolution) * resolution
    width = (x1 - x0) // resolution
    height = (y1 - y0) // resolution
    transform = Affine(resolution, 0, x0, 0, -resolution, y1)
    logger.info(
        "Grid: %d m, %d x %d pixels, corners (%d, %d) - (%d, %d)",
        resolution,
        width,
        height,
        x0,
        y0,
        x1,
        y1,
    )
    return Grid(transform, int(width), int(height), resolution)


def warp_to_grid(
    src: DatasetReader,
    out_path: str,
    grid: Grid,
    boundary_wgs84: gpd.GeoDataFrame,
    src_resolution: float,
) -> str:
    """Reproject a raster onto the grid, block by block, and mask the area.

    Uses average resampling when the grid is coarser than the source (so a
    pixel holds the mean of the source pixels inside it) and bilinear
    otherwise. Pixels whose centre is outside the boundary become nodata.
    Works in blocks of ``BLOCK_SIZE`` pixels, so memory use stays bounded.

    Parameters
    ----------
    src : rasterio.io.DatasetReader
        Open single-band source raster with a nodata value, in any CRS.
    out_path : str
        Path of the output GeoTIFF.
    grid : Grid
        Output grid.
    boundary_wgs84 : geopandas.GeoDataFrame
        Area boundary in EPSG:4326.
    src_resolution : float
        Approximate source pixel size in metres, used to pick the resampling.

    Returns
    -------
    str
        ``out_path``.
    """
    resampling = (
        Resampling.average if grid.resolution > src_resolution else Resampling.bilinear
    )
    nodata = src.nodata
    dtype = src.dtypes[0]
    logger.info(
        "Warping to %d m with %s resampling (source ~%g m, nodata %s)",
        grid.resolution,
        resampling.name,
        src_resolution,
        nodata,
    )
    geoms = list(boundary_wgs84.to_crs(GRID_CRS).geometry)
    profile = {
        "driver": "GTiff",
        "crs": GRID_CRS,
        "transform": grid.transform,
        "width": grid.width,
        "height": grid.height,
        "count": 1,
        "dtype": dtype,
        "nodata": nodata,
        "tiled": True,
        "blockxsize": 512,
        "blockysize": 512,
        "compress": "deflate",
        "predictor": 3 if np.dtype(dtype).kind == "f" else 2,
        "BIGTIFF": "IF_SAFER",
    }
    windows = [
        Window(
            col,
            row,
            min(BLOCK_SIZE, grid.width - col),
            min(BLOCK_SIZE, grid.height - row),
        )
        for row in range(0, grid.height, BLOCK_SIZE)
        for col in range(0, grid.width, BLOCK_SIZE)
    ]
    start = time.monotonic()
    last_log = start
    with (
        WarpedVRT(
            src,
            crs=GRID_CRS,
            transform=grid.transform,
            width=grid.width,
            height=grid.height,
            resampling=resampling,
            src_nodata=nodata,
            nodata=nodata,
        ) as vrt,
        rasterio.open(out_path, "w", **profile) as dst,
    ):
        for i, window in enumerate(windows, start=1):
            data = vrt.read(1, window=window)
            outside = geometry_mask(
                geoms,
                out_shape=data.shape,
                transform=rasterio.windows.transform(window, grid.transform),
            )
            data[outside] = nodata
            dst.write(data, 1, window=window)
            now = time.monotonic()
            if now - last_log >= LOG_INTERVAL or i == len(windows):
                log_progress(logger, "Blocks", i, len(windows), start)
                last_log = now
    logger.info("Wrote %s in %s", out_path, format_duration(time.monotonic() - start))
    return out_path
