# Sourced by setup.sh and the sbatch scripts: where things live on the Slurm
# server. Home is small, so the uv cache, Python, venv and data go elsewhere.
#   permanent (/data):  work/ (PCA basis) and output/ (final GeoTIFFs)
#   scratch   (/yolo):  uv cache, Python, venv, input/ (re-fetchable tile cache)
# Override any of these before sourcing if your paths differ.
: "${BD_DATA:=/data/volkerh/biodiv-data}"
: "${BD_SCRATCH:=/yolo/volkerh/biodiv-data}"

export UV_CACHE_DIR="$BD_SCRATCH/uv-cache"
export UV_PYTHON_INSTALL_DIR="$BD_SCRATCH/python"
export UV_PROJECT_ENVIRONMENT="$BD_SCRATCH/venv"

# BLAS (numpy) otherwise starts one thread per core of the whole node: limit
# it to the cores Slurm gave the job (1 on the login node).
export OMP_NUM_THREADS="${SLURM_CPUS_PER_TASK:-1}"
export OPENBLAS_NUM_THREADS="$OMP_NUM_THREADS"
export MKL_NUM_THREADS="$OMP_NUM_THREADS"
