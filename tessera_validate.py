#!/usr/bin/env python3
"""
Validate the streaming TESSERA PCA against batch PCA on a pixel subset.

All pixels of an area don't fit in memory (Trøndelag: ~420 million pixels,
~430 GB as float64), so a seeded random subset of the pixels the fit uses is
drawn in one pass over the cached tiles. Subsets of the requested fractions
are nested: each pixel gets a uniform random number u and belongs to every
subset with fraction > u.

Check 1, implementation (largest fraction): the same subset goes through
batch PCA (SVD of the centred data, via a blockwise QR) and through the streaming
``Moments`` of tessera_fit.py, fed tile by tile and strip by strip as in the
real fit, and once more with the tiles in reverse order. Both see the same
pixels, so they should agree to rounding error (~1e-10); anything larger is
a bug.

Check 2, sampling (every fraction): batch PCA on each subset is compared
with the full streaming basis from tessera_fit.py. Differences here are
sampling noise. Per-component directions are compared with |cos|; whole
k-dimensional subspaces with principal angles, which ignore rotations among
components of nearly equal variance.

Writes to work/tessera/validation/<area>_<year>/:
    check1_components.csv      eigenvalues and |cos| per component
    check2_components.csv      the same per fraction, against the full basis
    check2_subspaces.csv       largest principal angle per fraction and k
    validation.png             scree plots, |cos| and principal angles

Memory: about 5 x fraction x pixels x 1 KB, measured (1 % of Trøndelag:
~22 GB; 0.25 % of mainland Norway: ~42 GB).

Usage:
    uv run tessera_validate.py --trondelag
    uv run tessera_validate.py --trondelag --fractions 0.001 0.002 --seed 1
"""

import argparse
import logging
import os
import time
from dataclasses import dataclass

import geopandas as gpd
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from scipy.linalg import subspace_angles

from boundary import add_area_argument, get_boundary
from paths import work_dir
from progress import log_progress
from tessera import (
    MAX_SCALE,
    N_BANDS,
    Basis,
    Tile,
    add_year_argument,
    basis_path,
    cached_tiles,
    iter_pixels,
    pixel_mask,
    read_tile,
    tiles_for_boundary,
)
from tessera_fit import Moments, eigen_basis

logger = logging.getLogger(__name__)

LOG_INTERVAL = 30.0  # seconds between progress messages
QR_BLOCK_ROWS = 1_000_000  # rows per block in the batch PCA (~1 GB)
SUBSPACE_KS = (2, 4, 8, 16, 32, 64)  # subspace sizes for principal angles
N_SCORE_ROWS = 100_000  # subset rows used to compare scores


def sample_tiles(
    tiles: list[Tile],
    year: int,
    boundary: gpd.GeoDataFrame,
    fraction: float,
    seed: int,
    max_scale: float,
) -> tuple[list[np.ndarray], list[np.ndarray], Moments, str]:
    """Draw the pixel subset and stream it through ``Moments``.

    Parameters
    ----------
    tiles : list of Tile
        Cached tiles of the area.
    year : int
        TESSERA year.
    boundary : geopandas.GeoDataFrame
        Area boundary in EPSG:4326.
    fraction : float
        Largest subset fraction.
    seed : int
        Seed; each tile's draws depend only on it and the tile.
    max_scale : float
        Largest valid scale.

    Returns
    -------
    blocks : list of numpy.ndarray
        Sampled float64 pixels, one ``(n, N_BANDS)`` block per tile.
    draws : list of numpy.ndarray
        The uniform number of each sampled pixel, one block per tile.
    moments : Moments
        Streaming moments of the subset, fed strip by strip in tile order.
    model : str
        TESSERA model of the tiles.
    """
    blocks, draws = [], []
    moments = Moments(N_BANDS)
    models = set()
    n_used = 0
    start = last_log = time.monotonic()
    for done, tile in enumerate(tiles, start=1):
        data = read_tile(tile, year)
        models.add(data.model)
        mask, _ = pixel_mask(tile, data, boundary, max_scale)
        n_used += int(mask.sum())
        u = np.random.default_rng([seed, tile.i, tile.j]).random(int(mask.sum()))
        offset = 0
        tile_x, tile_u = [], []
        for x, _, _ in iter_pixels(data, mask):
            ub = u[offset : offset + len(x)]
            offset += len(x)
            keep = ub < fraction
            moments.add(x[keep])
            tile_x.append(x[keep])
            tile_u.append(ub[keep])
        blocks.append(np.concatenate(tile_x) if tile_x else np.empty((0, N_BANDS)))
        draws.append(np.concatenate(tile_u) if tile_u else np.empty(0))
        now = time.monotonic()
        if now - last_log >= LOG_INTERVAL or done == len(tiles):
            log_progress(logger, "Tiles", done, len(tiles), start)
            logger.info(
                "  %d of %d used pixels sampled (%.3f%%), %.2f GB",
                moments.n,
                n_used,
                100 * moments.n / max(n_used, 1),
                moments.n * N_BANDS * 8 / 1e9,
            )
            last_log = now
    if len(models) != 1:
        raise SystemExit(f"Tiles come from different TESSERA models: {models}")
    return blocks, draws, moments, models.pop()


@dataclass
class BatchPCA:
    """Exact PCA of a pixel subset, from the SVD of the centred data.

    Attributes
    ----------
    mean_ : numpy.ndarray
        Mean pixel, ``(N_BANDS,)``.
    components_ : numpy.ndarray
        Principal axes as rows, ``(N_BANDS, N_BANDS)``, largest variance first.
    explained_variance_ : numpy.ndarray
        Variance along each axis, ``(N_BANDS,)``.
    """

    mean_: np.ndarray
    components_: np.ndarray
    explained_variance_: np.ndarray

    def transform(self, x: np.ndarray) -> np.ndarray:
        """Return the principal component scores of ``x``."""
        return (x - self.mean_) @ self.components_.T


def batch_pca(x: np.ndarray, block_rows: int = QR_BLOCK_ROWS) -> BatchPCA:
    """Fit an exact PCA by SVD of the centred data, via a blockwise QR.

    The centred data ``Xc = Q R`` is reduced to its ``(N_BANDS, N_BANDS)``
    triangular factor ``R`` with Householder QR, one block of rows at a time
    (``R`` of ``[R_previous; block]``). ``Xc`` and ``R`` have the same right
    singular vectors and singular values, so the SVD of ``R`` is the SVD of
    ``Xc``. Unlike one SVD of all of ``Xc``, no LAPACK call sees more than
    ``2**31`` elements (32-bit LAPACK indices) and no centred copy of ``x``
    is made. The covariance matrix is never formed.

    Parameters
    ----------
    x : numpy.ndarray
        Pixels, ``(n, N_BANDS)``.
    block_rows : int
        Rows per QR block.

    Returns
    -------
    BatchPCA
    """
    n = len(x)
    mean = x.mean(axis=0)
    r = np.empty((0, x.shape[1]))
    start = last_log = time.monotonic()
    for i in range(0, n, block_rows):
        r = np.linalg.qr(np.vstack([r, x[i : i + block_rows] - mean]), mode="r")
        now = time.monotonic()
        if now - last_log >= LOG_INTERVAL:
            log_progress(logger, "Batch PCA (QR)", min(i + block_rows, n), n, start)
            last_log = now
    _, s, vt = np.linalg.svd(r)
    return BatchPCA(mean, vt, s**2 / (n - 1))


def abs_cos(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Return ``|cos|`` between matching rows of two component matrices."""
    return np.abs(np.sum(a * b, axis=1))


def check1(
    x: np.ndarray, batch: BatchPCA, moments: Moments, reverse: Moments
) -> pd.DataFrame:
    """Compare streaming and batch PCA on the same pixels, and log a summary.

    Parameters
    ----------
    x : numpy.ndarray
        The subset, ``(n, N_BANDS)``.
    batch : BatchPCA
        Batch PCA of ``x``.
    moments, reverse : Moments
        Streaming moments of ``x`` in tile order and in reverse tile order.

    Returns
    -------
    pandas.DataFrame
        Per component: eigenvalues of both, their relative difference and the
        ``|cos|`` between the axes.
    """
    comps, var = eigen_basis(moments)
    cov_b = np.cov(x, rowvar=False)
    cov_s = moments.covariance()
    norm = np.linalg.norm(cov_b)
    logger.info("Check 1: streaming vs batch on the same %d pixels", len(x))
    logger.info(
        "  mean:         max |diff| %.2e (max |mean| %.2e)",
        np.abs(moments.mean - batch.mean_).max(),
        np.abs(batch.mean_).max(),
    )
    logger.info(
        "  covariance:   relative Frobenius diff %.2e vs numpy.cov",
        np.linalg.norm(cov_s - cov_b) / norm,
    )
    logger.info(
        "  tile order:   relative Frobenius diff %.2e, forward vs reverse",
        np.linalg.norm(cov_s - reverse.covariance()) / norm,
    )
    ev_b = batch.explained_variance_
    rel = np.abs(var - ev_b) / ev_b[0]
    cos = abs_cos(comps, batch.components_)
    logger.info("  eigenvalues:  max |diff| / largest eigenvalue %.2e", rel.max())
    for k in (8, 32, N_BANDS):
        logger.info("  |cos|:        min over PC1-PC%d %.12f", k, cos[:k].min())

    rows = x[:N_SCORE_ROWS]
    signs = np.sign(np.sum(comps * batch.components_, axis=1))
    s_stream = (rows - moments.mean) @ (comps * signs[:, None]).T
    s_batch = batch.transform(rows)
    logger.info(
        "  scores:       max |diff| %.2e over %d pixels (score std PC1 %.2f)",
        np.abs(s_stream - s_batch).max(),
        len(rows),
        s_batch[:, 0].std(),
    )
    return pd.DataFrame(
        {
            "component": np.arange(1, N_BANDS + 1),
            "eigenvalue_batch": ev_b,
            "eigenvalue_streaming": var,
            "abs_diff_over_largest": rel,
            "abs_cos": cos,
        }
    )


def check2(
    x: np.ndarray, u: np.ndarray, fractions: list[float], largest: BatchPCA, full: Basis
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Compare batch PCA on each subset with the full streaming basis.

    Parameters
    ----------
    x : numpy.ndarray
        The largest subset, ``(n, N_BANDS)``.
    u : numpy.ndarray
        Uniform number of each row of ``x``.
    fractions : list of float
        Subset fractions, ascending; the last one is all of ``x``.
    largest : BatchPCA
        Batch PCA of all of ``x``.
    full : Basis
        Streaming basis fitted on all pixels.

    Returns
    -------
    components : pandas.DataFrame
        Per fraction and component: eigenvalues, relative difference, ``|cos|``.
    subspaces : pandas.DataFrame
        Per fraction and k: largest and mean principal angle in degrees.
    """
    comp_rows, sub_rows = [], []
    logger.info(
        "Check 2: batch PCA on subsets vs the full basis (%d pixels)", full.n_pixels
    )
    for f in fractions:
        if f == fractions[-1]:
            n, pca = len(x), largest
        else:
            sub = x[u < f]
            n, pca = len(sub), batch_pca(sub)
            del sub
        rel = (
            np.abs(pca.explained_variance_ - full.explained_variance)
            / full.explained_variance
        )
        cos = abs_cos(pca.components_, full.components)
        comp_rows.append(
            pd.DataFrame(
                {
                    "fraction": f,
                    "n_pixels": n,
                    "component": np.arange(1, N_BANDS + 1),
                    "eigenvalue_subset": pca.explained_variance_,
                    "eigenvalue_full": full.explained_variance,
                    "rel_diff": rel,
                    "abs_cos": cos,
                }
            )
        )
        angles = []
        for k in SUBSPACE_KS:
            a = np.degrees(
                subspace_angles(pca.components_[:k].T, full.components[:k].T)
            )
            sub_rows.append(
                {
                    "fraction": f,
                    "n_pixels": n,
                    "k": k,
                    "max_angle_deg": a.max(),
                    "mean_angle_deg": a.mean(),
                }
            )
            angles.append(f"k={k}: {a.max():.2f}")
        logger.info(
            "  %.3f%% (%d px): eigenvalue rel diff PC1-8 max %.2e; |cos| PC1-8 min %.4f; "
            "largest principal angle (deg) %s",
            100 * f,
            n,
            rel[:8].max(),
            cos[:8].min(),
            ", ".join(angles),
        )
    return pd.concat(comp_rows), pd.DataFrame(sub_rows)


def plot(
    c1: pd.DataFrame,
    c2: pd.DataFrame,
    subspaces: pd.DataFrame,
    full: Basis,
    path: str,
) -> None:
    """Draw scree plots, ``|cos|`` per component and principal angles."""
    fig, axes = plt.subplots(1, 3, figsize=(15, 4.5), constrained_layout=True)
    k = c1["component"]

    ax = axes[0]
    ax.plot(k, full.explained_variance_ratio, "k-", lw=2, label="streaming, all pixels")
    total_b = c1["eigenvalue_batch"].sum()
    ax.plot(k, c1["eigenvalue_batch"] / total_b, "C0--", label="batch, largest subset")
    ax.plot(
        k,
        c1["eigenvalue_streaming"] / total_b,
        "C1:",
        label="streaming, largest subset",
    )
    ax.set(
        yscale="log",
        xlabel="component",
        ylabel="explained variance ratio",
        title="Scree plot",
    )
    ax.legend()

    ax = axes[1]
    ax.plot(
        k, c1["abs_cos"], "k-", lw=2, label="check 1: streaming vs batch, same pixels"
    )
    for i, f in enumerate(np.unique(c2["fraction"])):
        g = c2[c2["fraction"] == f]
        ax.plot(
            g["component"],
            g["abs_cos"],
            f"C{i}-",
            alpha=0.7,
            label=f"check 2: {100 * f:g}% subset vs full",
        )
    ax.set(
        xlabel="component",
        ylabel="|cos|",
        title="Component directions",
        ylim=(-0.02, 1.02),
    )
    ax.legend(fontsize=8, loc="lower left", framealpha=0.9)

    ax = axes[2]
    for i, f in enumerate(np.unique(subspaces["fraction"])):
        g = subspaces[subspaces["fraction"] == f]
        ax.plot(
            g["k"], g["max_angle_deg"], f"C{i}o-", label=f"{100 * f:g}% subset vs full"
        )
    ax.set_xscale("log", base=2)
    ax.minorticks_off()
    ax.set_xticks(SUBSPACE_KS, [str(s) for s in SUBSPACE_KS])
    ax.set(
        xlabel="k (first k components)",
        ylabel="largest principal angle (deg)",
        title="Subspaces (check 2)",
    )
    ax.legend()

    fig.savefig(path, dpi=150)
    plt.close(fig)


def main() -> None:
    """Run both checks on the chosen area."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    add_area_argument(parser)
    add_year_argument(parser)
    parser.add_argument(
        "--fractions",
        type=float,
        nargs="+",
        default=[0.0025, 0.005, 0.01],
        help="Subset fractions; the largest is used for check 1 (default: %(default)s)",
    )
    parser.add_argument(
        "--seed", type=int, default=0, help="Random seed (default: %(default)s)"
    )
    parser.add_argument(
        "--basis",
        default=None,
        help="Full streaming basis (default: work/tessera/pca_<area>_<year>.npz)",
    )
    parser.add_argument(
        "--max-scale",
        type=float,
        default=MAX_SCALE,
        help="Drop pixels with a larger (corrupt) scale (default: %(default)s)",
    )
    parser.add_argument(
        "--max-tiles",
        type=int,
        default=None,
        help="Use only this many tiles, spread over the area (for testing)",
    )
    parser.add_argument(
        "--skip-missing",
        action="store_true",
        help="Leave out tiles that are not cached instead of failing (for testing)",
    )
    args = parser.parse_args()
    fractions = sorted(args.fractions)
    if fractions[0] <= 0 or fractions[-1] > 1:
        parser.error("fractions must be in (0, 1]")
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )

    full = Basis.load(args.basis or basis_path(args.area, args.year))
    if full.area != args.area or full.year != args.year:
        raise SystemExit(
            f"Basis is for {full.area} {full.year}, not {args.area} {args.year}"
        )
    logger.info(
        "Full basis: %s %d, %d pixels; largest subset %.3f%% -> ~%.1f GB of pixels",
        full.area,
        full.year,
        full.n_pixels,
        100 * fractions[-1],
        fractions[-1] * full.n_pixels * N_BANDS * 8 / 1e9,
    )
    out_dir = os.path.join(
        work_dir("tessera"), "validation", f"{args.area}_{args.year}"
    )
    os.makedirs(out_dir, exist_ok=True)

    boundary = get_boundary(args.area)
    tiles = cached_tiles(tiles_for_boundary(boundary), args.year, args.skip_missing)
    if args.max_tiles is not None and args.max_tiles < len(tiles):
        tiles = tiles[:: len(tiles) // args.max_tiles][: args.max_tiles]
        logger.warning(
            "Using %d tiles only: check 2 compares against a basis fitted on all",
            len(tiles),
        )
    blocks, draws, moments, model = sample_tiles(
        tiles, args.year, boundary, fractions[-1], args.seed, args.max_scale
    )
    if model != full.model:
        raise SystemExit(f"Tiles are from model {model}, the basis from {full.model}")
    if args.skip_missing:
        logger.warning(
            "Tiles were skipped: check 2 compares against a basis fitted on more pixels"
        )

    reverse = Moments(N_BANDS)
    for block in reversed(blocks):
        reverse.add(block)
    x = np.concatenate(blocks)
    u = np.concatenate(draws)
    del blocks, draws

    batch = batch_pca(x)
    c1 = check1(x, batch, moments, reverse)
    c2, subspaces = check2(x, u, fractions, batch, full)

    c1.to_csv(
        os.path.join(out_dir, "check1_components.csv"),
        index=False,
        float_format="%.10g",
    )
    c2.to_csv(
        os.path.join(out_dir, "check2_components.csv"),
        index=False,
        float_format="%.10g",
    )
    subspaces.to_csv(
        os.path.join(out_dir, "check2_subspaces.csv"), index=False, float_format="%.6g"
    )
    plot(c1, c2, subspaces, full, os.path.join(out_dir, "validation.png"))
    logger.info("Wrote CSVs and validation.png to %s", out_dir)


if __name__ == "__main__":
    main()
