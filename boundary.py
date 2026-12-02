"""Coverage areas (Trøndelag, mainland Norway) shared by all covariate scripts."""

import argparse
import io
import logging

import geopandas as gpd
import requests

logger = logging.getLogger(__name__)

# Maintained boundary file with Norway's current counties (contains
# "Trøndelag", not the pre-2018 "Nord-/Sør-Trøndelag" split). It covers
# mainland Norway only, without Svalbard and Jan Mayen.
BOUNDARY_URL = (
    "https://raw.githubusercontent.com/robhop/fylker-og-kommuner/main/Fylker-M.geojson"
)

# Area key (used in flags and file names) -> human-readable name.
AREAS = {"trondelag": "Trøndelag", "norway": "mainland Norway"}


def add_area_argument(parser: argparse.ArgumentParser) -> None:
    """Add the mutually exclusive, required ``--trondelag``/``--norway`` flags.

    The chosen area is stored as ``args.area`` (``"trondelag"`` or
    ``"norway"``).

    Parameters
    ----------
    parser : argparse.ArgumentParser
        Parser to add the flags to.
    """
    group = parser.add_mutually_exclusive_group(required=True)
    for key, name in AREAS.items():
        group.add_argument(
            f"--{key}",
            dest="area",
            action="store_const",
            const=key,
            help=f"Clip to {name}",
        )


def get_boundary(area: str) -> gpd.GeoDataFrame:
    """Fetch the boundary of a coverage area as a single polygon.

    Parameters
    ----------
    area : str
        ``"trondelag"`` for Trøndelag county, ``"norway"`` for mainland
        Norway (all counties).

    Returns
    -------
    geopandas.GeoDataFrame
        One-row frame with the dissolved geometry in EPSG:4326.

    Raises
    ------
    ValueError
        If ``area`` is unknown.
    requests.HTTPError
        If the boundary file cannot be downloaded.
    RuntimeError
        If no feature named Trøndelag is found.
    """
    if area not in AREAS:
        raise ValueError(f"Unknown area {area!r}; expected one of {list(AREAS)}")

    logger.info("Fetching county boundaries from %s", BOUNDARY_URL)
    resp = requests.get(BOUNDARY_URL, timeout=60)
    resp.raise_for_status()
    gdf = gpd.read_file(io.BytesIO(resp.content))
    if gdf.crs is None:
        gdf = gdf.set_crs("EPSG:4326")

    if area == "trondelag":
        gdf = gdf[gdf["fylkesnavn"].str.contains("Trøndelag", case=False, na=False)]
        if gdf.empty:
            raise RuntimeError("No feature matching 'Trøndelag' found.")
    selected = gdf.copy()

    # Source polygons can contain minor topology issues; repair before dissolving.
    selected["geometry"] = selected.geometry.buffer(0)
    selected = selected.dissolve().reset_index(drop=True)
    logger.info(
        "Boundary of %s ready (%d county feature(s), bounds %s)",
        AREAS[area],
        len(gdf),
        selected.total_bounds,
    )
    return selected
