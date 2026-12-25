"""A small, all-or-nothing Unicode rendering of display math for the terminal."""
from __future__ import annotations

import re
from collections.abc import Iterator

_DELIMITERS = {"$$": "$$", r"\[": r"\]"}
_SYMBOLS = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "epsilon": "ε", "theta": "θ", "lambda": "λ",
    "mu": "μ", "pi": "π", "rho": "ρ", "sigma": "σ", "phi": "φ", "omega": "ω", "Delta": "Δ", "Omega": "Ω",
    "sum": "∑", "int": "∫", "infty": "∞", "partial": "∂", "times": "×", "cdot": "⋅", "pm": "±", "div": "÷",
    "le": "≤", "leq": "≤", "ge": "≥", "geq": "≥", "ne": "≠", "neq": "≠", "approx": "≈", "in": "∈",
    "to": "→", "rightarrow": "→", "leftarrow": "←", "Rightarrow": "⇒", "equiv": "≡", "prod": "∏",
}
_SCRIPTS = {
    "^": dict(zip("0123456789+-=()in", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁱⁿ", strict=True)),
    "_": dict(zip("0123456789+-=()aehijklmnoprstuvx", "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ", strict=True)),
}
_TOKEN = re.compile(r"\\[a-zA-Z]+|[_^](?:\{[^{}]+\}|[a-zA-Z0-9])|.")


def _render(source: str) -> str:
    """Keep the delimiters too if any part of the expression can't be represented."""
    body = source[2:-2].strip().replace("\n", " ")
    result = []
    scripts = set()
    for match in _TOKEN.finditer(body):
        token = match[0]
        mark = token[0]
        if mark in _SCRIPTS:
            if not result or result[-1] in " +-*/=<>(" or mark in scripts:
                return source
            scripts.add(mark)
            chars = token[2:-1] if token[1:2] == "{" else token[1:]
            table = _SCRIPTS[mark]
            if not chars or not all(c in table for c in chars):
                return source
            result.append("".join(table[c] for c in chars))
        else:
            scripts.clear()
            if token.startswith("\\") and token[1:] in _SYMBOLS:
                result.append(_SYMBOLS[token[1:]])
            elif token.isalnum() or token in " +-*/=<>(),.!":
                result.append(token)
            else:
                return source
    rendered = "".join(result)
    # Leave amounts and plain words alone even when surrounded by dollar signs.
    return rendered if rendered != body or re.search(r"\w\s*[=+]\s*\w", body) else source


def display_lines(lines: list[str]) -> Iterator[tuple[int, int, str]]:
    """Yield the line slices occupied by standalone displays and their literal terminal text."""
    i = 0
    while i < len(lines):
        first = i
        line = lines[i].strip()
        i += 1
        close = _DELIMITERS.get(line[:2])
        if not close:
            continue
        if len(line) == 2:
            while i < len(lines):
                i += 1
                if close in lines[i - 1]:
                    break
            else:
                # An unfinished opener shouldn't consume markup on subsequent lines.
                yield first, first + 1, line
                return
        source = "\n".join(lines[first:i]).strip()
        if "`" in source or (close in source[2:] and not source.endswith(close)):
            continue
        complete = len(source) > 4 and source.endswith(close)
        yield first, i, _render(source) if complete else source
