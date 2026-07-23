#!/usr/bin/env python3
"""
Download ETH Global Canopy Height (10m, 2020) data, clip it to Trøndelag fylke
(Norway), and save as GeoTIFF.

The ETH canopy height product (Lang et al. 2023, Nature Ecology & Evolution;
https://langnico.github.io/globalcanopyheight/) is published as a mosaic of
Cloud-Optimized GeoTIFFs, described by a .vrt file hosted on ETH's libdrive.

As with the SoilGrids script, we open the remote VRT via GDAL's /vsicurl/
virtual filesystem and do a windowed read + mask, so only the tiles that
actually intersect Trøndelag get pulled over the wire.
"""

import io
import os
import time

import geopandas as gpd
import numpy as np
import rasterio
import requests
from rasterio.mask import mask
from rasterio.warp import Resampling, calculate_default_transform, reproject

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
OUTPUT_DIR = "soilgrids_trondelag_output"


def get_trondelag_boundary() -> gpd.GeoDataFrame:
    """Fetch an up-to-date Trøndelag county boundary (post-2020 Norwegian
    regional reform — old GADM Norway files with 'Nord-/Sør-Trøndelag' won't
    match), dissolved to a single polygon in EPSG:4326."""
    # Maintained source of current Norwegian fylke boundaries
    url = (
        "https://raw.githubusercontent.com/robhop/fylker-og-kommuner-2020/"
        "master/Fylker-M.geojson"
    )
    resp = requests.get(url, timeout=60)
    resp.raise_for_status()
    gdf = gpd.read_file(io.BytesIO(resp.content))

    name_col = "fylkesnavn" if "fylkesnavn" in gdf.columns else gdf.columns[0]
    trondelag = gdf[
        gdf[name_col].str.contains("Trøndelag", case=False, na=False)
    ].copy()
    if trondelag.empty:
        raise RuntimeError("No feature matching 'Trøndelag' found in boundary source.")

    # Source polygons can contain minor topology issues; repair before dissolving.
    trondelag["geometry"] = trondelag.geometry.buffer(0)
    trondelag = trondelag.dissolve().reset_index(drop=True)
    if trondelag.crs is None:
        trondelag = trondelag.set_crs("EPSG:4326")
    return trondelag


def open_remote_vrt():
    """Open the canopy height mosaic VRT via /vsicurl/.
    Must be called inside an active `with rasterio.Env(**GDAL_HTTP_ENV):` block."""
    src = rasterio.open(f"/vsicurl/{VRT_URL}")
    print(f"Opened remote raster: {VRT_URL}")
    print(f"  CRS: {src.crs}, size: {src.width}x{src.height}, dtype: {src.dtypes[0]}")
    return src


def read_with_retry(read_fn, max_attempts=6, base_delay=20):
    """Call read_fn() and retry with growing backoff on transient HTTP errors
    (e.g. 429 from a rate-limited share link). GDAL's own retry logic doesn't
    always wait long enough for a Nextcloud-style throttle window to clear."""
    for attempt in range(1, max_attempts + 1):
        try:
            return read_fn()
        except rasterio.errors.RasterioIOError as e:
            if attempt == max_attempts:
                raise
            delay = base_delay * attempt
            print(
                f"Read failed ({e}); attempt {attempt}/{max_attempts}, "
                f"retrying in {delay}s..."
            )
            time.sleep(delay)


def clip_and_reproject(src, boundary_wgs84: gpd.GeoDataFrame, out_path: str) -> str:
    """Clip the remote raster to the boundary (reprojected into the raster's
    own CRS for the windowed read) and reproject the clipped result to
    OUTPUT_CRS."""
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

    tmp_path = out_path.replace(".tif", "_native.tif")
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


def main():
    os.makedirs(OUTPUT_DIR, exist_ok=True)

    print("Fetching Trøndelag boundary...")
    boundary = get_trondelag_boundary()

    print("Opening remote canopy height mosaic (windowed read only)...")
    out_path = os.path.join(OUTPUT_DIR, "canopy_height_trondelag_10m.tif")
    with rasterio.Env(**GDAL_HTTP_ENV):
        src = open_remote_vrt()
        print(f"Clipping to Trøndelag and reprojecting to {OUTPUT_CRS}...")
        result_path = clip_and_reproject(src, boundary, out_path)
        src.close()

    print("\nDone. File written:")
    print(f"  {result_path}")


if __name__ == "__main__":
    main()
