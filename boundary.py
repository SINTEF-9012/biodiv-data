"""Trøndelag county boundary shared by all covariate scripts."""

import io
import logging

import geopandas as gpd
import requests

logger = logging.getLogger(__name__)

# Maintained boundary file reflecting Norway's current counties (contains
# "Trøndelag", not the pre-2018 "Nord-/Sør-Trøndelag" split).
BOUNDARY_URL = (
    "https://raw.githubusercontent.com/robhop/fylker-og-kommuner/main/Fylker-M.geojson"
)


def get_trondelag_boundary() -> gpd.GeoDataFrame:
    """Fetch the Trøndelag county boundary as a single polygon.

    Returns
    -------
    geopandas.GeoDataFrame
        One-row frame with the dissolved Trøndelag geometry in EPSG:4326.

    Raises
    ------
    requests.HTTPError
        If the boundary file cannot be downloaded.
    RuntimeError
        If no feature named Trøndelag is found.
    """
    logger.info("Fetching county boundaries from %s", BOUNDARY_URL)
    resp = requests.get(BOUNDARY_URL, timeout=60)
    resp.raise_for_status()
    gdf = gpd.read_file(io.BytesIO(resp.content))
    if gdf.crs is None:
        gdf = gdf.set_crs("EPSG:4326")

    trondelag = gdf[
        gdf["fylkesnavn"].str.contains("Trøndelag", case=False, na=False)
    ].copy()
    if trondelag.empty:
        raise RuntimeError("No feature matching 'Trøndelag' found in boundary source.")

    # Source polygons can contain minor topology issues; repair before dissolving.
    trondelag["geometry"] = trondelag.geometry.buffer(0)
    trondelag = trondelag.dissolve().reset_index(drop=True)
    logger.info("Trøndelag boundary ready (bounds %s)", trondelag.total_bounds)
    return trondelag
