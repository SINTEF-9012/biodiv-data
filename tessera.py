"""Shared helpers for TESSERA Earth embeddings (10 m, 128 dimensions).

TESSERA is read from the public zarr store through ``geotessera``, in tiles
of ``DLON`` x ``DLAT`` degrees. A tile is cached as two GeoTIFFs in the UTM
zone of the store, without resampling:

- ``input/tessera/<year>/<tile>_embeddings.tif``: 128 int8 bands
- ``input/tessera/<year>/<tile>_scales.tif``: float32 scale per pixel
  (NaN = water, +inf = no data)

The embedding of a pixel is ``int8 value * scale``. Water has embeddings
too; only pixels whose centre is inside the area are used, so the sea is
left out but lakes are kept. A tile's UTM window is a
little larger than the tile, so neighbouring windows overlap; every pixel
belongs to the one tile that holds its centre in longitude/latitude, and is
only used there.
"""

import argparse
import logging
import math
import os
from collections.abc import Iterator
from dataclasses import dataclass

import geopandas as gpd
import numpy as np
import rasterio
from affine import Affine
from pyproj import Transformer
from rasterio.features import geometry_mask
from shapely.geometry import box

from grid import GRID_CRS
from paths import input_dir, work_dir

logger = logging.getLogger(__name__)

N_BANDS = 128
DEFAULT_YEAR = 2024
# Tile size in degrees. 0.25 divides the 6-degree UTM zones, so a tile never
# straddles a zone seam and all its pixels are in one zone of the store.
DLON = 0.25
DLAT = 0.125
# Scales above this are corrupt (seen up to ~1e28); such pixels are dropped.
MAX_SCALE = 100.0
STRIP_ROWS = 256  # rows dequantized at a time


@dataclass(frozen=True)
class Tile:
    """A ``DLON`` x ``DLAT`` degree tile, given by its south-west corner index.

    Attributes
    ----------
    i, j : int
        Corner at longitude ``i * DLON`` and latitude ``j * DLAT``.
    """

    i: int
    j: int

    @property
    def bbox(self) -> tuple[float, float, float, float]:
        """``(min_lon, min_lat, max_lon, max_lat)`` in degrees."""
        return (self.i * DLON, self.j * DLAT, (self.i + 1) * DLON, (self.j + 1) * DLAT)

    @property
    def name(self) -> str:
        """For example ``"E010.250_N63.375"``."""
        lon, lat = self.i * DLON, self.j * DLAT
        return f"E{lon:07.3f}_N{lat:06.3f}"


@dataclass
class TileData:
    """A cached tile in memory.

    Attributes
    ----------
    emb : numpy.ndarray
        int8 embeddings, shape ``(N_BANDS, H, W)``.
    scales : numpy.ndarray
        float32 scales, shape ``(H, W)``.
    transform : affine.Affine
        Transform of the window in ``crs``.
    crs : str
        UTM CRS of the window.
    model : str
        TESSERA model version the tile was downloaded from.
    """

    emb: np.ndarray
    scales: np.ndarray
    transform: Affine
    crs: str
    model: str


def add_year_argument(parser: argparse.ArgumentParser) -> None:
    """Add ``--year`` (stored as ``args.year``).

    Parameters
    ----------
    parser : argparse.ArgumentParser
        Parser to add the flag to.
    """
    parser.add_argument(
        "--year",
        type=int,
        default=DEFAULT_YEAR,
        help="TESSERA year (default: %(default)s)",
    )


def parse_shard(value: str) -> tuple[int, int]:
    """Parse ``"i/n"`` into ``(i, n)`` with ``0 <= i < n``.

    Parameters
    ----------
    value : str
        Shard as ``"i/n"``, e.g. ``"0/4"``.

    Returns
    -------
    tuple of int
        ``(i, n)``.

    Raises
    ------
    argparse.ArgumentTypeError
        If ``value`` is malformed.
    """
    try:
        i, n = (int(v) for v in value.split("/"))
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected i/n, got {value!r}") from None
    if not 0 <= i < n:
        raise argparse.ArgumentTypeError(f"need 0 <= i < n, got {value!r}")
    return i, n


def tiles_for_boundary(boundary_wgs84: gpd.GeoDataFrame) -> list[Tile]:
    """List the tiles that intersect the boundary.

    Parameters
    ----------
    boundary_wgs84 : geopandas.GeoDataFrame
        Area boundary in EPSG:4326.

    Returns
    -------
    list of Tile
        Sorted south to north, then west to east.
    """
    geom = boundary_wgs84.geometry.iloc[0]
    minx, miny, maxx, maxy = geom.bounds
    tiles = []
    for j in range(math.floor(miny / DLAT), math.ceil(maxy / DLAT)):
        for i in range(math.floor(minx / DLON), math.ceil(maxx / DLON)):
            tile = Tile(i, j)
            if geom.intersects(box(*tile.bbox)):
                tiles.append(tile)
    logger.info("%d tile(s) of %g x %g degrees cover the area", len(tiles), DLON, DLAT)
    return tiles


def tile_paths(tile: Tile, year: int) -> tuple[str, str]:
    """Return the cached embeddings and scales paths of a tile.

    Parameters
    ----------
    tile : Tile
        The tile.
    year : int
        TESSERA year.

    Returns
    -------
    tuple of str
        ``(embeddings_path, scales_path)``.
    """
    folder = os.path.join(input_dir("tessera"), str(year))
    return (
        os.path.join(folder, f"{tile.name}_embeddings.tif"),
        os.path.join(folder, f"{tile.name}_scales.tif"),
    )


def basis_path(area: str, year: int) -> str:
    """Return the default path of the PCA basis fitted on an area.

    Parameters
    ----------
    area : str
        Area key of the fit.
    year : int
        TESSERA year.

    Returns
    -------
    str
        For example ``"work/tessera/pca_norway_2024.npz"``.
    """
    return os.path.join(work_dir("tessera"), f"pca_{area}_{year}.npz")


def cached_tiles(tiles: list[Tile], year: int, skip_missing: bool) -> list[Tile]:
    """Return the tiles that are in the cache.

    Parameters
    ----------
    tiles : list of Tile
        Tiles needed.
    year : int
        TESSERA year.
    skip_missing : bool
        Log and leave out missing tiles instead of failing (for testing).

    Returns
    -------
    list of Tile
        The cached tiles.

    Raises
    ------
    SystemExit
        If tiles are missing and ``skip_missing`` is False.
    """
    missing = [t for t in tiles if not is_cached(t, year)]
    if missing and not skip_missing:
        raise SystemExit(
            f"{len(missing)} of {len(tiles)} tile(s) are not in the cache, "
            f"e.g. {missing[0].name}. Run tessera_download.py first."
        )
    if missing:
        logger.warning(
            "Skipping %d of %d tile(s) not in the cache", len(missing), len(tiles)
        )
    return [t for t in tiles if t not in missing]


def is_cached(tile: Tile, year: int) -> bool:
    """Return True if both files of a tile are in the cache."""
    return all(os.path.exists(p) for p in tile_paths(tile, year))


def read_tile(tile: Tile, year: int) -> TileData:
    """Read a cached tile.

    Parameters
    ----------
    tile : Tile
        The tile.
    year : int
        TESSERA year.

    Returns
    -------
    TileData
        Embeddings, scales and georeferencing.
    """
    emb_path, scales_path = tile_paths(tile, year)
    with rasterio.open(emb_path) as src:
        emb = src.read()
        transform, crs = src.transform, src.crs.to_string()
        model = src.tags().get("TESSERA_MODEL", "unknown")
    with rasterio.open(scales_path) as src:
        scales = src.read(1)
    return TileData(emb, scales, transform, crs, model)


def pixel_mask(
    tile: Tile,
    data: TileData,
    area_wgs84: gpd.GeoDataFrame | None = None,
    max_scale: float = MAX_SCALE,
) -> tuple[np.ndarray, int]:
    """Select the pixels of a tile to use.

    A pixel is used if its scale is finite (not water, not no-data) and at
    most ``max_scale``, its centre lies in the tile (half-open in longitude
    and latitude), and, if ``area_wgs84`` is given, its centre lies in the
    area.

    Parameters
    ----------
    tile : Tile
        The tile.
    data : TileData
        The tile's data.
    area_wgs84 : geopandas.GeoDataFrame, optional
        Area boundary in EPSG:4326. Default None (no area test).
    max_scale : float, optional
        Largest valid scale. Default ``MAX_SCALE``.

    Returns
    -------
    mask : numpy.ndarray
        Boolean ``(H, W)``, True for pixels to use.
    n_corrupt : int
        Pixels in the tile (and area) dropped for a scale above ``max_scale``.
    """
    height, width = data.scales.shape
    cols, rows = np.meshgrid(np.arange(width) + 0.5, np.arange(height) + 0.5)
    xs, ys = data.transform * (cols, rows)
    lon, lat = Transformer.from_crs(data.crs, "EPSG:4326", always_xy=True).transform(
        xs, ys
    )
    min_lon, min_lat, max_lon, max_lat = tile.bbox
    mask = (lon >= min_lon) & (lon < max_lon) & (lat >= min_lat) & (lat < max_lat)
    if area_wgs84 is not None:
        mask &= geometry_mask(
            list(area_wgs84.to_crs(data.crs).geometry),
            out_shape=(height, width),
            transform=data.transform,
            invert=True,
        )
    finite = np.isfinite(data.scales)
    corrupt = finite & (np.abs(data.scales) > max_scale)
    n_corrupt = int((mask & corrupt).sum())
    mask &= finite & ~corrupt
    return mask, n_corrupt


def iter_pixels(
    data: TileData, mask: np.ndarray, coords: bool = False
) -> Iterator[tuple[np.ndarray, np.ndarray | None, np.ndarray | None]]:
    """Dequantize the selected pixels of a tile, ``STRIP_ROWS`` rows at a time.

    Parameters
    ----------
    data : TileData
        The tile's data.
    mask : numpy.ndarray
        Boolean ``(H, W)`` from :func:`pixel_mask`.
    coords : bool, optional
        Also return the pixel centres in ``GRID_CRS``. Default False.

    Yields
    ------
    x : numpy.ndarray
        float64 embeddings, shape ``(n, N_BANDS)``.
    gx, gy : numpy.ndarray or None
        Pixel centres in ``GRID_CRS``, shape ``(n,)``, if ``coords``.
    """
    to_grid = Transformer.from_crs(data.crs, GRID_CRS, always_xy=True)
    for top in range(0, mask.shape[0], STRIP_ROWS):
        r, c = np.nonzero(mask[top : top + STRIP_ROWS])
        if r.size == 0:
            continue
        r += top
        x = data.emb[:, r, c].T.astype(np.float64)
        x *= data.scales[r, c][:, None]
        if not coords:
            yield x, None, None
            continue
        px, py = data.transform * (c + 0.5, r + 0.5)
        gx, gy = to_grid.transform(px, py)
        yield x, np.asarray(gx), np.asarray(gy)


@dataclass
class Basis:
    """PCA basis fitted on TESSERA pixels.

    Attributes
    ----------
    mean : numpy.ndarray
        Mean embedding, shape ``(N_BANDS,)``.
    components : numpy.ndarray
        Principal axes as rows, by decreasing variance, ``(N_BANDS, N_BANDS)``.
    explained_variance : numpy.ndarray
        Variance along each axis, shape ``(N_BANDS,)``.
    n_pixels : int
        Number of 10 m pixels the basis was fitted on.
    area : str
        Area key of the fit.
    year : int
        TESSERA year of the fit.
    model : str
        TESSERA model version of the fitted embeddings.
    """

    mean: np.ndarray
    components: np.ndarray
    explained_variance: np.ndarray
    n_pixels: int
    area: str
    year: int
    model: str

    @property
    def explained_variance_ratio(self) -> np.ndarray:
        """Fraction of the total variance along each axis."""
        return self.explained_variance / self.explained_variance.sum()

    def save(self, path: str) -> None:
        """Write the basis to an ``.npz`` file."""
        np.savez(
            path,
            mean=self.mean,
            components=self.components,
            explained_variance=self.explained_variance,
            n_pixels=self.n_pixels,
            area=self.area,
            year=self.year,
            model=self.model,
        )

    @classmethod
    def load(cls, path: str) -> "Basis":
        """Read a basis written by :meth:`save`."""
        with np.load(path) as z:
            return cls(
                z["mean"],
                z["components"],
                z["explained_variance"],
                int(z["n_pixels"]),
                str(z["area"]),
                int(z["year"]),
                str(z["model"]),
            )
