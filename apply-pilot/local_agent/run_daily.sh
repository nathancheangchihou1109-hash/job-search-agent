#!/bin/sh
# Runs one day of the local job search (Mac or Linux). cron/launchd points here.
cd "$(dirname "$0")/.." && exec python3 tools/local_daily.py "$@"
