"""Builds a release into dist/.

    backend\\.venv\\Scripts\\python scripts\\build.py [--version 1.2.0] [--repo OWNER/NAME] [--dir]

--version  sets the version in every part of the app before building
--repo     saves the GitHub repository that the app checks for updates (kept in electron/package.json)
--dir      only makes the unpacked app, which is faster for testing

Needs Node.js, npm and uv on PATH, and `npm install` done once in frontend/ and electron/.
Upload the three files from dist/ to a GitHub release with the tag v<version>.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
OUT, DIST, CORE = HERE / "build" / "python", HERE / "dist", HERE / "backend" / "lavs" / "core.py"
a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
a.add_argument("--version")
a.add_argument("--repo")
a.add_argument("--dir", action="store_true")
o = a.parse_args()


def run(*cmd: str, cwd: Path = HERE) -> str:
    print(">", " ".join(cmd), flush=True)
    exe = shutil.which(cmd[0]) or cmd[0]
    return subprocess.run([exe, *cmd[1:]], cwd=cwd, check=True, text=True, stdout=subprocess.PIPE if cmd[:3] == ("uv", "python", "find") else None).stdout or ""


def package(part: str, **change: object) -> dict:
    f = HERE / part / "package.json"
    d = json.loads(f.read_text("utf-8"))
    if change:
        d |= change
        f.write_text(json.dumps(d, indent=2, ensure_ascii=False) + "\n", "utf-8", newline="\n")
    return d


if o.repo is not None:
    o.repo = re.sub(r"^(https?://)?(www\.)?github\.com/|(\.git)?/*$", "", o.repo.strip())  # a pasted address works too
    if not re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", o.repo):
        raise SystemExit("The repository must look like OWNER/NAME")
    package("electron", repository={"type": "git", "url": f"https://github.com/{o.repo}.git"})
if o.version:
    if not re.fullmatch(r"\d+\.\d+\.\d+", o.version):
        raise SystemExit("The version must look like 1.2.0")
    for part in ("electron", "frontend"):
        package(part, version=o.version)
    CORE.write_text(re.sub(r'APP_VERSION = "[^"]*"', f'APP_VERSION = "{o.version}"', CORE.read_text("utf-8")), "utf-8", newline="\n")
pkg = package("electron")
version = pkg["version"]
if f'APP_VERSION = "{version}"' not in CORE.read_text("utf-8") or package("frontend")["version"] != version:
    raise SystemExit("The parts have different versions. Run again with --version.")
m = re.fullmatch(r"https://github\.com/([^/]+)/(.+?)(?:\.git)?", (pkg.get("repository") or {}).get("url", ""))
publish = [f"-c.publish.provider=github", f"-c.publish.owner={m[1]}", f"-c.publish.repo={m[2]}"] if m else []

run("npm", "run", "build", cwd=HERE / "frontend")

# A relocatable CPython (python-build-standalone, installed by uv). The user's own Python is never used.
base = Path(run("uv", "python", "find", "--managed-python", "--no-project", "3.12").strip()).parent
if OUT.exists():
    shutil.rmtree(OUT)
skip = shutil.ignore_patterns("__pycache__", "test", "tests", "idlelib", "tkinter", "turtledemo", "lib2to3", "ensurepip", "*.pdb", "tcl*", "tk*", "_tkinter*", "EXTERNALLY-MANAGED", "include", "libs", "Scripts", "share")
shutil.copytree(base, OUT, ignore=skip)
site = OUT / "Lib" / "site-packages"
run("uv", "pip", "install", "--python", str(OUT / "python.exe"), "--target", str(site), "--no-compile", "-r", str(HERE / "backend" / "requirements.txt"))
shutil.copytree(HERE / "backend" / "lavs", site / "lavs", ignore=shutil.ignore_patterns("__pycache__"))
shutil.rmtree(site / "bin", ignore_errors=True)
# Compiled once here, because the install folder may be read-only later.
run(str(OUT / "python.exe"), "-I", "-m", "compileall", "-q", "-j", "0", "--invalidation-mode", "unchecked-hash", str(OUT / "Lib"))
run(str(OUT / "python.exe"), "-I", "-c", "import lavs.api, pip, soundfile, numpy; print('bundled Python works:', __import__('sys').version.split()[0])")

# The app compares its files with this list at every start, so it never runs with half of an update.
parts = {"python": OUT, "frontend": HERE / "frontend" / "dist"}
sizes = {f"{k}/{f.relative_to(d).as_posix()}": f.stat().st_size for k, d in parts.items() for f in sorted(d.rglob("*")) if f.is_file()}
(HERE / "electron" / "manifest.json").write_text(json.dumps(sizes), "utf-8")

os.environ["CSC_IDENTITY_AUTO_DISCOVERY"] = "false"
run("npx", "electron-builder", "--win", *(["--dir"] if o.dir else []), "--publish", "never", *publish, cwd=HERE / "electron")
packed = DIST / "win-unpacked" / "resources"
if wrong := [f for f, n in sizes.items() if not (packed / f).is_file() or (packed / f).stat().st_size != n]:
    raise SystemExit(f"Do not publish this build: {len(wrong)} files differ from the start-up list, for example {wrong[:3]}")
print(f"start-up list matches the package: {len(sizes)} files")
if not m:
    print("\nNOTE: no repository is set, so this build cannot find updates. Run again with --repo OWNER/NAME.")
elif not o.dir:
    print(f"\nUpload these files to https://github.com/{m[1]}/{m[2]}/releases/new with the tag v{version}:")
    for f in (f"Local-AI-Voice-Studio-Setup-{version}.exe", f"Local-AI-Voice-Studio-Setup-{version}.exe.blockmap", "latest.yml"):
        print("  ", DIST / f, "" if (DIST / f).exists() else "MISSING")
if not o.dir:
    run(str(HERE / "backend" / ".venv" / "Scripts" / "python.exe"), "scripts/export_github.py")
