# Some Biodiversity Covariates

This repository contains scripts to download (or remotely access) globally available covariates to help scale biodiversity predictions from https://github.com/gjearevoll/BioDivMapping.

For now (testing phase), soil properties, canopy height, land evaporation and TESSERA Earth embeddings are provided.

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

All outputs are Cloud Optimized GeoTIFFs (COGs), ready to serve from S3 or a STAC catalogue:
- 512 x 512 tiles, deflate-compressed
- one band per tile (band interleave), so reading one band of a multi-band file is fast
- internal overviews (average resampling)
- band statistics, used by QGIS and STAC

Each file is written to a temporary GeoTIFF first and converted when done, so a killed job leaves no partial output. The conversion adds about 20% to the file size. For 10 m outputs it takes minutes (about 3 minutes for canopy in Trøndelag).

## Directory layout

Run all commands from the root of this repository. Data lives in three folders (all ignored by git; see `paths.py`):

```
input/                 downloaded source data
├── canopy/            ETH canopy height tiles
├── evaporation/       CCI evaporation NetCDF files
└── tessera/<year>/    TESSERA embedding tiles
work/                  cached intermediate files (canopy tile index, cropped evaporation means, TESSERA PCA bases)
output/                final GeoTIFFs, one folder per dataset and area
├── canopy_<area>/
├── evaporation_<area>/
├── soilgrids_<area>/
└── tessera_<area>/
```

SoilGrids is read remotely, so it has no input folder.

## Overview

- SoilGrids ([Website](https://isric.org/explore/soilgrids), [Viewer](https://soilgrids.org), [Paper 1](https://doi.org/10.5194/soil-7-217-2021), [Paper 2](https://doi.org/10.1016/j.iswcr.2022.08.001), [Paper 3](https://doi.org/10.5194/essd-2024-14), [Data Help](https://docs.isric.org/globaldata/soilgrids/), [Data](https://files.isric.org/soilgrids/latest/data/))
- ETH Canopy Height ([Website](https://langnico.github.io/globalcanopyheight/), [Viewer](https://nlang.users.earthengine.app/view/global-canopy-height-2020), [Paper](https://www.nature.com/articles/s41559-023-02206-6), [Data Help](https://www.research-collection.ethz.ch/entities/researchdata/2ecca65c-bc7b-4e72-9b62-534d606a062e), [Data](https://libdrive.ethz.ch/index.php/s/cO8or7iOe5dT2Rt))
- CCI Land Evaporation ([Website](https://climate.esa.int/en/projects/Land-Evaporation/))
- TESSERA Earth Embeddings ([Website](https://geotessera.org), [Paper](https://arxiv.org/abs/2506.20380), [Code](https://github.com/ucam-eo/geotessera))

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

## TESSERA Earth Embeddings

TESSERA provides a 128-dimensional embedding per 10 m pixel and year. The covariates are its principal components, summarised (mean and standard deviation) on the 1 km grid. This takes three steps:

1. `tessera_download.py` caches the tiles (0.25 x 0.125 degrees, still quantized, in their UTM zone) in `input/tessera/<year>/`. Already cached tiles are skipped, so rerun it to resume or retry. It takes every tile within 15 km of the area boundary (`--buffer-km`), not just those the boundary touches; see [Download buffer](#download-buffer).
2. `tessera_fit.py` fits a PCA on all 10 m pixels of the area. It streams the tiles one at a time and accumulates the pixel count, mean and centred scatter matrix, so memory stays small and the result equals PCA on all pixels at once. The basis is written to `work/tessera/pca_<area>_<year>.npz`.
3. `tessera_project.py` projects each 10 m pixel onto the first k components and takes their mean and standard deviation per 1 km cell. The mean says what a cell is like on average, the standard deviation how mixed it is (e.g. half forest, half bog).

Only pixels whose centre is inside the area are used, both for the fit and for the cell statistics. The sea is therefore left out (lakes are kept), and coastal cells summarise their land pixels only. Pixels with corrupt quantization scales (above 100) are dropped and counted in the log.

For Trøndelag with 8 components (480 tiles with the buffer, ~70 GB of cache), run

```sh
$ uv run tessera_download.py --trondelag
$ uv run tessera_fit.py --trondelag
$ uv run tessera_project.py --trondelag --components 8
```

This generates, in `output/tessera_<area>/`,

| File | Content |
| ---- | ---- |
| `tessera_<year>_pca<k>_mean_fit-<fit area>_<area>_1000m.tif` | Mean of each component per cell; k bands, PC1 first, each with its explained variance ratio |
| `tessera_<year>_pca<k>_std_fit-<fit area>_<area>_1000m.tif` | Standard deviation (population, ddof = 0) of each component per cell; same bands. Noisy where few pixels; NaN with fewer than 2 |
| `tessera_<year>_nvalid_<area>_1000m.tif` | Number of 10 m pixels per cell (~10,000 on land) |

The year defaults to 2024 (`--year`). To use a basis fitted on another area, e.g. the Norway basis for Trøndelag, add `--basis work/tessera/pca_norway_2024.npz` to `tessera_project.py`.

### Download buffer

The download takes more tiles than the fit and projection use, so the cache also serves biodiv-gfm. biodiv-gfm aggregates onto the 1 km SDM grid (`reference/allspeciesstats_vascularPlantsfinal.tiff`, same grid as ours), whose coastal and border cells reach past the county polygons. The polygons (`Fylker-M`, medium resolution) also leave out small islands and skerries that have SDM cells. Of the 2596 tiles the valid SDM cells touch, the plain boundary selection (2535 tiles) misses 69:

| Buffer | Tiles | SDM tiles missed |
| ---- | ---- | ---- |
| 0 km | 2535 | 69 |
| 1 km | 2585 | 28 |
| 2 km | 2635 | 19 |
| 5 km | 2755 | 9 |
| 10 km | 2933 | 4 |
| 15 km | 3119 | 0 |

The farthest needed tile is 14.7 km from the polygon, so the default is 15 km (23% more tiles than without buffer). The fit and projection are unchanged: they still read only the tiles the boundary touches and use only the pixels inside it.

### Which TESSERA release

We use model version 1.1, variant `dclimate`, read from the Zarr store `https://data.source.coop/tessera/tessera/zarr/v1.1-dclimate`. The store URL is pinned in `tessera.py` (`STORE_URL`), so a geotessera update cannot change the release silently.

Access is plain Zarr (v3, one group per UTM zone), not the deprecated per-tile NPY files and not the Icechunk copy of the same data (geotessera only uses Icechunk for locations ending in `.icechunk`; we need no versioned snapshots). The store is read only by `tessera_download.py`; the fit and projection read the cached GeoTIFFs in `input/tessera/<year>/`. Each tile records the store and model version in its GeoTIFF tags (`TESSERA_STORE`, `TESSERA_MODEL`), and the PCA basis records the model version as well.

Every version and variant was trained separately and has its own 128-dimensional feature space. Never mix them in one area, fit or model. Tiles, PCA bases and covariates from different releases cannot be compared.

| Version / variant | Use here? | Why |
|---|---|---|
| 1.1 / `dclimate` | yes | The full global v1.1 run, recommended for new work. Compared with 1.0 it has fewer seams (e.g. along the edges of Sentinel-1 orbit coverage), more stable embeddings across years, and full coastal coverage thanks to a 20 km inference buffer. |
| 1.0 / `vultr` | no | The frozen legacy line, only for reproducing earlier work (e.g. biodiv-gfm used it). |
| 1.1 / `cambridge` | no | Cambridge's early test embeddings. Superseded by `dclimate`. |
| 2.0 / `2B-L~beta*` | no | A new model family, still an experimental beta with incomplete coverage. Worth evaluating later; switching to it means downloading, fitting and projecting everything again. |

Source: [GeoTessera documentation, Dataset versions](https://geotessera.readthedocs.io/en/latest/#dataset-versions).

### Validating the PCA

`tessera_validate.py` checks the streaming fit against an exact batch PCA (SVD of the centred data) on a seeded random subset of the pixels (all pixels don't fit in memory):

```sh
$ uv run tessera_validate.py --trondelag
```

- Check 1 runs batch and streaming PCA on the same subset (1% by default, ~22 GB of memory). They should agree to rounding error (~1e-10), also when the tiles are fed in reverse order.
- Check 2 compares batch PCA on subsets of 0.25%, 0.5% and 1% with the basis fitted on all pixels. Differences here are sampling noise. Components with nearly equal variance can swap or rotate between fits, so whole subspaces of the first k components are also compared with principal angles.

Results (CSVs and `validation.png`) go to `work/tessera/validation/<area>_<year>/`. The script needs the dev dependency matplotlib.

### Running on Slurm

Mainland Norway (3,119 tiles with the buffer, ~430 GB of cache) is meant for a Slurm cluster. The scripts in `slurm/` assume the repository is at `~/src/biodiv-data` and keep data on `/data` and `/yolo` (see `slurm/env.sh`). Once, on the login node:

```sh
$ bash slurm/setup.sh
```

Then download (4 array tasks), fit and project, each starting when the previous one has finished:

```sh
$ jid=$(sbatch --parsable slurm/tessera_download.sbatch --norway)
$ jid=$(sbatch --parsable --dependency=afterok:$jid slurm/tessera_fit.sbatch --norway)
$ sbatch --dependency=afterok:$jid slurm/tessera_project.sbatch --norway --components 128
```

To validate the fit, use smaller fractions for Norway (memory is ~5 x the subset; 1% of Norway would need ~170 GB):

```sh
$ sbatch slurm/tessera_validate.sbatch --norway --fractions 0.001 0.002 0.0025
```

Logs are written to `slurm/logs/`. If some tiles fail to download, the download job fails and the later jobs don't start; resubmit the chain to retry.

The fit and projection save a checkpoint every 10 minutes (`--checkpoint-minutes`) in `work/tessera/`. If a job is killed, resubmit the same command and it continues from the last checkpoint; the result is the same as an uninterrupted run. A checkpoint is only used with the same parameters (otherwise the script stops; `--restart` starts over), and it is removed once the outputs are written.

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
