"""Charts as data: the categories, values and colours a chart part last showed.

Office caches every point beside the cell reference it came from, so a chart can be drawn without opening or
recalculating a workbook. Chart kinds that have no honest simple drawing come back as None and keep a labelled frame.
"""
from __future__ import annotations

import math
from typing import Any, Callable, List, Optional, Tuple

from freehand.office import numfmt
from freehand.office.ooxml import Package, Theme, color, css, number, rgb

SERIES_MAX = 40
POINTS_MAX = 1500
KINDS = {"barChart": "bar", "bar3DChart": "bar", "lineChart": "line", "line3DChart": "line",
         "areaChart": "area", "area3DChart": "area", "pieChart": "pie", "pie3DChart": "pie",
         "doughnutChart": "doughnut", "scatterChart": "scatter"}
ACCENTS = ("accent1", "accent2", "accent3", "accent4", "accent5", "accent6")
FORMULAS = ("numRef/f", "strRef/f", "multiLvlStrRef/f")
CACHES = ("numRef/numCache", "strRef/strCache", "multiLvlStrRef/multiLvlStrCache/lvl", "numLit", "strLit")


Lookup = Optional[Callable[[str], Tuple[List[Optional[str]], str]]]


def label(node: Any, lookup: Lookup = None) -> str:
    """Rich text or a cached reference, whichever the element carries."""
    if node is None:
        return ""
    cached = node.find("strRef/strCache")
    if cached is not None:
        return " ".join(v.text or "" for v in cached.iter("v"))[:200]
    formula = node.find("strRef/f")
    if formula is not None and lookup:
        return " ".join(value for value in lookup(formula.text or "")[0] if value)[:200]
    value = node.find("v")
    if value is not None:
        return (value.text or "")[:200]
    return "".join(t.text or "" for t in node.iter("t"))[:200]


def points(node: Any, lookup: Lookup = None) -> tuple[list[str | None], str]:
    """Cached points in index order, gaps as None, and the number format they were stored with."""
    cache = next((found for found in (node.find(path) for path in CACHES) if found is not None), None) \
        if node is not None else None
    if cache is None:
        # openpyxl and pandas write the reference alone; a workbook can still read the cells it names
        formula = next((f for f in (node.find(path) for path in FORMULAS) if f is not None), None) \
            if node is not None and lookup else None
        return lookup(formula.text or "") if formula is not None and lookup else ([], "")
    found: dict[int, str] = {}
    for point in cache.iter("pt"):
        index, value = int(number(point.get("idx"), -1)), point.find("v")
        if 0 <= index < POINTS_MAX and value is not None:
            found[index] = (value.text or "")[:200]
    count = cache.find("ptCount")
    size = max(int(number(count.get("val"))) if count is not None else 0, max(found, default=-1) + 1)
    code = cache.find("formatCode")
    return [found.get(i) for i in range(min(size, POINTS_MAX))], (code.text or "") if code is not None else ""


def numbers(values: list[str | None]) -> list[float | None]:
    out: list[float | None] = []
    for value in values:
        try:
            parsed = float(value) if value not in (None, "") else None
        except ValueError:
            parsed = None
        out.append(parsed if parsed is not None and parsed == parsed and abs(parsed) != float("inf") else None)
    return out


def shown(value: str | None, code: str, date1904: bool) -> str:
    """A category as the axis labels it: dates and percentages follow the cached number format."""
    if value is None:
        return ""
    if code and code != "General":
        try:
            return numfmt.render(float(value), code, date1904)[0]
        except ValueError:
            pass
    return value


def paint(props: Any, theme: Theme, line: bool) -> str | None:
    """The colour a series or point is drawn in, "" when it is explicitly not drawn, None when it does not say."""
    if props is None:
        return None
    holder = props.find("ln") if line else props
    if holder is None:
        return None
    if holder.find("noFill") is not None:
        return ""
    fill = holder.find("solidFill")
    if fill is None:
        grad = holder.find("gradFill/gsLst/gs")
        return color(grad, theme) if grad is not None else None
    return color(fill, theme)


def accent(theme: Theme, index: int) -> str:
    """Office cycles the six accents, then repeats them darker and lighter."""
    base = rgb(theme.colors.get(ACCENTS[index % 6])) or (68, 114, 196)
    lap = index // 6 % 3
    if lap == 1:
        return css(tuple(c * 0.6 for c in base))
    if lap == 2:
        return css(tuple(c + (255 - c) * 0.45 for c in base))
    return css(base)


def show(value: float, code: str) -> str:
    return numfmt.render(value, code)[0] if code else numfmt.general(round(value, 10))


def scale(low: float, high: float, code: str, exact: bool = False) -> dict[str, Any]:
    """The round scale Office picks for a value axis: from zero unless the data sits far away from it."""
    if low > 0 and (exact or high - low > high / 6):
        low = 0.0
    if high < 0 and (low - high) < low / 6:
        high = 0.0
    span = (high - low) or abs(high) or 1.0
    step = 10 ** math.floor(math.log10(span / 5))
    step = next(step * m for m in (1, 2, 5, 10) if step * m >= span / 5 - 1e-12)
    room = 0.0 if exact else span * 0.05
    start = 0.0 if low == 0 else math.floor((low - room) / step) * step
    end = 0.0 if high == 0 else math.ceil((high + room) / step) * step
    count = max(1, min(40, round((end - start) / step)))
    marks = [round(start + i * step, 12) for i in range(count + 1)]
    return {"min": start, "max": start + count * step, "ticks": [[mark, show(mark, code)] for mark in marks]}


def points_of(node: Any) -> float:
    """The font size a chart element sets for its text, in points; 0 when it leaves that to its parent."""
    found = next((run for run in node.iter() if run.tag in ("defRPr", "rPr") and run.get("sz")), None) \
        if node is not None else None
    return max(1.0, min(96.0, number(found.get("sz")) / 100)) if found is not None else 0.0


def read(pkg: Package, part: str, theme: Theme, date1904: bool = False, lookup: Lookup = None,
         size: float = 10.0) -> dict[str, Any] | None:
    """``size`` is the text size of the host: 10 points in a document or workbook, the deck's own in a slide."""
    try:
        return _read(pkg, part, theme, date1904, lookup, size)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError):
        return None                     # an odd chart leaves its labelled frame; the page around it still shows


def _read(pkg: Package, part: str, theme: Theme, date1904: bool, lookup: Lookup, size: float) -> dict[str, Any] | None:
    root = pkg.tree(part)
    chart = root.find("chart") if root is not None else None
    plot = chart.find("plotArea") if chart is not None else None
    if plot is None:
        return None
    base = points_of(root.find("txPr")) or size
    out: dict[str, Any] = {"series": [], "cats": [], "size": next(filter(None, (
        points_of(node.find("txPr")) for node in (*plot.findall("catAx"), *plot.findall("valAx"),
                                                   *chart.findall("legend")))), base)}
    out["titleSize"] = points_of(chart.find("title")) or round(base * 1.2, 1)
    groups = [child for child in plot if child.tag in KINDS]
    if not groups:
        return None
    first = groups[0]
    out["kind"] = KINDS[first.tag]

    def setting(node: Any, tag: str, default: str) -> str:
        found = node.find(tag)
        return found.get("val", default) if found is not None else default

    if out["kind"] == "bar":
        out["across"] = setting(first, "barDir", "col") == "bar"
    grouping = setting(first, "grouping", "standard")
    if grouping in ("stacked", "percentStacked"):
        out["stack"] = "percent" if grouping == "percentStacked" else "sum"
    if out["kind"] == "doughnut":
        out["hole"] = max(10.0, min(90.0, number(setting(first, "holeSize", "50"), 50.0)))
    code = label_code = ""
    for group in groups:
        kind = KINDS[group.tag]
        marks = setting(group, "scatterStyle", "lineMarker") if kind == "scatter" else ""
        for ser in group.findall("ser"):
            if len(out["series"]) >= SERIES_MAX:
                out["partial"] = True
                break
            index = len(out["series"])
            cats, cat_code = points(ser.find("xVal" if kind == "scatter" else "cat"), lookup)
            values, value_code = points(ser.find("yVal" if kind == "scatter" else "val"), lookup)
            code = code or value_code
            props = ser.find("spPr")
            stroke = kind in ("line", "scatter")
            tint = paint(props, theme, stroke)
            item: dict[str, Any] = {"name": label(ser.find("tx"), lookup) or f"Series{index + 1}",
                                    "values": numbers(values),
                                    "color": tint or accent(theme, index)}
            if kind != out["kind"]:
                item["kind"] = kind                          # a combination chart: bars with a line over them
            if kind == "scatter":
                item["x"] = numbers(cats)
                if tint == "" or marks == "marker" or "line" not in marks.lower() and marks != "smoothMarker":
                    item["dots"] = True
            elif len(cats) > len(out["cats"]):
                out["cats"] = [shown(value, cat_code, date1904) for value in cats]
            if stroke and setting(ser, "smooth", "0") in ("1", "true"):
                item["smooth"] = True
            # a line chart says once whether its series carry markers; a series can still opt out
            if stroke and setting(ser, "marker/symbol", "auto" if setting(group, "marker", "0") in ("1", "true")
                                  or kind == "scatter" and "arker" in marks else "none") != "none":
                item["marks"] = True
            if kind in ("pie", "doughnut"):
                each = {int(number(setting(point, "idx", "-1"), -1)): paint(point.find("spPr"), theme, False)
                        for point in ser.findall("dPt")}
                item["colors"] = [each.get(i) or accent(theme, i) for i in range(len(values))]
            if ser.find("dLbls/showVal") is not None and setting(ser, "dLbls/showVal", "0") in ("1", "true"):
                item["labels"] = True
            out["series"].append(item)
        if group.find("dLbls/showVal") is not None and setting(group, "dLbls/showVal", "0") in ("1", "true"):
            out["labels"] = True
        for shown_as in (*group.findall("dLbls/numFmt"), *group.findall("ser/dLbls/numFmt")):
            if shown_as.get("sourceLinked", "0") not in ("1", "true"):
                label_code = label_code or shown_as.get("formatCode", "")
        if group.find("dLbls/showPercent") is not None and setting(group, "dLbls/showPercent", "0") in ("1", "true"):
            out["percent"] = True
    if not out["series"]:
        return None
    size = max((len(item["values"]) for item in out["series"]), default=0)
    out["cats"] = (out["cats"] + [str(i + 1) for i in range(len(out["cats"]), size)])[:size]
    title = chart.find("title")
    if setting(chart, "autoTitleDeleted", "0") not in ("1", "true"):
        # Office titles a one-series chart after the series when the file leaves the title to it
        named = "".join(t.text or "" for t in title.iter("t"))[:300] if title is not None else ""
        if named or len(out["series"]) == 1:
            out["title"] = named or out["series"][0]["name"]
    legend = chart.find("legend")
    if legend is not None:
        out["legend"] = setting(legend, "legendPos", "r")
    for axis in plot:
        if axis.tag in ("valAx", "catAx", "dateAx") and axis.find("title") is not None:
            key = "valueTitle" if axis.tag == "valAx" and "valueTitle" not in out else "axisTitle"
            out[key] = "".join(t.text or "" for t in axis.find("title").iter("t"))[:200]
        if axis.tag == "valAx":
            found = axis.find("numFmt")
            if found is not None and found.get("sourceLinked", "0") not in ("1", "true"):
                code = found.get("formatCode", code)
            if axis.find("majorGridlines") is not None:
                out["grid"] = True
            if setting(axis, "delete", "0") in ("1", "true"):
                out["bare"] = True
    # Axis and data labels are formatted here: the page has no number-format engine of its own.
    code = code if code and code != "General" else ""
    label_code = label_code if label_code and label_code != "General" else code
    for item in out["series"]:
        if item.pop("labels", False) or out.get("labels"):
            item["texts"] = [show(value, label_code) if value is not None else "" for value in item["values"]]
    out.pop("labels", None)
    if out["kind"] in ("pie", "doughnut"):
        return out
    stacked = [item for item in out["series"] if "kind" not in item] if out.get("stack") else []
    if out.get("stack") == "percent":
        out["axis"] = scale(0.0, 1.0, "0%", exact=True)
    else:
        low, high = [0.0] * size, [0.0] * size
        for item in stacked:
            for i, value in enumerate(item["values"]):
                if value is not None:
                    if value >= 0:
                        high[i] += value
                    else:
                        low[i] += value
        plain = [v for item in out["series"] if item not in stacked for v in item["values"] if v is not None]
        values = plain + (low + high if stacked else [])
        if not values:
            return None
        out["axis"] = scale(min(values), max(values), code)
    if out["kind"] == "scatter":
        xs = [v for item in out["series"] for v in item.get("x", []) if v is not None]
        if not xs:
            return None
        out["xaxis"] = scale(min(xs), max(xs), "")
    return out

