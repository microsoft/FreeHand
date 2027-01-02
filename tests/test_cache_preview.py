"""A draft is a what-if, not an edit, model call or change to recorded usage."""
import io
import json

import pytest

from fakes import FakeResponses, call, developer_texts, say
from freehand import cli, control, session
from freehand.runtime import agent, cache_preview, compaction, providers


PRICES = {"input": 1e-6, "cached_input": 1e-7}
CFG = {"model": "test-model", "provider": providers.RESPONSES, "pricing_per_token": PRICES}
ITEMS = [{"content": str(i) * 4000} for i in range(10)]


def preview(draft, *, cfg=CFG, tokens=200_000, items=ITEMS, **meta):
    return cache_preview.estimate(cfg, {"last_context_tokens": tokens, **meta}, items, draft, agent.token_rates)


def test_removing_the_same_amount_at_the_front_or_back_has_different_payback():
    front, back = preview(ITEMS[1:]), preview(ITEMS[:-1])
    assert front["tokens_after"] == back["tokens_after"] == 180_000
    assert front["prefix_tokens"] == back["uncached_tokens"] == 0
    assert back["prefix_tokens"] == front["uncached_tokens"] == 180_000
    assert front["cost"] == {"keep_usd": 0.02, "edit_usd": 0.18, "savings_usd": -0.16,
                             "savings_pct": -800, "additional_calls": 80}
    assert back["cost"]["additional_calls"] == 0 and back["cost"]["savings_pct"] == 10
    # Later matching items aren't reusable, even when the changed entry has the same size.
    middle = preview(ITEMS[:2] + [ITEMS[0]] + ITEMS[3:])
    assert middle["prefix_tokens"] == 40_000 and middle["cost"]["additional_calls"] is None
    assert preview(ITEMS + [ITEMS[0]])["cost"]["additional_calls"] is None


def test_long_rate_recomputed_and_unknown_prices_not_treated_as_free():
    prices = {**PRICES, "long_above": 180_000, "long": {"input": 2e-6, "cached_input": 2e-7}}
    cost = preview(ITEMS[:-1], cfg={**CFG, "pricing_per_token": prices})["cost"]
    assert cost["keep_usd"] == 0.04 and cost["edit_usd"] == 0.018
    for rates in ({"input": 1e-6}, {**PRICES, "cached_input": None}, {**PRICES, "input": "nan"}, None):
        assert preview(ITEMS, cfg={**CFG, "pricing_per_token": rates})["cost"] is None
    free = preview(ITEMS[1:], cfg={**CFG, "pricing_per_token": {**PRICES, "cached_input": 0}})
    assert free["cost"]["savings_pct"] is None and free["cost"]["additional_calls"] is None
    claude = {**CFG, "provider": providers.ANTHROPIC, "pricing_per_token": {**PRICES, "cache_write": 1.25e-6}}
    assert preview(ITEMS[1:], cfg=claude)["cost"]["edit_usd"] == 0.225


def test_prefix_matches_responses_filter_and_partial_tool_result():
    message = {"type": "message", "role": "user", "content": "task"}
    output = {"type": "function_call_output", "call_id": "c", "output": "abcd" * 10_000}
    raw = [{**message, "id": "m"}, {"type": "reasoning"}, {"type": "clock_call"}, output]
    same = preview([message, output], items=raw)
    assert same["uncached_tokens"] == 0 and same["tokens_after"] == same["tokens_before"]
    half = preview([message, {**output, "output": "abcd" * 5000 + "new"}], items=raw)
    assert half["prefix_tokens"] == pytest.approx(100_000, rel=0.01)
    assert 0 < half["uncached_tokens"] < 300
    part = {"type": "input_text", "text": "abcd" * 10_000}
    shortened = {**part, "text": part["text"][:20_000]}
    partial = preview([{**message, "content": [shortened]}], items=[{**message, "content": [part]}])
    assert partial["prefix_tokens"] == pytest.approx(100_000, rel=0.01)
    assert 0 <= partial["uncached_tokens"] < 300
    image = {"type": "input_image", "image_url": "data:image/png;base64," + "a" * 2_000_000}
    assert preview([image], items=[output])["tokens_after"] < 30_000


def test_fixed_prefix_and_unsent_tail_are_distinct():
    meta = {"last_context_tokens": 11_000, "cache_baseline": {**CFG, "items": 10, "fixed": 1000}}
    tail = [{"content": "x" * 4000}]
    for draft in (ITEMS[1:], ITEMS[1:] + tail):
        result = cache_preview.estimate(CFG, meta, ITEMS + tail, draft, agent.token_rates, mid_turn=True)
        assert result["tokens_before"] == 12_000 and result["tokens_after"] == 11_000
        assert result["prefix_tokens"] == 1000 and result["uncached_tokens"] == 10_000
        assert result["uncached_before"] == 1000
        assert result["cost"]["keep_usd"] == 0.0021  # 11K warm and 1K new
    assert preview(ITEMS, tokens=0) is None
    assert preview(ITEMS, transcript_edit_pending=True) is None
    assert preview(ITEMS, cache_baseline={"model": "old"}) is None
    assert preview(ITEMS, cfg={**CFG, "provider": providers.COPILOT}) is None


def test_preview_live_session_then_apply_and_replay_the_same_estimate(tmp_path, monkeypatch, capsys):
    server = FakeResponses([[say("answer")]])
    try:
        d = session.create(tmp_path, interactive=True, overrides={**CFG, "api_base": server.url})
        a = agent.Agent(d)
        a.start()
        assert a.submit("local input " * 1000) == ("replied", "answer")
        assert "context-preview FILE" in server.requests[0]["instructions"]
        original = (d / "transcript.json").read_bytes()
        draft = tmp_path / "draft.json"
        draft.write_text(json.dumps({"items": [{"role": "user", "content": "short" * 100}]}))
        state = d / ".state" / "meta.json"
        usage = state.read_bytes()
        monkeypatch.setenv("FREEHAND_SESSION", str(d))
        with a._session_lock():
            assert cli.main(["context-preview", str(draft), "--json"]) == 0
            expected = json.loads(capsys.readouterr().out)
            assert 0 < expected["prefix_tokens"] < expected["tokens_after"] < expected["tokens_before"]
            monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(json.loads(draft.read_bytes())["items"])))
            assert cli.main(["context-preview", "-", "--session", d.name]) == 0
            out = capsys.readouterr().out
            assert "Matching prefix:" in out and "Break-even:" in out and "local input" not in out
        assert state.read_bytes() == usage and (d / "transcript.json").read_bytes() == original
        assert len(server.requests) == 1
    finally:
        server.close()
    seen = []
    a.observer = lambda kind, data: seen.append(data) if kind == "transcript_edit" else None
    (d / "transcript.json").write_bytes(draft.read_bytes())
    a.load_transcript_if_edited(when="between turns")
    assert seen[0]["cache_preview"] == expected
    event = next(e for e in control.history(d) if e["type"] == "context_edit")
    assert event == control.edit_event(seen[0], True)
    assert "matching prefix" in event["note"] and "next input cost" in event["note"]


def test_missing_session_and_invalid_draft_are_rejected(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("FREEHAND_SESSION", raising=False)
    assert cli.main(["context-preview", "-"]) != 0
    assert "--session ID" in capsys.readouterr().err
    d = session.create(tmp_path, interactive=True)
    a = agent.Agent(d)
    a.save_transcript()
    a.save_meta()
    for text in ('["private draft"]', '{"items": {}}', 'not json', '[]'):
        monkeypatch.setattr("sys.stdin", io.StringIO(text))
        assert cli.main(["context-preview", "-", "--session", d.name]) != 0
        captured = capsys.readouterr()
        assert captured.err and "private draft" not in captured.err and not captured.out


@pytest.mark.parametrize("provider", [providers.RESPONSES, providers.CHAT, providers.ANTHROPIC])
def test_preview_checks_both_halves_of_parallel_calls_but_allows_the_active_batch(provider):
    cfg = {**CFG, "provider": provider}
    batch = [call("bash", 1), call("bash", 2)]
    if provider == providers.CHAT:
        batch = [{"role": "assistant", "tool_calls": [{"id": c["call_id"]} for c in batch]}]
    elif provider == providers.ANTHROPIC:
        blocks = [{"type": "tool_use", "id": c["call_id"]} for c in batch]
        batch = [{"role": "assistant", "content": blocks}]
    results = [providers.get(provider).tool_result(f"call_bash_{i}", "private") for i in (2, 1)]
    original = ITEMS + batch + results
    meta = {"last_context_tokens": 1000, "status": "running", "cache_baseline": {**cfg, "items": len(original)}}
    for draft in (ITEMS + batch + results[:1], ITEMS + results, ITEMS + results + batch, original + results):
        with pytest.raises(compaction.ToolPairError, match="remove both"):
            cache_preview.preview(cfg, meta, original, draft, agent.token_rates)
    for draft in (ITEMS, original):
        assert cache_preview.preview(cfg, meta, original, draft, agent.token_rates)
    # A running command cannot have its own result on disk yet. The runtime keeps the whole batch even if omitted.
    meta["cache_baseline"]["items"] = len(ITEMS)
    current = original[:-1]
    for draft in (ITEMS, current):
        previewed = cache_preview.preview(cfg, meta, current, draft, agent.token_rates)
        assert previewed["tokens_before"] == previewed["tokens_after"]
    # Reusing that same draft after the command completed must not silently pass.
    meta["cache_baseline"]["items"] = len(original)
    with pytest.raises(compaction.ToolPairError, match="no matching result"):
        cache_preview.preview(cfg, meta, original, current, agent.token_rates)


def test_broken_draft_is_rejected_by_cli_and_skipping_preview_cannot_send_it(tmp_path, monkeypatch, capsys):
    server = FakeResponses([
        [call("bash", 1, command="original")],
        [call("bash", 2, command="edit"), call("bash", 3, command="next")],
        [say("ok")],
    ])
    try:
        d = session.create(tmp_path, interactive=True, overrides={**CFG, "api_base": server.url})
        a = agent.Agent(d)
        a.start()
        monkeypatch.setenv("FREEHAND_SESSION", str(d))
        path = d / "transcript.json"
        ran = []
        checks = []

        def bash(args, k):
            ran.append(args["command"])
            if args["command"] == "edit":
                original = path.read_bytes()
                items = json.loads(original)["items"]
                bad = [it for it in items if it.get("type") != "function_call_output"]
                draft = tmp_path / "draft.json"
                draft.write_text(json.dumps(bad))
                for flags in ([], ["--json"]):
                    status = cli.main(["context-preview", str(draft), *flags])
                    checks.append((status, capsys.readouterr(), path.read_bytes() == original))
                path.write_bytes(draft.read_bytes())  # Skip preview and try the same invalid edit anyway.
            return "private result"

        a.tool_bash = bash
        assert a.submit("keep this request") == ("replied", "ok")
    finally:
        server.close()
    assert len(checks) == 2
    for status, captured, unchanged in checks:
        assert status != 0 and not captured.out and unchanged
        assert "items[" in captured.err and "no matching result" in captured.err and "remove both" in captured.err
        assert "private" not in captured.err
    assert ran == ["original", "edit", "next"] and len(server.requests) == 3
    sent = server.requests[-1]["input"]
    assert any("no matching result" in text for text in developer_texts(sent))
    for n in (1, 2, 3):
        pair = [item["type"] for item in sent if item.get("call_id") == f"call_bash_{n}"]
        assert pair == ["function_call", "function_call_output"]
    assert a.meta["transcript_edits"] == 0 and not a.edited_pending


def test_second_edit_after_a_trim_keeps_the_live_tool_batch(tmp_path):
    a = agent.Agent(tmp_path / "session")
    a.start()
    a.items = [a.provider.user([{"type": "input_text", "text": f"old {i}"}]) for i in range(10)]
    steps = iter([[call("bash", 1, command="trim"), call("bash", 2, command="image")], [say("done")]])
    a.call_model = lambda: {"status": "completed", "output": next(steps), "usage": {"input_tokens": 1000}}
    path = a.h / "transcript.json"
    image = a.provider.user([{"type": "input_image", "image_url": "data:image/png;base64,AAAA"}])

    def edit(args, k):
        items = json.loads(path.read_bytes())["items"]
        path.write_text(json.dumps(items[:1] if k == 1 else items + [image]))
        return args["command"]

    a.tool_bash = edit
    assert a.submit("go") == ("replied", "done")
    assert a.meta["transcript_edits"] == 2 and a.items[5] == image
    assert [i.get("call_id") for i in a.items[1:5]] == ["call_bash_1", "call_bash_2"] * 2
    assert [i.get("output") for i in a.items[3:5]] == ["trim", "image"]


@pytest.mark.parametrize("send", [False, "auto", True])
def test_chat_preview_only_prices_reasoning_that_reaches_the_wire(tmp_path, send):
    a = agent.Agent(tmp_path / "session")
    a.cfg.update(CFG, provider=providers.CHAT, send_reasoning=send)
    a.provider = providers.Chat()
    reply = {"role": "assistant", "content": "answer"}
    a.items = [{"role": "user", "content": "start"}, {**reply, "reasoning_content": "think" * 2000},
               {"role": "user", "content": "work" * 1000}]
    wire = a.provider.body(a)["messages"]
    draft = [a.items[0], reply, a.items[2]]
    result = preview(draft, items=a.items, cfg=a.cfg)
    a.items = draft
    assert (wire == a.provider.body(a)["messages"]) == (send is not True)
    if send is True:
        assert result["uncached_tokens"] > 0 and result["tokens_after"] < result["tokens_before"]
    else:
        assert result["tokens_before"] == result["tokens_after"] == result["prefix_tokens"]
        assert result["cost"]["savings_usd"] == 0


@pytest.mark.parametrize("provider", [providers.CHAT, providers.ANTHROPIC])
def test_tool_results_must_immediately_follow_their_batch(tmp_path, provider):
    a = agent.Agent(tmp_path / "session")
    a.cfg.update(CFG, provider=provider)
    a.provider = providers.get(provider)
    calls = {"role": "assistant", "tool_calls": [{"id": "a"}, {"id": "b"}]}
    if provider == providers.ANTHROPIC:
        calls = {"role": "assistant", "content": [{"type": "tool_use", "id": k} for k in ("a", "b")]}
    first, second = [a.provider.tool_result(k, "ok") for k in ("b", "a")]
    note = a.provider.user([{"type": "input_text", "text": "new summary"}])
    a.items = [calls, first, second, note]
    a.meta["last_context_tokens"] = 1000
    a.save_transcript()
    assert cache_preview.preview(a.cfg, a.meta, a.items, a.items, agent.token_rates)
    for draft in ([calls, note, first, second], [calls, first, note, second]):
        with pytest.raises(compaction.ToolPairError, match="immediately"):
            cache_preview.preview(a.cfg, a.meta, a.items, draft, agent.token_rates)
        (a.h / "transcript.json").write_text(json.dumps(draft))
        a.load_transcript_if_edited(when="between turns")
        assert a.items == [calls, first, second, note] and not a.edited_pending


def test_removed_input_reasoning_does_not_make_new_output_warm(tmp_path):
    a = agent.Agent(tmp_path / "session")
    a.start()
    a.items = [{"type": "reasoning", "id": "old", "encrypted_content": "enc"}]
    a.call_model = lambda: {"status": "completed", "output": [say("result " * 2000)],
                            "input_transformations": [{"type": "reasoning", "action": "removed", "id": "old"}],
                            "usage": {"input_tokens": 1000}}
    assert a.submit("work")[0] == "replied"
    meta = json.loads((a.state_dir / "meta.json").read_bytes())
    assert a.items[0]["role"] == "user" and a.items[1]["role"] == "assistant"
    result = cache_preview.preview(a.cfg, meta, a.items, a.items[:1], agent.token_rates)
    assert result["tokens_after"] == result["prefix_tokens"] == 1000
    assert result["uncached_before"] > 1000


def test_catalog_distinguishes_unknown_and_zero_cache_rates():
    costs = {"input": 2, "output": 4}
    for read in ({}, {"cache_read": 0}):
        rates = session._catalog_price({**costs, **read})
        result = preview(ITEMS, cfg={**CFG, "pricing_per_token": rates})
        if read:
            assert result["cost"]["keep_usd"] == 0
        else:
            assert result["cost"] is None


def test_idle_shell_output_is_a_saved_checkpoint_not_an_external_edit(tmp_path, monkeypatch, capsys):
    a = agent.Agent(tmp_path / "session")
    a.start()
    a.call_model = lambda: {"status": "completed", "output": [say("ready")], "usage": {"input_tokens": 1000}}
    assert a.submit("start") == ("replied", "ready")
    a.add_user_context("$ echo hello\nhello")
    monkeypatch.setenv("FREEHAND_SESSION", str(a.h))
    path = a.h / "transcript.json"
    assert cli.main(["context-preview", str(path), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["uncached_before"] > 0
    path.write_text("[]")
    assert cli.main(["context-preview", str(path), "--json"]) != 0
    assert "transcript changed" in capsys.readouterr().err


@pytest.mark.parametrize("provider", [providers.CHAT, providers.ANTHROPIC])
@pytest.mark.parametrize("interrupt", [False, True])
def test_a_live_parallel_batch_finishes_before_the_note_added_by_its_first_command(tmp_path, provider, interrupt):
    a = agent.Agent(tmp_path / "session")
    a.start()
    a.cfg.update(CFG, provider=provider)
    a.provider = providers.get(provider)
    note = a.provider.user([{"type": "input_text", "text": "added by the first command"}])
    if provider == providers.CHAT:
        batch = {"role": "assistant", "tool_calls": [
            {"id": k, "function": {"name": "bash", "arguments": json.dumps({"command": k})}} for k in "ab"]}
        steps = iter([batch, {"role": "assistant", "content": "ok"}])
    else:
        batch = [{"type": "tool_use", "name": "bash", "id": k, "input": {"command": k}} for k in "ab"]
        steps = iter([batch, [{"type": "text", "text": "ok"}]])
    a.call_model = lambda: {"output": next(steps), "status": "completed", "usage": {"input_tokens": 1000}}

    def edit(args, k):
        if k == 1:
            (a.h / "transcript.json").write_text(json.dumps(a.items + [note]))
        elif interrupt:
            raise agent.Cancelled()
        return args["command"]

    a.tool_bash = edit
    if interrupt:
        with pytest.raises(agent.Cancelled):
            a.submit("go")
        tail = json.loads((a.state_dir / "meta.json").read_bytes())["transcript_edit_tail"]
        assert not a.provider.open_calls(tail)
    else:
        assert a.submit("go") == ("replied", "ok")
    second = "[interrupted by the user before this finished]" if interrupt else "b"
    assert a.items[2:5] == [a.provider.tool_result("a", "a"), a.provider.tool_result("b", second), note]


@pytest.mark.parametrize("gap", ["empty", "text", "between"])
def test_claude_checks_the_order_of_sendable_result_blocks(gap):
    cfg = {**CFG, "provider": providers.ANTHROPIC}
    calls = {"role": "assistant", "content": [{"type": "tool_use", "id": k} for k in "ab"]}
    a, b = [providers.Anthropic().tool_result(k, "ok")["content"][0] for k in "ab"]
    note = {"type": "text", "text": "summary"}
    before = [calls, {"role": "user", "content": [a, b, note]}]
    meta = {"last_context_tokens": 1000}
    if gap == "empty":
        draft = [calls, {"role": "user", "content": [{"type": "text", "text": ""}]}, before[1]]
        assert cache_preview.preview(cfg, meta, before, draft, agent.token_rates)["uncached_tokens"] == 0
    else:
        blocks = [note, a, b] if gap == "text" else [a, note, b]
        draft = [calls, {"role": "user", "content": blocks}]
        with pytest.raises(compaction.ToolPairError, match="items.*1.*immediately"):
            cache_preview.preview(cfg, meta, before, draft, agent.token_rates)
