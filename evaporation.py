#!/usr/bin/env python3
"""
Average yearly ESA CCI Land Evaporation files over time and clip to an area.

Expects files like:
    S_1982_ESA_CCI_E_v0.2_YR.nc
    S_1983_ESA_CCI_E_v0.2_YR.nc
    ...
each with a single-timestep variable (named after the file prefix -- 'S' for
evaporative stress, 'E' for actual evaporation, 'H' for heat flux, etc.) on a
global 0.1-degree lat/lon grid (1800 x 3600), as produced by the CCI Land
Evaporation Consortium product.

Usage:
    uv run evaporation.py --trondelag --input-dir input/evaporation/yearly/S --var S
    uv run evaporation.py --norway --input-dir input/evaporation/yearly/S --var S
"""

import argparse
import glob
import logging
import os

import geopandas as gpd
import numpy as np
import rioxarray  # noqa: F401 -- registers the .rio accessor on xarray objects
import xarray as xr

from boundary import AREAS, add_area_argument, get_boundary
from paths import output_dir

logger = logging.getLogger(__name__)


def find_files(folder: str, pattern: str) -> list[str]:
    """Find input files matching a glob pattern.

    Parameters
    ----------
    folder : str
        Folder to search.
    pattern : str
        Glob pattern for file names, e.g. ``"S_*_ESA_CCI_E_v0.2_YR.nc"``.

    Returns
    -------
    list of str
        Sorted paths of the matching files.

    Raises
    ------
    RuntimeError
        If no file matches.
    """
    files = sorted(glob.glob(os.path.join(folder, pattern)))
    if not files:
        raise RuntimeError(
            f"No files matching {pattern!r} found in {folder!r}. "
            "Check the path and --pattern."
        )
    return files


def stack_and_average(files: list[str], data_var: str) -> xr.DataArray:
    """Stack yearly files along time and average over time.

    ``combine="by_coords"`` handles each file having its own
    ``days since <year-1>-12-31`` reference date: xarray decodes each to an
    absolute date before combining, so the years line up even though the raw
    time units differ per file.

    Parameters
    ----------
    files : list of str
        Paths of the yearly NetCDF files.
    data_var : str
        Name of the data variable to average, e.g. ``"S"`` or ``"SMrz"``.

    Returns
    -------
    xarray.DataArray
        Time-mean of ``data_var`` on the original lat/lon grid (lazy, backed
        by dask).

    Raises
    ------
    RuntimeError
        If ``data_var`` is not in the dataset.
    """
    ds = xr.open_mfdataset(files, combine="by_coords")
    logger.info(
        "Stacked %d timesteps: %s",
        ds.sizes["time"],
        [str(t) for t in ds.time.values],
    )

    if data_var not in ds.data_vars:
        raise RuntimeError(
            f"Variable {data_var!r} not found in dataset. "
            f"Available variables: {list(ds.data_vars)}"
        )

    mean_da = ds[data_var].mean(dim="time", skipna=True)
    return mean_da


def clip_to_area(mean_da: xr.DataArray, boundary: gpd.GeoDataFrame) -> xr.DataArray:
    """Clip the averaged grid to an area boundary.

    The product's lat/lon grid is plain geographic EPSG:4326, so no
    reprojection is needed: the CRS is tagged and the grid clipped.

    Parameters
    ----------
    mean_da : xarray.DataArray
        Time-averaged grid with ``lat`` and ``lon`` dimensions.
    boundary : geopandas.GeoDataFrame
        Area boundary polygon.

    Returns
    -------
    xarray.DataArray
        Grid cropped to the boundary's extent, NaN outside the polygon.
    """
    mean_da = mean_da.rio.write_crs("EPSG:4326")
    mean_da = mean_da.rio.set_spatial_dims(x_dim="lon", y_dim="lat")
    mean_da = mean_da.rio.write_nodata(np.nan)
    clipped = mean_da.rio.clip(boundary.geometry.values, boundary.crs, drop=True)
    return clipped


def main() -> None:
    """Average one CCI evaporation variable over time and clip to an area."""
    parser = argparse.ArgumentParser(description=__doc__)
    add_area_argument(parser)
    parser.add_argument(
        "--input-dir",
        required=True,
        help="Folder containing the yearly NetCDF files",
    )
    parser.add_argument(
        "--var",
        required=True,
        help="Data variable / file prefix, e.g. S, E, Eb, H, SMrz",
    )
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        help="Output GeoTIFF path "
        "(default: output/evaporation_<area>/<var>_<area>_mean.tif)",
    )
    parser.add_argument(
        "--pattern",
        default=None,
        help="Glob pattern for input files (default: '<var>_*_ESA_CCI_E_v0.2_YR.nc')",
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    pattern = args.pattern or f"{args.var}_*_ESA_CCI_E_v0.2_YR.nc"
    output = args.output or os.path.join(
        output_dir("evaporation", args.area), f"{args.var}_{args.area}_mean.tif"
    )
    out_dir = os.path.dirname(output)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    logger.info("Globbing %r in %r", pattern, args.input_dir)
    files = find_files(args.input_dir, pattern)
    logger.info("Found %d file(s)", len(files))

    boundary = get_boundary(args.area)

    logger.info("Stacking and averaging over time")
    mean_da = stack_and_average(files, args.var)

    logger.info("Clipping to %s", AREAS[args.area])
    clipped = clip_to_area(mean_da, boundary)

    logger.info("Writing %s", output)
    clipped.rio.to_raster(output, compress="deflate")

    logger.info(
        "Done. Wrote %s (shape %s, value range %.4f to %.4f)",
        output,
        clipped.shape,
        float(clipped.min()),
        float(clipped.max()),
    )


if __name__ == "__main__":
    main()
