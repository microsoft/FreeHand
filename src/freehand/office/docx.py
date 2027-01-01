"""Documents as Word lays them out: pages, styles, lists, tables, pictures, headers, footers and notes.

The body is read one paragraph or table at a time so a long document ends early, marked as partial, instead of
failing. Pagination itself needs fonts and is done by the browser; this module says what is on the pages.
"""
from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

from freehand.office import chart
from freehand.office.ooxml import Package, Theme, Unreadable, alternate, css, flag, number, rgb, tinted

BLOCKS_MAX = 30_000
CHARS_MAX = 4_000_000
PICTURES_MAX = 600
DEPTH_MAX = 8
HIGHLIGHT = {"yellow": "#ffff00", "green": "#00ff00", "cyan": "#00ffff", "magenta": "#ff00ff", "blue": "#0000ff",
             "red": "#ff0000", "darkBlue": "#000080", "darkCyan": "#008080", "darkGreen": "#008000",
             "darkMagenta": "#800080", "darkRed": "#800000", "darkYellow": "#808000", "darkGray": "#808080",
             "lightGray": "#c0c0c0", "black": "#000000", "white": "#ffffff"}
THEME_COLOR = {"dark1": "dk1", "light1": "lt1", "dark2": "dk2", "light2": "lt2", "text1": "dk1", "text2": "dk2",
               "background1": "lt1", "background2": "lt2", "hyperlink": "hlink", "followedHyperlink": "folHlink"}
BULLETS = {"\uf0b7": "•", "\uf0a7": "▪", "\uf0d8": "➢", "\uf0fc": "✓", "\uf0a8": "◆", "\uf076": "❖",
           "\uf06e": "■",
           "\uf06c": "●", "\uf0e0": "→", "\uf02d": "–", "o": "○", "": "•"}
BORDER = {"single": "solid", "thick": "solid", "double": "double", "dotted": "dotted", "dashed": "dashed",
          "dashSmallGap": "dashed", "dotDash": "dashed", "dotDotDash": "dashed", "triple": "double",
          "wave": "solid", "thinThickSmallGap": "double", "thickThinSmallGap": "double", "inset": "solid",
          "outset": "solid"}
TAB = {"left": "left", "start": "left", "num": "left", "center": "center", "right": "right", "end": "right",
       "decimal": "right"}
CJK = "〇一二三四五六七八九"
LINK = re.compile(r"(?i)^(https?://|mailto:)[^\s\"<>]{1,2000}$")


@lru_cache(maxsize=512)
def name(value: str | None) -> str:
    """A font name that is safe to quote inside a CSS font-family list."""
    return re.sub(r"[\"'\\;{}<>\n]", "", value or "")[:64].strip()


def pt(twips: str | None) -> float:
    return round(number(twips) / 20, 2)


def roman(n: int) -> str:
    out = ""
    for value, letters in ((1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"),
                           (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")):
        while 0 < value <= n < 4000:
            out, n = out + letters, n - value
    return out


def letters(n: int) -> str:
    return chr(97 + (n - 1) % 26) * ((n - 1) // 26 + 1) if n > 0 else ""


def chinese(n: int) -> str:
    if not 0 < n < 100:
        return str(n)
    tens, ones = divmod(n, 10)
    return ("" if tens <= 1 else CJK[tens]) + ("十" if tens else "") + (CJK[ones] if ones else "")


def counter(kind: str, n: int) -> str:
    if kind in ("lowerLetter", "upperLetter"):
        return letters(n) if kind == "lowerLetter" else letters(n).upper()
    if kind in ("lowerRoman", "upperRoman"):
        return roman(n) if kind == "lowerRoman" else roman(n).upper()
    if kind in ("chineseCounting", "chineseCountingThousand", "japaneseCounting", "ideographDigital",
                "taiwaneseCounting", "chineseLegalSimplified"):
        return chinese(n)
    if kind == "decimalZero":
        return f"{n:02d}"
    if kind == "decimalEnclosedCircle" and 0 < n <= 20:
        return chr(0x245F + n)
    return "" if kind == "none" else str(n)


class Look:
    """styles.xml, numbering.xml and the theme: everything a paragraph inherits."""

    def __init__(self, pkg: Package, part: str):
        rels = {kind: target for kind, target, external in pkg.rels(part).values() if not external}
        self.theme = Theme(pkg.tree(rels.get("theme")))
        self.styles: dict[str, Any] = {}
        self.cache: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
        self.colors: dict[Any, str | None] = {}
        self.base_p: dict[str, Any] = {}
        self.base_r: dict[str, Any] = {"size": 10.0}
        self.default_p = self.default_table = ""
        root = pkg.tree(rels.get("styles"))
        if root is not None:
            self.base_r.update(self.run(root.find("docDefaults/rPrDefault/rPr")))
            self.base_p = self.para(root.find("docDefaults/pPrDefault/pPr"))
            for node in root.findall("style"):
                key, kind = node.get("styleId", ""), node.get("type", "paragraph")
                self.styles[key] = node
                if node.get("default") in ("1", "true"):
                    if kind == "paragraph":
                        self.default_p = key
                    elif kind == "table":
                        self.default_table = key
        self.levels: dict[str, dict[int, dict[str, Any]]] = {}
        self.nums: dict[str, tuple[str, dict[int, int]]] = {}
        self.counts: dict[str, list[int]] = {}
        root = pkg.tree(rels.get("numbering"))
        if root is not None:
            for node in root.findall("abstractNum"):
                self.levels[node.get("abstractNumId", "")] = {
                    int(number(lvl.get("ilvl"))): self.level(lvl) for lvl in node.findall("lvl")}
            for node in root.findall("num"):
                ref = node.find("abstractNumId")
                starts = {}
                for over in node.findall("lvlOverride"):
                    start = over.find("startOverride")
                    if start is not None:
                        starts[int(number(over.get("ilvl")))] = int(number(start.get("val"), 1))
                self.nums[node.get("numId", "")] = (ref.get("val", "") if ref is not None else "", starts)

    def level(self, node: Any) -> dict[str, Any]:
        def val(tag: str, default: str = "") -> str:
            child = node.find(tag)
            return child.get("val", default) if child is not None else default
        return {"fmt": val("numFmt", "decimal"), "text": val("lvlText"), "start": int(number(val("start", "1"), 1)),
                "p": self.para(node.find("pPr")), "r": self.run(node.find("rPr")), "suff": val("suff", "tab")}

    def color(self, node: Any, attr: str = "val") -> str | None:
        if node is None:
            return None
        key = (attr, node.get(attr), node.get("themeColor"), node.get("themeTint"), node.get("themeShade"))
        if key not in self.colors:
            try:
                self.colors[key] = self._color(node, attr)
            except ValueError:
                self.colors[key] = None
        return self.colors[key]

    def _color(self, node: Any, attr: str) -> str | None:
        value = node.get(attr, "")
        base = rgb(value) if re.fullmatch(r"[0-9A-Fa-f]{6}", value) else None
        if base is None and attr in ("val", "color"):
            theme = node.get("themeColor", "")
            base = rgb(self.theme.colors.get(THEME_COLOR.get(theme, theme), ""))
            if base is not None:
                if node.get("themeTint"):
                    base = tinted(base, 1 - int(node.get("themeTint", "FF"), 16) / 255)
                elif node.get("themeShade"):
                    base = tinted(base, -(1 - int(node.get("themeShade", "FF"), 16) / 255))
        return css(base) if base is not None else None

    def font(self, node: Any) -> dict[str, str]:
        out = {}
        for key, plain, themed in (("font", "ascii", "asciiTheme"), ("east", "eastAsia", "eastAsiaTheme")):
            value = node.get(plain)
            if node.get(themed):
                kind = "major" if node.get(themed, "").startswith("major") else "minor"
                value = (self.theme.fonts.get(kind + "-ea") if key == "east" else None) or (
                    self.theme.fonts[kind] if key == "font" else value)
            if name(value):
                out[key] = name(value)
        return out

    def run(self, node: Any) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for child in node if node is not None else ():
            tag, val = child.tag, child.get("val")
            if tag in ("b", "i", "strike", "dstrike", "caps", "smallCaps", "vanish", "webHidden"):
                out[{"dstrike": "strike", "webHidden": "vanish"}.get(tag, tag)] = flag(child)
            elif tag == "u":
                out["u"] = False if val == "none" else (val or "single")
            elif tag == "color":
                out["color"] = self.color(child) if val != "auto" else None
            elif tag == "sz":
                out["size"] = max(1.0, min(400.0, number(val, 20) / 2))
            elif tag == "rFonts":
                out.update(self.font(child))
            elif tag == "highlight":
                out["back"] = HIGHLIGHT.get(val or "")
            elif tag == "shd" and "back" not in out:
                out["back"] = self.color(child, "fill")
            elif tag == "vertAlign":
                out["va"] = {"superscript": "super", "subscript": "sub"}.get(val or "")
            elif tag == "spacing":
                out["track"] = pt(val)
            elif tag == "rStyle":
                out["style"] = val
        return out

    def edge(self, node: Any) -> str | None:
        kind = BORDER.get(node.get("val", "")) if node is not None else None
        if not kind:
            return "none" if node is not None and node.get("val") in ("nil", "none") else None
        width = max(0.5, min(6.0, number(node.get("sz"), 4) / 8)) * (3 if kind == "double" else 1)
        return f"{width:g}pt {kind} {self.color(node, 'color') or '#000000'}"

    def edges(self, node: Any, names: tuple[str, ...] = ("top", "left", "bottom", "right")) -> dict[str, str]:
        out = {}
        for side in names if node is not None else ():
            found = node.find(side)
            if found is None and side in ("left", "right"):
                found = node.find("start" if side == "left" else "end")
            line = self.edge(found)
            if line:
                out[side] = line
        return out

    def para(self, node: Any) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for child in node if node is not None else ():
            tag, val = child.tag, child.get("val")
            if tag == "jc":
                out["jc"] = {"both": "justify", "distribute": "justify", "start": "left", "end": "right"}.get(
                    val or "", val if val in ("left", "center", "right") else "left")
            elif tag == "ind":
                for key, names in (("left", ("left", "start")), ("right", ("right", "end"))):
                    for attr in names:
                        if child.get(attr) is not None:
                            out[key] = pt(child.get(attr))
                if child.get("hanging") is not None:
                    out["first"] = -pt(child.get("hanging"))
                elif child.get("firstLine") is not None:
                    out["first"] = pt(child.get("firstLine"))
                elif child.get("firstLineChars") is not None:
                    out["firstChars"] = number(child.get("firstLineChars")) / 100
            elif tag == "spacing":
                if child.get("before") is not None:
                    out["before"] = pt(child.get("before"))
                if child.get("after") is not None:
                    out["after"] = pt(child.get("after"))
                if child.get("beforeAutospacing") in ("1", "true"):
                    out["before"] = 14.0
                if child.get("afterAutospacing") in ("1", "true"):
                    out["after"] = 14.0
                if child.get("line") is not None:
                    out["line"] = (child.get("lineRule", "auto"), number(child.get("line"), 240))
            elif tag == "shd":
                out["back"] = self.color(child, "fill")
            elif tag == "pBdr":
                out["edges"] = self.edges(child)
            elif tag == "pageBreakBefore":
                out["break"] = flag(child)
            elif tag == "outlineLvl":
                out["outline"] = int(number(val, 9))
            elif tag == "numPr":
                num, lvl = child.find("numId"), child.find("ilvl")
                out["num"] = (num.get("val", "0") if num is not None else None,
                              int(number(lvl.get("val"))) if lvl is not None else None)
            elif tag == "tabs":
                stops = out.setdefault("tabs", {})
                for tab in child:
                    kind = TAB.get(tab.get("val", "left"))
                    stops[pt(tab.get("pos"))] = (kind, tab.get("leader", "none")) if kind else None
            elif tag == "pStyle":
                out["style"] = val
            elif tag in ("keepNext", "keepLines", "bidi", "contextualSpacing"):
                out[tag] = flag(child)
        return out

    def style(self, key: str | None) -> tuple[dict[str, Any], dict[str, Any]]:
        """Paragraph and run properties of a style with everything it is based on."""
        key = key or ""
        if key in self.cache:
            return self.cache[key]
        p: dict[str, Any] = {}
        r: dict[str, Any] = {}
        chain, node, seen = [], self.styles.get(key), set()
        while node is not None and id(node) not in seen and len(chain) < 20:
            seen.add(id(node))
            chain.append(node)
            based = node.find("basedOn")
            node = self.styles.get(based.get("val", "")) if based is not None else None
        for node in reversed(chain):
            own = self.para(node.find("pPr"))
            if "tabs" in own:
                own["tabs"] = {**p.get("tabs", {}), **own["tabs"]}
            p.update(own)
            r.update(self.run(node.find("rPr")))
            label = node.find("name")
            m = re.fullmatch(r"(?i)heading (\d)", label.get("val", "") if label is not None else "")
            if m:
                p.setdefault("outline", int(m.group(1)) - 1)
            if label is not None and label.get("val", "").lower() == "title":
                p.setdefault("outline", 0)
        self.cache[key] = (p, r)
        return p, r

    def table(self, key: str | None) -> dict[str, Any]:
        out: dict[str, Any] = {"edges": {}, "pad": {}, "p": {}, "r": {}, "cell": {}, "when": {}}
        chain, node, seen = [], self.styles.get(key or self.default_table), set()
        while node is not None and id(node) not in seen and len(chain) < 20:
            seen.add(id(node))
            chain.append(node)
            based = node.find("basedOn")
            node = self.styles.get(based.get("val", "")) if based is not None else None
        for node in reversed(chain):
            out["edges"].update(self.edges(node.find("tblPr/tblBorders"),
                                           ("top", "left", "bottom", "right", "insideH", "insideV")))
            out["pad"].update(self.padding(node.find("tblPr/tblCellMar")))
            out["p"].update(self.para(node.find("pPr")))
            out["r"].update(self.run(node.find("rPr")))
            out["cell"].update(self.cell(node.find("tcPr")))
            for part in node.findall("tblStylePr"):
                when = out["when"].setdefault(part.get("type", ""), {"p": {}, "r": {}, "cell": {}})
                when["p"].update(self.para(part.find("pPr")))
                when["r"].update(self.run(part.find("rPr")))
                when["cell"].update(self.cell(part.find("tcPr")))
        return out

    def padding(self, node: Any) -> dict[str, float]:
        out = {}
        for side in ("top", "left", "bottom", "right") if node is not None else ():
            found = node.find(side)
            if found is None and side in ("left", "right"):
                found = node.find("start" if side == "left" else "end")
            if found is not None:
                out[side] = pt(found.get("w"))
        return out

    def cell(self, node: Any) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if node is None:
            return out
        shade = node.find("shd")
        if shade is not None:
            out["back"] = self.color(shade, "fill")
        found = self.edges(node.find("tcBorders"), ("top", "left", "bottom", "right", "insideH", "insideV"))
        if found:
            out["edges"] = found
        align = node.find("vAlign")
        if align is not None:
            out["v"] = {"center": "middle", "bottom": "bottom"}.get(align.get("val", ""), "top")
        pad = self.padding(node.find("tcMar"))
        if pad:
            out["pad"] = pad
        return out

    def run_css(self, r: dict[str, Any]) -> dict[str, str]:
        out: dict[str, str] = {}
        if r.get("b"):
            out["fontWeight"] = "700"
        if r.get("i"):
            out["fontStyle"] = "italic"
        line = " ".join(k for k, on in (("underline", r.get("u")), ("line-through", r.get("strike"))) if on)
        if line:
            out["textDecoration"] = line
            if r.get("u") in ("double", "dotted", "dashed", "wave"):
                out["textDecorationStyle"] = {"wave": "wavy"}.get(r["u"], r["u"])
        if r.get("color"):
            out["color"] = r["color"]
        if r.get("back"):
            out["backgroundColor"] = r["back"]
        size = r.get("size")
        if size:
            out["fontSize"] = f"{size * (0.65 if r.get('va') else 1):g}pt"
        faces = [f'"{face}"' for face in dict.fromkeys((r.get("font"), r.get("east"))) if face]
        if faces:
            out["fontFamily"] = ", ".join(faces)
        if r.get("va"):
            out["verticalAlign"] = r["va"]
        if r.get("caps"):
            out["textTransform"] = "uppercase"
        elif r.get("smallCaps"):
            out["fontVariant"] = "small-caps"
        if r.get("track"):
            out["letterSpacing"] = f"{r['track']:g}pt"
        return out

    def para_css(self, p: dict[str, Any], size: float) -> dict[str, str]:
        out: dict[str, str] = {}
        if p.get("jc") and p["jc"] != "left":
            out["textAlign"] = p["jc"]
        left, first = p.get("left", 0.0), p.get("first", p.get("firstChars", 0.0) * size)
        if left:
            out["marginLeft"] = f"{left:g}pt"
        if p.get("right"):
            out["marginRight"] = f"{p['right']:g}pt"
        if first:
            out["textIndent"] = f"{first:g}pt"
        if p.get("before"):
            out["marginTop"] = f"{p['before']:g}pt"
        if p.get("after"):
            out["marginBottom"] = f"{p['after']:g}pt"
        rule, line = p.get("line", ("auto", 240))
        if rule == "auto":
            if line != 240:
                out["lineHeight"] = f"{line / 240 * 1.2:.3g}"
        elif rule == "exact":
            out["lineHeight"] = f"{line / 20:g}pt"
        else:
            out["lineHeight"] = f"max({line / 20:g}pt, 1.2em)"
        if p.get("back"):
            out["backgroundColor"] = p["back"]
        for side, line_ in (p.get("edges") or {}).items():
            out["border" + side.capitalize()] = line_
            out["padding" + side.capitalize()] = "1pt" if side in ("top", "bottom") else "4pt"
        if p.get("bidi"):
            out["direction"] = "rtl"
        return out

    def label(self, num: tuple[str | None, int | None]) -> tuple[str, dict[str, Any], dict[str, Any]] | None:
        """The bullet or number in front of a list paragraph, advancing that list's counters."""
        num_id, depth = num[0], num[1] or 0
        if not num_id or num_id == "0" or num_id not in self.nums:
            return None
        abstract, starts = self.nums[num_id]
        levels = self.levels.get(abstract, {})
        level = levels.get(depth)
        if level is None:
            return None
        counts = self.counts.setdefault(abstract if not starts else f"{abstract}/{num_id}", [])
        while len(counts) <= depth:
            at = len(counts)
            counts.append(starts.get(at, levels.get(at, {}).get("start", 1)) - 1)
        counts[depth] += 1
        for deeper in range(depth + 1, len(counts)):
            counts[deeper] = starts.get(deeper, levels.get(deeper, {}).get("start", 1)) - 1
        if level["fmt"] == "bullet":
            text = BULLETS.get(level["text"], level["text"] if level["text"] < "\ue000" else "•")
            return text, level["p"], {k: v for k, v in level["r"].items() if k not in ("font", "east")}
        text = re.sub(r"%(\d)", lambda m: counter(levels.get(int(m.group(1)) - 1, level)["fmt"]
                                                   if int(m.group(1)) - 1 != depth else level["fmt"],
                                                   counts[int(m.group(1)) - 1]
                                                   if int(m.group(1)) - 1 < len(counts) else 1), level["text"])
        return text, level["p"], level["r"]


class Reader:
    def __init__(self, pkg: Package, part: str, look: Look, notes: dict[str, dict[str, Any]] | None = None):
        self.pkg, self.part, self.look = pkg, part, look
        self.rels = pkg.rels(part)
        self.fields: list[dict[str, Any]] = []
        self.tight: tuple[str, dict[str, str]] | None = None
        self.blocks = self.chars = self.pictures = 0
        self.notes = notes if notes is not None else {}
        self.cited: list[tuple[str, str]] = []
        self.full = False

    def spend(self, text: str = "") -> bool:
        self.chars += len(text)
        if self.blocks > BLOCKS_MAX or self.chars > CHARS_MAX:
            self.full = self.pkg.partial = True
        return not self.full

    # ---- pictures and shapes -------------------------------------------------------------------------------------
    def drawing(self, node: Any, out: list[dict[str, Any]], after: list[dict[str, Any]], depth: int) -> None:
        for frame in node:
            if frame.tag not in ("inline", "anchor"):
                continue
            extent = frame.find("extent")
            w = round(number(extent.get("cx")) / 12700, 1) if extent is not None else 0.0
            h = round(number(extent.get("cy")) / 12700, 1) if extent is not None else 0.0
            item: dict[str, Any] = {"w": w, "h": h}
            props = frame.find("docPr")
            if props is not None and props.get("descr"):
                item["alt"] = props.get("descr", "")[:300]
            if frame.tag == "anchor":
                align = frame.findtext("positionH/align") or ""
                if frame.find("wrapSquare") is not None or frame.find("wrapTight") is not None \
                        or frame.find("wrapThrough") is not None:
                    item["float"] = "right" if align == "right" else "left"
                else:
                    item["block"] = align if align in ("left", "center", "right") else "left"
            boxes = [box for box in frame.iter("txbxContent")]
            blip = frame.find(".//blip")
            if boxes and depth < DEPTH_MAX:
                for box in boxes[:4]:
                    after.append({"t": "box", "w": w, "blocks": self.body(box, depth + 1)})
            elif blip is not None and self.pictures < PICTURES_MAX:
                kind, target, external = self.rels.get(blip.get("r:embed", ""), ("", "", True))
                image = None if external else self.pkg.image(target)
                self.pictures += 1
                out.append({"img": image, **item} if image else {"frame": "picture", **item})
            elif frame.find(".//chart") is not None:
                kind, target, external = self.rels.get(frame.find(".//chart").get("r:id", ""), ("", "", True))
                drawn = None if external or self.pictures >= PICTURES_MAX else chart.read(self.pkg, target,
                                                                                           self.look.theme)
                self.pictures += 1
                out.append({"chart": drawn, **item} if drawn else {"frame": "chart", **item})
            elif frame.find(".//relIds") is not None:
                out.append({"frame": "diagram", **item})

    def legacy(self, node: Any, out: list[dict[str, Any]], after: list[dict[str, Any]], depth: int) -> None:
        """VML, which Word 2003-era documents and the fallbacks of newer ones still use."""
        boxes = list(node.iter("txbxContent"))
        if boxes and depth < DEPTH_MAX:
            for box in boxes[:4]:
                after.append({"t": "box", "w": 0, "blocks": self.body(box, depth + 1)})
            return
        for data in node.iter("imagedata"):
            kind, target, external = self.rels.get(data.get("r:id", ""), ("", "", True))
            image = None if external else self.pkg.image(target)
            shape = next((s for s in node.iter("shape")), None)
            size = dict(re.findall(r"(width|height):([\d.]+)pt", shape.get("style", "") if shape is not None else ""))
            if self.pictures < PICTURES_MAX:
                self.pictures += 1
                item = {"w": number(size.get("width")), "h": number(size.get("height"))}
                out.append({"img": image, **item} if image else {"frame": "picture", **item})

    # ---- runs ----------------------------------------------------------------------------------------------------
    def run(self, node: Any, base: dict[str, Any], out: list[dict[str, Any]], after: list[dict[str, Any]],
            depth: int, href: str | None = None) -> None:
        own = self.look.run(node.find("rPr"))
        props = dict(base)
        if own.get("style"):
            props.update(self.look.style(own["style"])[1])
        props.update(own)
        hidden = props.get("vanish")
        text: list[str] = []

        def flush() -> None:
            if text:
                value = "".join(text)
                text.clear()
                if self.spend(value):
                    item: dict[str, Any] = {"x": value, "css": self.look.run_css(props)}
                    link = href or next((f.get("href") for f in reversed(self.fields) if f.get("href")), None)
                    if link:
                        item["href"] = link
                    out.append(item)

        for child in node:
            tag = child.tag
            if tag == "fldChar":
                kind = child.get("fldCharType")
                if kind == "begin":
                    self.fields.append({"instr": "", "result": False})
                elif kind in ("separate", "end") and self.fields and not self.fields[-1]["result"]:
                    # a field written by a program often has no cached result, so it has no separator either
                    field = self.fields[-1]
                    field["result"] = True
                    word = field["instr"].split(None, 1)[0].upper() if field["instr"].strip() else ""
                    field["word"] = word
                    m = re.search(r'HYPERLINK\s+"([^"]+)"', field["instr"])
                    if m and LINK.match(m.group(1)) and r"\l" not in field["instr"].split('"')[0]:
                        field["href"] = m.group(1)
                    if word in ("PAGE", "NUMPAGES", "SECTIONPAGES"):
                        flush()
                        out.append({"field": "page" if word == "PAGE" else "pages",
                                    "css": self.look.run_css(props)})
                if kind == "end" and self.fields:
                    self.fields.pop()
                continue
            if self.fields and not self.fields[-1]["result"]:
                if tag == "instrText":
                    self.fields[-1]["instr"] += child.text or ""
                continue
            if any(f.get("word") in ("PAGE", "NUMPAGES", "SECTIONPAGES") for f in self.fields) or hidden:
                continue
            if tag == "t":
                text.append(child.text or "")
            elif tag == "tab":
                flush()
                out.append({"tab": True})
            elif tag in ("br", "cr"):
                flush()
                kind = child.get("type")
                out.append({"page": True} if kind == "page" else {"br": True})
            elif tag == "noBreakHyphen":
                text.append("\u2011")
            elif tag == "sym":
                code = child.get("char", "")
                text.append(BULLETS.get(chr(int(code, 16)) if re.fullmatch(r"[0-9A-Fa-f]{4}", code) else "", "•"))
            elif tag == "drawing":
                flush()
                self.drawing(child, out, after, depth)
            elif tag in ("pict", "object"):
                flush()
                self.legacy(child, out, after, depth)
            elif tag in ("footnoteReference", "endnoteReference"):
                flush()
                key = ("f" if tag == "footnoteReference" else "e") + child.get("id", "")
                if key in self.notes:
                    if (key, "") not in [(k, "") for k, _ in self.cited]:
                        self.cited.append((key, str(len(self.cited) + 1)))
                    mark = next(n for k, n in self.cited if k == key)
                    out.append({"x": mark, "css": {**self.look.run_css(props), "verticalAlign": "super",
                                                   "fontSize": f"{props.get('size', 10) * 0.65:g}pt"}, "note": mark})
            elif tag == "AlternateContent":
                pick = child.find("Choice")
                pick = child.find("Fallback") if pick is None else pick
                for inner in pick if pick is not None else ():
                    if inner.tag == "drawing":
                        flush()
                        self.drawing(inner, out, after, depth)
                    elif inner.tag == "pict":
                        flush()
                        self.legacy(inner, out, after, depth)
        flush()

    def inline(self, node: Any, base: dict[str, Any], out: list[dict[str, Any]], after: list[dict[str, Any]],
               depth: int, href: str | None = None) -> None:
        for child in node:
            tag = child.tag
            if tag == "r":
                self.run(child, base, out, after, depth, href)
            elif tag == "hyperlink":
                kind, target, external = self.rels.get(child.get("r:id", ""), ("", "", False))
                link = target if external and LINK.match(target) else None
                self.inline(child, base, out, after, depth, link)
            elif tag in ("ins", "moveTo", "smartTag", "fldSimple", "sdtContent", "customXml", "dir", "bdo"):
                word = child.get("instr", "").split(None, 1)[0].upper() if tag == "fldSimple" else ""
                if word in ("PAGE", "NUMPAGES", "SECTIONPAGES"):
                    out.append({"field": "page" if word == "PAGE" else "pages", "css": self.look.run_css(base)})
                else:
                    self.inline(child, base, out, after, depth, href)
            elif tag == "sdt":
                content = child.find("sdtContent")
                if content is not None:
                    self.inline(content, base, out, after, depth, href)
            elif tag in ("oMath", "oMathPara"):
                value = "".join(t.text or "" for t in child.iter("t"))
                if value and self.spend(value):
                    out.append({"x": value, "css": {**self.look.run_css(base), "fontFamily": '"Cambria Math"',
                                                    "fontStyle": "italic"}})

    # ---- blocks --------------------------------------------------------------------------------------------------
    def paragraph(self, node: Any, depth: int, table: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        look = self.look
        direct = look.para(node.find("pPr"))
        style_p, style_r = look.style(direct.get("style") or look.default_p)
        p = {**look.base_p, **(table["p"] if table else {}), **style_p, **direct}
        r = {**look.base_r, **(table["r"] if table else {}), **style_r}
        mark = node.find("pPr/rPr")
        block: dict[str, Any] = {"t": "p"}
        label = look.label(p["num"]) if p.get("num") and p["num"][0] not in (None, "0") else None
        if label:
            text, level_p, level_r = label
            p = {**p, **{k: v for k, v in level_p.items() if k in ("left", "first") and k not in direct}}
            block["list"] = {"x": text, "css": look.run_css({**r, **look.run(mark), **level_r, "u": False}),
                             "w": round(max(0.0, -p.get("first", 0.0)), 2)}
        size = r.get("size", 10.0)
        block["css"] = look.para_css(p, size)
        if p.get("outline") is not None and p["outline"] < 9:
            block["h"] = p["outline"] + 1
        if p.get("break"):
            block["break"] = True
        if p.get("keepNext"):
            block["keep"] = True
        stops = {**style_p.get("tabs", {}), **direct.get("tabs", {})}
        if any(stops.values()):
            block["tabs"] = [[at, *stop] for at, stop in sorted(stops.items()) if stop and at > 0]
        # "Don't add space between paragraphs of the same style": list items and quotes sit tight together
        key = (direct.get("style") or look.default_p) if p.get("contextualSpacing") else None
        if key and self.tight and self.tight[0] == key:
            self.tight[1].pop("marginBottom", None)
            block["css"].pop("marginTop", None)
        self.tight = (key, block["css"]) if key else None
        runs: list[dict[str, Any]] = []
        after: list[dict[str, Any]] = []
        self.inline(node, r, runs, after, depth)
        block["runs"] = runs
        if not runs:                                   # an empty paragraph is still a line of its own font size
            block["empty"] = look.run_css({**r, **look.run(mark)}).get("fontSize", f"{size:g}pt")
        else:
            block["font"] = {k: v for k, v in look.run_css(r).items() if k in ("fontSize", "fontFamily")}
        self.blocks += 1
        out = [*self.split(block, key), *after]
        section = node.find("pPr/sectPr")
        if section is not None:
            out.append({"t": "section", "page": page(section), "refs": references(section)})
        return out

    def split(self, block: dict[str, Any], key: str | None) -> list[dict[str, Any]]:
        """Cut a paragraph at the page breaks inside it, so that the text after one starts the next page.

        A break that ends the paragraph stays a run: the page then turns after the paragraph, as Word does when the
        paragraph mark stays with its break.
        """
        parts: list[list[dict[str, Any]]] = [[]]
        for run in block["runs"]:
            if run.get("page"):
                parts.append([])
            else:
                parts[-1].append(run)
        if len(parts) == 1 or not any(parts[1:]):
            return [block]
        if not parts[-1]:
            parts[-2:] = [[*parts[-2], {"page": True}]]
        room = max(1, BLOCKS_MAX - self.blocks)
        if len(parts) > room:                          # each piece is a block, and a page: it counts like one
            del parts[room:]
            self.full = self.pkg.partial = True
        self.blocks += len(parts) - 1
        out: list[dict[str, Any]] = []
        for index, runs in enumerate(parts):
            if not runs and not out:                   # a break before any text: the whole paragraph moves on
                continue
            piece = {**block, "runs": runs, "css": dict(block["css"])}
            if index:
                piece["break"] = True
            if out:                                    # a continuation: no label, no first-line indent, no gap
                piece.pop("list", None)
                piece["css"].pop("textIndent", None)
                piece["css"].pop("marginTop", None)
                out[-1]["css"].pop("marginBottom", None)
            if not runs:
                piece.setdefault("empty", block.get("font", {}).get("fontSize", "10pt"))
            out.append(piece)
        if key:
            self.tight = (key, out[-1]["css"])
        return out

    def table(self, node: Any, depth: int) -> dict[str, Any]:
        look = self.look
        props = node.find("tblPr")
        style = props.find("tblStyle") if props is not None else None
        base = look.table(style.get("val") if style is not None else None)
        edges = {**base["edges"], **look.edges(props.find("tblBorders") if props is not None else None,
                                               ("top", "left", "bottom", "right", "insideH", "insideV"))}
        pad = {"top": 0.0, "left": 5.4, "bottom": 0.0, "right": 5.4, **base["pad"],
               **look.padding(props.find("tblCellMar") if props is not None else None)}
        flags = props.find("tblLook") if props is not None else None
        on = {"firstRow": True, "lastRow": False, "firstColumn": True, "lastColumn": False, "noHBand": False,
              "noVBand": True}
        if flags is not None:
            if flags.get("firstRow") is not None:
                on = {key: flags.get(key) in ("1", "true") for key in on}
            elif flags.get("val"):
                bits = int(flags.get("val", "0"), 16)
                on = {"firstRow": bool(bits & 0x20), "lastRow": bool(bits & 0x40), "firstColumn": bool(bits & 0x80),
                      "lastColumn": bool(bits & 0x100), "noHBand": bool(bits & 0x200), "noVBand": bool(bits & 0x400)}
        grid = [pt(col.get("w")) for col in node.findall("tblGrid/gridCol")][:128]
        out: dict[str, Any] = {"t": "table", "cols": grid, "rows": [], "css": {}}
        if props is not None:
            align, indent = props.find("jc"), props.find("tblInd")
            if align is not None and align.get("val") in ("center", "right", "end"):
                out["align"] = "center" if align.get("val") == "center" else "right"
            elif indent is not None and number(indent.get("w")):
                out["css"]["marginLeft"] = f"{pt(indent.get('w')):g}pt"
            width = props.find("tblW")
            if width is not None and width.get("type") == "pct":
                out["css"]["width"] = f"{min(100.0, number(width.get('w')) / 50):g}%"
        rows = [row for row in node if row.tag == "tr"]
        open_merge: dict[int, dict[str, Any]] = {}
        for y, row in enumerate(rows):
            if not self.spend():
                break
            made: dict[str, Any] = {"cells": []}
            row_props = row.find("trPr")
            if row_props is not None:
                height = row_props.find("trHeight")
                if height is not None:
                    made["h"] = pt(height.get("val"))
                if row_props.find("tblHeader") is not None:
                    made["head"] = True
            cells = [c for c in row if c.tag == "tc"]
            x = 0
            skip = row.find("trPr/gridBefore")
            if skip is not None:
                x = int(number(skip.get("val")))
                made["before"] = x
            for i, cell in enumerate(cells):
                tc = cell.find("tcPr")
                spans = int(number(tc.find("gridSpan").get("val"), 1)) if tc is not None and \
                    tc.find("gridSpan") is not None else 1
                spans = max(1, min(spans, 128))
                merge = tc.find("vMerge") if tc is not None else None
                if merge is not None and merge.get("val") != "restart" and x in open_merge:
                    open_merge[x]["rows"] = open_merge[x].get("rows", 1) + 1
                    x += spans
                    continue
                first_col, last_col = i == 0, i == len(cells) - 1
                first_row, last_row = y == 0, y == len(rows) - 1
                when = []
                band = y - (1 if on["firstRow"] else 0)
                if not on["noHBand"] and not (on["firstRow"] and first_row):
                    when.append("band1Horz" if band % 2 == 0 else "band2Horz")
                if not on["noVBand"]:
                    when.append("band1Vert" if (i - (1 if on["firstColumn"] else 0)) % 2 == 0 else "band2Vert")
                if on["firstColumn"] and first_col:
                    when.append("firstCol")
                if on["lastColumn"] and last_col:
                    when.append("lastCol")
                if on["lastRow"] and last_row:
                    when.append("lastRow")
                if on["firstRow"] and first_row:
                    when.append("firstRow")
                looks = {"p": dict(base["p"]), "r": dict(base["r"])}
                shape = dict(base["cell"])
                lines = {"top": edges.get("top") if first_row else edges.get("insideH"),
                         "bottom": edges.get("bottom") if last_row else edges.get("insideH"),
                         "left": edges.get("left") if first_col else edges.get("insideV"),
                         "right": edges.get("right") if last_col else edges.get("insideV")}
                for key in when:
                    part = base["when"].get(key)
                    if part:
                        looks["p"].update(part["p"])
                        looks["r"].update(part["r"])
                        shape.update({k: v for k, v in part["cell"].items() if k != "edges"})
                        for side, line in part["cell"].get("edges", {}).items():
                            if side in lines:
                                lines[side] = line
                own = look.cell(tc)
                shape.update({k: v for k, v in own.items() if k != "edges"})
                lines.update({k: v for k, v in own.get("edges", {}).items() if k in lines})
                style_: dict[str, str] = {}
                for side, line in lines.items():
                    if line and line != "none":
                        style_["border" + side.capitalize()] = line
                if shape.get("back"):
                    style_["backgroundColor"] = shape["back"]
                if shape.get("v") in ("middle", "bottom"):
                    style_["verticalAlign"] = shape["v"]
                padding = {**pad, **shape.get("pad", {})}
                style_["padding"] = " ".join(f"{padding[s]:g}pt" for s in ("top", "right", "bottom", "left"))
                self.tight = None
                item: dict[str, Any] = {"css": style_, "blocks": self.body(cell, depth + 1, looks)}
                if spans > 1:
                    item["span"] = spans
                if merge is not None:
                    open_merge[x] = item
                else:
                    open_merge.pop(x, None)
                made["cells"].append(item)
                x += spans
            out["rows"].append(made)
        self.blocks += 1
        return out

    def body(self, node: Any, depth: int, table: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for child in node:
            out.extend(self.block(child, depth, table))
        return out

    def block(self, child: Any, depth: int, table: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        if self.full or depth > DEPTH_MAX:
            return []
        if child.tag == "p":
            return self.paragraph(child, depth, table)
        if child.tag == "tbl":
            made = self.table(child, depth)
            self.tight = None                          # paragraphs on either side of a table are not neighbours
            return [made]
        if child.tag in ("sdt", "customXml", "ins", "moveTo", "sdtContent"):
            content = child.find("sdtContent") if child.tag == "sdt" else child
            return self.body(content, depth, table) if content is not None else []
        return []


def page(node: Any) -> dict[str, Any]:
    """Page size and margins in points. Letter with one-inch margins when the section does not say."""
    out = {"w": 612.0, "h": 792.0, "top": 72.0, "right": 72.0, "bottom": 72.0, "left": 72.0, "header": 36.0,
           "footer": 36.0, "cols": 1}
    size = node.find("pgSz") if node is not None else None
    if size is not None:
        w, h = pt(size.get("w")), pt(size.get("h"))
        if 72 <= w <= 4000 and 72 <= h <= 4000:
            out.update(w=w, h=h)
    margins = node.find("pgMar") if node is not None else None
    if margins is not None:
        for key in ("top", "right", "bottom", "left", "header", "footer"):
            if margins.get(key) is not None:
                out[key] = max(0.0, min(abs(pt(margins.get(key))), out["h" if key in ("top", "bottom") else "w"] / 2.5))
    cols = node.find("cols") if node is not None else None
    if cols is not None:
        out["cols"] = max(1, min(4, int(number(cols.get("num"), 1))))
    if node is not None and node.find("type") is not None and node.find("type").get("val") == "continuous":
        out["continuous"] = True
    return out


def references(node: Any) -> dict[str, str]:
    out = {}
    for tag, key in (("headerReference", "header"), ("footerReference", "footer")):
        for ref in node.findall(tag) if node is not None else ():
            kind = ref.get("type", "default")
            if kind == "default" or (kind == "first" and node.find("titlePg") is not None):
                out[key if kind == "default" else key + "First"] = ref.get("r:id", "")
    return out


def preview(pkg: Package) -> dict[str, Any]:
    part = pkg.main("word/document.xml")
    if pkg.name(part) is None:
        raise Unreadable("no document")
    look = Look(pkg, part)
    rels = pkg.rels(part)
    notes: dict[str, dict[str, Any]] = {}
    for kind, prefix in (("footnotes", "f"), ("endnotes", "e")):
        target = next((t for k, t, external in rels.values() if k == kind and not external), None)
        root = pkg.tree(target)
        for node in root if root is not None else ():
            if node.get("type") not in ("separator", "continuationSeparator", "continuationNotice"):
                notes[prefix + node.get("id", "")] = {"node": node, "part": target}
    reader = Reader(pkg, part, look, notes)
    sections: list[dict[str, Any]] = []
    blocks: list[dict[str, Any]] = []
    depth, found = 0, False
    background = None

    def close(layout: dict[str, Any], refs: dict[str, str]) -> None:
        nonlocal blocks
        section: dict[str, Any] = {"page": layout, "blocks": blocks}
        for key, rel in refs.items():
            kind, target, external = rels.get(rel, ("", "", True))
            root = None if external else pkg.tree(target)
            if root is not None:
                section[key] = Reader(pkg, target, look).body(root, 1)
        previous = sections[-1] if sections else {}
        for key in ("header", "footer"):               # a section without its own keeps the previous one's
            if key not in section and key in previous:
                section[key] = previous[key]
        sections.append(section)
        blocks = []

    for event, e in pkg.stream(part):
        if event == "start":
            depth += 1
            continue
        depth -= 1
        if depth == 1 and e.tag == "background":
            background = look.color(e, "color")
        if depth != 2:
            continue
        found = True
        alternate(e, "Choice")
        if e.tag == "sectPr":
            close(page(e), references(e))
        else:
            for block in reader.block(e, 0):
                if block["t"] == "section":
                    close(block["page"], block["refs"])
                else:
                    blocks.append(block)
        e.clear()
        if reader.full:
            break
    if not found and not blocks and not sections:
        raise Unreadable("no body")
    if blocks or not sections:
        close(sections[-1]["page"] if sections else page(None), {})
    if reader.cited:
        listed = []
        for key, mark in reader.cited[:2000]:
            inner = Reader(pkg, notes[key]["part"], look).body(notes[key]["node"], 1)
            listed.append({"mark": mark, "blocks": inner})
        sections[-1]["notes"] = listed
    out: dict[str, Any] = {"format": "docx", "sections": sections, "partial": pkg.partial,
                           "font": look.run_css(look.base_r)}
    if background:
        out["background"] = background
    return out
