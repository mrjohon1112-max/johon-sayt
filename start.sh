#!/usr/bin/env sh
set -e

if [ "${AUTOPILOT_ENABLED:-true}" != "false" ]; then
  python3 -u /app/autopilot/run_autopilot.py &
fi

exec node .output/server/index.mjs
