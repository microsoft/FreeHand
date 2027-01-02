"""An audio clip is context, not a large string of text."""
import base64
import io
import wave

import pytest

from fakes import FakeResponses, call, load_runtime, make_session, say
from freehand.runtime import agent, compaction


def recording(rate):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as out:
        out.setparams((1, 2, rate, 0, "NONE", ""))
        out.writeframes(bytes(2 * rate * 3))
    return buf.getvalue()


def test_listen_by_editing_the_transcript(tmp_path):
    command = """python3 - <<'PY'
import base64, json, os
from pathlib import Path
p = Path(os.environ['FREEHAND_SESSION']) / 'transcript.json'
t = json.loads(p.read_text())
url = 'data:audio/wav;base64,' + base64.b64encode(Path('clip.wav').read_bytes()).decode()
t['items'][0]['content'].append({'type': 'input_audio', 'audio_url': url})
p.write_text(json.dumps(t))
PY"""
    srv = FakeResponses([[call("bash", 1, command=command)], [say("heard")]])
    try:
        h = make_session(tmp_path, srv.url, model="gpt-6.3-astra")
        clip = recording(16000)
        (tmp_path / "work" / "clip.wav").write_bytes(clip)
        assert load_runtime(h).Agent(h).run() == 0
    finally:
        srv.close()
    assert "input_audio" in srv.requests[0]["instructions"]
    assert "audio_url" in srv.requests[0]["instructions"]
    assert srv.requests[1]["input"][0]["content"][-1] == {
        "type": "input_audio", "audio_url": "data:audio/wav;base64," + base64.b64encode(clip).decode()}


def test_other_models_keep_their_prompt(tmp_path):
    h = make_session(tmp_path, "http://localhost", model="gpt-6.2-astra")
    a = load_runtime(h).Agent(h)
    a.start()
    assert "input_audio" not in a.prompt and "{audio_hint}" not in a.prompt


@pytest.mark.parametrize("rate", [8000, 48000])
def test_audio_context_uses_duration_not_base64_or_billed_tokens(rate):
    part = {"type": "input_audio", "audio_url": "data:audio/wav;base64," + base64.b64encode(recording(rate)).decode()}
    assert compaction.estimate(part) == 30
    text = [{"type": "input_text", "text": "x" * 1000}]
    assert agent.estimate_tokens(250, text, text + [part]) == (280, 0, 0)
    assert agent.estimate_tokens(280, text + [part], text) == (250, 0, 0)


def test_opus_duration_and_unknown_audio_are_bounded():
    # Ogg Opus granule position is in 48 kHz samples, including pre-skip.
    data = b"OggS" + bytes(24) + b"OpusHead\x01\x01" + (312).to_bytes(2, "little")
    data += b"OggS\x00\x04" + (48000 * 60 + 312).to_bytes(8, "little") + bytes(14)
    url = "data:audio/ogg;base64," + base64.b64encode(data).decode()
    assert compaction.estimate({"type": "input_audio", "audio_url": url}) == 600
    for url in (None, "data:audio/ogg;base64,?", "data:audio/mp4;base64," + "A" * 1000000):
        assert 0 < compaction.estimate({"type": "input_audio", "audio_url": url}) <= 12000
