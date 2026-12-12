#!/usr/bin/env bash
# Run all checks from checks.json (Mac / Linux).
cd "$(dirname "$0")"
python3 healthcheck.py -c checks.json
