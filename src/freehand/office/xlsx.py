"""Workbooks as Excel shows them: one sheet at a time, with formats, widths, merges, frozen panes and tables."""
from __future__ import annotations

import posixpath
import re
from typing import Any

from freehand.office import numfmt
from freehand.office import chart
from freehand.office.ooxml import Package, Theme, Unreadable, css, flag, number, rgb, tinted

ROWS_MAX = 20_000               # rows of one sheet that are sent to the browser
ROW_NUMBER_MAX = 200_000        # a stray cell in row 1,048,576 would make the grid that tall
COLS_MAX = 512
CELLS_MAX = 250_000
STRINGS_MAX = 24 << 20          # characters of shared strings kept in memory
CELL_TEXT_MAX = 2_000
SHEETS_MAX = 500
LOOKUP_ROWS_MAX = 20_000         # rows searched for the cells a chart without cached values names
LOOKUP_CELLS_MAX = 200_000
POINTS_MAX = chart.POINTS_MAX

BUILTIN = {0: "General", 1: "0", 2: "0.00", 3: "#,##0", 4: "#,##0.00", 9: "0%", 10: "0.00%", 11: "0.00E+00",
           12: "# ?/?", 13: "# ??/??", 14: "m/d/yyyy", 15: "d-mmm-yy", 16: "d-mmm", 17: "mmm-yy", 18: "h:mm AM/PM",
           19: "h:mm:ss AM/PM", 20: "h:mm", 21: "h:mm:ss", 22: "m/d/yyyy h:mm", 27: "yyyy\"年\"m\"月\"",
           28: "m\"月\"d\"日\"", 29: "m\"月\"d\"日\"", 30: "m/d/yy", 31: "yyyy\"年\"m\"月\"d\"日\"",
           32: "h\"时\"mm\"分\"", 33: "h\"时\"mm\"分\"ss\"秒\"", 34: "上午/下午h\"时\"mm\"分\"",
           35: "上午/下午h\"时\"mm\"分\"ss\"秒\"", 36: "yyyy\"年\"m\"月\"", 37: "#,##0_);(#,##0)",
           38: "#,##0_);[Red](#,##0)", 39: "#,##0.00_);(#,##0.00)", 40: "#,##0.00_);[Red](#,##0.00)",
           41: '_(* #,##0_);_(* (#,##0);_(* "-"_);_(@_)', 42: '_("$"* #,##0_);_("$"* (#,##0);_("$"* "-"_);_(@_)',
           43: '_(* #,##0.00_);_(* (#,##0.00);_(* "-"??_);_(@_)',
           44: '_("$"* #,##0.00_);_("$"* (#,##0.00);_("$"* "-"??_);_(@_)', 45: "mm:ss", 46: "[h]:mm:ss",
           47: "mm:ss.0", 48: "##0.0E+0", 49: "@", 50: "yyyy\"年\"m\"月\"", 51: "m\"月\"d\"日\"",
           52: "yyyy\"年\"m\"月\"", 53: "m\"月\"d\"日\"", 54: "m\"月\"d\"日\"",
           55: "上午/下午h\"时\"mm\"分\"",
           56: "上午/下午h\"时\"mm\"分\"ss\"秒\"", 57: "yyyy\"年\"m\"月\"", 58: "m\"月\"d\"日\""}
INDEXED = ("000000 FFFFFF FF0000 00FF00 0000FF FFFF00 FF00FF 00FFFF 000000 FFFFFF FF0000 00FF00 0000FF FFFF00 FF00FF "
           "00FFFF 800000 008000 000080 808000 800080 008080 C0C0C0 808080 9999FF 993366 FFFFCC CCFFFF 660066 FF8080 "
           "0066CC CCCCFF 000080 FF00FF FFFF00 00FFFF 800080 800000 008080 0000FF 00CCFF CCFFFF CCFFCC FFFF99 99CCFF "
           "FF99CC CC99FF FFCC99 3366FF 33CCCC 99CC00 FFCC00 FF9900 FF6600 666699 969696 003366 339966 003300 333300 "
           "993300 993366 333399 333333").split()
THEME_ORDER = ("lt1", "dk1", "lt2", "dk2", "accent1", "accent2", "accent3", "accent4", "accent5", "accent6",
               "hlink", "folHlink")
LINES = {"thin": "1px solid", "medium": "2px solid", "thick": "3px solid", "double": "3px double",
         "hair": "1px dotted", "dotted": "1px dotted", "dashed": "1px dashed", "dashDot": "1px dashed",
         "dashDotDot": "1px dashed", "mediumDashed": "2px dashed", "mediumDashDot": "2px dashed",
         "mediumDashDotDot": "2px dashed", "slantDashDot": "2px dashed"}
ERRORS = {"#NULL!", "#DIV/0!", "#VALUE!", "#REF!", "#NAME?", "#NUM!", "#N/A", "#GETTING_DATA", "#SPILL!", "#CALC!"}
RANGE = re.compile(r"(?:'((?:[^']|'')+)'|([^'!:,]+))!(\$?[A-Za-z]{1,3}\$?\d{1,7}(?::\$?[A-Za-z]{1,3}\$?\d{1,7})?)")
CELL = re.compile(r"\$?([A-Za-z]{1,3})\$?(\d{1,7})")


def column(letters: str) -> int:
    n = 0
    for ch in letters.upper():
        n = n * 26 + ord(ch) - 64
    return n - 1


def cell_ref(ref: str | None) -> tuple[int, int] | None:
    """(row, column), both zero-based."""
    m = CELL.fullmatch(ref or "")
    return (int(m.group(2)) - 1, column(m.group(1))) if m and int(m.group(2)) > 0 else None


def span(ref: str | None) -> tuple[int, int, int, int] | None:
    first, _, last = (ref or "").partition(":")
    a, b = cell_ref(first), cell_ref(last or first)
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])) if a and b else None


def width_px(chars: float) -> int:
    """Excel widths count digits of the default font, 7 px wide, plus 5 px of padding."""
    return max(0, min(2000, int(chars * 7 + 5) if chars >= 1 else int(chars * 12)))


class Styles:
    def __init__(self, root: Any, theme: Theme):
        self.theme = theme
        self.formats = dict(BUILTIN)
        self.indexed = list(INDEXED)
        self.list: list[dict[str, Any]] = []
        self.codes: list[str] = []
        self.default_font = ("Calibri", 11.0)
        if root is None:
            return
        for node in root.iter("numFmt"):
            try:
                self.formats[int(node.get("numFmtId", ""))] = node.get("formatCode", "General")
            except ValueError:
                pass
        palette = root.find("colors/indexedColors")
        if palette is not None:
            custom = [c.get("rgb", "")[-6:] for c in palette]
            self.indexed[:len(custom)] = custom
        fonts = [self.font(n) for n in root.findall("fonts/font")[:4000]]
        fills = [self.fill(n) for n in root.findall("fills/fill")[:4000]]
        borders = [self.border(n) for n in root.findall("borders/border")[:4000]]
        first = root.find("fonts/font")
        if first is not None:
            name, size = first.find("name"), first.find("sz")
            self.default_font = (name.get("val", "Calibri") if name is not None else "Calibri",
                                 number(size.get("val"), 11.0) if size is not None else 11.0)

        def pick(items: list[dict[str, str]], xf: Any, key: str) -> dict[str, str]:
            try:
                return items[int(xf.get(key, "0"))]
            except (ValueError, IndexError):
                return {}

        for xf in root.findall("cellXfs/xf")[:8000]:
            style: dict[str, Any] = {}
            look = {**pick(fonts, xf, "fontId"), **pick(fills, xf, "fillId"), **pick(borders, xf, "borderId")}
            align = xf.find("alignment")
            if align is not None:
                horizontal, vertical = align.get("horizontal"), align.get("vertical")
                if horizontal in ("left", "center", "right", "justify", "centerContinuous", "distributed", "fill"):
                    style["h"] = {"centerContinuous": "center", "distributed": "justify", "fill": "left"}.get(
                        horizontal, horizontal)
                if vertical in ("top", "center", "justify", "distributed"):
                    style["v"] = "top" if vertical == "top" else "middle"
                if align.get("wrapText") in ("1", "true"):
                    style["wrap"] = True
                indent = int(number(align.get("indent")))
                if indent > 0:
                    style["indent"] = min(indent, 40)
                rotation = int(number(align.get("textRotation")))
                if rotation:
                    style["rot"] = "stack" if rotation == 255 else "up" if rotation <= 90 else "down"
            if look:
                style["css"] = look
            self.list.append(style)
            try:
                self.codes.append(self.formats.get(int(xf.get("numFmtId", "0")), "General"))
            except ValueError:
                self.codes.append("General")
        self.dxfs = root.findall("dxfs/dxf")

    def color(self, node: Any) -> str | None:
        if node is None:
            return None
        base = None
        if node.get("rgb"):
            base = rgb(node.get("rgb"))
        elif node.get("theme") is not None:
            index = int(number(node.get("theme"), -1))
            if 0 <= index < len(THEME_ORDER):
                base = rgb(self.theme.colors[THEME_ORDER[index]])
        elif node.get("indexed") is not None:
            index = int(number(node.get("indexed"), -1))
            if 0 <= index < len(self.indexed):
                base = rgb(self.indexed[index])
        if base is None:
            return None
        tint = number(node.get("tint"))
        return css(tinted(base, max(-1.0, min(1.0, tint))) if tint else base)

    def font(self, node: Any) -> dict[str, str]:
        out: dict[str, str] = {}
        for child in node:
            tag, val = child.tag, child.get("val")
            if tag == "b" and flag(child):
                out["fontWeight"] = "700"
            elif tag == "i" and flag(child):
                out["fontStyle"] = "italic"
            elif tag == "u" and val != "none":
                out["textDecoration"] = (out.get("textDecoration", "") + " underline").strip()
                if val in ("double", "doubleAccounting"):
                    out["textDecorationStyle"] = "double"
            elif tag == "strike" and flag(child):
                out["textDecoration"] = (out.get("textDecoration", "") + " line-through").strip()
            elif tag == "sz" and 1 <= number(val) <= 409:
                out["fontSize"] = f"{number(val):g}pt"
            elif tag == "color":
                color = self.color(child)
                if color:
                    out["color"] = color
            elif tag in ("name", "rFont") and val:
                out["fontFamily"] = val[:64]
            elif tag == "vertAlign" and val in ("superscript", "subscript"):
                out["verticalAlign"] = "super" if val == "superscript" else "sub"
        return out

    def fill(self, node: Any) -> dict[str, str]:
        pattern = node.find("patternFill")
        if pattern is not None:
            kind = pattern.get("patternType", "none")
            fg, bg = self.color(pattern.find("fgColor")), self.color(pattern.find("bgColor"))
            if kind == "solid":
                return {"backgroundColor": fg or bg} if (fg or bg) else {}
            if kind != "none":                           # hatch patterns read as a tint of their ink
                share = {"gray125": 12, "gray0625": 6, "lightGray": 25, "mediumGray": 50, "darkGray": 75}.get(kind, 30)
                return {"backgroundColor": f"color-mix(in srgb, {fg or '#000000'} {share}%, {bg or '#ffffff'})"}
            return {}
        gradient = node.find("gradientFill")
        if gradient is not None:
            stops = [self.color(stop.find("color")) for stop in gradient.findall("stop")]
            stops = [s for s in stops if s]
            if len(stops) >= 2:
                angle = number(gradient.get("degree")) + 90
                return {"backgroundImage": f"linear-gradient({angle:g}deg, {', '.join(stops[:6])})"}
        return {}

    def border(self, node: Any) -> dict[str, str]:
        out: dict[str, str] = {}
        for tag, key in (("left", "borderLeft"), ("start", "borderLeft"), ("right", "borderRight"),
                         ("end", "borderRight"), ("top", "borderTop"), ("bottom", "borderBottom")):
            side = node.find(tag)
            line = LINES.get(side.get("style", "")) if side is not None else None
            if line:
                out[key] = f"{line} {self.color(side.find('color')) or '#000000'}"
        return out

    def dxf(self, index: int) -> dict[str, str]:
        if not 0 <= index < len(self.dxfs):
            return {}
        node, out = self.dxfs[index], {}
        if node.find("font") is not None:
            out.update(self.font(node.find("font")))
        fill = node.find("fill/patternFill")
        if fill is not None:                            # differential fills keep their colour in bgColor
            color = self.color(fill.find("bgColor")) or self.color(fill.find("fgColor"))
            if color:
                out["backgroundColor"] = color
        return out


def strings(pkg: Package, part: str | None) -> list[str]:
    out: list[str] = []
    if not part or pkg.name(part) is None:
        return out
    size, depth, text, skip = 0, 0, [], 0
    for event, e in pkg.stream(part):
        if event == "start":
            depth += 1
            if e.tag in ("rPh", "phoneticPr"):          # furigana is a reading aid, not cell text
                skip += 1
            continue
        depth -= 1
        if e.tag in ("rPh", "phoneticPr"):
            skip -= 1
        elif e.tag == "t" and not skip:
            text.append(e.text or "")
        elif e.tag == "si":
            value = "".join(text)
            size += len(value)
            if size > STRINGS_MAX:
                pkg.partial = True
                break
            out.append(value)
            text = []
            e.clear()
    return out


def unescape(text: str) -> str:
    return re.sub(r"_x([0-9A-Fa-f]{4})_", lambda m: chr(int(m.group(1), 16)), text) if "_x" in text else text


def table_looks(pkg: Package, rels: dict[str, tuple[str, str, bool]], styles: Styles) -> list[dict[str, Any]]:
    """Excel tables carry only the name of a built-in style; the header fill and the stripes come from its family."""
    out = []
    for kind, target, external in rels.values():
        if kind != "table" or external or len(out) >= 50:
            continue
        root = pkg.tree(target)
        area = span(root.get("ref")) if root is not None else None
        info = root.find("tableStyleInfo") if root is not None else None
        if root is None or area is None:
            continue
        m = re.fullmatch(r"TableStyle(Light|Medium|Dark)(\d+)", info.get("name", "") if info is not None else "")
        look: dict[str, Any] = {"ref": list(area), "header": root.get("headerRowCount", "1") != "0",
                                "total": root.get("totalsRowCount", "0") not in ("0", ""),
                                "filter": root.find("autoFilter") is not None}
        if m:
            family, n = m.group(1), int(m.group(2))
            slot = (n - 1) % 7
            ink = rgb(styles.theme.colors["dk1"] if slot == 0 else styles.theme.colors[f"accent{slot}"]) or (0, 0, 0)
            neutral = slot == 0
            strong, soft = css(ink), css(tinted(ink, 0.8 if not neutral else 0.85))
            mid = css(tinted(ink, 0.6 if not neutral else 0.75))
            look["stripes"] = info is not None and info.get("showRowStripes", "1") != "0"
            if family == "Medium" and n <= 7:
                look.update(head={"backgroundColor": strong, "color": "#ffffff", "fontWeight": "700"}, band=soft,
                            line=f"1px solid {mid}")
            elif family == "Medium" and n <= 14:
                look.update(head={"backgroundColor": strong, "color": "#ffffff", "fontWeight": "700"}, band=mid,
                            base=soft, line="1px solid #ffffff")
            elif family == "Medium":
                look.update(head={"backgroundColor": strong, "color": "#ffffff", "fontWeight": "700"}, band=soft,
                            line=f"1px solid {strong}" if n > 21 else None)
            elif family == "Light" and n <= 7:
                look.update(head={"fontWeight": "700", "borderBottom": f"1px solid {strong}",
                                  "color": strong if not neutral else "#000000"}, band=soft)
            elif family == "Light" and n <= 14:
                look.update(head={"backgroundColor": strong, "color": "#ffffff", "fontWeight": "700"},
                            line=f"1px solid {strong}")
            elif family == "Light":
                look.update(head={"fontWeight": "700", "borderBottom": f"2px solid {strong}"}, band=soft,
                            line=f"1px solid {mid}")
            else:
                dark = css(tinted(ink, -0.25))
                look.update(head={"backgroundColor": "#000000" if n <= 7 else strong, "color": "#ffffff",
                                  "fontWeight": "700"}, band=dark if n <= 7 else soft,
                            base=strong if n <= 7 else None, ink="#ffffff" if n <= 7 else None)
        out.append(look)
    return out


class Cells:
    """The cells a chart names, for workbooks whose charts carry no cached values (openpyxl and pandas write none)."""

    def __init__(self, pkg: Package, parts: dict[str, str], styles: Styles, shared: list[str]):
        self.pkg, self.parts, self.styles, self.shared = pkg, parts, styles, shared
        self.grids: dict[str, dict[tuple[int, int], tuple[str, str]]] = {}
        self.budget = LOOKUP_CELLS_MAX

    def grid(self, part: str) -> dict[tuple[int, int], tuple[str, str]]:
        if part in self.grids:
            return self.grids[part]
        found = self.grids[part] = {}
        at: tuple[int, int] | None = None
        attr: dict[str, str] = {}
        value: str | None = None
        inline: list[str] = []
        for event, e in self.pkg.stream(part, 3):
            tag = e.tag
            if event == "start":
                if tag == "c":
                    attr, value, inline, at = dict(e.attrib), None, [], cell_ref(e.get("r"))
                continue
            if tag == "v":
                value = e.text
            elif tag == "t":
                inline.append(e.text or "")
            elif tag == "c":
                if at and at[0] >= LOOKUP_ROWS_MAX or self.budget <= 0:
                    break
                kind = attr.get("t", "n")
                if kind == "s":
                    try:
                        value = self.shared[int(value or "")]
                    except (ValueError, IndexError):
                        value = None
                elif kind == "inlineStr":
                    value = "".join(inline)
                if at and value not in (None, ""):
                    try:
                        code = self.styles.codes[int(attr.get("s", "0"))] if kind == "n" else ""
                    except (ValueError, IndexError):
                        code = ""
                    found[at] = (value[:200], code)
                    self.budget -= 1
                e.clear()
            elif tag == "row":
                e.clear()
        return found

    def __call__(self, formula: str) -> tuple[list[str | None], str]:
        match = RANGE.fullmatch(formula.strip().lstrip("=").strip("()"))
        part = self.parts.get((match.group(1) or match.group(2) or "").replace("''", "'")) if match else None
        area = span(match.group(3)) if match else None
        if not part or not area:
            return [], ""
        grid, (top, left, bottom, right) = self.grid(part), area
        bottom, right = min(bottom, top + POINTS_MAX), min(right, left + POINTS_MAX)
        found = [grid.get((r, c)) for r in range(top, bottom + 1) for c in range(left, right + 1)][:POINTS_MAX]
        code = next((cell[1] for cell in found if cell and cell[1]), "")
        return [cell[0] if cell else None for cell in found], code


def drawings(pkg: Package, part: str, theme: Theme, date1904: bool,
             lookup: chart.Lookup = None) -> list[dict[str, Any]]:
    """Pictures keep their place; charts and shapes leave a labelled frame where they sit."""
    root, rels, out = pkg.tree(part), pkg.rels(part), []
    for anchor in root if root is not None else ():
        start = anchor.find("from")
        if anchor.tag not in ("twoCellAnchor", "oneCellAnchor") or start is None or len(out) >= 200:
            continue

        def place(node: Any) -> tuple[int, int, float, float]:
            return (int(number(node.findtext("row"))), int(number(node.findtext("col"))),
                    number(node.findtext("colOff")) / 9525, number(node.findtext("rowOff")) / 9525)

        item: dict[str, Any] = {"at": list(place(start))}
        end, ext = anchor.find("to"), anchor.find("ext")
        if end is not None:
            item["to"] = list(place(end))
        size = anchor.find(".//xfrm/ext") if ext is None else ext
        if size is not None:
            item["size"] = [round(number(size.get("cx")) / 9525, 1), round(number(size.get("cy")) / 9525, 1)]
        blip = anchor.find("pic/blipFill/blip")
        if blip is not None:
            kind, target, external = rels.get(blip.get("r:embed", ""), ("", "", True))
            image = None if external else pkg.image(target)
            item.update({"image": image} if image else {"label": "picture"})
        elif anchor.find("graphicFrame") is not None:
            link = anchor.find(".//chart")
            target = rels.get(link.get("r:id", ""), ("", "", True)) if link is not None else ("", "", True)
            drawn = None if target[2] else chart.read(pkg, target[1], theme, date1904, lookup)
            item.update({"chart": drawn} if drawn else {"label": "chart" if link is not None else "object"})
        elif anchor.find("sp") is not None:
            text = "\n".join("".join(t.text or "" for t in p.iter("t")) for p in anchor.iter("p")).strip()
            if not text:
                continue
            item.update(label="shape", title=text[:1000])
        else:
            continue
        out.append(item)
    return out


def preview(pkg: Package, wanted: int | None = None) -> dict[str, Any]:
    book_part = pkg.main("xl/workbook.xml")
    book = pkg.tree(book_part)
    if book is None:
        raise Unreadable("no workbook")
    rels = pkg.rels(book_part)
    by_kind = {kind: target for kind, target, external in rels.values() if not external}
    theme = Theme(pkg.tree(by_kind.get("theme")))
    styles = Styles(pkg.tree(by_kind.get("styles", posixpath.join(posixpath.dirname(book_part), "styles.xml"))), theme)
    props = book.find("workbookPr")
    date1904 = props is not None and props.get("date1904") in ("1", "true")
    sheets, parts = [], {}
    for node in book.findall("sheets/sheet")[:SHEETS_MAX]:
        kind, target, external = rels.get(node.get("r:id", ""), ("", "", True))
        if kind == "worksheet" and not external:        # a chart may plot a hidden sheet
            parts[node.get("name", "")] = target
        if node.get("state", "visible") == "visible" and not external and kind in ("worksheet", "chartsheet"):
            sheets.append({"name": node.get("name", "")[:64], "part": target, "chart": kind == "chartsheet"})
    view = book.find("bookViews/workbookView")
    if wanted is None:
        wanted = 0
        if view is not None:                            # activeTab counts hidden sheets too
            every = [n.get("r:id") for n in book.findall("sheets/sheet")]
            active = int(number(view.get("activeTab")))
            if 0 <= active < len(every):
                target = rels.get(every[active] or "", ("", "", True))[1]
                wanted = next((i for i, s in enumerate(sheets) if s["part"] == target), 0)
    wanted = max(0, min(wanted, len(sheets) - 1))
    out: dict[str, Any] = {"format": "xlsx", "sheets": [{"name": s["name"]} for s in sheets], "active": wanted,
                           "font": {"fontFamily": styles.default_font[0], "fontSize": f"{styles.default_font[1]:g}pt"},
                           "styles": styles.list}
    if sheets:
        shared = strings(pkg, by_kind.get("sharedStrings"))
        out["sheet"] = sheet(pkg, sheets[wanted], styles, shared, date1904, out["sheets"],
                             Cells(pkg, parts, styles, shared))
    return out


def sheet(pkg: Package, entry: dict[str, Any], styles: Styles, shared: list[str], date1904: bool,
          tabs: list[dict[str, Any]], lookup: chart.Lookup = None) -> dict[str, Any]:
    part = entry["part"]
    out: dict[str, Any] = {"rows": [], "cols": {}, "merges": [], "grid": True, "partial": False}
    if entry["chart"] or pkg.name(part) is None:
        out["chart"] = entry["chart"]
        for kind, target, external in pkg.rels(part).values() if entry["chart"] else ():
            if kind == "drawing" and not external:      # a chart sheet is one chart filling the window
                root, inner = pkg.tree(target), pkg.rels(target)    # anchored to the window, not to cells
                for link in root.iter("chart") if root is not None else ():
                    found = inner.get(link.get("r:id", ""), ("", "", True))
                    out["chart"] = (not found[2] and chart.read(pkg, found[1], styles.theme, date1904, lookup)) or True
                    break
        return out
    hidden_cols: set[int] = set()
    col_styles: dict[int, int] = {}
    rows, cells, last_row, last_col = out["rows"], 0, -1, -1
    default_width, default_height = 64, 20
    row: dict[str, Any] | None = None
    row_hidden = False
    cell_attr: dict[str, str] = {}
    value = formula = inline = None
    in_inline = stop = False
    skip = 0
    rel_ids: dict[str, str] = {}
    for event, e in pkg.stream(part, 3):                # worksheet / sheetData / row
        tag = e.tag
        if event == "start":
            if tag == "row" and not stop:
                number_ = int(number(e.get("r"), last_row + 2)) - 1
                row_hidden = e.get("hidden") in ("1", "true")
                if number_ >= ROW_NUMBER_MAX or len(rows) >= ROWS_MAX or cells >= CELLS_MAX:
                    stop = out["partial"] = True
                    continue
                last_row = max(last_row, number_)
                row = {"r": number_, "c": []}
                if e.get("ht") and e.get("customHeight") in ("1", "true"):
                    row["h"] = round(max(0.0, min(409.0, number(e.get("ht")))) * 96 / 72, 1)
                if e.get("s") and e.get("customFormat") in ("1", "true"):
                    row["s"] = int(number(e.get("s")))
                row["next"] = 0
            elif tag == "c" and row is not None:
                cell_attr, value, formula, inline = dict(e.attrib), None, None, None
            elif tag == "is":
                in_inline, inline = True, []
            elif tag == "rPh":
                skip += 1
            continue
        if tag == "rPh":
            skip -= 1
        elif tag == "v":
            value = e.text
        elif tag == "f":
            formula = e.text or ""
        elif tag == "t" and in_inline and not skip and inline is not None:
            inline.append(e.text or "")
        elif tag == "is":
            in_inline = False
        elif tag == "c" and row is not None:
            at = cell_ref(cell_attr.get("r"))
            col = at[1] if at else row["next"]
            row["next"] = col + 1
            if col >= COLS_MAX:
                out["partial"] = True
            elif not row_hidden:
                made = cell(cell_attr, value, formula, inline, styles, shared, date1904)
                if made is not None:
                    row["c"].append([col, *made])
                    cells += 1
                    last_col = max(last_col, col)
            e.clear()
        elif tag == "row":
            if row is not None:
                del row["next"]
                if row_hidden:
                    rows.append({"r": row["r"], "hide": True})
                elif row["c"] or "h" in row or "s" in row:
                    rows.append(row)
            row = None
            e.clear()
        elif tag == "sheetView":
            out["grid"] = e.get("showGridLines") not in ("0", "false")
            if e.get("rightToLeft") in ("1", "true"):
                out["rtl"] = True
            pane = e.find("pane")
            if pane is not None and pane.get("state") in ("frozen", "frozenSplit"):
                out["freeze"] = [int(number(pane.get("ySplit"))), int(number(pane.get("xSplit")))]
        elif tag == "sheetFormatPr":
            if e.get("defaultRowHeight"):
                default_height = round(max(1.0, min(409.0, number(e.get("defaultRowHeight"), 15))) * 96 / 72, 1)
            if e.get("defaultColWidth"):
                default_width = width_px(number(e.get("defaultColWidth"), 8.43))
        elif tag == "col":
            first, last = int(number(e.get("min"), 1)) - 1, int(number(e.get("max"), 1)) - 1
            for index in range(max(0, first), min(last, COLS_MAX - 1) + 1):
                if e.get("hidden") in ("1", "true"):
                    hidden_cols.add(index)
                elif e.get("width"):
                    out["cols"][index] = width_px(number(e.get("width"), 8.43))
                if e.get("style") and last - first < COLS_MAX:
                    col_styles[index] = int(number(e.get("style")))
        elif tag == "mergeCell" and len(out["merges"]) < 5000:
            area = span(e.get("ref"))
            if area and area[0] < ROW_NUMBER_MAX and area[1] < COLS_MAX:
                out["merges"].append([area[0], area[1], min(area[2], ROW_NUMBER_MAX - 1), min(area[3], COLS_MAX - 1)])
        elif tag == "tabColor":
            color = styles.color(e)
            if color:
                next(t for t in tabs if t["name"] == entry["name"])["color"] = color
        elif tag == "dimension":
            area = span(e.get("ref"))
            if area:
                out["extent"] = [area[2] + 1, area[3] + 1]
        elif tag in ("drawing", "tablePart"):
            rel_ids[e.get("r:id", "")] = tag
    if pkg.partial:
        out["partial"] = True
    if hidden_cols:
        out["hidden"] = sorted(hidden_cols)
        for item in rows:
            if "c" in item:
                item["c"] = [c for c in item["c"] if c[0] not in hidden_cols]
    out.update(width=default_width, height=default_height, size=[last_row + 1, last_col + 1])
    if col_styles:
        out["colStyles"] = col_styles
    rels = pkg.rels(part)
    tables = table_looks(pkg, rels, styles)
    if tables:
        out["tables"] = tables
    for rel_id, tag in rel_ids.items():
        kind, target, external = rels.get(rel_id, ("", "", True))
        if tag == "drawing" and not external:
            found = drawings(pkg, target, styles.theme, date1904, lookup)
            if found:
                out["drawings"] = found
    return out


def cell(attr: dict[str, str], value: str | None, formula: str | None, inline: list[str] | None, styles: Styles,
         shared: list[str], date1904: bool) -> list[Any] | None:
    """[text, style index, kind, extras]; kind is n(umber), s(tring), b(oolean), e(rror) or f(ormula)."""
    try:
        index = int(attr.get("s", "0"))
    except ValueError:
        index = 0
    code = styles.codes[index] if 0 <= index < len(styles.codes) else "General"
    kind, text, extra = attr.get("t", "n"), "", {}
    if kind == "inlineStr":
        kind, text = "s", "".join(inline or [])
    elif value is None:
        kind = "s"
    elif kind == "s":
        try:
            text = shared[int(value)]
        except (ValueError, IndexError):
            text = ""
    elif kind == "str":
        kind, text = "s", value
    elif kind == "b":
        text = "TRUE" if value.strip() in ("1", "true") else "FALSE"
    elif kind == "e":
        text = value
    elif kind == "d":
        kind, text = "s", value
    else:
        kind = "n"
        try:
            amount = float(value)
            text, color = numfmt.render(amount, code, date1904)
            if color:
                extra["color"] = color
            if text != value and not numfmt.is_date(code):
                extra["v"] = numfmt.general(amount)
        except (ValueError, OverflowError):
            kind, text = ("e", value) if value in ERRORS else ("s", value)
    if kind == "s" and text:
        text = unescape(text)
        if code not in ("General", "@"):
            text = numfmt.text(text, code)
    if len(text) > CELL_TEXT_MAX:
        text = text[:CELL_TEXT_MAX] + "…"
    if formula is not None:
        extra["f"] = "=" + formula[:CELL_TEXT_MAX]
        if not text and attr.get("t", "n") == "n":
            # written by a program and never opened in Excel: there is no result to show, and none is invented
            kind, text = "f", extra["f"]
    if not text and not index and not extra:
        return None
    made: list[Any] = [text, index, kind]
    if extra:
        made.append(extra)
    return made
