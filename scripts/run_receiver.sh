#!/bin/sh
set -eu

script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
project_dir=$(CDPATH= cd -- "$script_dir/.." && pwd)

if [ -n "${VIRTUAL_ENV:-}" ] && [ -x "$VIRTUAL_ENV/bin/python" ]; then
    python_bin=$VIRTUAL_ENV/bin/python
elif [ -n "${NRF24_PYTHON:-}" ]; then
    python_bin=$NRF24_PYTHON
elif command -v python3 >/dev/null 2>&1; then
    python_bin=$(command -v python3)
else
    printf '%s\n' \
        "Python 3 was not found. Install project dependencies with Poetry or set NRF24_PYTHON." >&2
    exit 1
fi

if [ ! -x "$python_bin" ]; then
    printf 'Python is not executable: %s\n' "$python_bin" >&2
    printf '%s\n' \
        "Run this launcher with 'poetry run' or set NRF24_PYTHON to an interpreter with project dependencies." >&2
    exit 1
fi

PYTHONPATH="$project_dir${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONPATH
exec "$python_bin" -u -m direction_finder.receiver "$@"

