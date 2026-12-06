#!/usr/bin/env bash
set -euo pipefail

# Run after the host directory is mounted. Never recursively chown or clear it.
if [[ ! -w /workspace ]]; then
    printf 'Нет доступа на запись в /workspace.\n' >&2
    exit 1
fi

mkdir -p \
    "$HF_LEROBOT_CALIBRATION" \
    "$HF_LEROBOT_HOME" \
    "$HF_HOME" \
    /workspace/data/models \
    "$XDG_CONFIG_HOME"

so101 generate-configs
touch /tmp/so101-ready
exec "$@"
