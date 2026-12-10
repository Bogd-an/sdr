#!/bin/sh
set -eu

project_dir=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$project_dir"

poetry run "$project_dir/scripts/run_receiver.sh" \
    --calibrate-broadside \
    --uri ip:192.168.2.1 \
    --gui \
    --no-open-browser \
    --antenna-spacing-mm 60 \
    --camera-stream-url http://192.168.4.1/stream