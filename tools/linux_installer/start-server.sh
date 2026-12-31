#!/bin/sh
# Runs the RotorHazard server using the Python environment installed with it
program_dir=$(cd "$(dirname "$0")" && pwd) || exit 1
if [ "$1" = --service ]; then
    shift
else
    sh "$program_dir/server-manager.sh" check-app || exit 1
fi
python="$program_dir/.venv/bin/python"
if [ -f "$program_dir/existing_python.txt" ]; then  # Python of an earlier setup, kept by the installer
    IFS= read -r python <"$program_dir/existing_python.txt"
fi
if [ ! -x "$python" ]; then
    echo "ERROR: The Python used by the server was not found: $python" >&2
    echo "Please run the RotorHazard installer again." >&2
    exit 1
fi
cd "$program_dir/src/server" || exit 1
export PWD  # used to find the running server
exec "$python" server.py "$@"
