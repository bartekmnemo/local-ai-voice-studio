"""Runs the backend with the built frontend in a normal browser, for development.

    backend\\.venv\\Scripts\\python scripts\\dev.py [--port 8765] [--config DIR] [--root DIR]

Open the printed URL. It contains the session token.
"""
import argparse
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
a = argparse.ArgumentParser()
a.add_argument("--port", default="8765")
a.add_argument("--config", help="where locations.json is kept; the default is the installed app's folder")
a.add_argument("--root", help="data folder to use for this run")
o = a.parse_args()
if o.config:
    os.environ["LAVS_CONFIG_DIR"] = o.config
if o.root:
    os.environ["LAVS_DATA_ROOT"] = o.root
sys.path.insert(0, str(HERE / "backend"))
sys.argv = ["lavs", "--port", o.port]
from lavs.__main__ import main  # noqa: E402

main()
