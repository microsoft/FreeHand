"""Presentations as PowerPoint draws them: each slide's shapes placed and styled through its layout and master.

A slide says little by itself. Position, font, size, colour and bullets of a placeholder come from the layout, the
master, the master's text styles and the theme, so every shape is resolved through that chain before it is sent.
"""
from __future__ import annotations

import re
from typing import Any, Callable

from freehand.office import chart
from freehand.office.ooxml import Package, Theme, Unreadable, color, css, number, rgb

SLIDES_MAX = 500
SHAPES_MAX = 1500
CHARTS_MAX = 200
CHARS_MAX = 3_000_000
DEPTH_MAX = 8
EMU = 12700
MAP = {"bg1": "lt1", "tx1": "dk1", "bg2": "lt2", "tx2": "dk2", "accent1": "accent1", "accent2": "accent2",
       "accent3": "accent3", "accent4": "accent4", "accent5": "accent5", "accent6": "accent6", "hlink": "hlink",
       "folHlink": "folHlink"}
TITLES = ("title", "ctrTitle")
OTHER = ("dt", "ftr", "sldNum")
SYMBOL = {"§": "▪", "Ø": "➢", "ü": "✓", "v": "❖", "q": "❑", "n": "■", "l": "●", "p": "▲", "w": "◆",
          "·": "•",
          "\uf0b7": "•", "\uf0a7": "▪", "\uf0d8": "➢", "\uf0fc": "✓", "\uf076": "❖", "\uf06e": "■",
          "\uf06c": "●"}
DASH = {"dash": "dashed", "sysDash": "dashed", "lgDash": "dashed", "dashDot": "dashed", "lgDashDot": "dashed",
        "sysDot": "dotted", "dot": "dotted", "sysDashDot": "dashed", "lgDashDotDot": "dashed"}
LINK = re.compile(r"(?i)^(https?://|mailto:)[^\s\"<>]{1,2000}$")
Frame = Callable[[float, float, float, float], "tuple[float, float, float, float]"]


def pt(value: str | None, default: float = 0.0) -> float:
    return round(number(value, default * EMU) / EMU, 2)


def face(value: str | None) -> str:
    return re.sub(r"[\"'\\;{}<>\n]", "", value or "")[:64].strip()


def roman(n: int) -> str:
    out = ""
    for value, mark in ((1000, "m"), (900, "cm"), (500, "d"), (400, "cd"), (100, "c"), (90, "xc"), (50, "l"),
                        (40, "xl"), (10, "x"), (9, "ix"), (5, "v"), (4, "iv"), (1, "i")):
        while 0 < value <= n < 4000:
            out, n = out + mark, n - value
    return out


def auto_number(kind: str, n: int) -> str:
    if kind.startswith("alpha"):
        text = chr(97 + (n - 1) % 26) * ((n - 1) // 26 + 1)
        text = text.upper() if kind.startswith("alphaUc") else text
    elif kind.startswith("roman"):
        text = roman(n).upper() if kind.startswith("romanUc") else roman(n)
    elif kind.startswith("circleNum") and 0 < n <= 20:
        return chr(0x245F + n)
    else:
        text = str(n)
    if kind.endswith("ParenBoth"):
        return f"({text})"
    if kind.endswith("ParenR"):
        return f"{text})"
    return text if kind.endswith("Plain") else f"{text}."


class Sheet:
    """A slide, layout or master part with what it inherits from."""

    def __init__(self, deck: "Deck", part: str, kind: str):
        self.part, self.kind = part, kind
        self.root = deck.pkg.tree(part)
        self.rels = deck.pkg.rels(part)
        self.parent: Sheet | None = None
        self.theme = deck.theme
        self.mapping = dict(MAP)
        self.holders: list[tuple[str, str, Any]] = []
        want = {"slide": "slideLayout", "layout": "slideMaster"}.get(kind)
        target = next((t for k, t, external in self.rels.values() if k == want and not external), None)
        if target:
            self.parent = deck.sheet(target, "layout" if kind == "slide" else "master")
        if kind == "master":
            found = next((t for k, t, external in self.rels.values() if k == "theme" and not external), None)
            self.theme = deck.themes.setdefault(found or "", Theme(deck.pkg.tree(found)))
        elif self.parent is not None:
            self.theme, self.mapping = self.parent.theme, self.parent.mapping
        if self.root is not None:
            mapping = self.root.find("clrMap")
            if mapping is None:
                mapping = self.root.find("clrMapOvr/overrideClrMapping")
            if mapping is not None:
                self.mapping = {key: mapping.get(key, MAP[key]) for key in MAP}
            for sp in self.root.iter("sp"):
                ph = sp.find("nvSpPr/nvPr/ph")
                if ph is not None:
                    self.holders.append((ph.get("type", "obj" if kind != "master" else "body"), ph.get("idx", ""), sp))

    def holder(self, kind: str, idx: str) -> Any:
        if self.kind == "layout" and idx:
            for _, at, sp in self.holders:
                if at == idx:
                    return sp
        alike = {"ctrTitle": "title", "subTitle": "body", "obj": "body"}
        wanted = alike.get(kind, kind)
        for have, _, sp in self.holders:
            if have == kind or (alike.get(have, have) == wanted and (self.kind == "master" or kind in TITLES)):
                return sp
        return None


class Deck:
    def __init__(self, pkg: Package):
        self.pkg = pkg
        self.charts = 0
        self.size = (960.0, 540.0)
        self.loose = 0                  # text boxes on this slide that say nothing about where they are
        self.part = pkg.main("ppt/presentation.xml")
        self.root = pkg.tree(self.part)
        if self.root is None:
            raise Unreadable("no presentation")
        self.rels = pkg.rels(self.part)
        self.themes: dict[str, Theme] = {}
        self.theme = Theme(None)
        self.sheets: dict[str, Sheet] = {}
        self.chars = 0
        self.defaults = self.root.find("defaultTextStyle")
        self.table_styles: dict[str, Any] | None = None

    def sheet(self, part: str, kind: str) -> Sheet:
        if part not in self.sheets:
            self.sheets[part] = Sheet(self, part, kind)
        return self.sheets[part]

    # ---- colours, fills and lines --------------------------------------------------------------------------------
    def paint(self, node: Any, sheet: Sheet, inherit: str | None = None) -> str | None:
        return color(node, sheet.theme, sheet.mapping, inherit)

    def fill(self, node: Any, sheet: Sheet, inherit: str | None = None) -> dict[str, Any] | None:
        """None when the node does not say; otherwise no fill, a CSS background or a picture."""
        for child in node if node is not None else ():
            tag = child.tag
            if tag == "noFill":
                return {"none": True}
            if tag == "solidFill":
                found = self.paint(child, sheet, inherit)
                return {"css": found} if found else {"none": True}
            if tag == "pattFill":
                found = self.paint(child.find("bgClr"), sheet, inherit) or self.paint(child.find("fgClr"), sheet)
                return {"css": found} if found else None
            if tag == "gradFill":
                stops = []
                for stop in child.findall("gsLst/gs")[:12]:
                    found = self.paint(stop, sheet, inherit)
                    if found:
                        stops.append((number(stop.get("pos")) / 1000, found))
                if not stops:
                    return None
                stops.sort(key=lambda s: s[0])
                listed = ", ".join(f"{c} {p:g}%" for p, c in stops)
                if child.find("path") is not None:
                    return {"css": f"radial-gradient(circle, {listed})"}
                lin = child.find("lin")
                angle = number(lin.get("ang")) / 60000 if lin is not None else 90.0
                return {"css": f"linear-gradient({(angle + 90) % 360:g}deg, {listed})"}
            if tag == "blipFill":
                return self.picture(child, sheet) or {"none": True}
            if tag == "grpFill":
                return None
        return None

    def picture(self, node: Any, sheet: Sheet) -> dict[str, Any] | None:
        blip = node.find("blip") if node is not None else None
        if blip is None:
            return None
        kind, target, external = sheet.rels.get(blip.get("r:embed", ""), ("", "", True))
        image = None if external else self.pkg.image(target)
        if not image:
            return None
        out: dict[str, Any] = {"img": image}
        crop = node.find("srcRect")
        if crop is not None:
            sides = [max(0.0, min(0.95, number(crop.get(side)) / 100000)) for side in ("l", "t", "r", "b")]
            if any(sides) and sides[0] + sides[2] < 0.98 and sides[1] + sides[3] < 0.98:
                out["crop"] = [round(side, 4) for side in sides]
        fade = blip.find("alphaModFix")
        if fade is not None:
            out["alpha"] = round(number(fade.get("amt"), 100000) / 100000, 3)
        return out

    def line(self, node: Any, sheet: Sheet, inherit: str | None = None) -> dict[str, Any] | None:
        if node is None:
            return None
        found = self.fill(node, sheet, inherit)
        if found is not None and ("none" in found or "css" not in found):
            return {"none": True}
        out: dict[str, Any] = {"w": max(0.25, min(40.0, pt(node.get("w"), 0.75)))}
        if found:
            out["color"] = found["css"] if not found["css"].startswith(("linear", "radial")) else "#7f7f7f"
        dash = node.find("prstDash")
        if dash is not None and dash.get("val") in DASH:
            out["dash"] = DASH[dash.get("val", "")]
        for tag, key in (("headEnd", "head"), ("tailEnd", "tail")):
            end = node.find(tag)
            if end is not None and end.get("type", "none") != "none":
                out[key] = True
        return out

    # ---- text ----------------------------------------------------------------------------------------------------
    def run_props(self, node: Any, sheet: Sheet) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if node is None:
            return out
        get = node.get
        if get("sz"):
            out["size"] = max(1.0, min(400.0, number(get("sz"), 1800) / 100))
        for attr in ("b", "i"):
            if get(attr) is not None:
                out[attr] = get(attr) in ("1", "true")
        if get("u") is not None:
            out["u"] = get("u") != "none"
        if get("strike") is not None:
            out["strike"] = get("strike") != "noStrike"
        if get("baseline") is not None:
            out["base"] = number(get("baseline")) / 1000
        if get("cap") is not None:
            out["cap"] = get("cap")
        if get("spc") is not None:
            out["track"] = number(get("spc")) / 100
        fill = node.find("solidFill")
        if fill is not None:
            out["color"] = self.paint(fill, sheet)
        elif node.find("gradFill") is not None:
            out["color"] = self.paint(node.find("gradFill/gsLst/gs"), sheet)
        for tag, key in (("latin", "font"), ("ea", "east")):
            found = node.find(tag)
            if found is not None and found.get("typeface"):
                out[key] = face(sheet.theme.font(found.get("typeface")))
        mark = node.find("highlight")
        if mark is not None:
            out["back"] = self.paint(mark, sheet)
        link = node.find("hlinkClick")
        if link is not None:
            kind, target, external = sheet.rels.get(link.get("r:id", ""), ("", "", False))
            out["href"] = target if external and LINK.match(target) else None
        return out

    def para_props(self, node: Any, sheet: Sheet) -> dict[str, Any]:
        out: dict[str, Any] = {}
        if node is None:
            return out
        get = node.get
        if get("algn"):
            out["align"] = {"ctr": "center", "r": "right", "just": "justify",
                            "dist": "justify"}.get(get("algn"), "left")
        if get("marL") is not None:
            out["left"] = pt(get("marL"))
        if get("indent") is not None:
            out["indent"] = pt(get("indent"))
        if get("rtl") in ("1", "true"):
            out["rtl"] = True
        for tag, key in (("lnSpc", "line"), ("spcBef", "before"), ("spcAft", "after")):
            found = node.find(tag)
            if found is not None:
                pct, pts = found.find("spcPct"), found.find("spcPts")
                if pct is not None:
                    out[key] = ("pct", number(pct.get("val"), 100000) / 100000)
                elif pts is not None:
                    out[key] = ("pt", number(pts.get("val")) / 100)
        for child in node:
            tag = child.tag
            if tag == "buNone":
                out["bullet"] = None
            elif tag == "buChar":
                out["bullet"] = ("char", child.get("char", "•"))
            elif tag == "buAutoNum":
                out["bullet"] = ("auto", child.get("type", "arabicPeriod"), int(number(child.get("startAt"), 1)))
            elif tag == "buBlip":
                out["bullet"] = ("char", "•")
            elif tag == "buFont":
                out["buFont"] = child.get("typeface", "")
            elif tag == "buClr":
                out["buColor"] = self.paint(child, sheet)
            elif tag == "buSzPct":
                out["buSize"] = number(child.get("val"), 100000) / 100000
            elif tag == "defRPr":
                out["r"] = self.run_props(child, sheet)
        return out

    def level(self, lists: list[tuple[Any, Sheet]], depth: int) -> dict[str, Any]:
        merged: dict[str, Any] = {"r": {}}
        for node, sheet in lists:
            found = node.find(f"lvl{depth + 1}pPr") if node is not None else None
            if found is None and node is not None and depth == 0:
                found = node.find("defPPr")
            props = self.para_props(found, sheet)
            merged["r"] = {**merged["r"], **props.pop("r", {})}
            merged.update(props)
        return merged

    def run_css(self, r: dict[str, Any], scale: float = 1.0) -> dict[str, str]:
        out: dict[str, str] = {}
        size = r.get("size", 18.0) * scale
        base = r.get("base", 0)
        out["fontSize"] = f"{size * (0.66 if base else 1):.4g}pt"
        if r.get("b"):
            out["fontWeight"] = "700"
        if r.get("i"):
            out["fontStyle"] = "italic"
        marks = " ".join(k for k, on in (("underline", r.get("u")), ("line-through", r.get("strike"))) if on)
        if marks:
            out["textDecoration"] = marks
        if r.get("color"):
            out["color"] = r["color"]
        if r.get("back"):
            out["backgroundColor"] = r["back"]
        faces = [f'"{name}"' for name in dict.fromkeys((r.get("font"), r.get("east"))) if name]
        if faces:
            out["fontFamily"] = ", ".join(faces)
        if base:
            out["verticalAlign"] = "super" if base > 0 else "sub"
        if r.get("cap") == "all":
            out["textTransform"] = "uppercase"
        elif r.get("cap") == "small":
            out["fontVariant"] = "small-caps"
        if r.get("track"):
            out["letterSpacing"] = f"{r['track']:g}pt"
        return out

    def text(self, body: Any, sheet: Sheet, lists: list[tuple[Any, Sheet]], number_: int,
             tint: dict[str, Any] | None = None, scale: float = 1.0, squeeze: float = 0.0) -> list[dict[str, Any]]:
        paras: list[dict[str, Any]] = []
        counters: dict[int, tuple[Any, int]] = {}
        own = body.find("lstStyle")
        for node in body.findall("p"):
            if self.chars > CHARS_MAX or len(paras) > 2000:
                self.pkg.partial = True
                break
            props = node.find("pPr")
            depth = max(0, min(8, int(number(props.get("lvl")) if props is not None else 0)))
            level = self.level([*lists, (own, sheet)], depth)
            direct = self.para_props(props, sheet)
            base = {**level["r"], **(tint or {}), **direct.pop("r", {})}
            p = {**{k: v for k, v in level.items() if k != "r"}, **direct}
            size = base.get("size", 18.0) * scale
            style: dict[str, str] = {}
            if p.get("align") and p["align"] != "left":
                style["textAlign"] = p["align"]
            if p.get("rtl"):
                style["direction"] = "rtl"
            kind, amount = p.get("line", ("pct", 1.0))
            style["lineHeight"] = f"{amount:g}pt" if kind == "pt" else f"{max(0.5, amount - squeeze) * 1.2:.3g}"
            for key, name in (("before", "marginTop"), ("after", "marginBottom")):
                if p.get(key):
                    kind, amount = p[key]
                    value = amount if kind == "pt" else amount * size * 1.2
                    if value:
                        style[name] = f"{value * (scale if kind == 'pt' else 1):.4g}pt"
            runs: list[dict[str, Any]] = []
            for child in node:
                if child.tag in ("r", "fld"):
                    value = child.findtext("t") or ""
                    if child.tag == "fld" and child.get("type") == "slidenum":
                        value = str(number_)
                    r = {**base, **self.run_props(child.find("rPr"), sheet)}
                    self.chars += len(value)
                    item: dict[str, Any] = {"x": value, "css": self.run_css(r, scale)}
                    if r.get("href"):
                        item["href"] = r["href"]
                        item["css"].setdefault("color", css(rgb(sheet.theme.colors["hlink"]) or (5, 99, 193)))
                        item["css"].setdefault("textDecoration", "underline")
                    if value:
                        runs.append(item)
                elif child.tag == "br":
                    runs.append({"br": True})
                elif child.tag == "m":
                    value = "".join(t.text or "" for t in child.iter("t"))
                    runs.append({"x": value, "css": {**self.run_css(base, scale), "fontStyle": "italic"}})
            made: dict[str, Any] = {"css": style, "runs": runs}
            end = {**base, **self.run_props(node.find("endParaRPr"), sheet)}
            made["font"] = self.run_css(end if not runs else base, scale)
            bullet = p.get("bullet")
            left, indent = p.get("left", 0.0), p.get("indent", 0.0)
            if bullet and runs:
                if bullet[0] == "auto":
                    key = (bullet[1], bullet[2])
                    before = counters.get(depth)
                    count = before[1] + 1 if before and before[0] == key else bullet[2]
                    counters[depth] = (key, count)
                    mark = auto_number(bullet[1], count)
                else:
                    counters.pop(depth, None)
                    symbol = p.get("buFont", "").lower().startswith(("wingdings", "symbol", "webdings"))
                    mark = SYMBOL.get(bullet[1], "•" if symbol or bullet[1] >= "\ue000" else bullet[1])[:4]
                for deeper in [k for k in counters if k > depth]:
                    del counters[deeper]
                look = self.run_css({**base, "u": False, "href": None, "back": None,
                                     "size": base.get("size", 18.0) * p.get("buSize", 1.0)}, scale)
                if p.get("buColor"):
                    look["color"] = p["buColor"]
                if bullet[0] == "char":
                    look.pop("fontFamily", None)
                    look.pop("fontStyle", None)
                made["bullet"] = {"x": mark, "css": look, "w": round(max(0.0, -indent), 2)}
            else:
                counters.pop(depth, None) if not runs else counters.clear()
            if left:
                style["marginLeft"] = f"{left:g}pt"
            if indent:
                style["textIndent"] = f"{indent:g}pt"
            paras.append(made)
        return paras

    # ---- shapes --------------------------------------------------------------------------------------------------
    def box(self, node: Any, frame: Frame | None) -> dict[str, Any] | None:
        off, ext = (node.find("off"), node.find("ext")) if node is not None else (None, None)
        if off is None or ext is None:
            return None
        x, y, w, h = pt(off.get("x")), pt(off.get("y")), pt(ext.get("cx")), pt(ext.get("cy"))
        if frame:
            x, y, w, h = frame(x, y, w, h)
        out: dict[str, Any] = {"x": round(x, 2), "y": round(y, 2), "w": round(w, 2), "h": round(h, 2)}
        if number(node.get("rot")):
            out["rot"] = round(number(node.get("rot")) / 60000, 2)
        if node.get("flipH") in ("1", "true"):
            out["flipH"] = True
        if node.get("flipV") in ("1", "true"):
            out["flipV"] = True
        return out

    def shape(self, sp: Any, sheet: Sheet, frame: Frame | None, number_: int) -> dict[str, Any] | None:
        props = sp.find("spPr")
        ph = sp.find("nvSpPr/nvPr/ph")
        chain: list[tuple[Any, Sheet]] = []           # the same placeholder on the layout and the master
        kind = None
        if ph is not None:
            kind = ph.get("type", "obj")
            at: Sheet | None = sheet.parent
            while at is not None:
                found = at.holder(kind, ph.get("idx", ""))
                if found is not None:
                    chain.append((found, at))
                    own = found.find("nvSpPr/nvPr/ph")
                    kind = own.get("type", kind) if own is not None and kind == "obj" else kind
                at = at.parent
        out = self.box(props.find("xfrm") if props is not None else None, frame)
        for found, _ in chain:
            if out is None:
                out = self.box(found.find("spPr/xfrm"), None)
        if out is None:
            body = sp.find("txBody")
            if body is None or not any((t.text or "").strip() for t in body.iter("t")):
                return None
            # no position of its own and none to inherit: the words are kept readable rather than dropped
            w, h = self.size
            out = {"x": round(w * .06, 2), "y": round(h * (.08 + .15 * min(self.loose, 5)), 2),
                   "w": round(w * .88, 2), "h": round(h * .15, 2)}
            self.loose += 1
        geometry = props.find("prstGeom") if props is not None else None
        out["geom"] = geometry.get("prst", "rect") if geometry is not None else "rect"
        if geometry is not None:
            guides = {g.get("name"): g.get("fmla", "") for g in geometry.findall("avLst/gd")}
            if guides.get("adj", "").startswith("val "):
                out["adj"] = number(guides["adj"][4:]) / 100000
        custom = props.find("custGeom") if props is not None else None
        if custom is not None:
            path = outline(custom)
            if path:
                out["geom"], out["path"] = "custom", path
        style = sp.find("style")
        fill = self.fill(props, sheet)
        line = self.line(props.find("ln") if props is not None else None, sheet)
        for found, at in chain:
            inner = found.find("spPr")
            fill = self.fill(inner, at) if fill is None else fill
            line = self.line(inner.find("ln") if inner is not None else None, at) if line is None else line
        tint = None
        if style is not None:
            ref = style.find("fillRef")
            if fill is None and ref is not None and number(ref.get("idx")) > 0:
                found = self.paint(ref, sheet)
                fill = {"css": found} if found else None
            ref = style.find("lnRef")
            if line is None and ref is not None and number(ref.get("idx")) > 0:
                found = self.paint(ref, sheet)
                widths = [pt(ln.get("w"), 0.75) for ln in sheet.theme.root.iter("ln")][:3] \
                    if sheet.theme.root is not None else []
                index = int(number(ref.get("idx"))) - 1
                line = {"w": widths[index] if index < len(widths) else 0.75 * (index + 1), "color": found} \
                    if found else None
            ref = style.find("fontRef")
            found = self.paint(ref, sheet) if ref is not None else None
            if found:
                tint = {"color": found}
        if fill and "none" not in fill:
            out["fill"] = fill
        if line and "none" not in line:
            out["line"] = line
        if props is not None and props.find("effectLst/outerShdw") is not None:
            out["shadow"] = True
        body = sp.find("txBody")
        if body is not None:
            master = sheet
            while master.parent is not None:
                master = master.parent
            styles = master.root.find("txStyles") if master.root is not None and master.kind == "master" else None
            name = "otherStyle" if ph is None or kind in OTHER else "titleStyle" if kind in TITLES else "bodyStyle"
            lists: list[tuple[Any, Sheet]] = [(self.defaults, master)]
            if styles is not None:
                lists.append((styles.find(name), master))
            lists += [(found.find("txBody/lstStyle"), at) for found, at in reversed(chain)]
            frames = [body.find("bodyPr"), *(found.find("txBody/bodyPr") for found, _ in chain)]

            def setting(attr: str, default: str) -> str:
                return next((f.get(attr) for f in frames if f is not None and f.get(attr) is not None), default)
            fit = next((f.find("normAutofit") for f in frames[:1] if f is not None), None)
            scale = number(fit.get("fontScale"), 100000) / 100000 if fit is not None else 1.0
            squeeze = number(fit.get("lnSpcReduction")) / 100000 if fit is not None else 0.0
            paras = self.text(body, sheet, lists, number_, tint, scale, squeeze)
            if any(p["runs"] for p in paras):
                out["text"] = {
                    "paras": paras, "anchor": {"ctr": "middle", "b": "bottom"}.get(setting("anchor", "t"), "top"),
                    "inset": [pt(setting("lIns", "91440")), pt(setting("tIns", "45720")),
                              pt(setting("rIns", "91440")), pt(setting("bIns", "45720"))]}
                if setting("wrap", "square") == "none":
                    out["text"]["nowrap"] = True
                if setting("anchorCtr", "0") in ("1", "true"):
                    out["text"]["center"] = True
                if setting("vert", "horz") in ("vert", "vert270", "eaVert"):
                    out["text"]["vert"] = setting("vert", "horz")
                if ph is not None and kind in TITLES:
                    out["title"] = True
        if "fill" not in out and "line" not in out and "text" not in out:
            return None
        return out

    def table(self, frame_node: Any, table: Any, sheet: Sheet, box: dict[str, Any], number_: int) -> dict[str, Any]:
        cols = [pt(col.get("w")) for col in table.findall("tblGrid/gridCol")][:100]
        props = table.find("tblPr")
        on = {key: props is not None and props.get(key) in ("1", "true")
              for key in ("firstRow", "bandRow", "firstCol", "lastRow", "lastCol")}
        style = self.table_style(props.findtext("tableStyleId") if props is not None else None, sheet)
        rows = []
        all_rows = table.findall("tr")[:500]
        for y, row in enumerate(all_rows):
            cells = []
            for x, cell in enumerate(row.findall("tc")[:100]):
                if cell.get("hMerge") in ("1", "true") or cell.get("vMerge") in ("1", "true"):
                    cells.append(None)
                    continue
                parts = ["wholeTbl"]
                if on["bandRow"] and (y - (1 if on["firstRow"] else 0)) % 2 == 0:
                    parts.append("band1H")
                if on["firstCol"] and x == 0:
                    parts.append("firstCol")
                if on["lastRow"] and y == len(all_rows) - 1:
                    parts.append("lastRow")
                if on["firstRow"] and y == 0:
                    parts.append("firstRow")
                look: dict[str, Any] = {}
                for part in parts:
                    for key, value in style.get(part, {}).items():
                        look[key] = {**look.get(key, {}), **value} if isinstance(value, dict) else value
                own = cell.find("tcPr")
                fill = self.fill(own, sheet)
                made: dict[str, Any] = {"css": {}}
                if fill and "css" in fill:
                    made["css"]["background"] = fill["css"]
                elif fill is None and look.get("fill"):
                    made["css"]["background"] = look["fill"]
                for side, tag in (("Left", "lnL"), ("Right", "lnR"), ("Top", "lnT"), ("Bottom", "lnB")):
                    edge = self.line(own.find(tag) if own is not None else None, sheet)
                    if edge and "none" not in edge:
                        made["css"]["border" + side] = f"{edge['w']:g}pt {edge.get('dash', 'solid')} " \
                                                       f"{edge.get('color', '#000000')}"
                    elif edge is None and look.get("edges", {}).get(side):
                        made["css"]["border" + side] = look["edges"][side]
                anchor = own.get("anchor") if own is not None else None
                if anchor in ("ctr", "b"):
                    made["css"]["verticalAlign"] = "middle" if anchor == "ctr" else "bottom"
                pad = [pt(own.get(a) if own is not None else None, d)
                       for a, d in (("marT", 3.6), ("marR", 7.2), ("marB", 3.6), ("marL", 7.2))]
                made["css"]["padding"] = " ".join(f"{v:g}pt" for v in pad)
                body = cell.find("txBody")
                master = sheet
                while master.parent is not None:
                    master = master.parent
                if body is not None:
                    tint = {k: v for k, v in (("color", look.get("color")), ("b", look.get("b"))) if v}
                    made["paras"] = self.text(body, sheet, [(self.defaults, master)], number_, tint)
                if int(number(cell.get("gridSpan"), 1)) > 1:
                    made["span"] = min(100, int(number(cell.get("gridSpan"))))
                if int(number(cell.get("rowSpan"), 1)) > 1:
                    made["rows"] = min(500, int(number(cell.get("rowSpan"))))
                cells.append(made)
            rows.append({"h": pt(row.get("h")), "cells": cells})
        return {**box, "table": {"cols": cols, "rows": rows}}

    def table_style(self, key: str | None, sheet: Sheet) -> dict[str, Any]:
        """The parts of a table style a preview can show; PowerPoint's default look when the style is not stored."""
        if self.table_styles is None:
            target = next((t for k, t, external in self.rels.values() if k == "tableStyles" and not external), None)
            root = self.pkg.tree(target)
            self.table_styles = {node.get("styleId", ""): node for node in root.iter("tblStyle")} \
                if root is not None else {}
        node = self.table_styles.get(key or "")
        out: dict[str, Any] = {}
        if node is None:
            if not key:
                return out
            accent = rgb(sheet.theme.colors["accent1"]) or (68, 114, 196)
            edge = "1pt solid #ffffff"
            edges = {"Left": edge, "Right": edge, "Top": edge, "Bottom": edge}
            return {"wholeTbl": {"fill": css(tuple(c * 0.2 + 255 * 0.8 for c in accent)), "edges": edges},
                    "band1H": {"fill": css(tuple(c * 0.4 + 255 * 0.6 for c in accent))},
                    "firstRow": {"fill": css(accent), "color": "#ffffff", "b": True,
                                 "edges": {"Bottom": "3pt solid #ffffff"}},
                    "firstCol": {"fill": css(accent), "color": "#ffffff", "b": True},
                    "lastRow": {"fill": css(accent), "color": "#ffffff", "b": True}}
        for part in node:
            look: dict[str, Any] = {}
            fill = self.fill(part.find("tcStyle/fill"), sheet)
            if fill and "css" in fill:
                look["fill"] = fill["css"]
            text = part.find("tcTxStyle")
            if text is not None:
                found = self.paint(text, sheet)
                if found:
                    look["color"] = found
                if text.get("b") == "on":
                    look["b"] = True
            edges = {}
            for side, tag in (("Left", "left"), ("Right", "right"), ("Top", "top"), ("Bottom", "bottom"),
                              ("Top", "insideH"), ("Bottom", "insideH"), ("Left", "insideV"), ("Right", "insideV")):
                edge = self.line(part.find(f"tcStyle/tcBdr/{tag}/ln"), sheet)
                if edge and "none" not in edge and side not in edges:
                    edges[side] = f"{edge['w']:g}pt solid {edge.get('color', '#000000')}"
            if edges:
                look["edges"] = edges
            out[part.tag] = look
        return out

    def tree(self, node: Any, sheet: Sheet, out: list[dict[str, Any]], number_: int, plain: bool = False,
             frame: Frame | None = None, depth: int = 0) -> None:
        for child in node:
            if len(out) >= SHAPES_MAX or depth > DEPTH_MAX:
                self.pkg.partial = True
                return
            tag = child.tag
            if tag == "sp":
                if plain and child.find("nvSpPr/nvPr/ph") is not None:
                    continue
                made = self.shape(child, sheet, frame, number_)
                if made:
                    out.append(made)
            elif tag == "cxnSp":
                props = child.find("spPr")
                box = self.box(props.find("xfrm") if props is not None else None, frame)
                line = self.line(props.find("ln") if props is not None else None, sheet)
                ref = child.find("style/lnRef")
                if line is None and ref is not None:
                    found = self.paint(ref, sheet)
                    line = {"w": 0.75, "color": found} if found else None
                if box and line and "none" not in line:
                    out.append({**box, "geom": "line", "line": line})
            elif tag == "pic":
                if plain and child.find("nvPicPr/nvPr/ph") is not None:
                    continue
                props = child.find("spPr")
                box = self.box(props.find("xfrm") if props is not None else None, frame)
                if box is None:
                    continue
                picture = self.picture(child.find("blipFill"), sheet)
                geometry = props.find("prstGeom") if props is not None else None
                box["geom"] = geometry.get("prst", "rect") if geometry is not None else "rect"
                line = self.line(props.find("ln") if props is not None else None, sheet)
                if line and "none" not in line:
                    box["line"] = line
                out.append({**box, **picture} if picture else {**box, "frame": "picture"})
            elif tag == "grpSp":
                props = child.find("grpSpPr/xfrm")
                outer = self.box(props, frame)
                inner_off = props.find("chOff") if props is not None else None
                inner_ext = props.find("chExt") if props is not None else None
                if outer is None or inner_off is None or inner_ext is None:
                    self.tree(child, sheet, out, number_, plain, frame, depth + 1)
                    continue
                cx, cy = pt(inner_off.get("x")), pt(inner_off.get("y"))
                sx = outer["w"] / (pt(inner_ext.get("cx")) or 1)
                sy = outer["h"] / (pt(inner_ext.get("cy")) or 1)

                def place(x: float, y: float, w: float, h: float, ox: float = outer["x"], oy: float = outer["y"],
                          cx: float = cx, cy: float = cy, sx: float = sx, sy: float = sy) -> Any:
                    return ox + (x - cx) * sx, oy + (y - cy) * sy, w * sx, h * sy
                self.tree(child, sheet, out, number_, plain, place, depth + 1)
            elif tag == "graphicFrame":
                box = self.box(child.find("xfrm"), frame)
                data = child.find("graphic/graphicData")
                if box is None or data is None:
                    continue
                table = data.find("tbl")
                if table is not None:
                    out.append(self.table(child, table, sheet, box, number_))
                elif data.find("chart") is not None:
                    kind, target, external = sheet.rels.get(data.find("chart").get("r:id", ""), ("", "", True))
                    drawn = None
                    if not external and self.charts < CHARTS_MAX:
                        drawn = chart.read(self.pkg, target, sheet.theme, size=18.0)
                    self.charts += 1
                    out.append({**box, "chart": drawn} if drawn else {**box, "frame": "chart"})
                elif data.find("relIds") is not None:
                    out.append({**box, "frame": "diagram"})
                else:
                    out.append({**box, "frame": "object"})
            elif tag == "AlternateContent":
                pick = child.find("Fallback") if child.find("Fallback") is not None else child.find("Choice")
                if pick is not None:
                    self.tree(pick, sheet, out, number_, plain, frame, depth + 1)

    def background(self, sheet: Sheet) -> dict[str, Any]:
        at: Sheet | None = sheet
        while at is not None:
            node = at.root.find("cSld/bg") if at.root is not None else None
            if node is not None:
                found = self.fill(node.find("bgPr"), at)
                if found is None and node.find("bgRef") is not None:
                    ref = node.find("bgRef")
                    tone = self.paint(ref, at)
                    found = {"css": tone} if tone else None
                if found and "none" not in found:
                    return found
            at = at.parent
        return {"css": "#ffffff"}

    def slide(self, part: str, number_: int) -> dict[str, Any]:
        sheet = Sheet(self, part, "slide")
        self.loose = 0
        out: dict[str, Any] = {"bg": self.background(sheet), "shapes": []}
        if sheet.root is None:
            out["broken"] = True
            return out
        if sheet.root.get("show") in ("0", "false"):
            out["hidden"] = True
        layout = sheet.parent
        master = layout.parent if layout is not None else None
        shapes: list[dict[str, Any]] = out["shapes"]
        if layout is not None and layout.root is not None and sheet.root.get("showMasterSp") not in ("0", "false"):
            if master is not None and master.root is not None and layout.root.get("showMasterSp") not in ("0", "false"):
                found = master.root.find("cSld/spTree")
                if found is not None:
                    self.tree(found, master, shapes, number_, plain=True)
            found = layout.root.find("cSld/spTree")
            if found is not None:
                self.tree(found, layout, shapes, number_, plain=True)
        found = sheet.root.find("cSld/spTree")
        if found is not None:
            self.tree(found, sheet, shapes, number_)
        title = next((s for s in shapes if s.get("title")), None)
        if title:
            out["title"] = " ".join("".join(r.get("x", " ") for r in p["runs"]) for p in title["text"]["paras"])[:200]
        target = next((t for k, t, external in sheet.rels.values() if k == "notesSlide" and not external), None)
        notes = self.pkg.tree(target) if target else None
        if notes is not None:
            lines = []
            for sp in notes.iter("sp"):
                ph = sp.find("nvSpPr/nvPr/ph")
                if ph is not None and ph.get("type") == "body":
                    lines += ["".join(t.text or "" for t in p.iter("t")) for p in sp.iter("p")]
            text = "\n".join(lines).strip()
            if text:
                out["notes"] = text[:20000]
        return out


def outline(custom: Any) -> dict[str, Any] | None:
    """A custom geometry's first path as SVG path data in its own coordinate space."""
    path = custom.find("pathLst/path")
    if path is None:
        return None
    w, h = number(path.get("w")), number(path.get("h"))
    data: list[str] = []
    for step in list(path)[:2000]:
        points = [f"{number(p.get('x')):g} {number(p.get('y')):g}" for p in step.findall("pt")]
        if step.tag == "moveTo" and points:
            data.append("M" + points[0])
        elif step.tag == "lnTo" and points:
            data.append("L" + points[0])
        elif step.tag == "cubicBezTo" and len(points) == 3:
            data.append("C" + " ".join(points))
        elif step.tag == "quadBezTo" and len(points) == 2:
            data.append("Q" + " ".join(points))
        elif step.tag == "close":
            data.append("Z")
    if not data or w <= 0 or h <= 0:
        return None
    return {"d": "".join(data), "w": w, "h": h}


def preview(pkg: Package) -> dict[str, Any]:
    deck = Deck(pkg)
    size = deck.root.find("sldSz")
    w, h = (pt(size.get("cx")), pt(size.get("cy"))) if size is not None else (960.0, 540.0)
    if not (36 <= w <= 8000 and 36 <= h <= 8000):
        w, h = 960.0, 540.0
    deck.size = (w, h)
    parts = []
    for node in deck.root.findall("sldIdLst/sldId"):
        kind, target, external = deck.rels.get(node.get("r:id", ""), ("", "", True))
        if kind == "slide" and not external and pkg.name(target):
            parts.append(target)
    slides = []
    for number_, part in enumerate(parts, 1):
        if number_ > SLIDES_MAX or pkg.expired():
            pkg.partial = True
            break
        slides.append(deck.slide(part, number_))
    return {"format": "pptx", "w": w, "h": h, "slides": slides, "count": len(parts), "partial": pkg.partial}
