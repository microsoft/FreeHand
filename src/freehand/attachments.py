"""Budgets for user-attached images, separate from file previews and model tool output."""
from __future__ import annotations

import sys
from io import BytesIO
from pathlib import Path
import subprocess
import tempfile
from typing import Any

from freehand.runtime.agent import image_mime

INPUT_MAX = 20_000_000
IMAGES_MAX = 8
# Eight base64 attachments must still fit in the 64 MB message envelope, with room for text.
OUTPUT_MAX = 4_000_000
OUTPUT_MIN = 1024
_HEIC_BRANDS = {
    b"heic", b"heix", b"hevc", b"hevx",
    b"heim", b"heis", b"hevm", b"hevs",
    b"mif1", b"msf1",
}


def budget(cfg: dict[str, Any]) -> int:
    """A session may need a smaller copy for its model or gateway."""
    limit = cfg.get("image_max_bytes")
    return min(limit, OUTPUT_MAX) if type(limit) is int and limit > 0 else OUTPUT_MAX


def read(path: Path) -> bytes:
    with path.open("rb") as f:
        return f.read(INPUT_MAX + 1)


def _is_heic(data: bytes) -> bool:
    return len(data) >= 12 and data[4:8] == b"ftyp" and data[8:12].lower() in _HEIC_BRANDS


def _encode_to_limit(source: Any, limit: int, *, jpeg: bool) -> bytes:
    from PIL import Image, ImageOps

    if source.width * source.height > 40_000_000:
        raise ValueError("too many pixels · limit 40 MP")
    source.thumbnail((4096, 4096), Image.Resampling.LANCZOS)
    image = ImageOps.exif_transpose(source).convert("RGB" if jpeg else "RGBA")
    for _ in range(8):
        out = BytesIO()
        if jpeg:
            image.save(out, "JPEG", quality=90)
        else:
            image.save(out, "PNG")
        if out.tell() <= limit:
            return out.getvalue()
        # Preserve small text: scale by the estimated excess area, not a fixed half each time.
        scale = min(0.9, (limit / out.tell()) ** 0.5 * 0.96)
        size = tuple(max(1, round(n * scale)) for n in image.size)
        image = image.resize(size, Image.Resampling.LANCZOS)
    raise ValueError("too large after resizing")


def _reencode(data: bytes, limit: int, *, jpeg: bool, formats: tuple[str, ...] | None = None) -> bytes:
    from PIL import Image

    with Image.open(BytesIO(data), formats=formats) as source:
        return _encode_to_limit(source, limit, jpeg=jpeg)


def _heic_to_jpeg(data: bytes, limit: int) -> bytes:
    """Model APIs accept PNG/JPEG/GIF/WEBP only, so HEIC/HEIF photos are transcoded to JPEG."""
    if limit < OUTPUT_MIN:
        raise ValueError("too large")
    # Pillow 13 requires Python 3.11. Avoid older Pillow decoders left in Python 3.10 environments.
    if sys.version_info >= (3, 11):
        from PIL import Image

        try:
            return _reencode(data, limit, jpeg=True)
        except Image.DecompressionBombError as exc:
            raise ValueError("could not read this image") from exc
        except (OSError, SyntaxError, ImportError) as pillow_exc:
            if sys.platform != "darwin":
                raise ValueError(
                    "HEIC images cannot be attached on this platform; convert to JPEG or PNG first"
                ) from pillow_exc
    elif sys.platform != "darwin":
        raise ValueError("HEIC images cannot be attached on this platform; convert to JPEG or PNG first")

    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "input.heic"
        dst = Path(tmp) / "output.jpg"
        src.write_bytes(data)
        try:
            done = subprocess.run(
                ["sips", "-s", "format", "jpeg", str(src), "--out", str(dst)],
                capture_output=True,
                timeout=15,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError("could not read this image") from exc
        if done.returncode != 0 or not dst.is_file():
            raise ValueError("could not read this image")
        converted = dst.read_bytes()
    if image_mime(converted) != "image/jpeg":
        raise ValueError("could not read this image")
    if len(converted) <= limit:
        return converted
    if sys.version_info < (3, 11):
        raise ValueError("use a smaller image or Python 3.11+")
    from PIL import Image

    try:
        return _reencode(converted, limit, jpeg=True, formats=("JPEG",))
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("could not read this image") from exc


def prepare(data: bytes, limit: int) -> bytes:
    """Terminal equivalent of the browser canvas path. Never re-encode a fitting attachment."""
    if len(data) > INPUT_MAX:
        raise ValueError("too large · limit 20 MB")
    if _is_heic(data):
        return _heic_to_jpeg(data, limit)
    mime = image_mime(data)
    if not mime:
        raise ValueError("not a valid image")
    if len(data) <= limit:
        return data
    if limit < OUTPUT_MIN:
        raise ValueError("too large")

    # Pillow 13 requires Python 3.11. Never use an older decoder left in a 3.10 environment.
    if sys.version_info < (3, 11):
        raise ValueError("use a smaller image or Python 3.11+")
    from PIL import Image

    try:
        return _reencode(data, limit, jpeg=(mime == "image/jpeg"), formats=("PNG", "JPEG", "GIF", "WEBP"))
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("could not read this image") from exc
