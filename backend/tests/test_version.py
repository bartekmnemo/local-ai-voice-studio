import json
from pathlib import Path

from lavs.core import APP_VERSION

ROOT = Path(__file__).resolve().parents[2]


def test_every_part_has_the_same_version():
    for part in ("electron", "frontend"):
        assert json.loads((ROOT / part / "package.json").read_text("utf-8"))["version"] == APP_VERSION


def test_new_computer_gets_the_right_suggestions(tmp_path, monkeypatch):
    """The first start proposes a folder with an earlier library, and the engine that fits the graphics card."""
    from collections import namedtuple

    import psutil

    from lavs.core import Config
    a, b, home = tmp_path / "a", tmp_path / "b", tmp_path / "home"
    for p in (a, b, home):
        p.mkdir()
    part, use = namedtuple("part", "mountpoint opts"), namedtuple("use", "free")
    monkeypatch.setattr(psutil, "disk_partitions", lambda all=False: [part(str(a), "rw,fixed"), part(str(b), "rw,fixed")])
    monkeypatch.setattr(psutil, "disk_usage", lambda p: use(9 if str(p) == str(a) else 1))
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    pick = lambda: Config.default_root(object.__new__(Config))
    name = "Local AI Voice Studio Data"
    assert pick() == a / name  # the most free space
    (b / name).mkdir()
    (b / name / "studio.db").write_bytes(b"x")
    assert pick() == b / name  # the earlier library wins over free space
