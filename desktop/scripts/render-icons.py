# /// script
# requires-python = ">=3.10"
# dependencies = ["pillow==12.3.0", "resvg-py==0.5.0"]
# ///
"""Render desktop assets from the browser's canonical icon and lettering; never invoked by the application."""
from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path

from PIL import Image, ImageFilter
import resvg_py

ROOT = Path(__file__).resolve().parents[2]
SOURCE = "src/freehand/web/favicon.svg"
OUTPUTS = ("desktop/build/icon.png", "desktop/build/icon-mac.png")
LETTERING = "src/freehand/web/welcome-tagline.svg"
DISK_IMAGE = "desktop/build/dmg-background.tiff"
# Finder gives the disk image's window the size of its background picture, in points.
WINDOW = (640, 440)
# The slogan in points from the window's top left corner: as wide as the two icons that package.json puts under it.
SLOGAN = {"left": 126, "top": 48, "width": 388}


def sha256(names):
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest() for name in names}


def disk_image():
    # Finder paints a window that has a background picture white and labels its icons in dark text, in the dark
    # appearance as well, so the picture is white too and leaves no transparency for Finder to fill in.
    pages = []
    for scale in (1, 2):
        data = resvg_py.svg_to_bytes(svg_path=str(ROOT / LETTERING), width=SLOGAN["width"] * scale)
        lettering = Image.open(io.BytesIO(data)).convert("RGBA")
        page = Image.new("RGBA", (WINDOW[0] * scale, WINDOW[1] * scale), "white")
        page.alpha_composite(lettering, (SLOGAN["left"] * scale, SLOGAN["top"] * scale))
        page = page.convert("RGB")
        # One page per display density, told apart by its resolution, as `tiffutil -cathidpicheck` writes them.
        page.encoderinfo = {"dpi": (72 * scale, 72 * scale)}
        pages.append(page)
        if scale == 1:
            height = lettering.height
    pages[0].save(ROOT / DISK_IMAGE, save_all=True, append_images=pages[1:], compression="tiff_lzw", dpi=(72, 72))
    return {"sha256": sha256((LETTERING, DISK_IMAGE)), "window": list(WINDOW), "slogan": {**SLOGAN, "height": height}}


def main():
    data = resvg_py.svg_to_bytes(svg_path=str(ROOT / SOURCE), width=1024, height=1024)
    icon = Image.open(io.BytesIO(data)).convert("RGBA")
    (ROOT / OUTPUTS[0]).parent.mkdir(parents=True, exist_ok=True)
    icon.save(ROOT / OUTPUTS[0])

    # macOS does not add its own safe area; preserve the 824 px tile and its 100 px margins.
    tile = icon.resize((824, 824), Image.Resampling.LANCZOS)
    alpha = Image.new("L", (1024, 1024))
    alpha.paste(tile.getchannel("A"), (100, 110))
    alpha = alpha.filter(ImageFilter.GaussianBlur(14)).point(lambda p: round(p * 0.28))
    dock = Image.new("RGBA", (1024, 1024))
    dock.putalpha(alpha)
    dock.alpha_composite(tile, (100, 100))
    dock.save(ROOT / OUTPUTS[1])

    # Tests can detect stale raster assets without adding image libraries to the application's dependencies.
    manifest = {"sha256": sha256((SOURCE, *OUTPUTS)), "size": 1024, "mac_tile": 824, "disk_image": disk_image()}
    (ROOT / "desktop/build/icons.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print("Rendered", ", ".join((*OUTPUTS, DISK_IMAGE)))


if __name__ == "__main__":
    main()
