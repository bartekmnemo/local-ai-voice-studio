"""Everything a person made, in one file, to continue on another computer.

Saving copies the library and its sounds. Loading adds them to whatever is already there: nothing is ever deleted, and when
both computers hold the same item, the one changed last is used. Engines and models stay behind, because every computer has its own.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import threading
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterator

import psutil

from . import audio
from .core import APP_VERSION, MIGRATIONS, Store, new_id, now

FORMAT, VERSION, CHUNK = "lavs-transfer", 1, 4 << 20
PATH_KEYS = {"file", "src", "source", "cover", "folder"}  # the only fields that hold a place on the disk
SETTINGS = ("segment_limit", "speaking_rate", "autoplay", "gap_ms", "export")
ID = re.compile(r"[a-z0-9-]{4,60}")
Tick = Callable[[int, int], None]


class TransferError(ValueError):
    pass


class Stopped(Exception):
    pass


def _absolute(p: Any) -> bool:
    return isinstance(p, str) and bool(re.match(r"[A-Za-z]:[\\/]|\\\\", p))


def _key(p: str | Path) -> str:
    return os.path.normcase(os.path.normpath(str(p)))


def _paths(v: Any) -> Iterator[str]:
    if isinstance(v, dict):
        for k, x in v.items():
            if k in PATH_KEYS and _absolute(x):
                yield x
            else:
                yield from _paths(x)
    elif isinstance(v, list):
        for x in v:
            yield from _paths(x)


def _swap(v: Any, new: Callable[[str], str]) -> Any:
    if isinstance(v, dict):
        return {k: new(x) if k in PATH_KEYS and _absolute(x) else _swap(x, new) for k, x in v.items()}
    return [_swap(x, new) for x in v] if isinstance(v, list) else v


def _files(root: Path) -> Iterator[Path]:
    return (f for f in sorted(root.rglob("*")) if f.is_file())


# ---- saving ----
def content(db: Store, voices: Path, projects: Path, cache: Path, recordings: bool) -> tuple[list[tuple[str, Path]], list[list[str]]]:
    """The files that belong to the library, and which folder each part of the archive came from."""
    out = [("voices/" + f.relative_to(voices).as_posix(), f) for f in _files(voices)]
    roots = [["voices/", str(voices)], ["projects/", str(projects)]]
    if not recordings:
        covers = projects / "covers"
        return out + [("projects/covers/" + f.relative_to(covers).as_posix(), f) for f in _files(covers)], roots
    out += [("projects/" + f.relative_to(projects).as_posix(), f) for f in _files(projects)]
    for p in db.all("SELECT id, folder FROM projects"):  # a project can live in any folder
        d = Path(p["folder"])
        if d.is_dir() and not d.resolve().is_relative_to(projects.resolve()):
            roots.append([f"outside/{p['id']}/", str(d)])
            out += [(f"outside/{p['id']}/" + f.relative_to(d).as_posix(), f) for f in _files(d)]
    have, n = {_key(f) for _, f in out}, 0
    for row in (*db.all("SELECT file, segments FROM generations"), *db.all("SELECT data FROM documents")):
        for x in _paths(row):
            if _key(x) not in have and not _key(x).startswith(_key(cache) + os.sep) and Path(x).is_file():
                have.add(_key(x))
                name = f"loose/{n}{Path(x).suffix}"
                roots.append([name, x])
                out.append((name, Path(x)))
                n += 1
    return out, roots


def sizes(db: Store, voices: Path, projects: Path, cache: Path) -> dict[str, Any]:
    def total(recordings: bool) -> int:
        return sum(f.stat().st_size for _, f in content(db, voices, projects, cache, recordings)[0])
    return {**counts(db), "size": total(True), "size_without": total(False)}


def counts(db: Store) -> dict[str, int]:
    return {t: db.one(f"SELECT COUNT(*) n FROM {q}")["n"] for t, q in (("voices", "voices"), ("recordings", "generations"), ("projects", "projects"), ("documents", "documents WHERE kind!='montage'"))}


def _snapshot(db: Store, to: Path, recordings: bool) -> dict[str, int]:
    """A copy of the library without the things that only make sense on this computer."""
    db.backup_to(to)
    con = sqlite3.connect(to, isolation_level=None)
    try:
        con.execute("PRAGMA journal_mode=DELETE")
        con.execute("DELETE FROM jobs")
        con.execute("DELETE FROM installs")
        con.execute(f"DELETE FROM settings WHERE key NOT IN ({','.join('?' * len(SETTINGS))})", SETTINGS)
        if not recordings:  # edits are made of recordings, so they cannot go alone
            con.execute("DELETE FROM generations")
            con.execute("DELETE FROM documents WHERE kind='montage'")
        con.execute("VACUUM")
    finally:
        con.close()
    s = Store(to, to.parent)
    try:
        return counts(s)
    finally:
        s.close()


def _room(folder: Path, need: int) -> None:
    if shutil.disk_usage(folder).free < need * 1.01 + 50_000_000:
        raise TransferError("There is not enough free space on that drive.")
    disk = max((p for p in psutil.disk_partitions(all=True) if _key(folder).startswith(_key(p.mountpoint))), key=lambda p: len(p.mountpoint), default=None)
    if disk and disk.fstype.upper() in ("FAT32", "FAT") and need > 4_200_000_000:
        raise TransferError("This drive cannot hold files larger than 4 GB, because it is formatted as FAT32. Choose another drive.")


def save(db: Store, voices: Path, projects: Path, cache: Path, target: Path, recordings: bool, tick: Tick, stop: threading.Event) -> dict[str, Any]:
    tmp, part = cache / f"transfer-{new_id()}.db", target.with_name(target.name + ".part")
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        n = _snapshot(db, tmp, recordings)
        files, roots = content(db, voices, projects, cache, recordings)
        sized = [(name, f, f.stat().st_size) for name, f in files if f.exists()]
        total, done = sum(x[2] for x in sized), 0
        _room(target.parent, total + tmp.stat().st_size)
        with zipfile.ZipFile(part, "w", zipfile.ZIP_STORED, strict_timestamps=False) as z:
            z.writestr("transfer.json", json.dumps({"format": FORMAT, "version": VERSION, "app": APP_VERSION, "schema": len(MIGRATIONS), "created": now(), "recordings": recordings,
                                                    "roots": roots, "counts": n, "size": total}, ensure_ascii=False))
            z.write(tmp, "studio.db", zipfile.ZIP_DEFLATED, 3)
            for name, f, size in sized:
                if not f.exists():  # deleted while the file was being saved
                    continue
                with open(f, "rb") as src, z.open(zipfile.ZipInfo.from_file(f, name, strict_timestamps=False), "w", force_zip64=size > 1 << 30) as dst:
                    while b := src.read(CHUNK):
                        if stop.is_set():
                            raise Stopped
                        dst.write(b)
                        done += len(b)
                        tick(done, total)
        os.replace(part, target)
        return {"path": str(target), "size": target.stat().st_size, "counts": n}
    finally:
        tmp.unlink(missing_ok=True)
        part.unlink(missing_ok=True)


# ---- loading ----
BROKEN = "This file is damaged or was not made with “Save everything to one file”. Save it again on the other computer and copy it once more."


def _manifest(z: zipfile.ZipFile) -> dict[str, Any]:
    try:
        m = json.loads(z.read("transfer.json"))
        if m["format"] != FORMAT:
            raise ValueError
    except (KeyError, ValueError, TypeError):
        try:
            if json.loads(z.read("backup.json"))["format"] == "lavs-backup":
                raise TransferError("This is a backup, not a file for moving. Copy it to the backups folder and restore it under Backups in Settings.")
        except (KeyError, ValueError, TypeError) as e:
            if isinstance(e, TransferError):
                raise
        raise TransferError(BROKEN) from None
    if m["version"] > VERSION or m["schema"] > len(MIGRATIONS):
        raise TransferError("This file was made by a newer version of the app. Update the app on this computer first.")
    return m


def _open_library(z: zipfile.ZipFile, folder: Path) -> Store:
    f = folder / "studio.db"
    if z.getinfo("studio.db").file_size > 4 << 30:
        raise TransferError(BROKEN)
    with z.open("studio.db") as src, open(f, "wb") as dst:
        shutil.copyfileobj(src, dst, CHUNK)
    con = sqlite3.connect(f)
    try:
        con.execute("PRAGMA trusted_schema=OFF")
        if con.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or con.execute("SELECT COUNT(*) FROM sqlite_master WHERE type IN ('view','trigger')").fetchone()[0]:
            raise TransferError(BROKEN)
    finally:
        con.close()
    return Store(f, folder)  # brings a library of an older version up to date


def _takes(g: dict[str, Any]) -> set[str]:
    """Every try that was made for the parts of a recording. More tries mean that somebody worked on it later."""
    return {Path(t["file"]).name for s in g["segments"] or [] for t in (s.get("takes") or [s]) if t.get("file")}


def _plan(ours: Store, theirs: Store) -> dict[str, dict[str, tuple[dict[str, Any], bool]]]:
    """For every table: the rows to take, and whether each one is already here in an older state."""
    out: dict[str, dict[str, tuple[dict[str, Any], bool]]] = {}
    for t in ("voices", "projects", "documents"):
        have = {r["id"]: r["updated"] or 0 for r in ours.all(f"SELECT id, updated FROM {t}")}
        out[t] = {r["id"]: (r, r["id"] in have) for r in theirs.all(f"SELECT * FROM {t}") if ID.fullmatch(r["id"]) and (r["id"] not in have or (r["updated"] or 0) > have[r["id"]])}
    here = {r["id"]: r for r in ours.all("SELECT id, file, segments FROM generations")}
    out["generations"] = {r["id"]: (r, r["id"] in here) for r in theirs.all("SELECT * FROM generations") if ID.fullmatch(r["id"]) and (r["id"] not in here or _takes(r) > _takes(here[r["id"]]))}
    return out


def _tally(plan: dict[str, Any]) -> dict[str, dict[str, int]]:
    def n(rows: list[tuple[dict[str, Any], bool]]) -> dict[str, int]:
        return {"new": sum(not old for _, old in rows), "newer": sum(old for _, old in rows)}
    return {"voices": n(list(plan["voices"].values())), "recordings": n(list(plan["generations"].values())), "projects": n(list(plan["projects"].values())),
            "documents": n([x for x in plan["documents"].values() if x[0]["kind"] != "montage"])}


def _guarded(f: Callable[..., Any]) -> Callable[..., Any]:
    def run(*a: Any, **k: Any) -> Any:
        try:
            return f(*a, **k)
        except (zipfile.BadZipFile, sqlite3.DatabaseError, EOFError, NotImplementedError, KeyError, RuntimeError) as e:
            raise TransferError(BROKEN) from e
    return run


@_guarded
def peek(path: Path, db: Store, folder: Path) -> dict[str, Any]:
    """What is in the file, and how much of it is new here."""
    if not path.is_file():
        raise TransferError("This file does not exist. Check the path.")
    with zipfile.ZipFile(path) as z:
        m = _manifest(z)
        theirs = _open_library(z, folder)
        try:
            return {"path": str(path), "created": m["created"], "app": m["app"], "recordings": m["recordings"], "size": path.stat().st_size, "counts": counts(theirs), "add": _tally(_plan(db, theirs))}
        finally:
            theirs.close()


@_guarded
def load(path: Path, db: Store, voices: Path, projects: Path, folder: Path, tick: Tick, stop: threading.Event) -> dict[str, Any]:
    made: list[Path] = []
    with zipfile.ZipFile(path) as z:
        m = _manifest(z)
        theirs = _open_library(z, folder)
        try:
            plan = _plan(db, theirs)
            empty = not any(counts(db).values())
            swap, place = _places(db, theirs, m, plan, voices, projects)
            todo = []
            for i in z.infolist():
                if i.is_dir() or i.filename in ("transfer.json", "studio.db"):
                    continue
                if i.filename.startswith("voices/") and PurePosixPath(i.filename).parts[1] not in plan["voices"]:
                    continue
                todo.append((i, place(i.filename)))
            total, done = sum(i.file_size for i, _ in todo), 0
            _room(projects, total)
            put: dict[str, Path] = {}
            try:
                for i, to in todo:
                    if to.exists():
                        if to.name == "project.json" or (to.stat().st_size == i.file_size and _same(z, i, to)):
                            done += i.file_size
                            tick(done, total)
                            continue
                        to = audio.unique(to)
                    to.parent.mkdir(parents=True, exist_ok=True)
                    made.append(to)
                    with z.open(i) as src, open(to, "wb") as dst:  # reading to the end also checks the checksum
                        while b := src.read(CHUNK):
                            if stop.is_set():
                                raise Stopped
                            dst.write(b)
                            done += len(b)
                            tick(done, total)
                    put[i.filename.lower()] = to
                if stop.is_set():
                    raise Stopped
                _merge(db, theirs, plan, lambda p: swap(p, put), put, empty)
            except BaseException:
                for f in made:
                    f.unlink(missing_ok=True)
                for d in sorted({f.parent for f in made}, key=lambda d: -len(d.parts)):
                    while d not in (voices, projects) and d.is_dir() and not any(d.iterdir()):
                        d.rmdir()
                        d = d.parent
                raise
            for p, _ in plan["projects"].values():
                row = db.one("SELECT * FROM projects WHERE id=?", (p["id"],))
                d = Path(row["folder"])
                d.mkdir(parents=True, exist_ok=True)
                (d / "project.json").write_text(json.dumps(row, ensure_ascii=False, indent=2), "utf-8")
            return {"add": _tally(plan)}
        finally:
            theirs.close()


def _same(z: zipfile.ZipFile, i: zipfile.ZipInfo, f: Path) -> bool:
    with z.open(i) as a, open(f, "rb") as b:
        while x := a.read(CHUNK):
            if x != b.read(len(x)):
                return False
    return True


def _places(db: Store, theirs: Store, m: dict[str, Any], plan: dict[str, Any], voices: Path, projects: Path) -> tuple[Callable[[str, dict[str, Path]], str], Callable[[str], Path]]:
    """Two functions: where a path of the other computer is now, and where a file of the archive goes."""
    roots = sorted(((str(a), str(b)) for a, b in m["roots"]), key=lambda r: -len(r[1]))
    here = {r["id"]: Path(r["folder"]) for r in db.all("SELECT id, folder FROM projects")}
    taken = {_key(p) for p in here.values()}
    to: list[tuple[str, Path]] = [("voices/", voices), ("projects/", projects), ("outside/", projects), ("loose/", projects / "_unsorted" / "audio")]

    def name_of(p: str) -> str | None:
        for prefix, root in roots:
            k, r = _key(p), _key(root)
            if k == r:
                return prefix
            if prefix.endswith("/") and k.startswith(r.rstrip("\\") + os.sep):
                return prefix + os.path.normpath(p)[len(os.path.normpath(root).rstrip("\\")) + 1:].replace("\\", "/")
        return None

    for p in theirs.all("SELECT id, name, folder FROM projects"):
        prefix = (name_of(p["folder"]) or f"outside/{p['id']}").rstrip("/") + "/"
        folder = here.get(p["id"])
        if folder is None:
            folder = projects / audio.safe_name(Path(p["folder"]).name or p["name"], "project")
            while _key(folder) in taken or folder.exists():
                folder = folder.with_name(f"{folder.name} (2)")
            taken.add(_key(folder))
        to.append((prefix, folder))
        if p["id"] in plan["projects"]:
            plan["projects"][p["id"]][0]["folder"] = str(folder)
    to.sort(key=lambda x: -len(x[0]))

    def place(name: str) -> Path:
        bad = ":" in name or "\\" in name or name.startswith("/") or ".." in name.split("/")
        prefix, root = next(((a, b) for a, b in to if name.lower().startswith(a.lower())), ("", None))
        if bad or root is None or not name[len(prefix):]:
            raise TransferError(BROKEN)
        return root / name[len(prefix):]

    def swap(p: str, put: dict[str, Path]) -> str:
        name = name_of(p)
        if name and name.lower() in put:
            return str(put[name.lower()])
        if name and not name.endswith("/"):
            return str(place(name))
        return str(projects / "_unsorted" / "audio" / (re.split(r"[\\/]", p)[-1] or "missing"))  # not in the file, so it shows as missing
    return swap, place


def _merge(db: Store, theirs: Store, plan: dict[str, Any], new: Callable[[str], str], put: dict[str, Path], empty: bool) -> None:
    columns = {t: {r["name"] for r in db.all(f"SELECT name FROM pragma_table_info('{t}')")} for t in ("voices", "voice_refs", "voice_versions", "generations", "projects", "documents", "lexicon")}

    def row(t: str, r: dict[str, Any]) -> dict[str, Any]:
        return {k: int(v) if isinstance(v, bool) else v for k, v in r.items() if k in columns[t]}

    def name(vid: str, f: str) -> str:
        if Path(f).name != f or ":" in f:
            raise TransferError(BROKEN)
        return put[k].name if (k := f"voices/{vid}/{f}".lower()) in put else f

    with db.tx():
        for id_, (v, old) in plan["voices"].items():
            v = {**v, "avatar": name(id_, v["avatar"]) if v["avatar"] else v["avatar"]}
            db.update("voices", id_, {k: x for k, x in row("voices", v).items() if k != "id"}) if old else db.insert("voices", row("voices", v))
            refs = theirs.all("SELECT * FROM voice_refs WHERE voice_id=?", (id_,))
            if any(r["is_master"] for r in refs):
                db.run("UPDATE voice_refs SET is_master=0 WHERE voice_id=?", (id_,))
            for r in refs:
                db.insert("voice_refs", row("voice_refs", {**r, "file": name(id_, r["file"])}), replace=True)
            for r in theirs.all("SELECT * FROM voice_versions WHERE voice_id=?", (id_,)):
                db.insert("voice_versions", row("voice_versions", r), replace=True)
        for t in ("projects", "documents", "generations"):
            for r, _ in plan[t].values():
                db.insert(t, row(t, r if t == "projects" else _swap(r, new)), replace=True)
        for t in ("documents", "generations"):
            db.run(f"UPDATE {t} SET project_id=NULL WHERE project_id IS NOT NULL AND project_id NOT IN (SELECT id FROM projects)")
        words = {(x["word"].lower(), x["language"]) for x in db.all("SELECT word, language FROM lexicon")}
        for r in theirs.all("SELECT * FROM lexicon"):
            if (r["word"].lower(), r["language"]) not in words:
                db.insert("lexicon", row("lexicon", r), replace=True)
        if empty:
            for r in theirs.all("SELECT * FROM settings"):
                v = json.loads(r["value"])
                if r["key"] in SETTINGS and v is not None:
                    db.set_setting(r["key"], {k: x for k, x in v.items() if not _absolute(x)} if isinstance(v, dict) else v)
