#!/usr/bin/env bash
# LAST SEEN — start the web application.
set -e
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv
  .venv/bin/pip install -q -r requirements.txt
fi
echo "LAST SEEN running at http://127.0.0.1:8010/  (demo login: coordinator / coord123)"
exec .venv/bin/uvicorn app.api:app --host 127.0.0.1 --port 8010
