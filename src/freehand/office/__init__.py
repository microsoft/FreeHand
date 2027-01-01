"""Read-only previews of Word, Excel and PowerPoint files.

The files are parsed here, with the standard library, into plain data: pages of styled paragraphs, a grid of
formatted cells, slides of positioned shapes. The browser lays that data out with DOM nodes it creates itself, so
nothing in a document is ever interpreted as markup, script or a formula to run. Macros, embedded objects and
external references are never read.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from freehand.office import docx, pptx, xlsx
from freehand.office.ooxml import Package, Unreadable, media

FORMATS = {".docx": docx, ".docm": docx, ".dotx": docx,
           ".xlsx": xlsx, ".xlsm": xlsx, ".xltx": xlsx,
           ".pptx": pptx, ".pptm": pptx, ".ppsx": pptx, ".potx": pptx}
SUFFIXES = frozenset(FORMATS)

__all__ = ["SUFFIXES", "Unreadable", "media", "preview"]


def preview(path: Path, sheet: int | None = None) -> dict[str, Any] | None:
    """The document as data, or None when it cannot be read. A workbook carries one worksheet at a time."""
    reader = FORMATS.get(path.suffix.lower())
    if reader is None:
        return None
    try:
        with Package(path) as pkg:
            return xlsx.preview(pkg, sheet) if reader is xlsx else reader.preview(pkg)
    except Exception:       # a file is arbitrary bytes: whatever it breaks, the answer is "no preview", never a 500
        return None
