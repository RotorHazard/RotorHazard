#!/bin/sh
# RotorHazard Server Manager: runs and stops the installed server, changes its options or uninstalls it
# Usage: server-manager.sh [menu | status | start | stop | options | uninstall]   (shows the menu if none is given)
program_dir=$(cd "$(dirname "$0")" && pwd) || exit 1
[ $# != 0 ] || set -- menu
exec "$program_dir/runtime/python/bin/python3" -I -B "$program_dir/runtime/linux_setup.py" "$@"
