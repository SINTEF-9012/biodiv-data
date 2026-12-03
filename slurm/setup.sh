#!/usr/bin/env bash
# One-time setup on the Slurm server (login node, from the repo root):
#   bash slurm/setup.sh
# Installs the environment on scratch and links input/, work/ and output/ to
# scratch and permanent storage (see env.sh). Safe to re-run.
set -euo pipefail
cd "$(dirname "$0")/.."
source slurm/env.sh

mkdir -p slurm/logs "$BD_SCRATCH/input" "$BD_DATA/work" "$BD_DATA/output"
uv sync

link() {
    if [ ! -e "$1" ]; then
        ln -s "$2" "$1"
        echo "linked $1 -> $2"
    else
        echo "$1 exists, left alone: $(readlink "$1" || echo "not a link")"
    fi
}
link input "$BD_SCRATCH/input"
link work "$BD_DATA/work"
link output "$BD_DATA/output"
echo "setup done"
