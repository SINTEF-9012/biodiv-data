#!/usr/bin/env bash
# Project the cached TESSERA tiles of an area onto a PCA basis, on the 1 km
# grid (CPU):
#   sbatch slurm/tessera_project.sbatch --norway --components 128 [--basis ...]
#SBATCH --job-name=bd-tessera-project
#SBATCH --partition long
#SBATCH --cpus-per-task=8
#SBATCH --mem=16G
#SBATCH --time=1-00:00:00
#SBATCH --output=/home/volkerh/src/biodiv-data/slurm/logs/%x-%j.out
set -euo pipefail
source /home/volkerh/src/biodiv-data/slurm/env.sh
cd /home/volkerh/src/biodiv-data
echo "$(date -Is) tessera project $* on $(hostname)"
uv run tessera_project.py "$@"
echo "$(date -Is) done"
