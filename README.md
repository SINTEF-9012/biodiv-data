# Some Biodiversity Covariates

This repository contains scripts to download (or remotely access) globally available covariates to help scale biodiversity predictions from https://github.com/gjearevoll/BioDivMapping.

For now (testing phase), soil properties, canopy height and land evaporation are provided.

Every script takes a coverage area flag, `--trondelag` (Trøndelag county) or `--norway` (mainland Norway, without Svalbard and Jan Mayen). The area appears in output folder and file names, shown as `<area>` below. Boundaries are fetched at runtime from [robhop/fylker-og-kommuner](https://github.com/robhop/fylker-og-kommuner) (see `boundary.py`). Progress is logged with timestamps; long steps log elapsed and remaining time.

## Common grid

All outputs are on a common EPSG:25833 grid, chosen with `--resolution 10|100|1000` (metres, default 1000). For a given area and resolution, the grid is the area's bounding box extended outward to whole multiples of the resolution, so every file for the same area and resolution has the same size and pixel positions and can be stacked directly (see `grid.py`).

- When the grid is coarser than the source (e.g. canopy at 100 m), each pixel holds the **average** of the source pixels inside it. Otherwise values are **bilinearly** interpolated.
- Pixels whose centre lies outside the area boundary are nodata.
- SoilGrids (~250 m) and evaporation (~0.1°) only offer 100 m and 1000 m; 10 m would just stretch coarse data.
- Reprojection runs block by block, so memory use stays bounded even for mainland Norway at 10 m (119,129 x 149,100 pixels).

To skip reprojection, use `--native` instead of `--resolution`. The data is then only clipped to the area, keeping the source's own CRS, pixel size and pixel positions, with no resampling:

| Dataset | Native grid |
| ---- | ---- |
| SoilGrids | Interrupted Goode Homolosine, 250 m |
| Canopy | EPSG:4326, 1/12000° (~4 x 9 m in Norway) |
| Evaporation | EPSG:4326, 0.1° |

Native files differ between datasets and can't be stacked without reprojecting. Canopy for mainland Norway at native resolution is very large.

The resolution appears in file names, shown as `<res>` below (`1000m`, `100m`, `10m`, or `native`).

## Directory layout

Run all commands from the root of this repository. Data lives in three folders (all ignored by git; see `paths.py`):

```
input/                 downloaded source data
├── canopy/            ETH canopy height tiles
└── evaporation/       CCI evaporation NetCDF files
work/                  cached intermediate files (canopy tile index, cropped evaporation means)
output/                final GeoTIFFs, one folder per dataset and area
├── canopy_<area>/
├── evaporation_<area>/
└── soilgrids_<area>/
```

SoilGrids is read remotely, so it has no input folder.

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

By default, the script only fetches mean pH at 0-5cm. To produce all layers in the table below for Trøndelag at 1000 m, run

```sh
$ uv run soilgrids.py --trondelag --variable bdod cec cfvo clay nitrogen ocd phh2o sand silt soc --depth 0-5cm
$ uv run soilgrids.py --trondelag --variable ocs --depth 0-30cm
```

Organic carbon stock (`ocs`) only exists for 0-30cm, hence the second command. Other depths (`5-15cm`, `15-30cm`, `30-60cm`, `60-100cm`, `100-200cm`) and `--stat uncertainty` are also available; see `uv run soilgrids.py --help`. Use `--norway` for mainland Norway and `--resolution 100` for 100 m.

This generates the following files (in `output/soilgrids_<area>`)

| File | Variable | Unit | Depth |
| ---- | ---- | ---- | ---- |
| `bdod_0-5cm_mean_<area>_<res>m.tif` | Bulk Density | cg/cm3 | 0-5cm |
| `cec_0-5cm_mean_<area>_<res>m.tif` | Cation Exchange Capacity at pH7 | mmol(c)/kg | 0-5cm |
| `cfvo_0-5cm_mean_<area>_<res>m.tif` | Coarse Fragments Volume | cm3/dm3 | 0-5cm |
| `clay_0-5cm_mean_<area>_<res>m.tif` | Clay Content | g/kg | 0-5cm |
| `nitrogen_0-5cm_mean_<area>_<res>m.tif` | Nitrogen Content | cg/kg | 0-5cm |
| `ocd_0-5cm_mean_<area>_<res>m.tif` | Organic Carbon Density | hg/m3 | 0-5cm |
| `ocs_0-30cm_mean_<area>_<res>m.tif` | Organic Carbon Stock | t/ha | 0-30cm |
| `phh2o_0-5cm_mean_<area>_<res>m.tif` | pH in Water | ph*10 | 0-5cm |
| `sand_0-5cm_mean_<area>_<res>m.tif` | Sand| g/kg | 0-5cm |
| `silt_0-5cm_mean_<area>_<res>m.tif` | Silt | g/kg | 0-5cm |
| `soc_0-5cm_mean_<area>_<res>m.tif` | Soil Organic Carbon | dg/kg | 0-5cm |

See also https://docs.isric.org/globaldata/soilgrids/SoilGrids_faqs_01.html#sec-faq2.

## ETH Canopy Height

First, download the tiles covering the area into `input/canopy/` (6 tiles for Trøndelag, 23 for mainland Norway; `uv run canopy_tiles.py --norway` lists them)

```sh
$ ./canopy_download_tiles.sh --trondelag
```

Then put the tiles on the grid (here at 100 m; `--resolution 10` keeps the native detail, the default is 1000 m)

```sh
$ uv run canopy_local.py --trondelag --resolution 100
```

This generates the file `output/canopy_<area>/canopy_height_<area>_<res>m.tif` (canopy height in m; at 100 m and 1000 m the mean height per pixel). A small tile index is kept in `work/canopy/`.

You can also use `uv run canopy.py --trondelag`, which reads the remotely hosted global raster and writes the same file, but it's very slow to avoid being rate limited.

## CCI Land Evaporation

This is a pre-production dataset and not publicly available yet. We will update the scripts once it is.

First, download files from the FTP server into the following directory structure

```sh
$ tree -L 3 input/evaporation
input/evaporation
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

Then run (default 1000 m; add `--resolution 100` for 100 m)

```sh
$ ./evaporation.sh --trondelag
```

This will produce the following structure

```sh
$ tree -L 2 output/evaporation_<area>
output/evaporation_<area>
├── E_mean_<area>_<res>m.tif
├── Eb_mean_<area>_<res>m.tif
├── Ec_mean_<area>_<res>m.tif
├── Ei_mean_<area>_<res>m.tif
├── Ep_mean_<area>_<res>m.tif
├── Es_mean_<area>_<res>m.tif
├── Et_mean_<area>_<res>m.tif
├── Ew_mean_<area>_<res>m.tif
├── H_mean_<area>_<res>m.tif
├── S_mean_<area>_<res>m.tif
├── SMrz_mean_<area>_<res>m.tif
└── SMs_mean_<area>_<res>m.tif
```

Where files contain the following variables

| File | Variable | Unit |
| ---- | ---- | ---- |
| `E_mean_<area>_<res>m.tif` | Actual evaporation | mm/yr |
| `Eb_mean_<area>_<res>m.tif` | Bare soil evaporation | mm/yr |
| `Ec_mean_<area>_<res>m.tif` | Condensation | mm/yr |
| `Ei_mean_<area>_<res>m.tif` | Interception loss | mm/yr |
| `Ep_mean_<area>_<res>m.tif` | Potential evaporation | mm/yr |
| `Es_mean_<area>_<res>m.tif` | Snow sublimation | mm/yr |
| `Et_mean_<area>_<res>m.tif` | Transpiration | mm/yr |
| `Ew_mean_<area>_<res>m.tif` | Open-water evaporation | mm/yr |
| `H_mean_<area>_<res>m.tif` | Sensible heat flux | W/m2 |
| `S_mean_<area>_<res>m.tif` | Evaporative stress | - |
| `SMrz_mean_<area>_<res>m.tif` | Root-zone soil moisture | m3/m3 |
| `SMs_mean_<area>_<res>m.tif` | Surface soil moisture | m3/m3 |

Variables are averaged over the yearly values from 1980 to 2025, then put on the common grid. The time mean cropped to the area is cached in `work/evaporation/`.

To process a single variable, run

```sh
$ uv run evaporation.py --trondelag --var S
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
