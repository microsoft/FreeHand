"""Build src/freehand/model-metadata.json from the models.dev catalog (https://models.dev/api.json).

Run from the repository's root: uv run python scripts/model-metadata.py
The file keeps, per model ID, what a custom import needs to fill in: context window, max output,
input modalities and whether the model reasons. Freehand stays offline at runtime.
"""
from __future__ import annotations

import json
import urllib.request
from pathlib import Path

CATALOG_URL = "https://models.dev/api.json"
OUT = Path(__file__).resolve().parent.parent / "src/freehand/model-metadata.json"


def fetch(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "freehand-model-metadata/1.0"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read())


def norm(name: str) -> str:
    return "-".join(w for w in "".join(c if c.isalnum() else "-" for c in str(name).lower()).split("-") if w)


def main() -> None:
    catalog = fetch(CATALOG_URL)
    meta: dict[str, dict] = {}
    for prov in catalog.values():
        if not isinstance(prov, dict) or not isinstance(prov.get("models"), dict):
            continue
        for key, info in prov["models"].items():
            if not isinstance(info, dict):
                continue
            limit = info.get("limit") or {}
            modalities = info.get("modalities") or {}
            entry = {}
            if limit.get("context"):
                entry["context_window"] = int(limit["context"])
            if limit.get("output"):
                entry["max_output_tokens"] = int(limit["output"])
            if isinstance(modalities.get("input"), list) and modalities["input"]:
                entry["input_modalities"] = [str(m) for m in modalities["input"]]
            if isinstance(info.get("reasoning"), bool):
                entry["reasoning"] = info["reasoning"]
            if not entry:
                continue
            for name in {key, str(info.get("canonical_model_id") or "").split("/")[-1]}:
                if name:
                    meta[norm(name)] = entry
    OUT.write_text(json.dumps(meta, ensure_ascii=False, separators=(",", ":")) + "\n")
    print(f"wrote {OUT} with {len(meta)} model entries")


if __name__ == "__main__":
    main()
