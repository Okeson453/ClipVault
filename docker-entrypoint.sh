#!/bin/sh
set -eu
mkdir -p /app/data
chown -R clipvault:clipvault /app/data
exec gosu clipvault "$@"
