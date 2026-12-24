#!/usr/bin/env bash
# Sets up on first run, keeps yt-dlp current (YouTube changes often), starts the app.
set -e
cd "$(dirname "$(readlink -f "$0")")"
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/python -m pip install -q --disable-pip-version-check -U -r requirements.txt \
  || echo "Could not check for updates; starting with what is installed."
exec .venv/bin/python app.py
