"""Mid-turn steering over the Responses API's WebSocket mode, against a scripted fake service."""
from __future__ import annotations

import io
import json
import threading

from rich.console import Console

from fake_ws import FakeResponsesWS
from fakes import call, load_runtime, make_session, say, transcript
from freehand import tui
from freehand.ui import Renderer


def steerable_agent(tmp_path, url, **config):
    h = make_session(tmp_path, url, mid_turn_steering=True, **config)
    agent = load_runtime(h).Agent(h)
    agent.start()
    agent.steerable = True
    return h, agent


def run_and_steer(agent, srv, text, message):
    def steer():
        srv.holding.wait(10)
        agent.queue_message(message)
    threading.Thread(target=steer, daemon=True).start()
    return agent.submit(text)


def test_a_message_sent_while_the_model_writes_steers_the_running_response(tmp_path):
    srv = FakeResponsesWS([{"output": [say("Half a poem.")], "hold": True, "continue": [say("Steered.")]}])
    try:
        h, agent = steerable_agent(tmp_path, srv.url)
        status, reply = run_and_steer(agent, srv, "write a poem", "stop, say steered")
    finally:
        srv.close()
    assert status == "replied" and reply.endswith("Steered.")
    assert len(srv.creates) == 1 and srv.steers[0]["previous_response_id"] == "resp1"
    assert srv.steers[0]["input"] == "stop, say steered" and "stream" not in srv.creates[0]
    kinds = [(i.get("type"), i.get("role")) for i in transcript(h)
             if i.get("type") == "message" and i.get("role") != "developer"]
    assert kinds[-3:] == [("message", "assistant"), ("message", "user"), ("message", "assistant")]
    assert agent.take_inbox() == [] and agent.meta["model_calls"] == 2
    journal = [json.loads(line) for line in (h / "log" / "journal.jsonl").read_text().splitlines()]
    assert any(e["kind"] == "user" and e.get("steered") and e["text"] == "stop, say steered" for e in journal)


def test_terminal_shows_the_steer_once_between_the_two_streamed_replies(tmp_path):
    srv = FakeResponsesWS([{"output": [say("First reply.")], "hold": True, "continue": [say("New reply.")]}])
    try:
        _, agent = steerable_agent(tmp_path, srv.url)
        screen = io.StringIO()
        agent.observer = Renderer(Console(file=screen, width=80), live=True, draw_spinner=False)
        status, _ = run_and_steer(agent, srv, "start", "change direction")
    finally:
        srv.close()
    assert status == "replied"
    output = screen.getvalue()
    assert output.count("change direction") == 1
    assert output.index("First reply.") < output.index("change direction") < output.index("New reply.")


def test_a_dropped_continuation_rolls_back_the_steer_then_delivers_it_once(tmp_path):
    srv = FakeResponsesWS([
        {"output": [say("First reply.")], "hold": True, "continue": [say("Cut short.")], "drop_continuation": True},
        [call("bash", 1, command="echo ready")],
        [say("Final reply.")],
    ])
    log = tui.ScreenLog()
    console = Console(file=log, width=80, color_system=None)
    renderer = Renderer(console, live=True, draw_spinner=False)
    renderer.logc = tui.LogConsole(console, log)
    screen = io.StringIO()
    plain = Renderer(Console(file=screen, width=80), live=True, draw_spinner=False)
    retries = []

    def observe(kind, data):
        if kind == "retry":
            retries.append("\n".join(log.lines))
        renderer(kind, data)
        plain(kind, data)

    try:
        h, agent = steerable_agent(tmp_path, srv.url, stream_max_retries=1)
        agent.observer = observe
        status, reply = run_and_steer(agent, srv, "start", "change direction")
    finally:
        srv.close()
    assert status == "replied" and reply == "Final reply."
    assert len(retries) == 1 and "change direction" in retries[0] and "Cut short." in retries[0]
    # The retry repeats the original request. The queued steer goes into the call after the tool result.
    assert len(srv.creates) == 3 and len(srv.steers) == 1
    steer = agent.provider.user([{"type": "input_text", "text": "change direction"}])
    assert steer not in srv.creates[1]["input"]
    assert srv.creates[2]["input"].count(steer) == 1
    assert transcript(h).count(steer) == 1 and agent.take_inbox() == []
    shown = "\n".join(log.lines)
    assert "Cut short." not in shown and shown.count("change direction") == 1
    assert shown.index("change direction") < shown.index("Final reply.")
    output = screen.getvalue()
    assert output.count("change direction") == 1
    assert output.index("change direction") < output.index("Cut short.") < output.index("Final reply.")


def test_a_message_steered_at_a_tool_call_waits_for_the_next_call(tmp_path):
    srv = FakeResponsesWS([{"output": [call("bash", 1, command="echo hi")], "hold": True, "continue": None},
                           [say("Done, and noted.")]])
    try:
        h, agent = steerable_agent(tmp_path, srv.url)
        status, reply = run_and_steer(agent, srv, "run it", "also note this")
    finally:
        srv.close()
    assert status == "replied" and reply == "Done, and noted."
    second = json.dumps(srv.creates[1]["input"])
    assert "also note this" in second and second.index("function_call_output") < second.index("also note this")
    assert agent.take_inbox() == []


def test_a_service_without_websocket_mode_is_used_over_http(tmp_path):
    srv = FakeResponsesWS([[say("Over HTTP.")], [say("Still HTTP.")]], refuse=404)
    try:
        h, agent = steerable_agent(tmp_path, srv.url)
        assert agent.submit("hi") == ("replied", "Over HTTP.")
        assert agent.submit("again") == ("replied", "Still HTTP.")
    finally:
        srv.close()
    assert len(srv.http) == 2 and agent._ws_off


def test_steering_is_on_by_default_only_for_gpt_6_at_openai_and_an_interface(tmp_path):
    from freehand.runtime import providers
    h = make_session(tmp_path, "https://api.openai.com/v1", model="gpt-6.1-sol")
    agent = load_runtime(h).Agent(h)
    agent.start()
    r = providers.Responses()
    assert not r.steerable(agent)                                   # headless and benchmark runs: plain HTTP
    agent.steerable = True
    assert r.steerable(agent)
    agent.cfg["model"] = "gpt-5.6"
    assert not r.steerable(agent)                                   # the API steers the GPT-6 family only
    agent.cfg.update(model="gpt-6.1-sol", api_base="http://localhost:4000/v1")
    assert not r.steerable(agent)                                   # a gateway: unless mid_turn_steering is true
    agent.cfg["mid_turn_steering"] = True
    assert r.steerable(agent)


def test_image_messages_wait_whole_and_later_text_does_not_overtake_them(tmp_path):
    from freehand.runtime.agent import image_part

    h = make_session(tmp_path, "http://unused.invalid/v1")
    agent = load_runtime(h).Agent(h)
    agent.start()
    sent = []
    agent._steer = sent.append
    image = image_part(b"\x89PNG\r\n\x1a\nqueued")
    agent.queue_message("same")
    agent.queue_message("same", [image])
    agent.steered(["same"])
    agent.queue_message("after the screenshot")
    assert sent == ["same"]
    assert agent.take_pending() == [("same", [image]), ("after the screenshot", [])]
    agent.queue_message("withdraw", [image])
    assert agent.unqueue("withdraw")  # an image was never handed to the live transport
    assert agent.take_pending() == []
