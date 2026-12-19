"""The transcript is the conversation: a lost counters file must not restart the session over it."""
from __future__ import annotations

import json

import pytest

from fakes import FakeResponses, load_runtime, make_session, say


def user_texts(h) -> list[str]:
    items = json.loads((h / "transcript.json").read_text(encoding="utf-8"))["items"]
    return [part.get("text", "") for item in items if item.get("role") == "user"
            for part in item.get("content") or [] if isinstance(part, dict)]


@pytest.mark.parametrize("meta", [None, "[]", "{}"])
def test_a_session_without_usable_meta_resumes_its_transcript(tmp_path, meta):
    srv = FakeResponses([[say("still here")]])
    try:
        h = make_session(tmp_path, srv.url)
        (h / "transcript.json").write_text(json.dumps({"items": [
            {"type": "message", "role": "user",
             "content": [{"type": "input_text", "text": "remember ALPHA"}]},
            {"type": "message", "role": "assistant",
             "content": [{"type": "output_text", "text": "ALPHA recorded"}]}
        ]}), encoding="utf-8")
        if meta is not None:
            (h / ".state").mkdir(exist_ok=True)
            (h / ".state" / "meta.json").write_text(meta, encoding="utf-8")
        assert load_runtime(h).Agent(h).run() == 0
        texts = user_texts(h)
        assert "remember ALPHA" in texts
        assert "ALPHA recorded" in (h / "transcript.json").read_text(encoding="utf-8")
        assert not any("Create hello.txt" in text for text in texts)
    finally:
        srv.close()
