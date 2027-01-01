"""Going back to before a removed message in a conversation with images, for every kind of provider."""
import base64
import copy
import json
import sys

import pytest

from fake_providers import FakeAnthropic, FakeChat, text, tool_use
from fakes import FakeResponses, call, say
from freehand import session
from freehand.control import Controller
from freehand.runtime import copilot, imagefiles
from test_rewind_saved_context import forget_saved

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6"
                       "kgAAAABJRU5ErkJggg==")
ONLY_IMAGE = "(see the image)"
SENT = ["what is in this picture?", ONLY_IMAGE, "look at shot.png", ONLY_IMAGE, "tidy up"]
ATTACHED = (0, 1, 3)
STEPS = ["a cat", "a dog", "view.py", "a bird", "a fish", "edit.py", "done", "next", "again"]


class FakeCopilot:
    """The SDK's adapter: every call carries the whole conversation."""

    def __init__(self, script):
        self.script, self.sent = iter(script), []

    def request(self, operation, body, **kwargs):
        assert operation == "call"
        self.sent.append(copy.deepcopy(body["items"]))
        return {"output": next(self.script), "usage": {"input_tokens": 1000, "output_tokens": 5}, "status": "completed"}

    def close(self):
        pass


def chat_run(command):
    function = {"name": "bash", "arguments": json.dumps({"command": command})}
    return {"role": "assistant", "content": "", "tool_calls": [{"id": "run", "type": "function", "function": function}]}


def image_url(path):
    return {"type": "image_url", "image_url": {"url": path}}


FORMATS = {
    "openai-responses": (FakeResponses, lambda t: [say(t)], lambda c: [call("bash", len(c), command=c)],
                         lambda path: {"type": "input_image", "image_url": path}),
    "anthropic": (FakeAnthropic, lambda t: [text(t)], lambda c: [tool_use("bash", len(c), command=c)],
                  lambda path: {"type": "image", "source": {"type": "url", "url": path}}),
    "openai-chat": (FakeChat, lambda t: {"content": t}, lambda c: {"tool_calls": [("bash", {"command": c})]},
                    image_url),
    "copilot": (FakeCopilot, lambda t: {"role": "assistant", "content": t}, chat_run, image_url),
}


@pytest.fixture(params=FORMATS)
def conversation(request, tmp_path, monkeypatch):
    """One whose model looked at a local image, then took the second image-only message out of its transcript."""
    provider = request.param
    server, reply, run, part = FORMATS[provider]
    python = sys.executable.replace("\\", "/")
    srv = server([run(f'"{python}" {step}') if step.endswith(".py") else reply(step) for step in STEPS])
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    settings = {"provider": provider, "session_titles": "off",
                "model": {"anthropic": "claude-opus-4-8", "copilot": "test"}.get(provider, "gpt-5.5")}
    if provider == "copilot":
        monkeypatch.setattr(copilot, "available", lambda: True)
        monkeypatch.setattr(copilot, "Bridge", lambda: srv)
        copilot.remember({"authenticated": True, "login": "octocat"})
    else:
        settings.update(api_base=srv.url,
                        api_key_env="ANTHROPIC_API_KEY" if provider == "anthropic" else "OPENAI_API_KEY")
    for key, value in settings.items():
        session.save_setting(key, value)
    c = Controller(session.create(tmp_path, interactive=True), tmp_path)
    (tmp_path / "shot.png").write_bytes(PNG)
    item = {"role": "user", "content": [part("shot.png")]}
    if provider == "openai-responses":
        item = {"type": "message", **item}
    for name, edit in (("view.py", f"items.append({item!r})"),
                       ("edit.py", f"items.remove([i for i in items if {ONLY_IMAGE!r} in json.dumps(i)][-1])")):
        (tmp_path / name).write_text(
            f"import json\npath = {str(c.dir / 'transcript.json')!r}\n"
            f"items = json.load(open(path, encoding='utf-8'))['items']\n{edit}\n"
            "json.dump({'items': items}, open(path, 'w', encoding='utf-8'))\n", encoding="utf-8")
    before = []
    for n, message in enumerate(SENT):
        before.append(copy.deepcopy(c.agent.items))
        say_to(c, message, [("picture.png", PNG)] if n in ATTACHED else None)
    yield c, before
    if provider != "copilot":
        srv.close()


def say_to(c, message, images=None):
    c.send(message, images)
    c.worker.join(30)
    assert c.agent.meta["status"] == "idle", c.agent.meta


def viewed(item):
    return imagefiles.PREFIX in json.dumps(item)


@pytest.mark.parametrize("old", [False, True], ids=["saved", "from a request"])
def test_a_rewind_restores_the_images(conversation, old):
    c, before = conversation
    if old:
        forget_saved(c)
    done = c.rewind(3, "conversation")
    assert done["text"] == ONLY_IMAGE and not done["warning"]
    assert c.agent.items == before[3] and sum(map(viewed, before[3])) == 1
    say_to(c, "and now?", [("picture.png", PNG)])     # what was restored can be sent
    c.rewind(1, "conversation")
    assert c.agent.items == before[1]


@pytest.mark.parametrize("branch", [False, True])
@pytest.mark.parametrize("old", [False, True], ids=["saved", "from a request"])
def test_an_image_taken_out_by_hand_does_not_come_back(conversation, tmp_path, old, branch):
    c, before = conversation
    if old:
        forget_saved(c)
    kept = [i for i in c.agent.items if not viewed(i)]
    (c.dir / "transcript.json").write_text(json.dumps({"items": kept}), encoding="utf-8")
    c.agent.load_transcript_if_edited(when="between turns")
    c.agent.save_transcript()
    if branch:
        c = Controller(session.fork(c.dir), tmp_path)
    assert not c.rewind(3, "conversation")["warning"]
    assert c.agent.items == [i for i in before[3] if not viewed(i)]
