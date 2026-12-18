"""The HTML export attaches each image to the message that sent it."""
from __future__ import annotations

import base64
import json

from freehand import export, session

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def entry(page: str, text: str) -> str:
    """The one entry block of an exported page whose message is *text*."""
    return next(block for block in page.split('<div class="entry">') if f">{text}</div>" in block)


def test_html_export_keeps_the_images_of_messages_sent_after_a_rewind(tmp_path):
    saved = session.create(tmp_path, interactive=True)
    (saved / "log").mkdir(exist_ok=True)
    (saved / "images").mkdir()
    for number in range(1, 4):
        (saved / "images" / f"{number:04d}.png").write_bytes(PNG + bytes([number]))
    entries = [
        {"kind": "user", "text": "first", "images": 1, "ts": 1},
        {"kind": "assistant", "text": "answer one", "ts": 2},
        {"kind": "user", "text": "second", "images": 1, "ts": 3},
        {"kind": "assistant", "text": "answer two", "ts": 4},
        {"kind": "rewind", "users": 1, "ts": 5},
        {"kind": "user", "text": "third", "images": 1, "ts": 6},
    ]
    (saved / "log" / "journal.jsonl").write_text("\n".join(json.dumps(item) for item in entries))

    page = export.export_html(saved)

    def embedded(number: int) -> str:
        return base64.b64encode(PNG + bytes([number])).decode()

    assert embedded(1) in entry(page, "first")
    assert embedded(3) in entry(page, "third")
    assert embedded(2) not in page            # the rewound message is gone, and its image with it
