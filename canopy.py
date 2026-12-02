#!/usr/bin/env python3
"""
Clip the remote ETH Global Canopy Height (10m, 2020) mosaic to an area.

The ETH canopy height product (Lang et al. 2023, Nature Ecology & Evolution;
https://langnico.github.io/globalcanopyheight/) is published as a mosaic of
Cloud-Optimized GeoTIFFs, described by a .vrt file hosted on ETH's libdrive.

As with the SoilGrids script, we open the remote VRT via GDAL's /vsicurl/
virtual filesystem and do a windowed read + mask, so only the tiles that
actually intersect the area get pulled over the wire.

Usage:
    uv run canopy.py --trondelag
"""

import argparse
import logging
import os
import time
from collections.abc import Callable

import geopandas as gpd
import numpy as np
import rasterio
from rasterio.io import DatasetReader
from rasterio.mask import mask
from rasterio.warp import Resampling, calculate_default_transform, reproject

from boundary import AREAS, add_area_argument, get_boundary
from paths import output_dir, work_dir
from progress import heartbeat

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

OUTPUT_CRS = "EPSG:25833"  # ETRS89 / UTM zone 33N — Norway standard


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


def clip_and_reproject(
    src: DatasetReader,
    boundary_wgs84: gpd.GeoDataFrame,
    out_path: str,
    tmp_dir: str,
) -> str:
    """Clip the remote raster to the boundary and reproject to ``OUTPUT_CRS``.

    The boundary is reprojected into the raster's own CRS so only the window
    covering the area is read.

    Parameters
    ----------
    src : rasterio.io.DatasetReader
        Open remote raster.
    boundary_wgs84 : geopandas.GeoDataFrame
        Area boundary in EPSG:4326.
    out_path : str
        Path of the output GeoTIFF.
    tmp_dir : str
        Folder for the temporary GeoTIFF; created if missing.

    Returns
    -------
    str
        ``out_path``.
    """
    boundary_native = boundary_wgs84.to_crs(src.crs)
    geoms = [boundary_native.geometry.iloc[0].__geo_interface__]

    clipped, clipped_transform = read_with_retry(
        lambda: mask(src, geoms, crop=True, filled=True, nodata=src.nodata)
    )
    clipped_meta = src.meta.copy()
    clipped_meta.update(
        {
            "height": clipped.shape[1],
            "width": clipped.shape[2],
            "transform": clipped_transform,
        }
    )

    os.makedirs(tmp_dir, exist_ok=True)
    name = os.path.basename(out_path).removesuffix(".tif")
    tmp_path = os.path.join(tmp_dir, f"{name}_native.tif")
    with rasterio.open(tmp_path, "w", **clipped_meta) as dst:
        dst.write(clipped)

    # Reproject the clipped raster to the target CRS
    with rasterio.open(tmp_path) as tmp_src:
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

    os.remove(tmp_path)
    return out_path


def main() -> None:
    """Read the remote canopy height mosaic, clip to an area and reproject."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    add_area_argument(parser)
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    out_dir = output_dir("canopy", args.area)
    os.makedirs(out_dir, exist_ok=True)

    boundary = get_boundary(args.area)

    logger.info("Opening remote canopy height mosaic (windowed read only)")
    out_path = os.path.join(out_dir, f"canopy_height_{args.area}_10m.tif")
    with rasterio.Env(**GDAL_HTTP_ENV):
        src = open_remote_vrt()
        logger.info(
            "Clipping to %s and reprojecting to %s", AREAS[args.area], OUTPUT_CRS
        )
        with heartbeat(logger, "Remote read + clip + reproject"):
            result_path = clip_and_reproject(
                src, boundary, out_path, work_dir("canopy")
            )
        src.close()

    logger.info("Done. Wrote %s", result_path)


if __name__ == "__main__":
    main()
