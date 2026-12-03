"""Bundled model metadata from models.dev, for filling in what a custom connection would otherwise ask for.

scripts/model-metadata.py writes model-metadata.json from https://models.dev/api.json. Nothing is fetched at
runtime; a model the file does not know keeps its configured values.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

BUNDLED = Path(__file__).with_name("model-metadata.json")
_index: dict[str, Any] | None = None


def norm(name: str) -> str:
    """The same normalization scripts/model-metadata.py uses: lower case, words joined by "-"."""
    return "-".join(w for w in "".join(c if c.isalnum() else "-" for c in str(name).lower()).split("-") if w)


def index() -> dict[str, Any]:
    global _index
    if _index is None:
        try:
            _index = json.loads(BUNDLED.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _index = {}
    return _index


def lookup(model: str | None) -> dict[str, Any] | None:
    """context_window, max_output_tokens, input_modalities and reasoning for a model ID, or None."""
    if not model:
        return None
    name = norm(str(model).split("/")[-1].split(":")[0])
    got = index().get(name)
    return got if isinstance(got, dict) else None
