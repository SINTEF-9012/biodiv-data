#!/usr/bin/env python3
"""
Download TESSERA embeddings covering an area into input/tessera/<year>/.

Tiles within --buffer-km of the area boundary are included, so cells on the
coast and the border (and small islands the boundary leaves out) are covered.
The fit and projection still use only the pixels inside the boundary.

Each tile (0.25 x 0.125 degrees) is read from the public TESSERA zarr store
and written, still quantized and in its UTM zone, as two GeoTIFFs (see
tessera.py). Tiles already in the cache are skipped, so an interrupted run
resumes when rerun. Files are written under a temporary name and renamed
when complete.

On Slurm, --shard i/n splits the tiles over array tasks.

Usage:
    uv run tessera_download.py --trondelag
    uv run tessera_download.py --norway --workers 8 --shard 0/4
"""

import argparse
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
import rasterio

from boundary import add_area_argument, get_boundary
from progress import log_progress
from tessera import (
    DOWNLOAD_BUFFER_KM,
    N_BANDS,
    STORE_URL,
    Tile,
    add_year_argument,
    is_cached,
    parse_shard,
    tile_paths,
    tiles_for_boundary,
)

logger = logging.getLogger(__name__)

LOG_INTERVAL = 60.0  # seconds between progress messages


def _write(
    path: str, data: np.ndarray, profile: dict[str, object], tags: dict[str, str]
) -> None:
    """Write a GeoTIFF under a temporary name, then rename it to ``path``."""
    tmp = path.replace(".tif", ".tmp.tif")
    with rasterio.open(tmp, "w", **profile) as dst:
        dst.write(data)
        dst.update_tags(**tags)
    os.replace(tmp, path)


def download_tile(gt: object, tile: Tile, year: int) -> int:
    """Download one tile into the cache.

    Parameters
    ----------
    gt : geotessera.GeoTesseraZarr
        Open TESSERA store.
    tile : Tile
        Tile to download.
    year : int
        TESSERA year.

    Returns
    -------
    int
        Number of pixels with data (finite scale) in the tile's window.
    """
    emb, scales, transform, crs = gt.read_region_quantized(tile.bbox, year)  # type: ignore[attr-defined]
    if emb.shape[2] != N_BANDS:
        raise ValueError(f"{tile.name}: expected {N_BANDS} bands, got {emb.shape[2]}")
    height, width = scales.shape
    common = {
        "driver": "GTiff",
        "crs": crs,
        "transform": transform,
        "width": width,
        "height": height,
        "tiled": True,
        "blockxsize": 256,
        "blockysize": 256,
        "compress": "zstd",
        "BIGTIFF": "IF_SAFER",
    }
    tags = {
        "TESSERA_STORE": gt.url,  # type: ignore[attr-defined]
        "TESSERA_MODEL": str(gt.model_version),  # type: ignore[attr-defined]
        "TESSERA_YEAR": str(year),
        "TESSERA_TILE": tile.name,
    }
    emb_path, scales_path = tile_paths(tile, year)
    _write(scales_path, scales[None], {**common, "count": 1, "dtype": "float32"}, tags)
    # Embeddings last: a tile counts as cached once both files exist.
    _write(
        emb_path,
        np.ascontiguousarray(emb.transpose(2, 0, 1)),
        # Band interleave with horizontal differencing compresses to ~0.65 of
        # raw, like the store; pixel interleave barely compresses.
        {
            **common,
            "count": N_BANDS,
            "dtype": "int8",
            "interleave": "band",
            "predictor": 2,
        },
        tags,
    )
    return int(np.isfinite(scales).sum())


def main() -> None:
    """Download the TESSERA tiles covering the chosen area."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    add_area_argument(parser)
    add_year_argument(parser)
    parser.add_argument(
        "--workers",
        type=int,
        default=4,
        help="Tiles downloaded in parallel (default: %(default)s)",
    )
    parser.add_argument(
        "--shard",
        type=parse_shard,
        default=(0, 1),
        help="Only download every n-th tile, starting at i, given as i/n "
        "(default: 0/1, all tiles)",
    )
    parser.add_argument(
        "--buffer-km",
        type=float,
        default=DOWNLOAD_BUFFER_KM,
        help="Also download tiles within this distance of the boundary "
        "(default: %(default)s)",
    )
    parser.add_argument(
        "--max-tiles",
        type=int,
        default=None,
        help="Stop after this many tiles (for testing)",
    )
    args = parser.parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    from geotessera import GeoTesseraZarr  # slow import; after argument checks

    shard, n_shards = args.shard
    tiles = tiles_for_boundary(get_boundary(args.area), args.buffer_km)
    tiles = tiles[shard::n_shards]
    todo = [t for t in tiles if not is_cached(t, args.year)]
    logger.info(
        "Shard %d/%d: %d tile(s), %d already cached, %d to download",
        shard,
        n_shards,
        len(tiles),
        len(tiles) - len(todo),
        len(todo),
    )
    if args.max_tiles is not None:
        todo = todo[: args.max_tiles]
    if not todo:
        return
    os.makedirs(os.path.dirname(tile_paths(todo[0], args.year)[0]), exist_ok=True)

    gt = GeoTesseraZarr(store_url=STORE_URL)
    if args.year not in gt.years:
        raise SystemExit(f"Year {args.year} not in the store; available: {gt.years}")

    failed = []
    start = last_log = time.monotonic()
    with ThreadPoolExecutor(max_workers=args.workers) as ex:
        futures = {ex.submit(download_tile, gt, t, args.year): t for t in todo}
        for done, fut in enumerate(as_completed(futures), start=1):
            tile = futures[fut]
            try:
                n_valid = fut.result()
                logger.info("%s: done, %d pixels with data", tile.name, n_valid)
            except Exception as e:  # noqa: BLE001 - any failure: retry on rerun
                logger.warning("%s: FAILED: %s", tile.name, e)
                failed.append(tile.name)
            now = time.monotonic()
            if now - last_log >= LOG_INTERVAL or done == len(todo):
                log_progress(logger, "Tiles", done, len(todo), start)
                last_log = now

    if failed:
        logger.warning("%d tile(s) failed (rerun to retry): %s", len(failed), failed)
        raise SystemExit(1)
    logger.info("Done: %d tile(s) downloaded", len(todo))


if __name__ == "__main__":
    main()
