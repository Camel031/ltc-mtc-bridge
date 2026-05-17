"""Generate icon.ico for the LTC -> MTC Bridge app.

Run once to (re)create icon.ico in the project root. The build script and
the Tkinter app both load it from there. Pillow is only needed for this
script; the runtime app does not depend on it.

    python make_icon.py
"""

from __future__ import annotations

import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


BG = (31, 36, 48, 255)        # dark charcoal #1F2430
FG = (77, 208, 225, 255)      # cyan accent  #4DD0E1
TEXT = "TC"

FONT_CANDIDATES = [
    r"C:\Windows\Fonts\seguibl.ttf",   # Segoe UI Black
    r"C:\Windows\Fonts\segoeuib.ttf",  # Segoe UI Bold
    r"C:\Windows\Fonts\arialbd.ttf",   # Arial Bold
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


def _pick_font(target_px: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        if os.path.exists(path):
            return ImageFont.truetype(path, target_px)
    return ImageFont.load_default()


def make_image(size: int) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    pad = max(1, size // 24)
    radius = max(2, size // 8)
    draw.rounded_rectangle(
        [pad, pad, size - pad - 1, size - pad - 1],
        radius=radius,
        fill=BG,
    )

    target = int(size * 0.55)
    font = _pick_font(target)
    bbox = draw.textbbox((0, 0), TEXT, font=font)
    tw = bbox[2] - bbox[0]
    th = bbox[3] - bbox[1]
    x = (size - tw) // 2 - bbox[0]
    y = (size - th) // 2 - bbox[1]
    draw.text((x, y), TEXT, fill=FG, font=font)
    return img


def main() -> None:
    sizes = [256, 128, 64, 48, 32, 16]
    images = [make_image(s) for s in sizes]
    out = Path(__file__).parent / "icon.ico"
    images[0].save(
        out,
        format="ICO",
        sizes=[(im.width, im.height) for im in images],
        append_images=images[1:],
    )
    print(f"wrote {out}  ({out.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
