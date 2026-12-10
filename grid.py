"""Common EPSG:25833 output grid at 10, 100 or 1000 m, shared by all scripts.

For a given area and resolution, the grid is the area's bounding box in
EPSG:25833, extended outward to whole multiples of the resolution. Every
dataset written for the same area and resolution therefore has the same size,
pixel positions and corners, so the files can be stacked directly.

With ``--native`` instead, a source is only clipped to the area, keeping its
own CRS and pixel grid without any resampling.
"""

import argparse
import logging
import math
import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import geopandas as gpd
import numpy as np
import rasterio
import rasterio.shutil
from affine import Affine
from rasterio.enums import Resampling
from rasterio.features import geometry_mask
from rasterio.io import DatasetReader, DatasetWriter
from rasterio.vrt import WarpedVRT
from rasterio.windows import Window, from_bounds

from progress import format_duration, log_progress

logger = logging.getLogger(__name__)

GRID_CRS = "EPSG:25833"  # ETRS89 / UTM zone 33N, standard for Norway
RESOLUTIONS = (10, 100, 1000)  # metres
DEFAULT_RESOLUTION = 1000
BLOCK_SIZE = 4096  # output pixels per side processed at a time
LOG_INTERVAL = 30.0  # seconds between progress messages
# Outputs are Cloud Optimized GeoTIFFs (GDAL COG driver): tiled, with internal
# overviews (average resampling, down to one block) and band statistics, laid
# out so a client can read parts of them over HTTP (S3, STAC).
COG_OPTIONS = {
    "COMPRESS": "DEFLATE",
    "PREDICTOR": "YES",  # 2 for integers, 3 for floats
    "BLOCKSIZE": 512,
    "INTERLEAVE": "BAND",
    "OVERVIEW_RESAMPLING": "AVERAGE",
    "STATISTICS": "YES",
    "BIGTIFF": "IF_SAFER",
}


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
    """Add ``--resolution`` and the mutually exclusive ``--native`` flag.

    The values are stored as ``args.resolution`` (int) and ``args.native``
    (bool).

    Parameters
    ----------
    parser : argparse.ArgumentParser
        Parser to add the flags to.
    allowed : tuple of int, optional
        Resolutions this script accepts, in metres. Default is all of
        ``RESOLUTIONS``; coarse datasets leave out 10 m.
    """
    group = parser.add_mutually_exclusive_group()
    group.add_argument(
        "--resolution",
        type=int,
        choices=allowed,
        default=DEFAULT_RESOLUTION,
        help="Output pixel size in metres on the EPSG:25833 grid "
        "(default: %(default)s)",
    )
    group.add_argument(
        "--native",
        action="store_true",
        help="Don't reproject: clip to the area in the source's own CRS and grid",
    )


def resolution_tag(args: argparse.Namespace) -> str:
    """Return the resolution part of output file names.

    Parameters
    ----------
    args : argparse.Namespace
        Parsed arguments with ``resolution`` and ``native``.

    Returns
    -------
    str
        ``"native"`` with ``--native``, otherwise e.g. ``"1000m"``.
    """
    return "native" if args.native else f"{args.resolution}m"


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


def geotiff_profile(
    crs: object, transform: Affine, width: int, height: int, dtype: str, nodata: float
) -> dict[str, object]:
    """Return the GeoTIFF profile used for all outputs.

    Parameters
    ----------
    crs : object
        Output CRS (anything rasterio accepts).
    transform : affine.Affine
        Output transform.
    width, height : int
        Output size in pixels.
    dtype : str
        Output data type.
    nodata : float
        Nodata value.

    Returns
    -------
    dict
        Keyword arguments for ``rasterio.open(..., "w")`` or
        :func:`open_output`.
    """
    return {
        "driver": "GTiff",
        "crs": crs,
        "transform": transform,
        "width": width,
        "height": height,
        "count": 1,
        "dtype": dtype,
        "nodata": nodata,
        "tiled": True,
        "blockxsize": 512,
        "blockysize": 512,
        # One band per block: reading a band of a multi-band output (e.g. in
        # QGIS) then decompresses only that band, not all of them (~100x
        # faster for 128 bands, ~3% larger). No effect on single-band files.
        "interleave": "band",
        "compress": "deflate",
        "predictor": 3 if np.dtype(dtype).kind == "f" else 2,
        "BIGTIFF": "IF_SAFER",
    }


@contextmanager
def open_output(path: str, profile: dict[str, object]) -> Iterator[DatasetWriter]:
    """Open an output for writing; it becomes a Cloud Optimized GeoTIFF on close.

    The data goes to a temporary GeoTIFF next to ``path`` (written with
    ``profile``, e.g. from :func:`geotiff_profile`), which is then copied
    with the COG driver (``COG_OPTIONS``) and renamed to ``path``. Tags and
    band descriptions are kept. A killed job therefore never leaves a partial
    file at ``path``. Converting a large output (10 m) can take minutes; the
    elapsed time is logged meanwhile.

    Parameters
    ----------
    path : str
        Final output path.
    profile : dict
        Keyword arguments for ``rasterio.open(..., "w")``.

    Yields
    ------
    rasterio.io.DatasetWriter
        The temporary dataset to write to.
    """
    base = os.path.splitext(path)[0]
    tmp, tmp_cog = f"{base}.tmp.tif", f"{base}.cog.tmp.tif"
    try:
        with rasterio.open(tmp, "w", **profile) as dst:
            yield dst
        _copy_cog(tmp, tmp_cog)
        os.replace(tmp_cog, path)
    finally:
        for f in (tmp, tmp_cog):
            if os.path.exists(f):
                os.remove(f)


def _copy_cog(src: str, dst: str) -> None:
    """Copy a GeoTIFF to a COG, logging the elapsed time while it runs."""
    start = time.monotonic()
    done = threading.Event()

    def report() -> None:
        while not done.wait(LOG_INTERVAL):
            logger.info(
                "Converting to COG: elapsed %s (no estimate of the remaining time)",
                format_duration(time.monotonic() - start),
            )

    reporter = threading.Thread(target=report, daemon=True)
    reporter.start()
    try:
        rasterio.shutil.copy(src, dst, driver="COG", **COG_OPTIONS)
    finally:
        done.set()
        reporter.join()
    logger.info("Converted to COG in %s", format_duration(time.monotonic() - start))


def _copy_masked_blocks(
    reader: DatasetReader | WarpedVRT,
    dst: DatasetReader,
    geoms: list[object],
    offset: tuple[int, int] = (0, 0),
    boundless: bool = False,
) -> None:
    """Copy a reader into an open output block by block, masking the area.

    Parameters
    ----------
    reader : rasterio.io.DatasetReader or rasterio.vrt.WarpedVRT
        Source to read; its window at ``offset`` lines up with ``dst``.
    dst : rasterio.io.DatasetWriter
        Open output; its size, transform and nodata drive the copy.
    geoms : list of shapely geometries
        Area boundary in the output CRS; pixels whose centre is outside
        become nodata.
    offset : tuple of int, optional
        ``(col, row)`` of the output's top-left pixel in ``reader``.
    boundless : bool, optional
        Allow windows that extend past ``reader`` (filled with nodata). Needed
        for native clipping; a WarpedVRT does not support it. Default False.
    """
    windows = [
        Window(
            col,
            row,
            min(BLOCK_SIZE, dst.width - col),
            min(BLOCK_SIZE, dst.height - row),
        )
        for row in range(0, dst.height, BLOCK_SIZE)
        for col in range(0, dst.width, BLOCK_SIZE)
    ]
    start = time.monotonic()
    last_log = start
    for i, window in enumerate(windows, start=1):
        src_window = Window(
            window.col_off + offset[0],
            window.row_off + offset[1],
            window.width,
            window.height,
        )
        if boundless:
            data = reader.read(
                1, window=src_window, boundless=True, fill_value=dst.nodata
            )
        else:
            data = reader.read(1, window=src_window)
        outside = geometry_mask(
            geoms,
            out_shape=data.shape,
            transform=rasterio.windows.transform(window, dst.transform),
        )
        data[outside] = dst.nodata
        dst.write(data, 1, window=window)
        now = time.monotonic()
        if now - last_log >= LOG_INTERVAL or i == len(windows):
            log_progress(logger, "Blocks", i, len(windows), start)
            last_log = now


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
    logger.info(
        "Warping to %d m with %s resampling (source ~%g m, nodata %s)",
        grid.resolution,
        resampling.name,
        src_resolution,
        nodata,
    )
    start = time.monotonic()
    profile = geotiff_profile(
        GRID_CRS, grid.transform, grid.width, grid.height, src.dtypes[0], nodata
    )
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
        open_output(out_path, profile) as dst,
    ):
        geoms = list(boundary_wgs84.to_crs(GRID_CRS).geometry)
        _copy_masked_blocks(vrt, dst, geoms)
    logger.info("Wrote %s in %s", out_path, format_duration(time.monotonic() - start))
    return out_path


def clip_native(
    src: DatasetReader, out_path: str, boundary_wgs84: gpd.GeoDataFrame
) -> str:
    """Clip a raster to the area without reprojecting or resampling.

    The output keeps the source's CRS, resolution and pixel positions, cropped
    to the boundary's bounding box. Pixels whose centre is outside the boundary
    become nodata. Works in blocks of ``BLOCK_SIZE`` pixels.

    Parameters
    ----------
    src : rasterio.io.DatasetReader
        Open single-band source raster with a nodata value, in any CRS.
    out_path : str
        Path of the output GeoTIFF.
    boundary_wgs84 : geopandas.GeoDataFrame
        Area boundary in EPSG:4326.

    Returns
    -------
    str
        ``out_path``.
    """
    boundary = boundary_wgs84.to_crs(src.crs)
    window = (
        from_bounds(*boundary.total_bounds, transform=src.transform)
        .round_offsets(op="floor")
        .round_lengths(op="ceil")
    )
    col, row = int(window.col_off), int(window.row_off)
    width, height = int(window.width) + 1, int(window.height) + 1
    transform = rasterio.windows.transform(window, src.transform)
    logger.info(
        "Clipping without reprojection: %s, %d x %d pixels at %s (nodata %s)",
        src.crs.to_string(),
        width,
        height,
        tuple(round(r, 8) for r in src.res),
        src.nodata,
    )
    start = time.monotonic()
    profile = geotiff_profile(
        src.crs, transform, width, height, src.dtypes[0], src.nodata
    )
    with open_output(out_path, profile) as dst:
        _copy_masked_blocks(
            src, dst, list(boundary.geometry), offset=(col, row), boundless=True
        )
    logger.info("Wrote %s in %s", out_path, format_duration(time.monotonic() - start))
    return out_path


def write_output(
    src: DatasetReader,
    out_path: str,
    grid: Grid | None,
    boundary_wgs84: gpd.GeoDataFrame,
    src_resolution: float,
) -> str:
    """Warp onto the grid, or clip natively when ``grid`` is None.

    Parameters
    ----------
    src : rasterio.io.DatasetReader
        Open single-band source raster with a nodata value.
    out_path : str
        Path of the output GeoTIFF.
    grid : Grid or None
        Output grid, or None for ``--native``.
    boundary_wgs84 : geopandas.GeoDataFrame
        Area boundary in EPSG:4326.
    src_resolution : float
        Approximate source pixel size in metres (ignored when native).

    Returns
    -------
    str
        ``out_path``.
    """
    if grid is None:
        return clip_native(src, out_path, boundary_wgs84)
    return warp_to_grid(src, out_path, grid, boundary_wgs84, src_resolution)
