#!/usr/bin/env bash
# Download the TESSERA tiles of an area into input/tessera/<year>/, one array
# task per shard of the tiles (network-bound, no GPU). Resumable: resubmit to
# retry failed tiles.
#   sbatch slurm/tessera_download.sbatch --norway [--year 2024]
#SBATCH --job-name=bd-tessera-download
#SBATCH --partition long
#SBATCH --array=0-3
#SBATCH --cpus-per-task=8
#SBATCH --mem=32G
#SBATCH --time=2-00:00:00
#SBATCH --output=/home/volkerh/src/biodiv-data/slurm/logs/%x-%A_%a.out
set -euo pipefail
source /home/volkerh/src/biodiv-data/slurm/env.sh
cd /home/volkerh/src/biodiv-data
SHARD="${SLURM_ARRAY_TASK_ID:-0}/${SLURM_ARRAY_TASK_COUNT:-1}"
echo "$(date -Is) tessera download $* shard $SHARD on $(hostname)"
uv run tessera_download.py "$@" --workers 8 --shard "$SHARD"
echo "$(date -Is) done"
