#!/usr/bin/env python3
"""
Fit a PCA basis on the 10 m TESSERA pixels of an area, streaming.

The cached tiles (see tessera_download.py) are read one at a time. For every
used pixel (centre inside the area, not no-data, not corrupt) the
pixel count, mean and centred scatter matrix are accumulated, merging blocks
with the pairwise update of Chan et al. Memory stays at one tile plus a
128 x 128 matrix, and the result equals batch PCA on all pixels. At the end
the covariance is eigendecomposed.

The basis (mean, components, explained variance) is written to
work/tessera/pca_<area>_<year>.npz, for tessera_project.py.

Every --checkpoint-minutes the sums and the finished tiles are saved to
work/tessera/fit_<area>_<year>.state.npz. If the job is killed, rerun the
same command to continue; the result is the same as an uninterrupted run.
The checkpoint is removed once the basis is written.

Usage:
    uv run tessera_fit.py --trondelag
    uv run tessera_fit.py --norway
"""

import argparse
import logging
import os
import time

import numpy as np

from boundary import add_area_argument, get_boundary
from paths import work_dir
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

LOG_INTERVAL = 30.0  # seconds between progress messages


class Moments:
    """Running count, mean and centred scatter matrix of row vectors.

    Blocks are merged with the pairwise update of Chan, Golub and LeVeque
    (1979), which avoids the cancellation of accumulating raw sums.

    Attributes
    ----------
    n : int
        Number of rows seen.
    mean : numpy.ndarray
        Mean row, shape ``(d,)``.
    m2 : numpy.ndarray
        Sum of outer products of centred rows, shape ``(d, d)``.
    """

    def __init__(self, d: int) -> None:
        self.n = 0
        self.mean = np.zeros(d)
        self.m2 = np.zeros((d, d))

    def add(self, x: np.ndarray) -> None:
        """Add a block of rows.

        Parameters
        ----------
        x : numpy.ndarray
            float64 rows, shape ``(n, d)``.
        """
        nb = len(x)
        if nb == 0:
            return
        mb = x.mean(axis=0)
        xc = x - mb
        m2b = xc.T @ xc
        n = self.n + nb
        delta = mb - self.mean
        self.mean = self.mean + delta * (nb / n)
        self.m2 += m2b + np.outer(delta, delta) * (self.n * nb / n)
        self.n = n

    def covariance(self) -> np.ndarray:
        """Return the sample covariance, shape ``(d, d)``."""
        return self.m2 / (self.n - 1)


def eigen_basis(moments: Moments) -> tuple[np.ndarray, np.ndarray]:
    """Eigendecompose the covariance of accumulated moments.

    Components are sorted by decreasing variance. Each component's sign is
    chosen so that its largest absolute loading is positive, which makes
    repeated fits comparable.

    Parameters
    ----------
    moments : Moments
        Accumulated moments.

    Returns
    -------
    components : numpy.ndarray
        Principal axes as rows, shape ``(d, d)``.
    variance : numpy.ndarray
        Variance along each axis, shape ``(d,)``.
    """
    variance, vectors = np.linalg.eigh(moments.covariance())
    order = np.argsort(variance)[::-1]
    variance, components = variance[order], vectors[:, order].T
    largest = np.argmax(np.abs(components), axis=1)
    signs = np.sign(components[np.arange(len(components)), largest])
    return components * signs[:, None], np.clip(variance, 0, None)


def log_variance(basis: Basis) -> None:
    """Log the explained variance of the leading components."""
    ratio = basis.explained_variance_ratio
    cumulative = np.cumsum(ratio)
    for k in range(min(16, len(ratio))):
        logger.info(
            "PC%-3d %6.2f%% of variance (cumulative %6.2f%%)",
            k + 1,
            100 * ratio[k],
            100 * cumulative[k],
        )
    for target in (0.8, 0.9, 0.95, 0.99):
        k = int(np.searchsorted(cumulative, target)) + 1
        logger.info("%d component(s) explain %.0f%% of the variance", k, 100 * target)


def main() -> None:
    """Fit the PCA basis on the chosen area."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    add_area_argument(parser)
    add_year_argument(parser)
    parser.add_argument(
        "-o",
        "--output",
        default=None,
        help="Basis file (default: work/tessera/pca_<area>_<year>.npz)",
    )
    parser.add_argument(
        "--max-scale",
        type=float,
        default=MAX_SCALE,
        help="Drop pixels with a larger (corrupt) scale (default: %(default)s)",
    )
    add_run_arguments(parser)
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    output = args.output or basis_path(args.area, args.year)
    if os.path.dirname(output):
        os.makedirs(os.path.dirname(output), exist_ok=True)

    boundary = get_boundary(args.area)
    tiles = cached_tiles(tiles_for_boundary(boundary), args.year, args.skip_missing)
    tiles = spread_tiles(tiles, args.max_tiles)
    if not tiles:
        raise SystemExit("No cached tiles to fit on.")

    checkpoint = Checkpoint(
        os.path.join(work_dir("tessera"), f"fit_{args.area}_{args.year}.state.npz"),
        {
            "script": "tessera_fit",
            "area": args.area,
            "year": str(args.year),
            "max_scale": repr(args.max_scale),
            "tiles": tiles_id(tiles),
        },
        args.checkpoint_minutes,
        args.restart,
    )
    moments = Moments(N_BANDS)
    models: set[str] = set()
    n_corrupt = 0
    done: set[str] = set()
    state = checkpoint.load()
    if state is not None:
        arrays, done = state
        moments.n = int(arrays["n"])
        moments.mean = arrays["mean"]
        moments.m2 = arrays["m2"]
        n_corrupt = int(arrays["n_corrupt"])
        models = set(arrays["models"].tolist())
    todo = [t for t in tiles if t.name not in done]
    logger.info("%d of %d tile(s) to process", len(todo), len(tiles))

    def save() -> None:
        checkpoint.save(
            done,
            {
                "n": np.array(moments.n),
                "mean": moments.mean,
                "m2": moments.m2,
                "n_corrupt": np.array(n_corrupt),
                "models": np.array(sorted(models)),
            },
        )

    start = last_log = time.monotonic()
    for i, tile in enumerate(todo, start=1):
        data = read_tile(tile, args.year)
        models.add(data.model)
        mask, corrupt = pixel_mask(tile, data, boundary, args.max_scale)
        n_corrupt += corrupt
        for x, _, _ in iter_pixels(data, mask):
            moments.add(x)
        done.add(tile.name)
        now = time.monotonic()
        if now - last_log >= LOG_INTERVAL or i == len(todo):
            log_progress(logger, "Tiles", i, len(todo), start)
            logger.info(
                "  %d of %d tile(s) done in all; %d pixels, %d dropped for "
                "corrupt scales",
                len(done),
                len(tiles),
                moments.n,
                n_corrupt,
            )
            last_log = now
        if checkpoint.due() and i < len(todo):
            save()
    if todo:
        save()  # keep the sums if anything below fails

    if len(models) != 1:
        raise SystemExit(f"Tiles come from different TESSERA models: {models}")
    if moments.n < 2 * N_BANDS:
        raise SystemExit(f"Only {moments.n} pixels; too few to fit.")
    components, variance = eigen_basis(moments)
    basis = Basis(
        moments.mean,
        components,
        variance,
        moments.n,
        args.area,
        args.year,
        models.pop(),
    )
    log_variance(basis)
    basis.save(output)
    logger.info(
        "Wrote %s (fitted on %d pixels, %d dropped for corrupt scales)",
        output,
        basis.n_pixels,
        n_corrupt,
    )
    checkpoint.remove()


if __name__ == "__main__":
    main()
