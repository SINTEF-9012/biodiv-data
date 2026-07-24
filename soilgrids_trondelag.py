#!/usr/bin/env python3
"""
Download SoilGrids raw data, clip it to Trøndelag fylke (Norway), and save as GeoTIFF.

SoilGrids (https://soilgrids.org) publishes its rasters as Cloud-Optimized GeoTIFFs
mosaicked into VRT files under https://files.isric.org/soilgrids/latest/data/.
Rather than downloading the (huge) global rasters, this script opens the remote VRT
via GDAL's /vsicurl/ virtual file system and does a windowed read + mask, so only the
tiles covering Trøndelag are actually transferred.

Requirements:
    uv add rasterio geopandas shapely requests pyproj

Usage examples:
    # Default: mean topsoil pH (0-5 cm)
    uv run soilgrids_trondelag.py

    # Several variables/depths at once
    uv run soilgrids_trondelag.py --variable phh2o clay soc --depth 0-5cm 5-15cm --stat mean

    # Keep the native SoilGrids CRS (Homolosine) instead of reprojecting to UTM 33N
    uv run soilgrids_trondelag.py --no-reproject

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
import json
import os
import sys
import time
import traceback

import geopandas as gpd
import rasterio
import requests
from rasterio.mask import mask
from rasterio.warp import Resampling, calculate_default_transform, reproject
from shapely.geometry import mapping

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

# Maintained, regularly-updated boundary file that already reflects Norway's 2020
# regional reform (i.e. contains "Trøndelag", not the old "Nord-/Sør-Trøndelag" split).
BOUNDARY_URL = (
    "https://raw.githubusercontent.com/robhop/fylker-og-kommuner/main/Fylker-M.geojson"
)


def get_trondelag_boundary() -> gpd.GeoDataFrame:
    """Download Norwegian county boundaries and return only Trøndelag, dissolved to one polygon."""
    print(f"Fetching county boundaries from {BOUNDARY_URL} ...")
    resp = requests.get(BOUNDARY_URL, timeout=60)
    resp.raise_for_status()
    gdf = gpd.GeoDataFrame.from_features(json.loads(resp.text)["features"])

    # The source file may set CRS via a top-level "crs" member; geojson spec default is EPSG:4326.
    if gdf.crs is None:
        gdf = gdf.set_crs(4326)

    # Column holding the county name can vary; try common candidates.
    name_col = None
    for candidate in ("navn", "name", "fylkesnavn", "NAVN"):
        if candidate in gdf.columns:
            name_col = candidate
            break
    if name_col is None:
        raise RuntimeError(
            f"Could not find a name column in boundary file. Columns: {list(gdf.columns)}"
        )

    trondelag = gdf[
        gdf[name_col].str.contains("Trøndelag", case=False, na=False)
    ].copy()
    if trondelag.empty:
        raise RuntimeError("No feature matching 'Trøndelag' found in boundary source.")

    # Source polygons can contain minor topology issues; repair before dissolving.
    trondelag["geometry"] = trondelag.geometry.buffer(0)
    trondelag = trondelag.dissolve().reset_index(drop=True)
    print(f"Found Trøndelag boundary with {len(trondelag)} polygon feature(s).")
    return trondelag


def clip_soilgrids_layer(
    variable: str,
    depth: str,
    stat: str,
    boundary_wgs84: gpd.GeoDataFrame,
    out_dir: str,
    reproject_to_utm: bool = True,
) -> str:
    """Clip one SoilGrids layer to the boundary and write a GeoTIFF. Returns output path."""
    vrt_url = f"{SOILGRIDS_BASE}/{variable}/{variable}_{depth}_{stat}.vrt"
    src_path = f"/vsicurl/{vrt_url}"

    print(f"\nOpening remote layer: {vrt_url}")
    with rasterio.open(src_path) as src:
        # Reproject boundary into the raster's native CRS (Homolosine) for the mask.
        boundary_native = boundary_wgs84.to_crs(src.crs)
        geoms = [mapping(boundary_native.geometry.iloc[0])]

        print("Reading + clipping (windowed read over the network)...")
        last_exc = None
        for attempt in range(1, 4):
            try:
                clipped, clipped_transform = mask(
                    src, geoms, crop=True, all_touched=True
                )
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                print(
                    f"  Read attempt {attempt}/3 failed ({exc}); retrying...",
                    file=sys.stderr,
                )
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
    base_name = f"{variable}_{depth}_{stat}_trondelag"

    if not reproject_to_utm:
        out_path = os.path.join(out_dir, f"{base_name}_homolosine.tif")
        with rasterio.open(out_path, "w", **clipped_meta) as dst:
            dst.write(clipped)
        print(f"Saved: {out_path}")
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

    out_path = os.path.join(out_dir, f"{base_name}_utm33n.tif")
    with rasterio.open(out_path, "w", **dst_meta) as dst:
        for band_idx in range(1, clipped_meta["count"] + 1):
            reproject(
                source=clipped[band_idx - 1],
                destination=rasterio.band(dst, band_idx),
                src_transform=clipped_transform,
                src_crs=src_crs,
                dst_transform=transform,
                dst_crs=dst_crs,
                resampling=Resampling.bilinear,
            )
    print(f"Saved: {out_path}")
    return out_path


def _bounds_from_transform(transform, width, height):
    left, top = transform * (0, 0)
    right, bottom = transform * (width, height)
    return left, bottom, right, top


def main():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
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
        "--out-dir", default="soilgrids_trondelag_output", help="Output directory"
    )
    parser.add_argument(
        "--no-reproject",
        action="store_true",
        help="Keep native Homolosine CRS instead of reprojecting to UTM 33N",
    )
    args = parser.parse_args()

    boundary = get_trondelag_boundary()

    outputs = []
    for variable in args.variable:
        for depth in args.depth:
            try:
                out_path = clip_soilgrids_layer(
                    variable=variable,
                    depth=depth,
                    stat=args.stat,
                    boundary_wgs84=boundary,
                    out_dir=args.out_dir,
                    reproject_to_utm=not args.no_reproject,
                )
                outputs.append(out_path)
            except Exception:
                print(f"FAILED for {variable} {depth} {args.stat}:", file=sys.stderr)
                traceback.print_exc()

    print("\nDone. Files written:")
    for p in outputs:
        print(f"  {p}")


if __name__ == "__main__":
    main()
