#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

if [ ! -d "venv" ]; then
  python3 -m venv venv
  ./venv/bin/pip install -q -r requirements.txt
fi

exec ./venv/bin/python -m uvicorn main:app --host 0.0.0.0 --port 18185 "$@"
