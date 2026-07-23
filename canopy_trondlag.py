#!/usr/bin/env python3
"""
Download ETH Global Canopy Height (10m, 2020) data, clip it to Trøndelag fylke
(Norway), and save as GeoTIFF.

The ETH canopy height product (Lang et al. 2023, Nature Ecology & Evolution;
https://langnico.github.io/globalcanopyheight/) is published as a mosaic of
Cloud-Optimized GeoTIFFs, described by a .vrt file hosted on ETH's libdrive.

NOTE: the link you get from the "download" UI on libdrive often resolves to the
.vrt.ovr overview sidecar rather than the .vrt mosaic descriptor itself. GDAL
needs the .vrt (which lists the individual COG tile paths/URLs) — the .ovr on
its own isn't openable as a dataset. This script targets the .vrt by name and
falls back to the URL you supplied if that fails.

As with the SoilGrids script, we open the remote VRT via GDAL's /vsicurl/
virtual filesystem and do a windowed read + mask, so only the tiles that
actually intersect Trøndelag get pulled over the wire.
"""

import io
import os

import geopandas as gpd
import numpy as np
import rasterio
import requests
from rasterio.mask import mask
from rasterio.warp import Resampling, calculate_default_transform, reproject

# ETH GlobalCanopyHeight libdrive share
LIBDRIVE_SHARE = "https://libdrive.ethz.ch/index.php/s/cO8or7iOe5dT2Rt/download"
VRT_FILENAME = "ETH_GlobalCanopyHeight_10m_2020_mosaic_Map.vrt"

# Candidate remote paths to try, in order, via GDAL's /vsicurl/ driver
CANDIDATE_URLS = [
    f"{LIBDRIVE_SHARE}?path=%2F&files={VRT_FILENAME}",
    # fallback: the .ovr link you supplied, in case GDAL can still resolve it
    f"{LIBDRIVE_SHARE}?path=%2F&files={VRT_FILENAME}.ovr",
]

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
    """Try each candidate URL via /vsicurl/ until one opens successfully."""
    last_err = None
    for url in CANDIDATE_URLS:
        vsi_path = f"/vsicurl/{url}"
        try:
            src = rasterio.open(vsi_path)
            print(f"Opened remote raster: {url}")
            print(
                f"  CRS: {src.crs}, size: {src.width}x{src.height}, dtype: {src.dtypes[0]}"
            )
            return src
        except Exception as e:  # noqa: BLE001
            print(f"Could not open {url} ({e}); trying next candidate...")
            last_err = e
    raise RuntimeError(
        "Could not open the canopy height VRT from any candidate URL. "
        "You may need to grab the exact .vrt filename from the libdrive "
        "share listing (browse the share link in a browser to confirm it)."
    ) from last_err


def clip_and_reproject(src, boundary_wgs84: gpd.GeoDataFrame, out_path: str) -> str:
    """Clip the remote raster to the boundary (reprojected into the raster's
    own CRS for the windowed read) and reproject the clipped result to
    OUTPUT_CRS."""
    boundary_native = boundary_wgs84.to_crs(src.crs)
    geoms = [boundary_native.geometry.iloc[0].__geo_interface__]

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
    src = open_remote_vrt()

    out_path = os.path.join(OUTPUT_DIR, "canopy_height_trondelag_10m.tif")
    print(f"Clipping to Trøndelag and reprojecting to {OUTPUT_CRS}...")
    result_path = clip_and_reproject(src, boundary, out_path)
    src.close()

    print("\nDone. File written:")
    print(f"  {result_path}")


if __name__ == "__main__":
    main()
