"""Check local drawings for the static SVG preview. The original is still text, never an app document."""
from __future__ import annotations

import re
from xml.parsers import expat


SVG = "http://www.w3.org/2000/svg"
ACTIVE = {"script", "foreignobject", "iframe", "object", "embed", "audio", "video", "set", "discard", "handler"}
LOCAL_URL = re.compile(r'''url\(\s*['"]?#[^\s'"()]+['"]?\s*\)''', re.I)


def static_svg(text: str) -> bool:
    """A conservative subset for diagrams. The browser's image-only context is the isolation boundary."""
    depth = elements = 0
    styles: list[str] = []

    def reject(*args: object) -> None:
        raise ValueError

    def start(name: str, attrs: dict[str, str]) -> None:
        nonlocal depth, elements
        namespace, _, tag = name.rpartition(" ")
        if namespace != SVG or (not depth and tag != "svg"):
            reject()
        depth += 1
        elements += 1
        if depth > 96 or elements > 30000 or tag.lower() in ACTIVE or tag.lower().startswith("animate"):
            reject()
        for key, value in attrs.items():
            key = key.rsplit(" ", 1)[-1].lower()
            if key.startswith("on") or key in ("src", "base") or (key == "href" and not value.startswith("#")):
                reject()
            if key == "style" or "url" in value.lower():
                styles.append(value)
        if tag == "style":
            parser.CharacterDataHandler = styles.append

    def end(name: str) -> None:
        nonlocal depth
        depth -= 1
        if name == SVG + " style":
            parser.CharacterDataHandler = None
            styles.append("\n")

    parser = expat.ParserCreate("UTF-8", " ")
    parser.StartDoctypeDeclHandler = parser.ProcessingInstructionHandler = reject
    parser.StartElementHandler, parser.EndElementHandler = start, end
    try:
        parser.Parse(text, True)
    except (ValueError, expat.ExpatError):
        return False
    css = LOCAL_URL.sub("", "".join(styles))
    return not re.search(r"@import|@(?:-webkit-)?keyframes|url\s*\(|\\", css, re.I)
