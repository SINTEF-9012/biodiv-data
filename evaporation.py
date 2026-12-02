#!/usr/bin/env python3
"""
Average yearly ESA CCI Land Evaporation files and put them on the common grid.

Expects files like:
    S_1982_ESA_CCI_E_v0.2_YR.nc
    S_1983_ESA_CCI_E_v0.2_YR.nc
    ...
each with a single-timestep variable (named after the file prefix -- 'S' for
evaporative stress, 'E' for actual evaporation, 'H' for heat flux, etc.) on a
global 0.1-degree lat/lon grid (1800 x 3600), as produced by the CCI Land
Evaporation Consortium product.

The time mean is cropped to the area's bounding box, cached in
work/evaporation/ and warped onto the EPSG:25833 grid (see grid.py). The
source is ~0.1 degree (several km), so 10 m output is not offered. With
--native, the mean is only clipped, keeping the 0.1 degree EPSG:4326 grid.

Usage:
    uv run evaporation.py --trondelag --var S
    uv run evaporation.py --norway --var S --resolution 100
    uv run evaporation.py --trondelag --var S --native
"""

import argparse
import glob
import logging
import os

import geopandas as gpd
import numpy as np
import rasterio
import rioxarray  # noqa: F401 -- registers the .rio accessor on xarray objects
import xarray as xr

from boundary import add_area_argument, get_boundary
from grid import add_resolution_argument, make_grid, resolution_tag, write_output
from paths import input_dir, output_dir, work_dir

logger = logging.getLogger(__name__)

SOURCE_RESOLUTION = 5000  # metres; 0.1 degree is ~5 km east-west at 63N
BBOX_MARGIN = 0.5  # degrees kept around the area so edge pixels can interpolate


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


def crop_to_area(
    mean_da: xr.DataArray, boundary: gpd.GeoDataFrame, out_path: str
) -> str:
    """Crop the averaged grid to the area's bounding box and write a GeoTIFF.

    A margin of ``BBOX_MARGIN`` degrees is kept so pixels at the area's edge
    have neighbours to interpolate from when warped onto the grid.

    Parameters
    ----------
    mean_da : xarray.DataArray
        Time-averaged grid with ``lat`` and ``lon`` dimensions in EPSG:4326.
    boundary : geopandas.GeoDataFrame
        Area boundary in EPSG:4326.
    out_path : str
        Path of the cropped GeoTIFF (float32, NaN as nodata).

    Returns
    -------
    str
        ``out_path``.
    """
    minx, miny, maxx, maxy = boundary.total_bounds
    mean_da = mean_da.rio.write_crs("EPSG:4326")
    mean_da = mean_da.rio.set_spatial_dims(x_dim="lon", y_dim="lat")
    cropped = mean_da.rio.clip_box(
        minx - BBOX_MARGIN, miny - BBOX_MARGIN, maxx + BBOX_MARGIN, maxy + BBOX_MARGIN
    )
    cropped = cropped.astype("float32").rio.write_nodata(np.nan)
    cropped.rio.to_raster(out_path, compress="deflate")
    return out_path


def main() -> None:
    """Average one CCI evaporation variable over time and clip to an area."""
    parser = argparse.ArgumentParser(description=__doc__)
    add_area_argument(parser)
    add_resolution_argument(parser, allowed=(100, 1000))
    parser.add_argument(
        "--input-dir",
        default=None,
        help="Folder containing the yearly NetCDF files "
        "(default: input/evaporation/yearly/<var>)",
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
        "(default: output/evaporation_<area>/<var>_mean_<area>_<res>m|native.tif)",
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
    input_folder = args.input_dir or os.path.join(
        input_dir("evaporation"), "yearly", args.var
    )
    output = args.output or os.path.join(
        output_dir("evaporation", args.area),
        f"{args.var}_mean_{args.area}_{resolution_tag(args)}.tif",
    )
    out_dir = os.path.dirname(output)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    os.makedirs(work_dir("evaporation"), exist_ok=True)

    logger.info("Globbing %r in %r", pattern, input_folder)
    files = find_files(input_folder, pattern)
    logger.info("Found %d file(s)", len(files))

    boundary = get_boundary(args.area)
    grid = None if args.native else make_grid(boundary, args.resolution)

    logger.info("Stacking and averaging over time")
    mean_da = stack_and_average(files, args.var)

    cropped_path = os.path.join(
        work_dir("evaporation"), f"{args.var}_mean_{args.area}_epsg4326.tif"
    )
    logger.info("Cropping to the area's bounding box: %s", cropped_path)
    crop_to_area(mean_da, boundary, cropped_path)

    with rasterio.open(cropped_path) as src:
        write_output(src, output, grid, boundary, SOURCE_RESOLUTION)
        with rasterio.open(output) as out:
            data = out.read(1, masked=True)
    logger.info(
        "Done. Wrote %s (%d valid pixels, value range %.4f to %.4f)",
        output,
        data.count(),
        float(data.min()),
        float(data.max()),
    )


if __name__ == "__main__":
    main()
