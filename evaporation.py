#!/usr/bin/env python3
"""
Stack yearly ESA CCI Land Evaporation NetCDF files for one variable, average
over time, and clip to Trøndelag fylke (Norway).

Expects files like:
    S_1982_ESA_CCI_E_v0.2_YR.nc
    S_1983_ESA_CCI_E_v0.2_YR.nc
    ...
each with a single-timestep variable (named after the file prefix -- 'S' for
evaporative stress, 'E' for actual evaporation, 'H' for heat flux, etc.) on a
global 0.1-degree lat/lon grid (1800 x 3600), as produced by the CCI Land
Evaporation Consortium product.

Usage:
    uv run evaporation.py /path/to/nc/folder --var S
    uv run evaporation.py /path/to/nc/folder --var SMrz -o output.tif
"""

import argparse
import glob
import io
import os

import geopandas as gpd
import numpy as np
import requests
import rioxarray  # noqa: F401 -- registers the .rio accessor on xarray objects
import xarray as xr


def get_trondelag_boundary() -> gpd.GeoDataFrame:
    """Fetch an up-to-date Trøndelag county boundary (post-2020 Norwegian
    regional reform), dissolved to a single polygon in EPSG:4326."""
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

    trondelag["geometry"] = trondelag.geometry.buffer(0)
    trondelag = trondelag.dissolve().reset_index(drop=True)
    if trondelag.crs is None:
        trondelag = trondelag.set_crs("EPSG:4326")
    return trondelag


def find_files(folder: str, pattern: str) -> list[str]:
    files = sorted(glob.glob(os.path.join(folder, pattern)))
    if not files:
        raise RuntimeError(
            f"No files matching {pattern!r} found in {folder!r}. "
            "Check the path and --pattern."
        )
    return files


def stack_and_average(files: list[str], data_var: str) -> xr.DataArray:
    """a) glob is done by the caller; b) stack all files along time;
    c) average over time. combine='by_coords' correctly handles each file
    having its own 'days since <year-1>-12-31' reference date -- xarray
    decodes each to an absolute date before combining, so the years line up
    even though the raw time units differ per file."""
    ds = xr.open_mfdataset(files, combine="by_coords")
    print(f"Stacked {ds.sizes['time']} timesteps: {[str(t) for t in ds.time.values]}")

    if data_var not in ds.data_vars:
        raise RuntimeError(
            f"Variable {data_var!r} not found in dataset. "
            f"Available variables: {list(ds.data_vars)}"
        )

    mean_da = ds[data_var].mean(dim="time", skipna=True)
    return mean_da


def clip_to_trondelag(
    mean_da: xr.DataArray, boundary: gpd.GeoDataFrame
) -> xr.DataArray:
    """d) clip the averaged grid to Trøndelag. The product's lat/lon grid is
    plain geographic EPSG:4326, so no reprojection is needed -- just tag the
    CRS and clip."""
    mean_da = mean_da.rio.write_crs("EPSG:4326")
    mean_da = mean_da.rio.set_spatial_dims(x_dim="lon", y_dim="lat")
    mean_da = mean_da.rio.write_nodata(np.nan)
    clipped = mean_da.rio.clip(boundary.geometry.values, boundary.crs, drop=True)
    return clipped


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", help="Folder containing the yearly NetCDF files")
    parser.add_argument(
        "--var",
        required=True,
        help="Data variable / file prefix, e.g. S, E, Eb, H, SMrz",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        help="Output GeoTIFF path (default: <var>_trondelag_mean.tif)",
    )
    parser.add_argument(
        "--pattern",
        default=None,
        help="Glob pattern for input files (default: '<var>_*_ESA_CCI_E_v0.2_YR.nc')",
    )
    args = parser.parse_args()

    pattern = args.pattern or f"{args.var}_*_ESA_CCI_E_v0.2_YR.nc"
    output = args.output or f"{args.var}_trondelag_mean.tif"

    print(f"Globbing {pattern!r} in {args.folder!r}...")
    files = find_files(args.folder, pattern)
    print(f"Found {len(files)} file(s).")

    print("Fetching Trøndelag boundary...")
    boundary = get_trondelag_boundary()

    print("Stacking and averaging over time...")
    mean_da = stack_and_average(files, args.var)

    print("Clipping to Trøndelag...")
    clipped = clip_to_trondelag(mean_da, boundary)

    print(f"Writing {output}...")
    clipped.rio.to_raster(output, compress="deflate")

    print("\nDone. File written:")
    print(f"  {output}")
    print(
        f"  shape: {clipped.shape}, "
        f"value range: {float(clipped.min()):.4f} to {float(clipped.max()):.4f}"
    )


if __name__ == "__main__":
    main()
