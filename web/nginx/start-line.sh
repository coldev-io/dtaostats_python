#!/bin/sh
# The one line the container prints at start: what runs, and where the data comes from.
set -eu

files=$(cd /srv/data 2>/dev/null && ls dtaostats.json dtaostats.csv 2>/dev/null | xargs || true)
version=$(nginx -v 2>&1 | cut -d/ -f2)
if [ "${DATA_SOURCE:-}" = live ]; then
    other="the files of $DATA_URL, read through this server"
else
    other="the bundled sample (${DATA_NOTE:-no live source})"
fi

echo "dtaostats frontend: nginx $version on port 8080; data folder holds: ${files:-nothing}; while it holds neither file the page shows: $other"
