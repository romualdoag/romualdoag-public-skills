#!/bin/sh
# Media-skills launcher (issue #210): macOS/Linux entry point (same stdlib app).
exec python3 -I "$(dirname "$0")/launcher.py" "$@"
