"""Bounded reading of Office Open XML packages.

A document is untrusted input that a model or a stranger may have produced. Nothing here extracts a file, follows a
link, expands an entity or runs a macro, and every loop is capped by bytes, elements and wall-clock time.
"""
from __future__ import annotations

import colorsys
import posixpath
import time
import zipfile
import zlib
from pathlib import Path
from typing import Iterator
from xml.etree import ElementTree as ET

# What a damaged or hostile archive raises while it is opened or read; none of it is a bug to report.
DAMAGED = (zipfile.BadZipFile, zlib.error, OSError, ValueError, EOFError, RuntimeError, NotImplementedError, KeyError)

FILE_MAX = 256 << 20            # media makes real decks large; XML parts have their own, smaller caps
PART_MAX = 128 << 20            # decompressed bytes of a part that is read as a stream
TREE_MAX = 12 << 20             # decompressed bytes of a part that is held in memory
BLOCK_NODES_MAX = 500_000       # elements of one paragraph, table or row of a streamed part
TEXT_MAX = 8 << 20              # bytes of a streamed part that arrive without closing or opening an element
NODES_MAX = 400_000             # elements of a part that is held in memory
SECONDS = 6.0
MEDIA_MAX = 32 << 20
MEDIA = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".bmp": "image/bmp",
         ".webp": "image/webp", ".svg": "image/svg+xml"}
PRESET = {"black": "000000", "white": "FFFFFF", "red": "FF0000", "green": "008000", "blue": "0000FF",
          "yellow": "FFFF00", "gray": "808080", "grey": "808080", "ltGray": "D3D3D3", "dkGray": "A9A9A9",
          "orange": "FFA500", "purple": "800080", "cyan": "00FFFF", "magenta": "FF00FF", "lime": "00FF00",
          "navy": "000080", "teal": "008080", "maroon": "800000", "olive": "808000", "silver": "C0C0C0",
          "darkBlue": "00008B", "darkRed": "8B0000", "darkGreen": "006400", "pink": "FFC0CB", "brown": "A52A2A"}


class Unreadable(Exception):
    """The file is not a package this preview understands."""


class Budget(Exception):
    """A limit was reached. What was read before it is still shown, marked as partial."""


def _plain(e: ET.Element) -> None:
    """Drop namespaces so Transitional and Strict files read alike; relationship ids keep an ``r:`` prefix."""
    tag = e.tag
    if tag[0] == "{":
        e.tag = tag[tag.index("}") + 1:]
    if e.attrib:
        items = list(e.attrib.items())
        if any(k[0] == "{" for k, _ in items):
            e.attrib.clear()
            for k, v in items:
                if k[0] == "{":
                    ns, _, name = k[1:].partition("}")
                    k = "r:" + name if ns.endswith("/relationships") else name
                e.attrib.setdefault(k, v)


def alternate(root: ET.Element, prefer: str) -> None:
    """Keep one branch of each mc:AlternateContent; showing both repeats text boxes and pictures."""
    for node in list(root.iter("AlternateContent")):
        keep = node.find(prefer)
        if keep is None:
            keep = next(iter(node), None)
        for child in list(node):
            if child is not keep:
                node.remove(child)


class Package:
    def __init__(self, path: Path):
        try:
            if path.stat().st_size > FILE_MAX:
                raise Unreadable("too large")
            self.zip = zipfile.ZipFile(path)
        except DAMAGED as e:                            # legacy .doc and password-protected files are not zips
            raise Unreadable(str(e)) from None
        self.names = {i.filename: i for i in self.zip.infolist()}
        self.lower = {name.lower(): name for name in self.names}
        self.deadline = time.monotonic() + SECONDS
        self.partial = False

    def expired(self) -> bool:
        return time.monotonic() > self.deadline

    def __enter__(self) -> "Package":
        return self

    def __exit__(self, *_: object) -> None:
        self.zip.close()

    def name(self, part: str) -> str | None:
        part = part.lstrip("/")
        return part if part in self.names else self.lower.get(part.lower())

    def _chunks(self, part: str, limit: int) -> Iterator[bytes]:
        name = self.name(part)
        if name is None:
            raise KeyError(part)
        read, tail = 0, b""
        with self.zip.open(self.names[name]) as stream:
            while True:
                chunk = stream.read(1 << 16)
                if not chunk:
                    return
                if not read and chunk[:2] in (b"\xff\xfe", b"\xfe\xff"):
                    raise Unreadable("UTF-16 parts are not supported")      # the DTD scan below reads bytes
                read += len(chunk)
                scan = tail + chunk
                if b"<!DOCTYPE" in scan or b"<!ENTITY" in scan:
                    raise Unreadable("document type declarations are not allowed")
                tail = chunk[-16:]
                if read > limit or time.monotonic() > self.deadline:
                    raise Budget(part)
                yield chunk

    def tree(self, part: str | None, prefer: str = "Choice") -> ET.Element | None:
        """A small part as a whole tree, or None when it is absent, malformed or over budget."""
        if not part or self.name(part) is None:
            return None
        parser, nodes, root = ET.XMLPullParser(("start",)), 0, None
        try:
            for chunk in self._chunks(part, TREE_MAX):
                parser.feed(chunk)
                for _, e in parser.read_events():
                    if root is None:
                        root = e
                    _plain(e)
                    nodes += 1
                if nodes > NODES_MAX:
                    raise Budget(part)
            parser.close()
        except Budget:
            self.partial = True
            return None
        except (ET.ParseError, *DAMAGED):
            return None
        if root is not None:
            alternate(root, prefer)
        return root

    def stream(self, part: str, level: int = 2) -> Iterator[tuple[str, ET.Element]]:
        """Start and end events of a large part. The caller discards each element at depth ``level`` once it ends.

        What is held in memory is therefore one such element, and that is bounded too: a single paragraph of
        millions of runs, or one text node of a hundred megabytes, ends the part instead of being built.
        """
        parser = ET.XMLPullParser(("start", "end"))
        depth = held = quiet = 0
        try:
            for chunk in self._chunks(part, PART_MAX):
                parser.feed(chunk)
                quiet += len(chunk)
                if quiet > TEXT_MAX:
                    raise Budget(part)
                for event, e in parser.read_events():
                    quiet = 0
                    if event == "start":
                        depth += 1
                        held += 1
                        if held > BLOCK_NODES_MAX:
                            raise Budget(part)
                        _plain(e)
                    else:
                        if depth <= level:
                            held = 0
                        depth -= 1
                    yield event, e
            parser.close()
        except (ET.ParseError, *DAMAGED):
            self.partial = True         # a damaged tail still leaves the rows or paragraphs before it
        except Budget:
            self.partial = True

    def rels(self, part: str) -> dict[str, tuple[str, str, bool]]:
        """Relationship id -> (kind, target part or URL, external)."""
        folder, _, leaf = part.rpartition("/")
        root = self.tree(f"{folder}/_rels/{leaf}.rels" if folder else f"_rels/{leaf}.rels")
        found: dict[str, tuple[str, str, bool]] = {}
        for rel in root if root is not None else ():
            target, external = rel.get("Target", ""), rel.get("TargetMode") == "External"
            if not external:
                target = target[1:] if target.startswith("/") else posixpath.normpath(posixpath.join(folder, target))
            found[rel.get("Id", "")] = (rel.get("Type", "").rpartition("/")[2], target, external)
        return found

    def main(self, fallback: str) -> str:
        for kind, target, external in self.rels("").values():
            if kind == "officeDocument" and not external and self.name(target):
                return target
        if self.name(fallback) is None:
            raise Unreadable("no main part")
        return fallback

    def image(self, part: str | None) -> str | None:
        """The part when a browser can draw it. EMF, WMF and TIFF pictures become placeholders."""
        name = self.name(part) if part else None
        if name and posixpath.splitext(name)[1].lower() in MEDIA and self.names[name].file_size <= MEDIA_MAX:
            return name
        return None


def media(path: Path, part: str) -> tuple[bytes, str]:
    """One embedded picture. Only media folders are served, never XML, macros or embedded files."""
    kind = MEDIA.get(posixpath.splitext(part)[1].lower())
    folder = part.split("/")
    if not kind or len(folder) != 3 or folder[0] not in ("word", "xl", "ppt") or folder[1] != "media":
        raise Unreadable("not a picture")
    with Package(path) as pkg:
        name = pkg.name(part)
        if name is None or pkg.names[name].file_size > MEDIA_MAX:
            raise Unreadable("not a picture")
        try:
            with pkg.zip.open(pkg.names[name]) as stream:
                body = stream.read(MEDIA_MAX + 1)
        except DAMAGED as e:
            raise Unreadable(str(e)) from None
    if len(body) > MEDIA_MAX:
        raise Unreadable("too large")
    return body, kind


def rgb(value: str | None) -> tuple[int, int, int] | None:
    value = (value or "").lstrip("#")[-6:]
    try:
        return (int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)) if len(value) == 6 else None
    except ValueError:
        return None


def css(color: tuple[float, float, float], alpha: float = 1.0) -> str:
    r, g, b = (max(0, min(255, round(c))) for c in color)
    return f"#{r:02x}{g:02x}{b:02x}" if alpha >= 0.999 else f"rgba({r},{g},{b},{round(alpha, 3)})"


def lighten(color: tuple[float, float, float], mod: float = 1.0, off: float = 0.0) -> tuple[float, float, float]:
    h, l, s = colorsys.rgb_to_hls(*(c / 255 for c in color))
    return tuple(c * 255 for c in colorsys.hls_to_rgb(h, max(0.0, min(1.0, l * mod + off)), s))   # type: ignore


def tinted(color: tuple[float, float, float], tint: float) -> tuple[float, float, float]:
    """SpreadsheetML and WordprocessingML tint: below zero darkens, above zero lightens."""
    h, l, s = colorsys.rgb_to_hls(*(c / 255 for c in color))
    l = l * (1 + tint) if tint < 0 else l * (1 - tint) + tint
    return tuple(c * 255 for c in colorsys.hls_to_rgb(h, max(0.0, min(1.0, l)), s))               # type: ignore


class Theme:
    ORDER = ("dk1", "lt1", "dk2", "lt2", "accent1", "accent2", "accent3", "accent4", "accent5", "accent6",
             "hlink", "folHlink")
    OFFICE = ("000000", "FFFFFF", "44546A", "E7E6E6", "4472C4", "ED7D31", "A5A5A5", "FFC000", "5B9BD5", "70AD47",
              "0563C1", "954F72")

    def __init__(self, root: ET.Element | None):
        self.colors = dict(zip(self.ORDER, self.OFFICE))
        self.fonts = {"major": "Calibri Light", "minor": "Calibri", "major-ea": "", "minor-ea": ""}
        self.root = root
        if root is None:
            return
        for node in root.iter("clrScheme"):
            for child in node:
                for color in child:
                    value = color.get("val") if color.tag == "srgbClr" else color.get("lastClr")
                    if rgb(value):
                        self.colors[child.tag] = value or ""
        for kind in ("major", "minor"):
            for node in root.iter(kind + "Font"):
                for tag, key in (("latin", kind), ("ea", kind + "-ea")):
                    face = node.find(tag)
                    if face is not None and face.get("typeface"):
                        self.fonts[key] = face.get("typeface", "")

    def font(self, face: str | None) -> str | None:
        """Theme references look like +mj-lt, +mn-ea (DrawingML) or majorHAnsi, minorEastAsia (Word)."""
        if not face:
            return None
        low = face.lower()
        if face[0] == "+" or low.startswith(("major", "minor")):
            kind = "major" if low.startswith(("+mj", "major")) else "minor"
            asian = low.endswith(("-ea", "eastasia"))
            return self.fonts.get(kind + "-ea" if asian else kind) or self.fonts[kind]
        return face


def color(parent: ET.Element | None, theme: Theme, mapping: dict[str, str] | None = None,
          inherit: str | None = None) -> str | None:
    """The CSS colour of a DrawingML colour choice (a:srgbClr, a:schemeClr, ...) inside ``parent``."""
    for node in parent if parent is not None else ():
        alpha = 1.0
        if node.tag == "srgbClr":
            base = rgb(node.get("val"))
        elif node.tag == "schemeClr":
            name = node.get("val", "")
            if name == "phClr":
                if not inherit:
                    return None
                if inherit.startswith("rgba"):
                    return inherit
                base = rgb(inherit)
            else:
                base = rgb(theme.colors.get((mapping or {}).get(name, name)))
        elif node.tag == "sysClr":
            base = rgb(node.get("lastClr") or ("FFFFFF" if node.get("val") == "window" else "000000"))
        elif node.tag == "prstClr":
            base = rgb(PRESET.get(node.get("val", "")))
        elif node.tag == "scrgbClr":
            try:
                base = tuple(int(node.get(k, "0")) * 255 // 100000 for k in "rgb")     # type: ignore[assignment]
            except ValueError:
                base = None
        else:
            continue
        if base is None:
            return None
        value: tuple[float, float, float] = base
        for mod in node:
            try:
                amount = int(mod.get("val", "100000")) / 100000
            except ValueError:
                continue
            if mod.tag == "lumMod":
                value = lighten(value, mod=amount)
            elif mod.tag == "lumOff":
                value = lighten(value, off=amount)
            elif mod.tag == "tint":
                value = tuple(c * amount + 255 * (1 - amount) for c in value)          # type: ignore[assignment]
            elif mod.tag == "shade":
                value = tuple(c * amount for c in value)                               # type: ignore[assignment]
            elif mod.tag == "alpha":
                alpha = amount
        return css(value, alpha)
    return None


def number(value: str | None, default: float = 0.0) -> float:
    try:
        return float(value) if value is not None else default
    except ValueError:
        return default


def flag(node: ET.Element | None, default: bool = False) -> bool:
    """An on/off element such as w:b: present means on unless its val says otherwise."""
    if node is None:
        return default
    return node.get("val", "1").lower() not in ("0", "false", "off", "none")
