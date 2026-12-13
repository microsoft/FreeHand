"""Media sent with an explicit user attachment on GPT-6.3 Astra."""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any

AUDIO = {".wav": "audio/wav", ".mp3": "audio/mpeg"}
AUDIO_LIMIT = 8_000_000
REFERENCE = re.compile(r'''(?<!\S)@(?:"([^"\n]+)"|'([^'\n]+)'|([^\s]+))''')


def supports(provider: str, model: Any) -> bool:
    return provider == "openai-responses" and str(model).strip().lower() == "gpt-6.3-astra"


def limit(suffix: str) -> int:
    return AUDIO_LIMIT if suffix in AUDIO else 0


def attachments(text: str, cwd: Path, uploads: Path) -> list[Path]:
    """Honor explicit @files under the project and the browser's own session uploads."""
    refs = [(next(x for x in match.groups() if x is not None), cwd) for match in REFERENCE.finditer(text)]
    for line in text.splitlines():
        raw = line.strip()
        if raw.startswith('"'):
            try:
                raw = json.loads(raw)
            except json.JSONDecodeError:
                continue
        if isinstance(raw, str) and Path(raw).is_absolute():
            refs.append((raw, uploads))
    paths: list[Path] = []
    for raw, root in refs:
        path = Path(raw.rstrip(",;!?"))
        if not limit(path.suffix.lower()):
            continue
        try:
            resolved = (root / path).resolve()
            resolved.relative_to(root.resolve())
        except (OSError, RuntimeError, ValueError):
            continue
        if resolved not in paths:
            paths.append(resolved)
    return paths


def audio_part(data: bytes, suffix: str) -> dict[str, Any]:
    wav = data[:4] == b"RIFF" and data[8:12] == b"WAVE"
    mp3 = data[:3] == b"ID3" or (len(data) > 2 and data[0] == 255 and data[1] & 224 == 224)
    if not ((suffix == ".wav" and wav) or (suffix == ".mp3" and mp3)):
        raise ValueError("The attachment is not a valid WAV or MP3.")
    return {"type": "input_audio", "audio_url": data_url(data, AUDIO[suffix])}


def data_url(data: bytes, mime: str) -> str:
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def read_media(path: Path) -> dict[str, Any]:
    kind = path.suffix.lower()
    if not path.is_file() or path.stat().st_size > limit(kind):
        raise ValueError(f"{path.name} is missing, unreadable, or larger than {limit(kind) // 1_000_000} MB.")
    with path.open("rb") as stream:
        data = stream.read(AUDIO_LIMIT + 1)
    if len(data) > AUDIO_LIMIT:
        raise ValueError(f"{path.name} is larger than {AUDIO_LIMIT // 1_000_000} MB.")
    return audio_part(data, kind)
