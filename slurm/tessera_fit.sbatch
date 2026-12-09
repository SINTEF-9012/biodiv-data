#!/usr/bin/env bash
# Fit the PCA basis on the cached TESSERA tiles of an area (CPU):
#   sbatch slurm/tessera_fit.sbatch --norway [--year 2024]
#SBATCH --job-name=bd-tessera-fit
#SBATCH --partition sintef
#SBATCH --cpus-per-task=1
#SBATCH --mem=8G
#SBATCH --time=08:00:00
#SBATCH --output=/home/volkerh/src/biodiv-data/slurm/logs/%x-%j.out
set -euo pipefail
source /home/volkerh/src/biodiv-data/slurm/env.sh
cd /home/volkerh/src/biodiv-data
echo "$(date -Is) tessera fit $* on $(hostname)"
uv run tessera_fit.py "$@"
echo "$(date -Is) done"
