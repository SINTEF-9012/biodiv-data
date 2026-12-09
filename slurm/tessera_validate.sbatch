#!/usr/bin/env bash
# Validate the streaming PCA against batch PCA on a pixel subset (CPU). Needs
# the cached tiles and the basis from tessera_fit. Peak memory is ~5 x the
# subset (fraction x pixels x 1 KB): Trøndelag at 1 % ~22 GB, mainland Norway
# at 0.25 % ~42 GB (at 1 % ~170 GB, so use smaller fractions there):
#   sbatch slurm/tessera_validate.sbatch --trondelag
#   sbatch slurm/tessera_validate.sbatch --norway --fractions 0.001 0.002 0.0025
# Override the memory with sbatch --mem=... if needed.
#SBATCH --job-name=bd-tessera-validate
#SBATCH --partition sintef
#SBATCH --cpus-per-task=4
#SBATCH --mem=64G
#SBATCH --time=08:00:00
#SBATCH --output=/home/volkerh/src/biodiv-data/slurm/logs/%x-%j.out
set -euo pipefail
source /home/volkerh/src/biodiv-data/slurm/env.sh
cd /home/volkerh/src/biodiv-data
echo "$(date -Is) tessera validate $* on $(hostname)"
uv run tessera_validate.py "$@"
echo "$(date -Is) done"
