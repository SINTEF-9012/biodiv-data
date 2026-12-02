"""Default directory layout, relative to the repository root.

- ``input/<dataset>/``: downloaded source data
- ``work/<dataset>/``: temporary and cached files
- ``output/<dataset>_<area>/``: final GeoTIFFs
"""

import os

INPUT_DIR = "input"
WORK_DIR = "work"
OUTPUT_DIR = "output"


def input_dir(dataset: str) -> str:
    """Return the input folder of a dataset.

    Parameters
    ----------
    dataset : str
        Dataset name, e.g. ``"canopy"``.

    Returns
    -------
    str
        For example ``"input/canopy"``.
    """
    return os.path.join(INPUT_DIR, dataset)


def work_dir(dataset: str) -> str:
    """Return the work folder of a dataset.

    Parameters
    ----------
    dataset : str
        Dataset name, e.g. ``"canopy"``.

    Returns
    -------
    str
        For example ``"work/canopy"``.
    """
    return os.path.join(WORK_DIR, dataset)


def output_dir(dataset: str, area: str) -> str:
    """Return the output folder of a dataset and area.

    Parameters
    ----------
    dataset : str
        Dataset name, e.g. ``"soilgrids"``.
    area : str
        Area key, e.g. ``"trondelag"``.

    Returns
    -------
    str
        For example ``"output/soilgrids_trondelag"``.
    """
    return os.path.join(OUTPUT_DIR, f"{dataset}_{area}")
