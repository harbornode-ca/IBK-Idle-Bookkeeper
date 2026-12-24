#!/bin/sh
set -eu

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"

case "$PUID" in
    ''|*[!0-9]*)
        echo "ibk: PUID must be a non-negative integer, got '$PUID'" >&2
        exit 1
        ;;
esac
case "$PGID" in
    ''|*[!0-9]*)
        echo "ibk: PGID must be a non-negative integer, got '$PGID'" >&2
        exit 1
        ;;
esac

if [ "$PUID" -eq 0 ]; then
    echo "ibk: PUID=0 (root) is not supported; set PUID to a non-root user ID" >&2
    exit 1
fi

export HOME=/data

# CMD is just the ibk arguments (e.g. --config ...); prepend the binary unless
# the caller already supplied a full command.
case "${1:-}" in
    -*)
        set -- ibk "$@"
        ;;
esac

# Started as non-root (for example via a Compose `user:` override): we cannot
# remap IDs or chown the volume, so only proceed when already running as
# exactly PUID:PGID.
if [ "$(id -u)" -ne 0 ]; then
    if [ "$(id -u)" -ne "$PUID" ] || [ "$(id -g)" -ne "$PGID" ]; then
        echo "ibk: container started as $(id -u):$(id -g) but PUID:PGID is $PUID:$PGID." >&2
        echo "ibk: set PUID/PGID to match the container user, or remove the user: override." >&2
        exit 1
    fi
    exec "$@"
fi

# Started as root: remap the ibk account to PUID:PGID, make sure /data is
# owned by it, then drop privileges for good.
groupmod -o -g "$PGID" ibk
usermod -o -u "$PUID" -g "$PGID" ibk

mkdir -p /data
if [ "$(stat -c '%u:%g' /data)" != "$PUID:$PGID" ]; then
    chown -R "$PUID:$PGID" /data
fi

echo "ibk: starting as uid=$PUID gid=$PGID"
exec gosu ibk "$@"
