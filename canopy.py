#!/usr/bin/env python3
"""
Put the remote ETH Global Canopy Height (10m, 2020) mosaic on the common grid.

The ETH canopy height product (Lang et al. 2023, Nature Ecology & Evolution;
https://langnico.github.io/globalcanopyheight/) is published as a mosaic of
Cloud-Optimized GeoTIFFs, described by a .vrt file hosted on ETH's libdrive.

As with the SoilGrids script, we open the remote VRT via GDAL's /vsicurl/
virtual filesystem and warp it block by block onto the EPSG:25833 grid (see
grid.py), so only the tiles that intersect the area get pulled over the wire.
This is slow because of rate limiting; canopy_local.py is the faster route.

Usage:
    uv run canopy.py --trondelag --resolution 100
    uv run canopy.py --trondelag --native
"""

import argparse
import logging
import os
import time
from collections.abc import Callable

import rasterio
from rasterio.io import DatasetReader

from boundary import add_area_argument, get_boundary
from grid import add_resolution_argument, make_grid, resolution_tag, write_output
from paths import output_dir

logger = logging.getLogger(__name__)

# libdrive (Nextcloud share links) rate-limits aggressively — a windowed read
# over Trøndelag touches ~15-20 underlying COG tiles, each needing several
# range requests, which easily trips 429s. These GDAL settings make it retry
# with backoff and avoid bursting requests, rather than failing immediately.
GDAL_HTTP_ENV = {
    "GDAL_HTTP_MAX_RETRY": "15",
    "GDAL_HTTP_RETRY_DELAY": "5",  # seconds; GDAL backs this off exponentially per retry
    "GDAL_HTTP_MULTIPLEX": "NO",  # serialize requests instead of bursting them
    "GDAL_HTTP_TIMEOUT": "120",
    "GDAL_DISABLE_READDIR_ON_OPEN": "EMPTY_DIR",
    # "CPL_VSIL_CURL_ALLOWED_EXTENSIONS": ".tif,.vrt",
    "VSI_CACHE": "TRUE",
    "VSI_CACHE_SIZE": "536870912",  # 512MB
    "CPL_VSIL_CURL_CHUNK_SIZE": "1048576",  # 1MB range-request chunks -> fewer, bigger requests per tile
}

# ETH GlobalCanopyHeight libdrive share
LIBDRIVE_SHARE = "https://libdrive.ethz.ch/index.php/s/cO8or7iOe5dT2Rt/download"
VRT_FILENAME = "ETH_GlobalCanopyHeight_10m_2020_mosaic_Map.vrt"
VRT_URL = f"{LIBDRIVE_SHARE}?path=%2F&files={VRT_FILENAME}"

SOURCE_RESOLUTION = 10  # metres


def open_remote_vrt() -> DatasetReader:
    """Open the remote canopy height mosaic VRT via ``/vsicurl/``.

    Must be called inside an active ``with rasterio.Env(**GDAL_HTTP_ENV):``
    block.

    Returns
    -------
    rasterio.io.DatasetReader
        Open dataset; the caller closes it.
    """
    src = rasterio.open(f"/vsicurl/{VRT_URL}")
    logger.info("Opened remote raster: %s", VRT_URL)
    logger.info(
        "CRS: %s, size: %dx%d, dtype: %s",
        src.crs,
        src.width,
        src.height,
        src.dtypes[0],
    )
    return src


def read_with_retry[T](
    read_fn: Callable[[], T], max_attempts: int = 6, base_delay: float = 20
) -> T:
    """Call a read function, retrying with growing delays on HTTP errors.

    Handles transient errors such as 429 from a rate-limited share link.
    GDAL's own retry logic doesn't always wait long enough for a
    Nextcloud-style throttle window to clear.

    Parameters
    ----------
    read_fn : callable
        Function without arguments that performs the read and returns ``T``.
    max_attempts : int, optional
        Number of attempts before giving up. Default is 6.
    base_delay : float, optional
        Seconds to wait after the first failure; attempt ``n`` waits
        ``n * base_delay``. Default is 20.

    Returns
    -------
    T
        Whatever ``read_fn`` returns.

    Raises
    ------
    rasterio.errors.RasterioIOError
        If the last attempt fails.
    """
    for attempt in range(1, max_attempts):
        try:
            return read_fn()
        except rasterio.errors.RasterioIOError as e:
            delay = base_delay * attempt
            logger.warning(
                "Read failed (%s); attempt %d/%d, retrying in %ds",
                e,
                attempt,
                max_attempts,
                delay,
            )
            time.sleep(delay)
    # Last attempt: let any error propagate.
    return read_fn()


def main() -> None:
    """Warp the remote canopy height mosaic onto the grid of the chosen area."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    add_area_argument(parser)
    add_resolution_argument(parser)
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    out_dir = output_dir("canopy", args.area)
    os.makedirs(out_dir, exist_ok=True)

    boundary = get_boundary(args.area)
    grid = None if args.native else make_grid(boundary, args.resolution)
    out_path = os.path.join(
        out_dir, f"canopy_height_{args.area}_{resolution_tag(args)}.tif"
    )

    def warp() -> str:
        with open_remote_vrt() as src:
            return write_output(src, out_path, grid, boundary, SOURCE_RESOLUTION)

    with rasterio.Env(**GDAL_HTTP_ENV):
        result_path = read_with_retry(warp)

    logger.info("Done. Wrote %s", result_path)


if __name__ == "__main__":
    main()
