#!/bin/sh
# Runs the RotorHazard server using the Python environment installed with it
program_dir=$(cd "$(dirname "$0")" && pwd) || exit 1
if [ "$1" = --service ]; then
    shift
else
    sh "$program_dir/server-manager.sh" check-app || exit 1
fi
cd "$program_dir/src/server" && exec "$program_dir/.venv/bin/python" server.py "$@"
