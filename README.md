# Some Biodiversity Covariates

This repository contains scripts to download (or remotely access) globally available covariates to help scale biodiversity predictions from https://github.com/gjearevoll/BioDivMapping.

For now (testing phase), soil properties, canopy height and land evaporation are provided for the Trøndelag region.

All scripts clip to the same Trøndelag boundary, fetched at runtime from [robhop/fylker-og-kommuner](https://github.com/robhop/fylker-og-kommuner) (see `boundary.py`). Progress is logged with timestamps; long steps log elapsed and remaining time.

## Overview

- SoilGrids ([Website](https://isric.org/explore/soilgrids), [Viewer](https://soilgrids.org), [Paper 1](https://doi.org/10.5194/soil-7-217-2021), [Paper 2](https://doi.org/10.1016/j.iswcr.2022.08.001), [Paper 3](https://doi.org/10.5194/essd-2024-14), [Data Help](https://docs.isric.org/globaldata/soilgrids/), [Data](https://files.isric.org/soilgrids/latest/data/))
- ETH Canopy Height ([Website](https://langnico.github.io/globalcanopyheight/), [Viewer](https://nlang.users.earthengine.app/view/global-canopy-height-2020), [Paper](https://www.nature.com/articles/s41559-023-02206-6), [Data Help](https://www.research-collection.ethz.ch/entities/researchdata/2ecca65c-bc7b-4e72-9b62-534d606a062e), [Data](https://libdrive.ethz.ch/index.php/s/cO8or7iOe5dT2Rt))
- CCI Land Evaporation ([Website](https://climate.esa.int/en/projects/Land-Evaporation/))

## Prerequisites

0. Install `uv` from https://docs.astral.sh/uv/.
1. Sync packages
```sh
$ uv sync
```

## Soilgrids

Without arguments, the script only fetches mean pH at 0-5cm. To produce all layers in the table below, run

```sh
$ uv run soilgrids_trondelag.py --variable bdod cec cfvo clay nitrogen ocd phh2o sand silt soc --depth 0-5cm
$ uv run soilgrids_trondelag.py --variable ocs --depth 0-30cm
```

Organic carbon stock (`ocs`) only exists for 0-30cm, hence the second command. Other depths (`5-15cm`, `15-30cm`, `30-60cm`, `60-100cm`, `100-200cm`) and `--stat uncertainty` are also available; see `uv run soilgrids_trondelag.py --help`.

This generates the following files (in `soilgrids_trondelag_output`)

| File | Variable | Unit | Depth |
| ---- | ---- | ---- | ---- |
| `bdod_0-5cm_mean_trondelag_utm33n.tif` | Bulk Density | cg/cm3 | 0-5cm |
| `cec_0-5cm_mean_trondelag_utm33n.tif` | Cation Exchange Capacity at pH7 | mmol(c)/kg | 0-5cm |
| `cfvo_0-5cm_mean_trondelag_utm33n.tif` | Coarse Fragments Volume | cm3/dm3 | 0-5cm |
| `clay_0-5cm_mean_trondelag_utm33n.tif` | Clay Content | g/kg | 0-5cm |
| `nitrogen_0-5cm_mean_trondelag_utm33n.tif` | Nitrogen Content | cg/kg | 0-5cm |
| `ocd_0-5cm_mean_trondelag_utm33n.tif` | Organic Carbon Density | hg/m3 | 0-5cm |
| `ocs_0-30cm_mean_trondelag_utm33n.tif` | Organic Carbon Stock | t/ha | 0-30cm |
| `phh2o_0-5cm_mean_trondelag_utm33n.tif` | pH in Water | ph*10 | 0-5cm |
| `sand_0-5cm_mean_trondelag_utm33n.tif` | Sand| g/kg | 0-5cm |
| `silt_0-5cm_mean_trondelag_utm33n.tif` | Silt | g/kg | 0-5cm |
| `soc_0-5cm_mean_trondelag_utm33n.tif` | Soil Organic Carbon | dg/kg | 0-5cm |

See also https://docs.isric.org/globaldata/soilgrids/SoilGrids_faqs_01.html#sec-faq2.

## ETH Canopy Height

First, download tiles containing Trøndelag

```sh
$ ./canopy_trondelag_download_tiles.sh
```

Then clip to Trøndelag boundary

```sh
$ uv run canopy_trondelag_local.py --tile-dir canopy_tiles
```

This generates the file `canopy_trondelag_output/canopy_height_trondelag_10m.tif`

You can also use `uv run canopy_trondelag.py`, which reads the remotely hosted global raster and writes the same file, but it's very slow to avoid being rate limited.

## CCI Land Evaporation

This is a pre-production dataset and not publicly available yet. We will update the scripts once it is.

First, download files from the FTP server into the following directory structure

```sh
$ tree -L 3 data
data
└── cci-evaporation
    └── yearly
        ├── E
        ├── Eb
        ├── Ec
        ├── Ei
        ├── Ep
        ├── Es
        ├── Et
        ├── Ew
        ├── H
        ├── S
        ├── SMrz
        └── SMs
```

Then, from the root of this repository, run

```sh
$ ./evaporation.sh
```

This will produce the following structure

```sh
$ tree -L 3 output/cci-evaporation
output/cci-evaporation
└── trondelag
    ├── E_trondelag_mean.tif
    ├── Eb_trondelag_mean.tif
    ├── Ec_trondelag_mean.tif
    ├── Ei_trondelag_mean.tif
    ├── Ep_trondelag_mean.tif
    ├── Es_trondelag_mean.tif
    ├── Et_trondelag_mean.tif
    ├── Ew_trondelag_mean.tif
    ├── H_trondelag_mean.tif
    ├── S_trondelag_mean.tif
    ├── SMrz_trondelag_mean.tif
    └── SMs_trondelag_mean.tif
```

Where files contain the following variables

| File | Variable | Unit |
| ---- | ---- | ---- |
| `E_trondelag_mean.tif` | Actual evaporation | mm/yr |
| `Eb_trondelag_mean.tif` | Bare soil evaporation | mm/yr |
| `Ec_trondelag_mean.tif` | Condensation | mm/yr |
| `Ei_trondelag_mean.tif` | Interception loss | mm/yr |
| `Ep_trondelag_mean.tif` | Potential evaporation | mm/yr |
| `Es_trondelag_mean.tif` | Snow sublimation | mm/yr |
| `Et_trondelag_mean.tif` | Transpiration | mm/yr |
| `Ew_trondelag_mean.tif` | Open-water evaporation | mm/yr |
| `H_trondelag_mean.tif` | Sensible heat flux | W/m2 |
| `S_trondelag_mean.tif` | Evaporative stress | - |
| `SMrz_trondelag_mean.tif` | Root-zone soil moisture | m3/m3 |
| `SMs_trondelag_mean.tif` | Surface soil moisture | m3/m3 |

Variables are averaged over the yearly values from 1980 to 2025. Output stays on the product's 0.1° grid in EPSG:4326 (the SoilGrids and canopy outputs are in EPSG:25833).

To process a single variable, run

```sh
$ uv run evaporation.py --input-dir data/cci-evaporation/yearly/S --var S -o S_trondelag_mean.tif
```

## Development

`uv sync` also installs the dev dependencies (MyPy and type stubs). Code uses PEP 484 type annotations on all functions; check them with

```sh
$ uv run mypy *.py
```

MyPy is configured in `pyproject.toml` (`[tool.mypy]`). `affine`, `rasterio`, `geopandas` and `rioxarray` ship no type stubs and are skipped.

Format code with ruff:

```sh
$ uvx ruff format *.py
```

## Contact

- Volker Hoffmann (volker.hoffmann@sintef.no)
