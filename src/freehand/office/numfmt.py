"""Excel number formats: what a cell shows for the number it stores.

Covers the built-in formats and the custom codes people write: sections, conditions, colours, thousands and scaling
commas, percent, scientific, fractions, literals, and dates and times including elapsed [h]:mm. Locale-specific
month names are English, as in a file opened on an English system.
"""
from __future__ import annotations

import datetime
import re
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from functools import lru_cache

BUILTIN = {
    0: "General", 1: "0", 2: "0.00", 3: "#,##0", 4: "#,##0.00", 5: '"$"#,##0_);("$"#,##0)',
    6: '"$"#,##0_);[Red]("$"#,##0)', 7: '"$"#,##0.00_);("$"#,##0.00)', 8: '"$"#,##0.00_);[Red]("$"#,##0.00)',
    9: "0%", 10: "0.00%", 11: "0.00E+00", 12: "# ?/?", 13: "# ??/??", 14: "m/d/yyyy", 15: "d-mmm-yy", 16: "d-mmm",
    17: "mmm-yy", 18: "h:mm AM/PM", 19: "h:mm:ss AM/PM", 20: "h:mm", 21: "h:mm:ss", 22: "m/d/yyyy h:mm",
    27: "yyyy/m/d", 28: "yyyy/m/d", 29: "yyyy/m/d", 30: "m/d/yy", 31: 'yyyy"年"m"月"d"日"', 32: 'h"时"mm"分"',
    33: 'h"时"mm"分"ss"秒"', 34: "yyyy/m/d", 35: "yyyy/m/d", 36: "yyyy/m/d", 37: "#,##0_);(#,##0)",
    38: "#,##0_);[Red](#,##0)", 39: "#,##0.00_);(#,##0.00)", 40: "#,##0.00_);[Red](#,##0.00)",
    41: '_(* #,##0_);_(* (#,##0);_(* "-"_);_(@_)', 42: '_("$"* #,##0_);_("$"* (#,##0);_("$"* "-"_);_(@_)',
    43: '_(* #,##0.00_);_(* (#,##0.00);_(* "-"??_);_(@_)',
    44: '_("$"* #,##0.00_);_("$"* (#,##0.00);_("$"* "-"??_);_(@_)', 45: "mm:ss", 46: "[h]:mm:ss", 47: "mm:ss.0",
    48: "##0.0E+0", 49: "@", 50: "yyyy/m/d", 51: "yyyy/m/d", 52: "yyyy/m/d", 53: "yyyy/m/d", 54: "yyyy/m/d",
    55: "yyyy/m/d", 56: "yyyy/m/d", 57: "yyyy/m/d", 58: "yyyy/m/d",
}
COLORS = {"black": "#000000", "blue": "#0000ff", "cyan": "#00ffff", "green": "#008000", "magenta": "#ff00ff",
          "red": "#ff0000", "white": "#ffffff", "yellow": "#ffff00"}
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
CONDITION = re.compile(r"(<=|>=|<>|<|>|=)\s*(-?\d+(?:\.\d+)?)$")
TOKEN = re.compile(r"\[(?:h+|m+|s+)\]|AM/PM|A/P|上午/下午|y+|m+|d+|h+|s+|a{3,4}|e+", re.I)


class Section:
    def __init__(self, code: str):
        self.color: str | None = None
        self.condition: tuple[str, float] | None = None
        self.tokens: list[tuple[str, str]] = []         # (kind, text); kind: lit, num, date, text, general
        bare = []
        i, n = 0, len(code)
        while i < n:
            ch = code[i]
            if ch == '"':
                end = code.find('"', i + 1)
                end = n if end < 0 else end
                self.tokens.append(("lit", code[i + 1:end]))
                i = end + 1
            elif ch == "\\" and i + 1 < n:
                self.tokens.append(("lit", code[i + 1]))
                i += 2
            elif ch == "_" and i + 1 < n:                # the width of the next character: a space is close enough
                self.tokens.append(("lit", " "))
                i += 2
            elif ch == "*" and i + 1 < n:                # fill to the column width: nothing to repeat here
                i += 2
            elif ch == "[":
                end = code.find("]", i)
                end = n - 1 if end < 0 else end
                inner = code[i + 1:end]
                low = inner.lower()
                if low in COLORS:
                    self.color = COLORS[low]
                elif inner.startswith("$"):
                    self.tokens.append(("lit", inner[1:].split("-")[0]))
                elif CONDITION.match(inner):
                    op, value = CONDITION.match(inner).groups()      # type: ignore[union-attr]
                    self.condition = (op, float(value))
                elif low and low.strip("hms") == "":
                    self.tokens.append(("date", "[" + low + "]"))
                    bare.append(low)
                i = end + 1
            else:
                self.tokens.append(("raw", ch))
                bare.append(ch)
                i += 1
        text = "".join(bare)
        self.general = "general" in text.lower()
        self.date = not self.general and bool(re.search(r"[ymdhs]", text, re.I)) and "@" not in text
        self._merge()

    def _merge(self) -> None:
        """Turn runs of raw characters into number placeholders, date tokens or literals."""
        out: list[tuple[str, str]] = []
        raw = ""

        def flush() -> None:
            nonlocal raw
            text, raw = raw, ""
            if not text:
                return
            if self.general:
                for piece in re.split("(general)", text, flags=re.I):
                    if piece:
                        out.append(("general", "") if piece.lower() == "general" else ("lit", piece))
            elif self.date:
                at = 0
                for m in TOKEN.finditer(text):
                    if m.start() > at:
                        out.append(("lit", text[at:m.start()]))
                    out.append(("date", m.group().lower() if m.group()[0] not in "Aa上" or len(m.group()) < 3
                                else m.group().upper()))
                    at = m.end()
                if at < len(text):
                    out.append(("lit", text[at:]))
            else:
                for m in re.finditer(r"[0#?.,%/]|E[+-]|@|[^0#?.,%/@E]+|E", text):
                    piece = m.group()
                    out.append(("text", "") if piece == "@" else ("num", piece) if piece[0] in "0#?.,%/E"
                               and (len(piece) == 1 or piece[0] == "E") and piece != "E" else ("lit", piece))

        for kind, text in self.tokens:
            if kind == "raw":
                raw += text
            else:
                flush()
                out.append((kind, text))
        flush()
        self.tokens = out


@lru_cache(maxsize=4096)
def sections(code: str) -> tuple[Section, ...]:
    parts, current, quoted, bracket = [], "", False, False
    i = 0
    while i < len(code):
        ch = code[i]
        if ch == "\\" and not quoted and i + 1 < len(code):
            current += code[i:i + 2]
            i += 2
            continue
        if ch == '"':
            quoted = not quoted
        elif not quoted and ch in "[]":
            bracket = ch == "["
        if ch == ";" and not quoted and not bracket:
            parts.append(current)
            current = ""
        else:
            current += ch
        i += 1
    parts.append(current)
    return tuple(Section(p) for p in parts[:4])


def is_date(code: str) -> bool:
    return sections(code)[0].date


def general(value: float) -> str:
    if value == int(value) and abs(value) < 1e11:
        return str(int(value))
    text = f"{value:.10g}"
    if "e" in text:
        mantissa, _, exponent = text.partition("e")
        return f"{mantissa}E{'-' if exponent[0] == '-' else '+'}{abs(int(exponent)):02d}"
    return text


def _fixed(value: float, places: int) -> str:
    """Excel rounds halves away from zero on 15 significant digits; float formatting rounds them to even."""
    try:
        exact = Decimal(f"{value:.15g}")
        return format(exact.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP), "f")
    except ArithmeticError:
        return f"{value:.{places}f}"


def _moment(serial: float, date1904: bool, digits: int) -> tuple[int, int, int, int, float, int] | None:
    """Year, month, day, weekday, seconds into the day, whole days. None outside what Excel calls a date."""
    if serial < 0 or serial >= 2958466:
        return None
    days = int(serial)
    seconds = round((serial - days) * 86400, digits)
    if seconds >= 86400:
        days, seconds = (days + 1, 0.0) if digits < 3 else (days, 86399.0)
    if date1904:
        day = datetime.date(1904, 1, 1) + datetime.timedelta(days)
    elif days == 60:                    # Excel's 29 February 1900 never happened
        return 1900, 2, 29, 2, seconds, days
    elif days == 0:
        return 1900, 1, 0, 5, seconds, days
    else:
        day = datetime.date(1899, 12, 30 if days > 60 else 31) + datetime.timedelta(days)
    return day.year, day.month, day.day, day.weekday(), seconds, days


def _date(section: Section, serial: float, date1904: bool) -> str | None:
    tokens = section.tokens
    digits = 0
    for i, (kind, text) in enumerate(tokens):          # ss.00 shows hundredths
        if kind == "lit" and re.fullmatch(r"\.0+", text) and i and tokens[i - 1][1] in ("s", "ss", "[s]", "[ss]"):
            digits = max(digits, len(text) - 1)
    # Seconds round only to what is shown; a date or h:mm alone never rolls 23:59:59.9 into the next day.
    shows_seconds = any(kind == "date" and text.strip("[]").startswith("s") for kind, text in tokens)
    moment = _moment(serial, date1904, digits if shows_seconds else 3)
    if moment is None:
        return None
    year, month, day, weekday, seconds, days = moment
    whole = int(seconds)
    hour, minute, second = whole // 3600, whole // 60 % 60, whole % 60
    twelve = any(kind == "date" and text in ("AM/PM", "A/P", "上午/下午") for kind, text in tokens)
    dates = [i for i, (kind, _) in enumerate(tokens) if kind == "date"]
    out = []
    for i, (kind, text) in enumerate(tokens):
        if kind == "lit":
            if digits and re.fullmatch(r"\.0+", text):
                out.append("." + f"{seconds - whole:.{len(text) - 1}f}"[2:])
            else:
                out.append(text)
            continue
        if kind != "date":
            continue
        if text[0] == "m" and len(text) <= 2:           # minutes next to hours or seconds, months otherwise
            at = dates.index(i)
            before = tokens[dates[at - 1]][1] if at else ""
            after = tokens[dates[at + 1]][1] if at + 1 < len(dates) else ""
            if before[:1] in ("h", "[") and before.strip("[]")[:1] == "h" or after.strip("[]")[:1] == "s":
                out.append(f"{minute:0{len(text)}d}")
                continue
        if text[0] == "y" or text[0] == "e":
            out.append(f"{year % 100:02d}" if text[0] == "y" and len(text) <= 2 else str(year))
        elif text[0] == "m":
            out.append(str(month) if len(text) == 1 else f"{month:02d}" if len(text) == 2
                       else MONTHS[month - 1][:3] if len(text) == 3 else MONTHS[month - 1][0] if len(text) == 5
                       else MONTHS[month - 1])
        elif text[0] == "d":
            out.append(str(day) if len(text) == 1 else f"{day:02d}" if len(text) == 2
                       else DAYS[weekday][:3] if len(text) == 3 else DAYS[weekday])
        elif text[0] == "a":
            out.append(("周" if len(text) == 3 else "星期") + "一二三四五六日"[weekday])
        elif text[0] == "h":
            shown = (hour % 12 or 12) if twelve else hour
            out.append(f"{shown:0{min(len(text), 2)}d}")
        elif text[0] == "s":
            out.append(f"{second:0{min(len(text), 2)}d}")
        elif text[0] == "[":
            unit = text[1]
            total = days * 24 + hour if unit == "h" else days * 1440 + whole // 60 if unit == "m" \
                else days * 86400 + whole
            out.append(f"{total:0{len(text) - 2}d}")
        elif text == "AM/PM":
            out.append("PM" if hour >= 12 else "AM")
        elif text == "A/P":
            out.append("P" if hour >= 12 else "A")
        else:
            out.append("下午" if hour >= 12 else "上午")
    return "".join(out)


def _digits(slots: str, digits: str, grouped: bool) -> list[str]:
    """Place integer digits into placeholders from the right; the leftmost placeholder takes what is left."""
    out = [""] * len(slots)
    rest = digits
    for i in range(len(slots) - 1, -1, -1):
        if i == 0:
            piece, rest = rest, ""
        else:
            piece, rest = rest[-1:], rest[:-1]
        out[i] = piece or {"0": "0", "?": " "}.get(slots[i], "")
    if grouped:
        seen = 0
        for i in range(len(out) - 1, -1, -1):
            piece = out[i]
            if not piece.strip():
                continue
            chars = []
            for ch in reversed(piece):
                if seen and seen % 3 == 0:
                    chars.append(",")
                chars.append(ch)
                seen += 1
            out[i] = "".join(reversed(chars))
    return out


def _number(section: Section, value: float) -> str:
    tokens = section.tokens
    nums = [(i, text) for i, (kind, text) in enumerate(tokens) if kind == "num"]
    marks = "".join(text[0] for _, text in nums)
    value *= 100 ** marks.count("%")
    core = marks.replace("%", "")
    if "/" in core and "E" not in core and "." not in core:
        return _fraction(section, value)
    point = core.find(".")
    exponent = core.find("E")
    body = core if exponent < 0 else core[:exponent]
    whole = body if point < 0 else body[:point]
    decimals = "" if point < 0 else body[point + 1:].replace(".", "").replace(",", "")
    tail = "" if point < 0 else body[point + 1:]
    scale = len(whole) - len(whole.rstrip(",")) + len(tail) - len(tail.rstrip(","))
    grouped = "," in whole.rstrip(",").strip(",") and bool(re.search(r"[0#?],+[0#?]", whole))
    value /= 1000 ** scale
    slots = whole.replace(",", "")
    power = 0
    if exponent >= 0 and value:
        step = max(1, len(slots)) if len(slots) > 1 else 1
        text = f"{value:e}"
        power = int(text.partition("e")[2])
        power -= power % step if step > 1 else 0
        value /= 10 ** power
        if float(_fixed(value, len(decimals))) >= 10 ** step:       # 9.996 rounds up into the next power
            value, power = value / 10 ** step, power + step
    fixed = _fixed(value, len(decimals))
    integer, _, fraction = fixed.partition(".")
    if integer == "0" and "0" not in slots:
        integer = ""
    keep = len(decimals.rstrip("#?"))                   # trailing # and ? drop trailing zeros
    fraction = fraction[:keep] + fraction[keep:].rstrip("0")
    placed = iter(_digits(slots, integer, grouped)) if slots else iter(())
    if not slots and integer and point >= 0:
        fraction_prefix = integer
    else:
        fraction_prefix = ""
    out, seen_point, at, in_exponent = [], False, 0, False
    exp_slots = core[exponent + 1:].replace(",", "").replace(".", "") if exponent >= 0 else ""
    exp_digits = iter(_digits(exp_slots, str(abs(power)), False)) if exp_slots else iter(())
    for kind, text in tokens:
        if kind == "lit":
            out.append(text)
        elif kind == "text":
            out.append("")
        elif kind == "general":
            out.append(general(value))
        elif kind == "num":
            ch = text[0]
            if ch == "%":
                out.append("%")
            elif ch == "E":
                in_exponent = True
                out.append("E" + ("-" if power < 0 else "+" if text[1] == "+" else ""))
            elif ch == ",":
                continue
            elif in_exponent:
                out.append(next(exp_digits, ""))
            elif ch == ".":
                if not seen_point:
                    out.append(fraction_prefix + ".")
                seen_point = True
            elif not seen_point:
                out.append(next(placed, ""))
            else:
                out.append(fraction[at] if at < len(fraction) else " " if ch == "?" else "")
                at += 1
    return "".join(out)


def _fraction(section: Section, value: float) -> str:
    marks = [text for kind, text in section.tokens if kind in ("num", "lit")]
    pattern = "".join(marks)
    m = re.search(r"([0#?]*)(\s*)([0#?]+)/([0#?]+|\d+)", pattern)
    if not m:
        return general(value)
    whole_slots, _, _, bottom = m.groups()
    whole = int(value) if whole_slots else 0
    rest = Fraction(value - whole)
    part = rest.limit_denominator(int(bottom) if bottom.isdigit() else 10 ** len(bottom) - 1)
    if bottom.isdigit():
        part = Fraction(round(rest * int(bottom)), int(bottom))
        top, under = round(rest * int(bottom)), int(bottom)
    else:
        top, under = part.numerator, part.denominator
    if whole_slots and top == under:
        whole, top = whole + 1, 0
    pieces = []
    if whole_slots and (whole or not top):
        pieces.append(str(whole))
    if top:
        pieces.append(f"{top}/{under}")
    return pattern[:m.start()] + " ".join(pieces) + pattern[m.end():]


def _compare(op: str, value: float, limit: float) -> bool:
    return {"<": value < limit, ">": value > limit, "=": value == limit, "<=": value <= limit,
            ">=": value >= limit, "<>": value != limit}[op]


def render(value: float, code: str, date1904: bool = False) -> tuple[str, str | None]:
    """The text a number shows under a format code, and the colour the code asks for, if any."""
    try:
        parts = sections(code or "General")
        numeric = [s for s in parts[:3] if not any(kind == "text" for kind, _ in s.tokens)] or list(parts[:1])
        chosen, magnitude = numeric[0], value
        if any(s.condition for s in numeric):
            for section in numeric:
                if section.condition is None or _compare(*section.condition[:1], value, section.condition[1]):
                    chosen = section
                    break
            else:
                chosen = numeric[-1]
            if value < 0 and chosen is not numeric[0]:
                magnitude = -value
        elif len(numeric) >= 3 and value == 0:
            chosen = numeric[2]
        elif len(numeric) >= 2 and value < 0:
            chosen, magnitude = numeric[1], -value
        if chosen.date:
            text = _date(chosen, value, date1904)
            return (general(value) if text is None else text), chosen.color
        if chosen.general and len(chosen.tokens) == 1:
            return general(value), chosen.color
        if chosen is numeric[0] and value < 0:
            text = _number(chosen, -value)
            return ("-" + text if re.search(r"[1-9]", text) else text), chosen.color
        return _number(chosen, magnitude), chosen.color
    except (ValueError, OverflowError, IndexError, ZeroDivisionError, ArithmeticError):
        return general(value), None


def text(value: str, code: str) -> str:
    """Text cells use the fourth section, or any section that holds @; other formats leave text alone."""
    try:
        for section in reversed(sections(code or "General")):
            if any(kind == "text" for kind, _ in section.tokens):
                return "".join(value if kind == "text" else piece for kind, piece in section.tokens
                               if kind in ("text", "lit"))
    except (ValueError, IndexError):
        pass
    return value
