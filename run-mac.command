#!/bin/bash
# Double-click to update the news and open the dashboard (macOS).
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
. .venv/bin/activate
pip install -q -r requirements.txt
python archnews.py && open site/index.html
