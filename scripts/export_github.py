"""Copies only the files meant for GitHub.

    backend\\.venv\\Scripts\\python scripts\\export_github.py

github/repo     source code, ready to upload to the repository
github/release  the three files for a GitHub release, if dist/ has the current version
Only the paths listed here are copied, so voices, recordings and models can never end up in the upload.
"""
import json
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
OUT = HERE / "github"
SOURCE = [".gitignore", ".gitattributes", "README.md", "CHANGELOG.md", "THIRD_PARTY.md", "LICENSE", "docs/*.md", "docs/img/*.png", "scripts/*.py", "backend/requirements.txt", "backend/lavs/**/*.py", "backend/tests/**/*.py",
          "frontend/package.json", "frontend/package-lock.json", "frontend/index.html", "frontend/tsconfig*.json", "frontend/vite.config.ts", "frontend/src/**/*", "frontend/public/**/*",
          "electron/package.json", "electron/package-lock.json", "electron/main.js", "electron/preload.js", "electron/updater.js", "electron/lang.js", "electron/complete.js", "electron/splash.html", "electron/icon.ico"]

repo, release = OUT / "repo", OUT / "release"
for d in (repo, release):
    if d.is_dir():  # a .git folder made there by the user is kept
        for x in d.iterdir():
            if x.name != ".git":
                shutil.rmtree(x) if x.is_dir() else x.unlink()
    d.mkdir(parents=True, exist_ok=True)
files = sorted({f for p in SOURCE for f in HERE.glob(p) if f.is_file() and "__pycache__" not in f.parts})
for f in files:
    to = repo / f.relative_to(HERE)
    to.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(f, to)
print(f"{len(files)} files, {sum(f.stat().st_size for f in files) / 1e6:.1f} MB in {repo}")

pkg = json.loads((HERE / "electron" / "package.json").read_text("utf-8"))
name = f"Local-AI-Voice-Studio-Setup-{pkg['version']}.exe"
wanted = [HERE / "dist" / n for n in (name, name + ".blockmap", "latest.yml")]
if all(f.exists() for f in wanted) and f"version: {pkg['version']}" in wanted[2].read_text("utf-8"):
    for f in wanted:
        shutil.copy2(f, release)
    print(f"Release files for v{pkg['version']} in {release}")
else:
    print("No release files: build this version with --repo OWNER/NAME first.")
