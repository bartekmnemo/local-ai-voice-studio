"""Paths, configuration, structured logging and the SQLite store."""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

APP_NAME = "Local AI Voice Studio"
APP_VERSION = "2.0.0"
CATEGORIES = ("runtime", "models", "cache", "voices", "projects", "exports", "backups", "logs")
CATEGORY_LABELS = {
    "runtime": "Engines and runtime", "models": "AI model weights", "cache": "Inference and download cache",
    "voices": "Voice library", "projects": "Projects and recordings", "exports": "Audio exports",
    "backups": "Backups", "logs": "Diagnostic logs",
}

log = logging.getLogger("lavs")


def now() -> float:
    return time.time()


def new_id() -> str:
    return uuid.uuid4().hex[:16]


def config_dir() -> Path:
    override = os.environ.get("LAVS_CONFIG_DIR")
    if override:
        return Path(override)
    return Path(os.environ.get("APPDATA", str(Path.home()))) / APP_NAME


class Config:
    """Tiny JSON pointer file: where the user keeps their data. Everything else lives in the data root."""

    def __init__(self) -> None:
        self.file = config_dir() / "locations.json"
        self.data: dict[str, Any] = {}
        if self.file.exists():
            try:
                self.data = json.loads(self.file.read_text("utf-8"))
            except (OSError, ValueError):
                self.data = {}
        env_root = os.environ.get("LAVS_DATA_ROOT")
        if env_root:
            self.data["root"] = env_root

    @property
    def configured(self) -> bool:
        return bool(self.data.get("root"))

    @property
    def root(self) -> Path:
        return Path(self.data["root"])

    def default_root(self) -> Path:
        """An earlier library on this computer, or the fixed drive with the most free space."""
        import psutil
        name = "Local AI Voice Studio Data"
        best, free = None, -1
        for part in psutil.disk_partitions(all=False):
            if "fixed" not in part.opts:
                continue
            try:
                if (Path(part.mountpoint) / name / "studio.db").is_file():
                    return Path(part.mountpoint) / name
                usage = psutil.disk_usage(part.mountpoint)
            except OSError:
                continue
            if usage.free > free:
                best, free = part.mountpoint, usage.free
        if (Path.home() / name / "studio.db").is_file():
            return Path.home() / name
        home_drive = Path.home().drive + "\\"
        base = Path.home() if best in (None, home_drive) else Path(best)
        return base / name

    def dir(self, category: str) -> Path:
        if category not in CATEGORIES:
            raise KeyError(category)
        custom = (self.data.get("dirs") or {}).get(category)
        return Path(custom) if custom else self.root / category

    def set_dir(self, category: str, path: Path) -> None:
        self.data.setdefault("dirs", {})[category] = str(path)
        self.save()

    def set_root(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".write-test-{new_id()}"
        probe.write_text("ok", "utf-8")
        probe.unlink()
        self.data["root"] = str(path)
        self.save()
        self.ensure()

    def ensure(self) -> None:
        for c in CATEGORIES:
            self.dir(c).mkdir(parents=True, exist_ok=True)

    def save(self) -> None:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), "utf-8")
        os.replace(tmp, self.file)


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(record.created)),
               "level": record.levelname, "msg": record.getMessage()}
        out.update(getattr(record, "data", None) or {})
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, ensure_ascii=False, default=str)


def setup_logging(folder: Path) -> None:
    for h in list(log.handlers):
        log.removeHandler(h)
        h.close()
    h = logging.handlers.RotatingFileHandler(folder / "studio.log", maxBytes=4_000_000, backupCount=4, encoding="utf-8")
    h.setFormatter(JsonFormatter())
    log.addHandler(h)
    log.setLevel(logging.INFO)
    log.propagate = False


MIGRATIONS: list[str] = [
    """
    CREATE TABLE settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE voices(
      id TEXT PRIMARY KEY, name TEXT NOT NULL, type TEXT NOT NULL, avatar TEXT, description TEXT DEFAULT '',
      personality TEXT DEFAULT '', language TEXT DEFAULT 'auto', languages TEXT DEFAULT '[]', accent TEXT DEFAULT '',
      engine TEXT DEFAULT '', model_id TEXT DEFAULT '', preset_speaker TEXT DEFAULT '', params TEXT DEFAULT '{}',
      lexicon TEXT DEFAULT '[]', presets TEXT DEFAULT '[]', tags TEXT DEFAULT '[]', category TEXT DEFAULT '',
      favorite INTEGER DEFAULT 0, archived INTEGER DEFAULT 0, seeds TEXT DEFAULT '[]', provenance TEXT DEFAULT '{}',
      created REAL, updated REAL);
    CREATE TABLE voice_refs(
      id TEXT PRIMARY KEY, voice_id TEXT NOT NULL REFERENCES voices(id) ON DELETE CASCADE,
      kind TEXT NOT NULL CHECK(kind IN ('clean','expressive')), is_master INTEGER DEFAULT 0, file TEXT NOT NULL,
      transcript TEXT DEFAULT '', language TEXT DEFAULT 'auto', style TEXT DEFAULT 'neutral', seed INTEGER,
      params TEXT DEFAULT '{}', model TEXT DEFAULT '', description TEXT DEFAULT '', duration REAL, sample_rate INTEGER,
      notes TEXT DEFAULT '', created REAL);
    CREATE INDEX voice_refs_voice ON voice_refs(voice_id);
    CREATE TABLE voice_versions(id TEXT PRIMARY KEY, voice_id TEXT NOT NULL REFERENCES voices(id) ON DELETE CASCADE,
      snapshot TEXT NOT NULL, created REAL);
    CREATE TABLE generations(
      id TEXT PRIMARY KEY, kind TEXT NOT NULL, job_id TEXT, group_id TEXT, engine TEXT, model_id TEXT, model_file TEXT,
      voice_id TEXT, voice_name TEXT DEFAULT '', clean_text TEXT DEFAULT '', model_input TEXT DEFAULT '',
      params TEXT DEFAULT '{}', seed INTEGER, file TEXT, duration REAL, sample_rate INTEGER, segments TEXT DEFAULT '[]',
      project_id TEXT, favorite INTEGER DEFAULT 0, elapsed REAL, notes TEXT DEFAULT '', created REAL);
    CREATE INDEX generations_created ON generations(created DESC);
    CREATE TABLE jobs(
      id TEXT PRIMARY KEY, type TEXT NOT NULL, title TEXT DEFAULT '', payload TEXT NOT NULL, status TEXT NOT NULL,
      stage TEXT DEFAULT '', progress REAL, position REAL NOT NULL, batch INTEGER DEFAULT 0, error TEXT, error_kind TEXT,
      result TEXT, created REAL, started REAL, finished REAL);
    CREATE INDEX jobs_queue ON jobs(status, position);
    CREATE TABLE projects(id TEXT PRIMARY KEY, name TEXT NOT NULL, folder TEXT NOT NULL, notes TEXT DEFAULT '',
      created REAL, updated REAL);
    CREATE TABLE documents(id TEXT PRIMARY KEY, project_id TEXT, kind TEXT NOT NULL, name TEXT NOT NULL,
      data TEXT NOT NULL, created REAL, updated REAL);
    CREATE TABLE lexicon(id TEXT PRIMARY KEY, word TEXT NOT NULL, replacement TEXT NOT NULL, mode TEXT DEFAULT 'respell',
      language TEXT DEFAULT '', enabled INTEGER DEFAULT 1);
    CREATE TABLE installs(id TEXT PRIMARY KEY, component TEXT NOT NULL, path TEXT NOT NULL, managed INTEGER DEFAULT 0,
      status TEXT NOT NULL, detail TEXT DEFAULT '', checked REAL);
    CREATE UNIQUE INDEX installs_path ON installs(component, path);
    """,
]

JSON_COLUMNS = {"languages", "params", "lexicon", "presets", "tags", "seeds", "provenance", "segments", "payload",
                "result", "snapshot", "data"}
BOOL_COLUMNS = {"favorite", "archived", "is_master", "batch", "enabled", "managed"}


class FolderLock:
    """Two running copies must never write to the same library. Windows frees the lock if a process dies."""

    def __init__(self, file: Path) -> None:
        import msvcrt
        self.f = open(file, "a+b")
        try:
            self.f.seek(0)
            msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            self.f.close()
            raise RuntimeError("This data folder is already open in another copy of the app. Close it and try again.")

    def release(self) -> None:
        import msvcrt
        if not self.f.closed:
            self.f.seek(0)
            msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
            self.f.close()


class Store:
    def __init__(self, file: Path, backups: Path) -> None:
        self.file = file
        self.lock = threading.RLock()
        self._open()
        self._migrate(backups)

    def _open(self) -> None:
        self.con = sqlite3.connect(self.file, check_same_thread=False, isolation_level=None)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA foreign_keys=ON")

    def _migrate(self, backups: Path) -> None:
        have = self.con.execute("PRAGMA user_version").fetchone()[0]
        if have > len(MIGRATIONS):
            raise RuntimeError("This library was created by a newer version of the app. Please update the app.")
        if 0 < have < len(MIGRATIONS):
            self.backup_to(backups / f"before-migration-v{have}-{int(now())}.db")
        for i in range(have, len(MIGRATIONS)):
            self.con.executescript(f"BEGIN;{MIGRATIONS[i]};PRAGMA user_version={i + 1};COMMIT;")

    def backup_to(self, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        with self.lock:
            dst = sqlite3.connect(target)
            try:
                self.con.backup(dst)
            finally:
                dst.close()

    def close(self) -> None:
        with self.lock:
            self.con.close()

    @contextmanager
    def tx(self):
        with self.lock:
            self.con.execute("BEGIN IMMEDIATE")
            try:
                yield self
                self.con.execute("COMMIT")
            except BaseException:
                self.con.execute("ROLLBACK")
                raise

    @staticmethod
    def _decode(row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        out = dict(row)
        for k, v in out.items():
            if k in JSON_COLUMNS and isinstance(v, str):
                out[k] = json.loads(v)
            elif k in BOOL_COLUMNS and v is not None:
                out[k] = bool(v)
        return out

    @staticmethod
    def _encode(values: dict[str, Any]) -> dict[str, Any]:
        return {k: (json.dumps(v, ensure_ascii=False) if k in JSON_COLUMNS and v is not None else v) for k, v in values.items()}

    def all(self, sql: str, args: Iterable[Any] = ()) -> list[dict[str, Any]]:
        with self.lock:
            return [self._decode(r) for r in self.con.execute(sql, tuple(args)).fetchall()]  # type: ignore[misc]

    def one(self, sql: str, args: Iterable[Any] = ()) -> dict[str, Any] | None:
        with self.lock:
            return self._decode(self.con.execute(sql, tuple(args)).fetchone())

    def run(self, sql: str, args: Iterable[Any] = ()) -> int:
        with self.lock:
            return self.con.execute(sql, tuple(args)).rowcount

    def insert(self, table: str, values: dict[str, Any], replace: bool = False) -> None:
        v = self._encode(values)
        verb = "INSERT OR REPLACE" if replace else "INSERT"
        self.run(f"{verb} INTO {table}({','.join(v)}) VALUES({','.join('?' * len(v))})", v.values())

    def update(self, table: str, id_: str, values: dict[str, Any]) -> int:
        if not values:
            return 0
        v = self._encode(values)
        return self.run(f"UPDATE {table} SET {','.join(k + '=?' for k in v)} WHERE id=?", [*v.values(), id_])

    def setting(self, key: str, default: Any = None) -> Any:
        r = self.one("SELECT value FROM settings WHERE key=?", (key,))
        return json.loads(r["value"]) if r else default

    def set_setting(self, key: str, value: Any) -> None:
        self.run("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                 (key, json.dumps(value, ensure_ascii=False)))
