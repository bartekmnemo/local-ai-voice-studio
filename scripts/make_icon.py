"""Draws the app icon. Run: uv run --no-project --with pillow scripts/make_icon.py"""
from pathlib import Path

from PIL import Image, ImageDraw

S = 1024
im = Image.new("RGBA", (S, S))
d = ImageDraw.Draw(im)
u = S / 24
d.rounded_rectangle((0, 0, S - 1, S - 1), 6 * u, fill="#e3a857")
for x, a, b in ((5, 10, 14), (8.5, 7, 17), (12, 4.5, 19.5), (15.5, 8, 16), (19, 10.5, 13.5)):
    d.rounded_rectangle(((x - 1) * u, (a - 1) * u, (x + 1) * u, (b + 1) * u), u, fill="#1c1408")
im.save(Path(__file__).resolve().parents[1] / "electron" / "icon.ico", sizes=[(n, n) for n in (16, 24, 32, 48, 64, 128, 256)])
