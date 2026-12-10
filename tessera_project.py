#!/usr/bin/env python3
"""
Project 10 m TESSERA pixels onto a PCA basis and summarise them on the 1 km grid.

Every used 10 m pixel (centre inside the area, not no-data, not corrupt) is
projected onto the first k principal components of the basis from
tessera_fit.py. Per cell of the common EPSG:25833 grid (see grid.py), the
mean and the standard deviation of the projected values are taken over the
pixels whose centre falls in the cell. The mean says what the cell is like
on average, the standard deviation how mixed it is. The standard deviation
is the population one (ddof = 0), from the per-cell sums of values and
squared values; cells with fewer than 2 pixels have none. The sea is
outside the area, so coastal cells summarise their land (and lake) pixels
only. As in the other datasets, cells whose centre is outside the area are
nodata.

Memory holds one tile plus the per-cell sums and sums of squares (2 x cells
x k float64; ~3.6 GB for mainland Norway with k = 128).

Every --checkpoint-minutes the per-cell sums, sums of squares and the
finished tiles are saved to
work/tessera/project_<area>_<year>_pca<k>_fit-<fit area>.state.npz (~3.6 GB
for Norway). If the job is killed, rerun the same command to continue.
Checkpoints from before the standard deviation was added are refused
(--restart). The checkpoint is removed once the outputs are written.

Writes to output/tessera_<area>/:
    tessera_<year>_pca<k>_mean_fit-<fit area>_<area>_1000m.tif  k bands, PC1 first
    tessera_<year>_pca<k>_std_fit-<fit area>_<area>_1000m.tif   k bands, PC1 first
    tessera_<year>_nvalid_<area>_1000m.tif                      used pixels per cell

Usage:
    uv run tessera_project.py --trondelag --components 8
    uv run tessera_project.py --norway --components 128
    uv run tessera_project.py --trondelag --components 128 \\
        --basis work/tessera/pca_norway_2024.npz
"""

import argparse
import hashlib
import logging
import os
import time

import numpy as np
import rasterio
from rasterio.features import geometry_mask

from boundary import add_area_argument, get_boundary
from grid import GRID_CRS, Grid, geotiff_profile, make_grid
from paths import output_dir, work_dir
from progress import log_progress
from tessera import (
    MAX_SCALE,
    N_BANDS,
    Basis,
    Checkpoint,
    add_run_arguments,
    add_year_argument,
    basis_path,
    cached_tiles,
    iter_pixels,
    pixel_mask,
    read_tile,
    spread_tiles,
    tiles_for_boundary,
    tiles_id,
)

logger = logging.getLogger(__name__)

RESOLUTION = 1000  # metres
LOG_INTERVAL = 30.0  # seconds between progress messages


def accumulate(
    sums: np.ndarray,
    squares: np.ndarray,
    counts: np.ndarray,
    grid: Grid,
    values: np.ndarray,
    gx: np.ndarray,
    gy: np.ndarray,
) -> None:
    """Add values to the sums of the grid cells holding their points.

    Parameters
    ----------
    sums, squares : numpy.ndarray
        Per-cell sums of the values and of their squares, shape
        ``(height * width, k)``; updated in place.
    counts : numpy.ndarray
        Per-cell counts, shape ``(height * width,)``; updated in place.
    grid : Grid
        Output grid.
    values : numpy.ndarray
        Values to add, shape ``(n, k)``.
    gx, gy : numpy.ndarray
        Point coordinates in ``GRID_CRS``, shape ``(n,)``.
    """
    cols, rows = ~grid.transform * (gx, gy)
    cols, rows = np.floor(cols).astype(np.int64), np.floor(rows).astype(np.int64)
    inside = (cols >= 0) & (cols < grid.width) & (rows >= 0) & (rows < grid.height)
    cells = rows[inside] * grid.width + cols[inside]
    values = values[inside]
    order = np.argsort(cells, kind="stable")
    cells, values = cells[order], values[order]
    uniq, starts, n = np.unique(cells, return_index=True, return_counts=True)
    if uniq.size == 0:
        return
    sums[uniq] += np.add.reduceat(values, starts, axis=0)
    squares[uniq] += np.add.reduceat(values**2, starts, axis=0)
    counts[uniq] += n


def write_components(
    path: str,
    values: np.ndarray,
    statistic: str,
    grid: Grid,
    basis: Basis,
    year: int,
) -> None:
    """Write per-cell statistics of the k components as a k-band GeoTIFF.

    Parameters
    ----------
    path : str
        Output file.
    values : numpy.ndarray
        ``(cells, k)``, NaN for nodata.
    statistic : str
        Name of the statistic, for the tags and band descriptions.
    grid : Grid
        Output grid.
    basis : Basis
        The basis the values were projected onto.
    year : int
        TESSERA year.
    """
    k = values.shape[1]
    cube = values.astype(np.float32).T.reshape(k, grid.height, grid.width)
    profile = geotiff_profile(
        GRID_CRS, grid.transform, grid.width, grid.height, "float32", np.nan
    )
    ratio = basis.explained_variance_ratio
    with rasterio.open(path, "w", **{**profile, "count": k}) as dst:
        dst.write(cube)
        dst.update_tags(
            STATISTIC=statistic,
            TESSERA_YEAR=str(year),
            TESSERA_MODEL=basis.model,
            PCA_FIT_AREA=basis.area,
            PCA_FIT_PIXELS=str(basis.n_pixels),
        )
        for b in range(k):
            dst.set_band_description(b + 1, f"PC{b + 1} {statistic}")
            dst.update_tags(b + 1, EXPLAINED_VARIANCE_RATIO=f"{ratio[b]:.6g}")
    logger.info("Wrote %s", path)


def main() -> None:
    """Project the chosen area's pixels and write the k-band grids."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    add_area_argument(parser)
    add_year_argument(parser)
    parser.add_argument(
        "--components",
        type=int,
        required=True,
        help=f"Number of principal components to write (1-{N_BANDS})",
    )
    parser.add_argument(
        "--basis",
        default=None,
        help="Basis from tessera_fit.py (default: work/tessera/pca_<area>_<year>.npz)",
    )
    parser.add_argument(
        "--max-scale",
        type=float,
        default=MAX_SCALE,
        help="Drop pixels with a larger (corrupt) scale (default: %(default)s)",
    )
    add_run_arguments(parser)
    args = parser.parse_args()
    if not 1 <= args.components <= N_BANDS:
        parser.error(f"--components must be between 1 and {N_BANDS}")
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    basis = Basis.load(args.basis or basis_path(args.area, args.year))
    if basis.year != args.year:
        raise SystemExit(f"Basis is for {basis.year}, not {args.year}")
    k = args.components
    logger.info(
        "Basis fitted on %s %d (%d pixels, model %s); first %d component(s) "
        "explain %.2f%% of the variance",
        basis.area,
        basis.year,
        basis.n_pixels,
        basis.model,
        k,
        100 * basis.explained_variance_ratio[:k].sum(),
    )
    mean, components = basis.mean, basis.components[:k].T  # (N_BANDS, k)

    out_dir = output_dir("tessera", args.area)
    os.makedirs(out_dir, exist_ok=True)
    tag = f"{args.area}_{RESOLUTION}m"
    pca_path = os.path.join(
        out_dir, f"tessera_{args.year}_pca{k}_{{}}_fit-{basis.area}_{tag}.tif"
    )
    nvalid_path = os.path.join(out_dir, f"tessera_{args.year}_nvalid_{tag}.tif")

    boundary = get_boundary(args.area)
    grid = make_grid(boundary, RESOLUTION)
    tiles = cached_tiles(tiles_for_boundary(boundary), args.year, args.skip_missing)
    tiles = spread_tiles(tiles, args.max_tiles)
    sums = np.zeros((grid.height * grid.width, k))
    squares = np.zeros_like(sums)
    counts = np.zeros(grid.height * grid.width, np.int64)
    logger.info("Per-cell sums and sums of squares: %.2f GB", 2 * sums.nbytes / 1e9)

    basis_id = hashlib.sha1(mean.tobytes() + components.tobytes()).hexdigest()[:16]
    checkpoint = Checkpoint(
        os.path.join(
            work_dir("tessera"),
            f"project_{args.area}_{args.year}_pca{k}_fit-{basis.area}.state.npz",
        ),
        {
            "script": "tessera_project",
            "area": args.area,
            "year": str(args.year),
            "components": str(k),
            "basis": basis_id,
            "grid": f"{grid.width}x{grid.height}",
            "max_scale": repr(args.max_scale),
            "tiles": tiles_id(tiles),
            "statistics": "mean,std",
        },
        args.checkpoint_minutes,
        args.restart,
    )
    n_corrupt = 0
    done: set[str] = set()
    state = checkpoint.load()
    if state is not None:
        arrays, done = state
        sums, squares = arrays["sums"], arrays["squares"]
        counts = arrays["counts"]
        n_corrupt = int(arrays["n_corrupt"])
    todo = [t for t in tiles if t.name not in done]
    logger.info("%d of %d tile(s) to process", len(todo), len(tiles))

    def save() -> None:
        checkpoint.save(
            done,
            {
                "sums": sums,
                "squares": squares,
                "counts": counts,
                "n_corrupt": np.array(n_corrupt),
            },
        )

    start = last_log = time.monotonic()
    for i, tile in enumerate(todo, start=1):
        data = read_tile(tile, args.year)
        if data.model != basis.model:
            raise SystemExit(
                f"{tile.name} is from model {data.model}, the basis from {basis.model}"
            )
        mask, corrupt = pixel_mask(tile, data, boundary, args.max_scale)
        n_corrupt += corrupt
        for x, gx, gy in iter_pixels(data, mask, coords=True):
            assert gx is not None and gy is not None
            accumulate(sums, squares, counts, grid, (x - mean) @ components, gx, gy)
        done.add(tile.name)
        now = time.monotonic()
        if now - last_log >= LOG_INTERVAL or i == len(todo):
            log_progress(logger, "Tiles", i, len(todo), start)
            logger.info("  %d of %d tile(s) done in all", len(done), len(tiles))
            last_log = now
        if checkpoint.due() and i < len(todo):
            save()
    if todo:
        save()  # keep the sums if writing the outputs fails

    outside = geometry_mask(
        list(boundary.to_crs(GRID_CRS).geometry),
        out_shape=(grid.height, grid.width),
        transform=grid.transform,
    ).ravel()
    # Population standard deviation (ddof = 0) from E[x^2] - E[x]^2. The
    # scores are centred on the basis mean, so float64 keeps it accurate.
    # Computed in place: Norway with k = 128 has 1.8 GB per (cells, k) array.
    empty = (counts == 0) | outside
    n = counts[:, None].astype(np.float64)
    with np.errstate(invalid="ignore", divide="ignore"):
        mean = sums / n
        mean[empty] = np.nan
        write_components(pca_path.format("mean"), mean, "mean", grid, basis, args.year)
        std = squares / n
        std -= np.square(mean, out=mean)
        del mean
        np.sqrt(np.maximum(std, 0.0, out=std), out=std)
    std[empty | (counts < 2)] = np.nan
    write_components(pca_path.format("std"), std, "std", grid, basis, args.year)
    del std

    nvalid = np.where(outside, -1, counts).astype(np.int32)
    profile = geotiff_profile(
        GRID_CRS, grid.transform, grid.width, grid.height, "int32", -1
    )
    with rasterio.open(nvalid_path, "w", **profile) as dst:
        dst.write(nvalid.reshape(1, grid.height, grid.width))
        dst.set_band_description(1, "used 10 m pixels")
    logger.info("Wrote %s", nvalid_path)

    covered = counts[~empty]
    q = np.percentile(covered, [5, 50, 95]).astype(int) if covered.size else [0] * 3
    logger.info(
        "%d of %d cells in the area have data; used 10 m pixels per cell: "
        "5%%=%d, median=%d, 95%%=%d (a full land cell has ~10,000). "
        "%d pixels dropped for corrupt scales.",
        covered.size,
        int((~outside).sum()),
        *q,
        n_corrupt,
    )
    checkpoint.remove()


if __name__ == "__main__":
    main()
