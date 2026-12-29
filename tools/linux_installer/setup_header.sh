#!/bin/sh
# Self-extracting installer for the RotorHazard server; made by 'build_linux_installer.py'
# Usage: sh FILE [options]   (use --help to show the options)

fail() {
    echo "ERROR: $1" >&2
    exit 1
}

echo "RotorHazard Server @VERSION@ setup"
[ "$(uname -s)" = Linux ] || fail "This installer is for Linux."
[ "$(uname -m)" = "@ARCH@" ] || fail "This installer is for @ARCH@ computers; this one is $(uname -m)."
[ "$(id -u)" != 0 ] || fail "Please run this as the user who will run the server, without 'sudo'."

libc_version=$(getconf GNU_LIBC_VERSION 2>/dev/null | sed -n 's/^glibc \([0-9]*\.[0-9]*\).*/\1/p')
[ -n "$libc_version" ] || fail "This Linux distribution is not supported, as it does not use glibc."
if [ "${libc_version%%.*}" -lt @GLIBC_MAJOR@ ] ||
        { [ "${libc_version%%.*}" -eq @GLIBC_MAJOR@ ] && [ "${libc_version#*.}" -lt @GLIBC_MINOR@ ]; }; then
    fail "This Linux distribution is too old; glibc @GLIBC_MAJOR@.@GLIBC_MINOR@ or later is needed, and it has $libc_version."
fi
for name in tar gzip tail mktemp; do
    command -v "$name" >/dev/null 2>&1 || fail "The '$name' program is needed; please install it."
done

if command -v sha256sum >/dev/null 2>&1; then
    payload_hash=$(tail -n +@PAYLOAD_LINE@ "$0" | sha256sum | cut -d ' ' -f 1)
    [ "$payload_hash" = "@PAYLOAD_SHA256@" ] || fail "This file is damaged or incomplete; please download it again."
fi

cache_dir=${XDG_CACHE_HOME:-$HOME/.cache}
mkdir -p "$cache_dir" || fail "Unable to create $cache_dir"
work_dir=$(mktemp -d "$cache_dir/rotorhazard-setup.XXXXXX") || fail "Unable to create a directory in $cache_dir"
trap 'rm -rf "$work_dir"' EXIT
trap 'exit 130' INT TERM HUP

echo "Unpacking..."
tail -n +@PAYLOAD_LINE@ "$0" | tar -xzf - -C "$work_dir" || fail "Unable to unpack the files; is the disk full?"
python="$work_dir/runtime/python/bin/python3"
"$python" -I -c '' || fail "The included Python does not run on this system."
"$python" -I -B "$work_dir/runtime/linux_setup.py" install "$@"
exit $?
