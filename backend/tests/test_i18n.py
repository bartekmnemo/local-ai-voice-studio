"""Every sentence of the interface and the backend has a Polish version."""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]


def test_nothing_is_left_in_english():
    r = subprocess.run([sys.executable, str(HERE / "scripts" / "check_i18n.py")], capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout[:3000]
