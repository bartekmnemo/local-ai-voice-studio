"""Checks that every sentence of the interface has a Polish version. Prints what is missing; exit code 1 if anything is.

    backend\\.venv\\Scripts\\python scripts\\check_i18n.py [--unused]
"""
import ast
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
SRC = HERE / "frontend" / "src"
STR = r'"((?:[^"\\]|\\.)*)"'
# Lists of labels that live outside any function, so they are translated where they are shown.
TABLES = {"main.tsx": ["MENU"], "components.tsx": ["CLIP_LABEL", "TYPE_LABEL", "ENGINE_BADGE"], "ui.tsx": ["STAGE"], "pages/manage.tsx": ["STATUS", "JOB_TYPE", "KINDS"],
          "pages/system.tsx": ["INSTALL", "SLOTS", "KEYS"], "pages/create.tsx": ["TRAITS", "MORE"], "pages/timeline.tsx": ["FX", "OLD"], "pages/script.tsx": ["COLUMNS"], "pages/book.tsx": ["HOW", "GRADES"]}
SAME = re.compile(r"^(ok|warn|bad|engine|tool|model|ffmpeg|dashboard|[a-z_0-9]+|\?|Qwen3(-TTS)?( \w+)?|Fish Audio Drama 3|Drama 3|FFmpeg|[^A-Za-z]*|(\W|\{\d\}|kHz|dBFS|LUFS|Hz|dB|GB|MB|KB|kbps|ms|s|SHA-256|PyTorch|Python|Local AI Voice Studio)*)$")


def text(s: str) -> str:
    return json.loads(f'"{s}"')


def dictionaries() -> tuple[dict[str, str], dict[str, str]]:
    t = (SRC / "pl.ts").read_text("utf-8")
    a, b = t.split("export const PL_BACKEND")
    return tuple({text(k): text(v) for k, v in re.findall(rf"^\s*{STR}: {STR},?$", x, re.M)} for x in (a, b))  # type: ignore[return-value]


def interface() -> dict[str, str]:
    out: dict[str, str] = {}
    traits: dict[str, str] = {}  # single words that SAME would take for identifiers
    for f in [*SRC.glob("*.ts*"), *(SRC / "pages").glob("*.tsx")]:
        if f.name in ("pl.ts", "i18n.ts"):
            continue
        t, name = f.read_text("utf-8"), f.relative_to(SRC).as_posix()
        for m in re.finditer(rf"\bT\({STR}", t):
            out.setdefault(text(m[1]), name)
            if re.fullmatch("[a-z]{3,}", text(m[1])):  # a word on its own, which SAME would skip
                traits.setdefault(text(m[1]), name)
        for m in re.finditer(rf"\bN\((?:[^\"]*?), {STR}, {STR}", t):
            out.setdefault(text(m[1]), name)
            out.setdefault(text(m[2]), name)
        for table in TABLES.get(name, []):
            i = t.index(f"const {table}:")
            i = t.index("=", t.index("[] =", i) if "[] =" in t[i:i + 200] else t.index("> =", i))
            for m in re.finditer(rf"([a-z_]+: )?{STR}(:)?", t[i:t.index(";\n", i)]):
                if table == "TRAITS" or not m[3] and (table == "MORE" or not (m[1] or "").startswith(("id:", "group:"))):
                    traits.setdefault(text(m[2]), name) if table == "TRAITS" else out.setdefault(text(m[2]), name)
    return {k: v for k, v in out.items() if not SAME.match(k)} | traits


def backend() -> dict[str, str]:
    """Sentences that the backend raises or reports, and the fixed descriptions it sends to the interface."""
    sys.path.insert(0, str(HERE / "backend"))
    from lavs import audio, caps, catalog
    out: dict[str, str] = {}
    fields = {"label", "about", "help", "description", "quality", "license", "why", "feature", "group"}

    def walk(v: object, where: str) -> None:
        if isinstance(v, dict):
            for k, x in v.items():
                if isinstance(x, str) and k in fields:
                    out.setdefault(x, where)
                else:
                    walk(x, where)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x, where)
    walk(caps.registry(), "caps.py")
    walk([catalog.COMPONENTS, catalog.QWEN_PARAMS, catalog.DRAMA_PARAMS, catalog.SESSION_PARAMS, catalog.UNAVAILABLE], "catalog.py")
    walk([{"about": s["about"]} for s in catalog.PRESET_SPEAKERS], "catalog.py")
    walk([audio.FORMATS, audio.PRESETS], "audio.py")
    for v in (*caps.registry()["classes"].values(), *caps.registry()["notes"].values(), *catalog.QWEN_LANGUAGES.values()):
        out.setdefault(v, "caps.py")

    def render(n: ast.AST) -> str | None:
        if isinstance(n, ast.Constant) and isinstance(n.value, str):
            return n.value
        def parts(x: ast.AST) -> list[str | None]:  # None stands for a value that is filled in
            if isinstance(x, ast.BinOp) and isinstance(x.op, ast.Add):
                return parts(x.left) + parts(x.right)
            if isinstance(x, ast.JoinedStr):
                return [v.value if isinstance(v, ast.Constant) else None for v in x.values]
            return [x.value] if isinstance(x, ast.Constant) and isinstance(x.value, str) else [None]
        i, s, all_ = 0, "", parts(n)
        for v in all_:
            s, i = (s + v, i) if v is not None else (s + "{%d}" % i, i + 1)
        return s if any(all_) else None
    for f in sorted((HERE / "backend" / "lavs").glob("*.py")):
        for n in ast.walk(ast.parse(f.read_text("utf-8"))):
            if isinstance(n, ast.Call) and (name := getattr(n.func, "id", getattr(n.func, "attr", ""))) and (name.endswith("Error") or name in ("fail", "append")) and n.args:
                a = n.args[0]
                for x in (a.body, a.orelse) if isinstance(a, ast.IfExp) else (a,):
                    if (s := render(x)) and " " in s and not re.search(r"LIKE|\bIN \(|<\|", s):
                        out.setdefault(s, f"{f.name}:{n.lineno}")
    return {k: v for k, v in out.items() if not SAME.match(k)}


def main() -> int:
    ui, srv = dictionaries()
    need_ui, need_srv = interface(), backend()
    known = lambda s: s in srv or s in ui or any(re.fullmatch("(.*?)".join(re.escape(p) for p in re.split(r"\{\d\}", k)), s, re.S) for k in srv if "{0}" in k)  # noqa: E731
    bad = [(w, s) for s, w in need_ui.items() if s not in ui] + [(w, s) for s, w in need_srv.items() if not known(s)]
    for k, v in [*ui.items(), *srv.items()]:
        if sorted(set(re.findall(r"\{\d\}", k))) != sorted(set(re.findall(r"\{\d\}", v))) and not re.match(r"^\{0\} \S+", k):
            bad.append(("pl.ts, different placeholders", k))
    for w, s in bad:
        print(f"{w}\t{json.dumps(s, ensure_ascii=False)}")
    if "--unused" in sys.argv:
        print("unused:", *[k for k in ui if k not in need_ui], sep="\n  ")
    print(f"{len(need_ui) + len(need_srv)} sentences, {len(bad)} without a Polish version", file=sys.stderr)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
