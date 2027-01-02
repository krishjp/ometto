#!/bin/bash
# Runs a command with a BRouter server up on this machine, then says how much disk
# BRouter takes and the most memory it used.
#
#   scripts/with-brouter.sh docker run ... \
#     -e BROUTER_URL=http://host.docker.internal:17777 ... python -m app.load_region ...
#
# Needs Java. BRouter is kept in MAP_DATA/brouter (backend/map_data by default), and is
# downloaded there the first time. The app downloads the map squares it needs.
set -euo pipefail

ROOT=$(cd "$(dirname "$0")/.." && pwd)
B=${MAP_DATA:-$ROOT/backend/map_data}/brouter
VERSION=1.7.11
SUM=d90c0849020d93bec4e0c194f5904b65b768db7a1af72cac3390d9cde7b2693e
PORT=${BROUTER_PORT:-17777}
APP=$B/brouter-$VERSION

if [ ! -f "$APP/brouter-$VERSION-all.jar" ]; then
  mkdir -p "$B/download"
  curl -fL -o "$B/download/brouter-$VERSION.zip" \
    "https://github.com/abrensch/brouter/releases/download/v$VERSION/brouter-$VERSION.zip"
  echo "$SUM  $B/download/brouter-$VERSION.zip" | shasum -a 256 -c -
  unzip -oq "$B/download/brouter-$VERSION.zip" -d "$B"
fi
mkdir -p "$B/segments4" "$B/customprofiles"

if curl -s -o /dev/null "http://127.0.0.1:$PORT/"; then
  echo "Port $PORT is already in use" >&2
  exit 1
fi
PEAK=$(mktemp)
trap 'rm -f "$PEAK"' EXIT
# Only this machine can reach it; Docker Desktop's host.docker.internal does too
java -Xmx128M -Xss1M -cp "$APP/brouter-$VERSION-all.jar" btools.server.RouteServer \
  "$B/segments4" "$APP/profiles2" "$B/customprofiles" "$PORT" 1 127.0.0.1 \
  > "$B/server.log" 2>&1 &
SERVER=$!
trap 'kill "$SERVER" 2>/dev/null || true; rm -f "$PEAK"' EXIT
(
  most=0
  while kb=$(ps -o rss= -p "$SERVER"); do
    if [ "$kb" -gt "$most" ]; then most=$kb; echo "$most" > "$PEAK"; fi
    sleep 1
  done
) &

up=
for _ in $(seq 30); do
  if curl -s -o /dev/null "http://127.0.0.1:$PORT/"; then up=1; break; fi
  sleep 1
done
[ -n "$up" ] || { echo "BRouter didn't start: see $B/server.log" >&2; exit 1; }

code=0
"$@" || code=$?
echo "BRouter: $(du -sh "$B" | cut -f1 | tr -d ' ') on disk, peak memory $(( $(cat "$PEAK") / 1024 )) MB"
exit "$code"
