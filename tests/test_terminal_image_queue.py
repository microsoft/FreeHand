"""The terminal must not turn an image follow-up into just its placeholder."""
import threading

import pytest
from fakes import FakeResponses, call, say
from repl_driver import Driver, wait_until

from freehand import export, session
from freehand.runtime.agent import image_part

PNG = b"\x89PNG\r\n\x1a\nqueued"


@pytest.mark.parametrize("during_last_step", [True, False])
def test_queued_image_arrives_once_with_its_message(tmp_path, during_last_step):
    started, release = threading.Event(), threading.Event()

    def hold(body):
        started.set()
        release.wait(10)
        return [say("first reply")] if during_last_step else [call("bash", 1, command="echo test")]

    srv = FakeResponses([hold, [say("noted")]])
    session.save_setting("api_base", srv.url)
    d = session.create(tmp_path, interactive=True)
    drv = Driver(d, tmp_path)
    try:
        drv.send("first\r")
        assert started.wait(10)
        text = "compare " + drv.app.add_image(PNG, "clipboard")
        drv.send(text + "\r")
        wait_until(lambda: drv.app.queued == [text], timeout=3)
        drv.send("\x1b[A")  # Withdraw with Up and send the same clipboard image again.
        wait_until(lambda: not drv.app.queued and drv.app.prompt.buffer.text == text, timeout=3)
        assert not export.stored_images(d)
        drv.send("\r")
        wait_until(lambda: drv.app.queued == [text], timeout=3)
        release.set()
        drv.wait_idle()
        assert len(srv.requests) == 2 and not drv.app.queued
        users = [item for item in srv.requests[1]["input"] if item.get("role") == "user"]
        assert users[-1]["content"] == [{"type": "input_text", "text": text}, image_part(PNG)]
        assert [path.read_bytes() for path in export.stored_images(d)] == [PNG]
        assert "Images go with a new message" not in drv.out
    finally:
        release.set()
        srv.close()
        drv.quit()
