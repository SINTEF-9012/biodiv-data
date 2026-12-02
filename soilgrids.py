#!/usr/bin/env python3
"""
Clip SoilGrids layers to Trøndelag or mainland Norway and save as GeoTIFF.

SoilGrids (https://soilgrids.org) publishes its rasters as Cloud-Optimized GeoTIFFs
mosaicked into VRT files under https://files.isric.org/soilgrids/latest/data/.
Rather than downloading the (huge) global rasters, this script opens the remote VRT
via GDAL's /vsicurl/ virtual file system and does a windowed read + mask, so only the
tiles covering the chosen area are actually transferred.

Requirements:
    uv add rasterio geopandas shapely requests pyproj

Usage examples:
    # Default: mean topsoil pH (0-5 cm)
    uv run soilgrids.py --trondelag

    # Several variables/depths at once
    uv run soilgrids.py --norway --variable phh2o clay soc --depth 0-5cm 5-15cm

    # Keep the native SoilGrids CRS (Homolosine) instead of reprojecting to UTM 33N
    uv run soilgrids.py --trondelag --no-reproject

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
from affine import Affine
from rasterio.mask import mask
from rasterio.warp import Resampling, calculate_default_transform, reproject
from shapely.geometry import mapping

from boundary import add_area_argument, get_boundary
from paths import output_dir
from progress import heartbeat, log_progress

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
# SoilGrids' native CRS: Interrupted Goode Homolosine
HOMOLOSINE_PROJ4 = "+proj=igh +lat_0=0 +lon_0=0 +datum=WGS84 +units=m +no_defs"


def clip_soilgrids_layer(
    variable: str,
    depth: str,
    stat: str,
    area: str,
    boundary_wgs84: gpd.GeoDataFrame,
    out_dir: str,
    reproject_to_utm: bool = True,
) -> str:
    """Clip one SoilGrids layer to the boundary and write a GeoTIFF.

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
    out_dir : str
        Output folder; created if missing.
    reproject_to_utm : bool, optional
        Reproject to EPSG:25833 if True (default), otherwise keep the native
        Homolosine CRS.

    Returns
    -------
    str
        Path of the written GeoTIFF.

    Raises
    ------
    Exception
        If the remote read fails after three attempts.
    """
    vrt_url = f"{SOILGRIDS_BASE}/{variable}/{variable}_{depth}_{stat}.vrt"
    src_path = f"/vsicurl/{vrt_url}"

    logger.info("Opening remote layer: %s", vrt_url)
    with rasterio.open(src_path) as src:
        # Reproject boundary into the raster's native CRS (Homolosine) for the mask.
        boundary_native = boundary_wgs84.to_crs(src.crs)
        geoms = [mapping(boundary_native.geometry.iloc[0])]

        last_exc = None
        for attempt in range(1, 4):
            try:
                with heartbeat(logger, f"Reading + clipping {variable} {depth}"):
                    clipped, clipped_transform = mask(
                        src, geoms, crop=True, all_touched=True
                    )
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                logger.warning("Read attempt %d/3 failed (%s); retrying", attempt, exc)
                time.sleep(3 * attempt)
        if last_exc is not None:
            raise last_exc
        clipped_meta = src.meta.copy()
        clipped_meta.update(
            {
                "height": clipped.shape[1],
                "width": clipped.shape[2],
                "transform": clipped_transform,
                "driver": "GTiff",
                "compress": "deflate",
            }
        )
        src_crs = src.crs

    os.makedirs(out_dir, exist_ok=True)
    base_name = f"{variable}_{depth}_{stat}_{area}"

    if not reproject_to_utm:
        out_path = os.path.join(out_dir, f"{base_name}_homolosine.tif")
        with rasterio.open(out_path, "w", **clipped_meta) as dst:
            dst.write(clipped)
        logger.info("Saved: %s", out_path)
        return out_path

    # Reproject clipped array to EPSG:25833 (ETRS89 / UTM zone 33N), standard for Norway.
    dst_crs = "EPSG:25833"
    transform, width, height = calculate_default_transform(
        src_crs,
        dst_crs,
        clipped.shape[2],
        clipped.shape[1],
        *_bounds_from_transform(clipped_transform, clipped.shape[2], clipped.shape[1]),
    )
    dst_meta = clipped_meta.copy()
    dst_meta.update(
        {"crs": dst_crs, "transform": transform, "width": width, "height": height}
    )

    # A NumPy source carries no nodata value, so pass it explicitly. Otherwise
    # GDAL treats -32768 as data: it gets rewritten to -32767 and blended into
    # neighbouring pixels by the bilinear resampling.
    nodata = clipped_meta["nodata"]
    out_path = os.path.join(out_dir, f"{base_name}_utm33n.tif")
    with rasterio.open(out_path, "w", **dst_meta) as dst:
        for band_idx in range(1, clipped_meta["count"] + 1):
            reproject(
                source=clipped[band_idx - 1],
                destination=rasterio.band(dst, band_idx),
                src_transform=clipped_transform,
                src_crs=src_crs,
                src_nodata=nodata,
                dst_transform=transform,
                dst_crs=dst_crs,
                dst_nodata=nodata,
                resampling=Resampling.bilinear,
            )
    logger.info("Saved: %s", out_path)
    return out_path


def _bounds_from_transform(
    transform: Affine, width: int, height: int
) -> tuple[float, float, float, float]:
    """Compute raster bounds from an affine transform and size.

    Parameters
    ----------
    transform : affine.Affine
        Raster transform.
    width, height : int
        Raster size in pixels.

    Returns
    -------
    tuple of float
        ``(left, bottom, right, top)``.
    """
    left, top = transform * (0, 0)
    right, bottom = transform * (width, height)
    return left, bottom, right, top


def main() -> None:
    """Clip the requested SoilGrids layers to the chosen area."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    add_area_argument(parser)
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
    parser.add_argument(
        "--no-reproject",
        action="store_true",
        help="Keep native Homolosine CRS instead of reprojecting to UTM 33N",
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    out_dir = args.out_dir or output_dir("soilgrids", args.area)
    boundary = get_boundary(args.area)

    outputs = []
    total = len(args.variable) * len(args.depth)
    done = 0
    start = time.monotonic()
    for variable in args.variable:
        for depth in args.depth:
            try:
                out_path = clip_soilgrids_layer(
                    variable=variable,
                    depth=depth,
                    stat=args.stat,
                    area=args.area,
                    boundary_wgs84=boundary,
                    out_dir=out_dir,
                    reproject_to_utm=not args.no_reproject,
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
