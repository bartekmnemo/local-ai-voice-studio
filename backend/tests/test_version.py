import json
from pathlib import Path

from lavs.core import APP_VERSION

ROOT = Path(__file__).resolve().parents[2]


def test_every_part_has_the_same_version():
    for part in ("electron", "frontend"):
        assert json.loads((ROOT / part / "package.json").read_text("utf-8"))["version"] == APP_VERSION
