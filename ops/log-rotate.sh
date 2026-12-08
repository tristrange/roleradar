#!/usr/bin/env bash
# RoleRadar bounded log rotator (M09A.2, ADR 0009).
#
# Reads ONE stream from stdin and appends it to FILE, rotating by size: when
# the active file reaches MAX_BYTES it is renamed FILE.1 (older rotations
# shift up) and a fresh FILE is started. ROTATIONS rotated copies are kept
# (default: 5 MiB per file plus 3 rotations per stream). The rotator holds
# the pipe descriptor itself, so both stdout and stderr of the server can be
# wired through separate rotator instances (`exec > >(log-rotate.sh out.log)
# 2> >(log-rotate.sh err.log)`) and the active output descriptor is really
# rotated/reopened — launchd's StandardOutPath alone cannot do size-based
# rotation. Files are created owner-only (umask 077, chmod 600).
#
# Usage: log-rotate.sh FILE [MAX_BYTES] [ROTATIONS]
#   (defaults: 5 MiB = 5242880 bytes, 3 rotations)
#
# Tested with temporary directories in tests/test_m09a2_ops.py.

set -euo pipefail

FILE="${1:?usage: log-rotate.sh FILE [MAX_BYTES] [ROTATIONS]}"
MAX_BYTES="${2:-$((5 * 1024 * 1024))}"
ROTATIONS="${3:-3}"

umask 077
DIR="$(dirname "$FILE")"
mkdir -p "$DIR"
chmod 700 "$DIR"
touch "$FILE"
chmod 600 "$FILE"

# Portable file size (BSD `stat -f%z` vs GNU `stat -c%s`): wc -c works on both.
fsize() {
    wc -c < "$1" 2>/dev/null | tr -d '[:space:]' || echo 0
}

size=0
if [ -f "$FILE" ]; then
    size="$(fsize "$FILE")"
fi

rotate() {
    local i
    rm -f "$FILE.$ROTATIONS"
    i=$((ROTATIONS - 1))
    while [ "$i" -ge 1 ]; do
        if [ -f "$FILE.$i" ]; then
            mv "$FILE.$i" "$FILE.$((i + 1))"
        fi
        i=$((i - 1))
    done
    if [ -f "$FILE" ]; then
        mv "$FILE" "$FILE.1"
    fi
    touch "$FILE"
    chmod 600 "$FILE"
    size=0
}

TMP="$(mktemp "${TMPDIR:-/tmp}/roleradar-log-rotate.XXXXXX")"
trap 'rm -f "$TMP"' EXIT

while :; do
    rm -f "$TMP"
    # Read one chunk; dd returns short reads on pipes and 0 at EOF.
    dd bs=65536 count=1 of="$TMP" 2>/dev/null || break
    if [ ! -s "$TMP" ]; then
        break
    fi
    cat "$TMP" >> "$FILE"
    size=$((size + $(fsize "$TMP")))
    if [ "$size" -ge "$MAX_BYTES" ]; then
        rotate
    fi
done
