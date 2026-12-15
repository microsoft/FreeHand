"""Opt-in cache policy, including real shell output and offline Responses requests."""

from __future__ import annotations

import copy
import os
import subprocess
import sys
import uuid
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
from freehand import mcp, session
from freehand.runtime import agent, providers, calltrace, compaction, preview, cache_policy as policy


def message(text, role="user"):
    return {
        "type": "message",
        "role": role,
        "content": [{"type": "input_text" if role == "user" else "output_text", "text": text}],
    }


def pair(i, result):
    return [
        {
            "type": "function_call",
            "call_id": f"c{i}",
            "id": f"f{i}",
            "arguments": '{"command":"true"}',
            "name": "bash",
        },
        {"type": "function_call_output", "call_id": f"c{i}", "output": result},
    ]


def mock_reply(text="ok", n=1234):
    return dict(
        status="completed",
        output=[message(text, "assistant")],
        usage={
            "input_tokens": n,
            "input_tokens_details": {"cached_tokens": 1000, "cache_write_tokens": 17},
            "output_tokens": 7,
            "total_tokens": n + 7,
        },
    )


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name) / "agent"
        self.d.mkdir()
        self.cfg = dict(
            model="gpt-6.3-astra",
            reasoning_effort="max",
            provider="openai-responses",
            context_window=272000,
            cache_optimization=True,
            workdir=str(self.d),
        )
        self.a = self.make()

    def make(self, **options):
        (self.d / "config.json").write_text(json.dumps(dict(self.cfg, **options)))
        (self.d / "prompt.md").write_text(session.PROMPT.read_text() + session.INTERACTIVE_NOTE)
        a = agent.Agent(self.d)
        a.log_to_stderr = False
        a.start()
        a.credentials = lambda force_refresh=False: (None, "chatgpt")
        return a

    def test_stable_and_immutable(self):
        a = self.a
        a.items = [message("task"), *pair(1, "abc")]
        a.save_transcript()
        first = a.provider.body(a, True)
        a.items.append(message("next"))
        a.save_transcript()
        second = a.provider.body(a, True)
        self.assertEqual(first["input"], second["input"][:-1])
        self.assertEqual(
            {k: v for k, v in first.items() if k != "input"}, {k: v for k, v in second.items() if k != "input"}
        )
        self.assertEqual(a.items[1]["id"], "f1")
        self.assertEqual(first["input"][2]["call_id"], "c1")
        self.assertNotIn("id", first["input"][2])
        self.assertEqual(first["input"][3], a.items[2])
        self.assertIs(first["input"][2], second["input"][2])
        with self.assertRaises(TypeError):
            a.items[0]["content"][0]["text"] = "mutated"
        with self.assertRaises(TypeError):
            a.items[0]["content"].pop()
        with self.assertRaises(TypeError):
            first["tools"][0]["name"] = "mutated"
        self.assertEqual(first["prompt_cache_key"], a.meta["session_id"])
        self.assertFalse(first["store"])
        self.assertTrue(first["stream"])
        self.assertTrue(
            {"previous_response_id", "conversation", "prompt_cache_retention", "max_output_tokens"}.isdisjoint(first)
        )

    def test_stateless_reasoning(self):
        a = self.a
        a.items = [
            dict(type="reasoning", id="rx", summary=[]),
            dict(type="reasoning", encrypted_content="opaque", id="ry", summary=[]),
        ]
        a.save_transcript()
        body = a.provider.body(a, True)
        self.assertEqual(len(body["input"]), 2)
        self.assertEqual(body["input"][-1]["encrypted_content"], "opaque")
        self.assertEqual(a.items[0]["id"], "rx")

    def test_no_rewrite_and_resume(self):
        a = self.a
        a.items = [message("pinned"), *pair(1, "do not delete")]
        a.save_transcript()
        a.save_meta()
        p = self.d / "transcript.json"
        p.write_text('{"items":[]}')
        a.load_transcript_if_edited("mid-turn")
        self.assertEqual(len(a.items), 3)
        a.save_transcript()
        a.save_meta()
        key = a.meta["session_id"]
        b = self.make()
        self.assertEqual(b.meta["session_id"], key)
        self.assertEqual(a.prompt, b.prompt)
        self.assertEqual(b.items, a.items)
        self.assertEqual(len(list(calltrace.history_versions(a.trace.dir))), 1)
        self.assertIn("append-only", a.prompt)
        self.assertNotIn(str(self.d), a.prompt)

    def test_external_edit_gets_own_branch(self):
        a = self.a
        a.items = [message("original"), *pair(1, "retained")]
        a.save_transcript()
        (self.d / "transcript.json").write_text(json.dumps({"items": [message("user edited")]}))
        a.load_transcript_if_edited("between turns")
        a.save_transcript()
        history = list(calltrace.history_versions(a.trace.dir))
        self.assertEqual(len(history), 2)
        self.assertEqual(history[0][1]["id"], "f1")
        self.assertEqual(history[0][2]["output"], "retained")
        self.assertEqual(list(history[1]), a.items)

    def test_append_images_and_recovery(self):
        a = self.a
        a.items = [message("initial")]
        a.save_transcript()
        image = message("image")
        image["content"].append(dict(type="input_image", image_url="data:image/png;base64,AA=="))
        (self.d / "transcript.json").write_text(json.dumps({"items": a.items + [image]}))
        a.items.extend(pair(1, "result"))
        a.load_transcript_if_edited("mid-turn")
        a.save_transcript()
        self.assertEqual(a.items[-1]["call_id"], "c1")
        self.assertEqual(a.provider.strip_images(a.items), 1)
        a.save_transcript()
        versions = list(calltrace.history_versions(a.trace.dir))
        self.assertEqual(versions[-2][1]["content"][-1]["type"], "input_image")
        self.assertEqual(a.items[1]["content"][-1]["type"], "input_text")

    def test_mcp(self):
        t = [
            dict(name="z", description="line\n2", inputSchema={"z": 2, "a": 1}),
            dict(name="a", description="verbatim"),
        ]
        self.assertEqual(mcp.ordered_tools(t), mcp.ordered_tools(list(reversed(t))))
        self.assertEqual(mcp.ordered_tools(t)[1]["description"], "line\n2")
        self.assertEqual(json.loads(mcp.result_text({"structuredContent": {"a": [2, 1]}})), {"a": [2, 1]})
        with (
            patch.object(session, "user_file", return_value=None),
            patch.object(session, "skills", return_value=[]),
            patch.object(session, "environment", return_value="date today"),
        ):
            text = session.context_block(self.d, project=False, mcp_names=["z", "a", "z"], cache_optimized=True)
            self.assertEqual(text.count("<mcp_servers>"), 1)
            self.assertLess(text.index("<mcp_servers>"), text.index("<environment>"))
            self.assertNotIn("inputSchema", text)

    def test_cli_schema_order(self):
        import argparse, io, contextlib
        from freehand import cli

        args = argparse.Namespace(action="tools", server="stub", tool=None, json=True, timeout=1)

        class Client:
            def tools(self):
                return [
                    {"name": "z", "inputSchema": {"type": "object", "properties": {"z": {}, "a": {}}}},
                    {"name": "a"},
                ]

        buf = io.StringIO()
        with (
            patch.dict(os.environ, {"FREEHAND_COMPACT_MCP": "1"}),
            patch.object(session, "read_settings", return_value={"mcp_servers": {"stub": {"command": "unused"}}}),
            patch.object(mcp, "open_client", return_value=contextlib.nullcontext(Client())),
            contextlib.redirect_stdout(buf),
        ):
            self.assertEqual(cli.cmd_mcp(args), 0)
        self.assertEqual([t["name"] for t in json.loads(buf.getvalue())], ["a", "z"])
        self.assertIn('"a":{},"z":{}', buf.getvalue())

    def test_duplicate_stdout(self):
        a = self.a
        s = "x" * 1300
        a.items = pair(1, s + "\n[exit 0, 0.2s]")
        self.assertIn("identical to call c1", policy.concise(a, s + "\n", "saved"))
        self.assertEqual(policy.concise(a, s + "y\n", "saved"), s + "y\n")
        self.assertIn("repeated 199", policy.concise(a, "build 55\n" * 200, "saved"))
        self.assertEqual(policy.concise(a, "error", "saved"), "error")

    def test_real_bash_output_references(self):
        a = self.a
        (self.d / "fixture.txt").write_text("data" * 500 + "\n")
        args = {"command": "cat fixture.txt"}
        original = a.tool_bash(args, 1)
        a.items = pair(1, original)
        repeat = a.tool_bash(args, 2)
        self.assertIn("identical", repeat)
        self.assertIn("data" * 500, a.out_path(2).read_text())
        self.assertNotIn("identical", a.tool_bash({"command": "cat fixture.txt; exit 1"}, 3))
        self.assertEqual(a.meta["bash_calls"], 3)

    def test_opt_out_and_explicit_controls(self):
        a = self.make(cache_optimization=False)
        self.assertIn("editable context", a.prompt)
        self.assertTrue(a.cfg["status_line"])
        b = self.make(prompt_cache_key=False, status_line=True, compaction={"enabled": False})
        self.assertNotIn("prompt_cache_key", b.provider.body(b, True))
        self.assertTrue(b.cfg["status_line"])
        self.assertFalse(b.cfg["compaction"]["enabled"])
        (self.d / "prompt.md").write_text("My stable instructions")
        b.load_prompt()
        self.assertEqual(b.prompt, "My stable instructions")

    def test_developer_prefix_and_custom_prompt(self):
        a = self.a
        a.items = [message("task")]
        for _ in range(3):
            body = a.provider.body(a, True)
            self.assertEqual(body["instructions"], "You are a coding agent.")
            self.assertEqual(body["input"][0]["role"], "developer")
            self.assertEqual(body["instructions"] + " " + body["input"][0]["content"][0]["text"], a.prompt)
            self.assertEqual(body["input"][1:], a.items)
        self.assertEqual(a.provider.body(a, False)["input"], a.items)
        self.assertEqual(a.provider.body(a, False)["instructions"], a.prompt)
        custom = session.PROMPT.read_text() + "My special system instruction"
        (self.d / "prompt.md").write_text(custom)
        a.load_prompt()
        self.assertEqual(a.provider.body(a, True)["instructions"], a.prompt)
        self.assertIn("My special system instruction", a.prompt)
        self.assertEqual(a.provider.body(a, True)["input"], a.items)
        self.assertNotIn("append-only", a.prompt)

    def test_summarization_preserves_user_and_pairs(self):
        a = self.make(compaction=dict(enabled=True, threshold_tokens=900, keep_recent_tokens=500, reserve_tokens=1000))
        a.items = [message("keep exactly including instructions")]
        for i in range(12):
            a.items.extend(pair(i, "long result " * 156))
        a.save_transcript()
        original = a.items[:]
        with patch.object(providers, "_post", return_value=mock_reply("summary")):
            self.assertTrue(a.compact_context())
        self.assertEqual(a.items[0], original[0])
        self.assertTrue(compaction.text(a.items[1]["content"]).startswith(compaction.PREFIX))
        self.assertEqual(a.items[-2:], original[-2:])
        self.assertFalse(a.provider.open_calls(a.items))
        self.assertLess(len(a.items), len(original))
        archived = list(calltrace.history_versions(a.trace.dir))
        self.assertEqual(list(archived[0]), original)
        self.assertEqual(list(archived[-1]), a.items)
        self.assertFalse(a.compact_context())
        with patch.object(providers, "_post", return_value=mock_reply()):
            a.submit("next")
        reader = calltrace.Reader(a.trace.dir)
        self.assertEqual(a.meta["model_calls"], len(reader.requests))

    def test_compaction_failure_preserves_history(self):
        a = self.make(compaction=dict(enabled=True, threshold_tokens=500, keep_recent_tokens=24))
        a.items = [message("pinned")] + [message("important " * 200) for _ in range(10)]
        a.save_transcript()
        old = a.items[:]
        with patch.object(providers, "_post", return_value=mock_reply("")) as post:
            self.assertFalse(a.compact_context())
            self.assertFalse(a.compact_context())
            self.assertEqual(post.call_count, 1)
        self.assertEqual(old, a.items)
        self.assertFalse(a._compacting)
        self.assertIsNone(a._summary_request)

    def test_unanswered_calls_do_not_compact(self):
        a = self.a
        a.items = [message("keep"), message("user 2"), *pair(1, "text" * 2000), pair(2, "")[0]]
        self.assertIsNone(policy.prepare_compaction(a, compaction, 5, True))

    def test_checkpoint_accounts_for_appends(self):
        a = self.a
        a.items = [message("first")]
        a.save_transcript()
        a.meta["compaction_usage"] = dict(compaction.usage_checkpoint(a), tokens=3456)
        a.items.append(message("second"))
        self.assertEqual(compaction.context_tokens(a), 3456 + compaction.estimate(a.items[1:]))
        a.items[0] = message("modified")
        self.assertLess(compaction.context_tokens(a), 3456)

    def test_unrelated_transport_left_alone(self):
        a = self.make(provider="openai-chat")
        self.assertTrue(a.cfg["status_line"])
        self.assertIn("editable context", a.prompt)
        a.items = [a.provider.user([{"type": "input_text", "text": "hello"}])]
        a.save_transcript()
        self.assertEqual(type(a.items[0]), dict)
        self.assertFalse(a.trace.history_path.exists())

    def test_partial_repeat_fidelity(self):
        a = self.a
        block = "\n".join(f"line {i} " + "xyz" * 21 for i in range(48))
        old = "start\n" + block + "\nend\n[exit 0, 0.2s]"
        a.items = pair(1, old)
        text = "new leading detail\n" + block + "\nnew trailing detail\n"
        preview = policy.concise(a, text, "saved")
        self.assertIn("48 identical lines from call c1, lines 2-49", preview)
        self.assertIn("new leading detail", preview)
        self.assertIn("new trailing detail", preview)
        self.assertIn("Full output: saved", preview)
        changed = text.replace("line 23 ", "a critical difference ")
        self.assertIn("a critical difference", policy.concise(a, changed, "saved"))
        self.assertEqual(a.items[-1]["output"], old)
        a.items = []
        self.assertEqual(policy.concise(a, text, "saved"), text)

    def test_http_uses_exact_trace_bytes(self):
        a = self.a
        a.items = [message("task")]
        a.save_transcript()
        captured = []

        class Reply:
            headers = {"Content-Type": "application/json"}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                pass

            def read(self):
                return json.dumps(mock_reply()).encode()

        class Client:
            def open(self, req, timeout):
                captured.append(req.data)
                self.timeout = timeout
                return Reply()

        with patch.object(providers, "_abortable_opener", return_value=Client()):
            a._send_once(None, "chatgpt")
        self.assertEqual(captured, [json.dumps(calltrace.Reader(a.trace.dir).body(1)).encode()])
        self.assertIsNone(a.trace.raw_request)

    def test_compaction_summary_never_inherits_framework(self):
        a = self.a
        req = compaction.SummaryRequest(a)
        req.items = [message("summary input")]
        body = a.provider.body(req, True)
        self.assertEqual(body["instructions"], compaction.SYSTEM)
        self.assertEqual(body["input"], req.items)
        self.assertEqual(body["tools"], [])

    def test_status_does_not_reappear_after_resume(self):
        a = self.a
        with patch.object(providers, "_post", return_value=mock_reply()):
            a.submit("hello")
            b = self.make()
            b.submit("again")
        self.assertNotIn("[harness] turn", json.dumps(b.items))
        self.assertFalse(b.notes)
        reader = calltrace.Reader(b.trace.dir)
        self.assertEqual(reader.requests[1]["frame"], reader.requests[2]["frame"])

    def test_global_opt_in_and_explicit_controls(self):
        ordinary = session.create(self.d, interactive=False)
        a = agent.Agent(ordinary)
        a.start()
        self.assertFalse(a.cache_optimized)
        self.assertTrue(a.cfg["status_line"])
        session.write_settings({"cache_optimization": True})
        new = agent.Agent(session.create(self.d, interactive=True))
        new.start()
        self.assertTrue(new.cache_optimized)
        self.assertFalse(new.cfg["status_line"])
        self.assertFalse(compaction.settings(new.cfg)["enabled"])
        self.assertNotIn("append-only", a.prompt)
        a.start()
        self.assertEqual(
            a.prompt,
            session.PROMPT.read_text()
            .replace("{image_part}", a.provider.image_part)
            .replace("{transcript_path}", str(ordinary / "transcript.json")),
        )


    def test_enabling_on_an_old_session_keeps_its_prompt(self):
        a = self.make(cache_optimization=False)
        a.items = [message("original user message")]
        a.save_transcript()
        a.save_meta()
        b = self.make()
        self.assertEqual(b.prompt, a.prompt)
        self.assertEqual(b.items, a.items)
        self.assertTrue(any("Keep prior" in text for text in b.notes))
        b.flush_notes()
        b.save_transcript()
        b.save_meta()
        c = self.make()
        self.assertEqual(c.items, b.items)
        self.assertFalse(c.notes)


class Adaptive(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.file = self.root / "config.json"
        self.file.write_text(
            json.dumps(
                dict(
                    workdir=t.name,
                    provider="openai-responses",
                    model="gpt-6.3-astra",
                    context_window=272000,
                    tool_output_max_chars=16000,
                    cache_optimization=True,
                )
            )
        )
        self.a = agent.Agent(self.root)
        self.a.start()
        self.a.meta["turn"] = 1

    def test_short_tool_descriptions_preserve_contract_and_defaults(self):
        a = self.a
        stock = agent.tool_specs(a.user)
        size = lambda x: len(json.dumps(x, ensure_ascii=False, separators=(",", ":")).encode())
        self.assertLess(size(a.tools), size(stock))
        self.assertIs(a.tools, a.tools)
        lean = json.loads(json.dumps(a.tools))
        for specs in (stock, lean):
            for prop in specs[0]["parameters"]["properties"].values():
                prop.pop("description", None)
        self.assertEqual(lean, stock)
        a.cfg["cache_optimization"] = False
        self.assertEqual(a.tools, agent.tool_specs(a.user))
        a.cfg.update(provider="anthropic", cache_optimization=True)
        self.assertEqual(a.tools, agent.tool_specs(a.user))

    def test_batch_echo_keeps_unicode_body_and_full_log(self):
        label = "read " + "module_" * 24
        body = f"=== [1] {label} ===\nαβ✓\n=== [2] short ===\nsecond\n[21ms · 2 jobs]\n"
        cmd = f"cat <<'END'\n{body}END"
        result = self.a.tool_bash({"command": cmd}, 1)
        self.assertIn("αβ✓\n=== [2] short ===\nsecond", result)
        self.assertNotIn(label, result)
        self.assertIn("freehand output 1:1 START:END", result)
        self.assertTrue(self.a.out_path(1).read_bytes().endswith(body.encode()))
        self.assertEqual(b"".join(preview.output(self.root, "1:1", "1:5")), body.encode())

    def test_batch_echo_keeps_unmatched_labels_and_failures(self):
        label = "read " + "module_" * 24
        x = f"=== [1] {label} ===\nunchanged\n[21ms · 2 jobs]"
        for rc, killed, partial in [(1, False, False), (0, True, False), (0, False, True)]:
            shown = preview.render(self.a, label, x, "some.log", 1, rc, killed, partial, 16000, policy)
            self.assertEqual(shown, x)
        self.assertEqual(preview.trim_echoes("other", x, "1:1"), x)
        for text in (x + "\n[1 failed]", x + "\nerror C1234", x.replace(" jobs", " lines")):
            self.assertEqual(preview.trim_echoes(label, text, "1:1"), text)
        small = x.replace(label, label[:65])
        self.assertEqual(preview.trim_echoes(label, small, "1:1"), small)

    def test_range(self):
        a = self.a
        cmd = "printf 'noise\\n'\nseq 1 15000"
        x = a.tool_bash({"command": cmd}, 1)
        self.assertIn("freehand output 1:1", x)
        self.assertEqual(list(preview.output(self.root, "1:1", "101:103")), [b"100\n", b"101\n", b"102\n"])
        self.assertTrue(a.out_path(1).read_bytes().endswith(b"14999\n15000\n"))
        for ref, lines in [("../x", "1:1"), ("1:1", "1:501"), ("0:0", "1:1"), ("1:2", "5:4")]:
            with self.assertRaises(ValueError):
                list(preview.output(self.root, ref, lines))
        z = subprocess.run(
            [sys.executable, "-B", "-m", "freehand", "output", "1:1", "102:103"],
            cwd=self.root,
            capture_output=True,
            env={**os.environ, "FREEHAND_SESSION": str(self.root)},
        )
        self.assertEqual((z.returncode, z.stdout), (0, b"101\n102\n"))

    def test_error_middle(self):
        a = self.a
        x = a.tool_bash({"command": "seq 1 3200; echo 'error C1234: first important error'; seq 1 3800; exit 1"}, 1)
        self.assertIn("C1234", x)
        self.assertIn("exit 1", x)
        self.assertIn("Selected diagnostics", x)

    def test_budgets(self):
        a = self.a
        body = "a" * 30000
        self.assertEqual(preview.limit(a, 16000, "cat file", body, False), 16000)
        a.meta["last_context_tokens"] = 160000
        self.assertEqual(preview.limit(a, 16000, "cat file", body, False), 12000)
        a.meta["last_context_tokens"] = 240000
        self.assertEqual(preview.limit(a, 16000, "cat file", body, False), 8000)
        self.assertEqual(preview.limit(a, 16000, "cmake --build x", body, False), 3600)
        self.assertEqual(preview.limit(a, 16000, "freehand output 1:2 30:55", body, False), 16000)
        self.assertEqual(preview.limit(a, 100, "x", body, True), 100)
        a._preview_spent = (1, 10000)
        self.assertEqual(preview.limit(a, 16000, "x", body, False), 3000)

    def test_stale(self):
        a = self.a
        cmd = {"command": "cat f"}
        (self.root / "f").write_text("hello " * 9000)
        before = a.tool_bash(cmd, 1)
        a.items = pair(1, before)
        frozen = copy.deepcopy(a.items)
        a.meta["turn"] = 2
        again = a.tool_bash(cmd, 1)
        self.assertIn("identical to 1:1", again)
        self.assertEqual(a.items, frozen)
        self.assertIn("hello " * 9000, a.out_path(1).read_text())
        (self.root / "f").write_text("new! " + ("hello " * 9000))
        a.meta["turn"] = 3
        self.assertIn("new!", a.tool_bash(cmd, 1))
        a.items = []
        a.meta["turn"] = 4
        self.assertNotIn("identical", a.tool_bash(cmd, 1))

    def test_explicit_range(self):
        a = self.a
        body = "ERROR in row #000  target build_101\n" * 300
        a.meta["last_context_tokens"] = 230000
        self.assertEqual(preview.limit(a, 16000, "freehand output 1:1 1:300", body, False), 16000)
        with patch.object(os, "setxattr", side_effect=OSError, create=True):
            output = a.tool_bash({"command": "yes 'repeat this line' | head -100"}, 1)
        self.assertIn("freehand output 1:1", output)
        self.assertEqual(list(preview.output(self.root, "1:1", "97:98")), [b"repeat this line\n"] * 2)
        with patch.object(os, "setxattr", side_effect=OSError, create=True):
            (a.out_path(2).parent / (a.out_path(2).name + ".offset")).symlink_to(self.file)
            before = self.file.read_bytes()
            self.assertIn("not skipped", a.tool_bash({"command": "echo not skipped"}, 2))
            self.assertEqual(self.file.read_bytes(), before)
            with self.assertRaises(ValueError):
                list(preview.output(self.root, "1:2", "1:2"))

    def test_clipped_lines_are_not_complete(self):
        a = self.a
        s = "".join(f"line {i} original source text abcdefghijklmnopqrstuvwxyz\n" for i in range(400))
        result = preview.excerpt(s, 8000, "saved", "1:1") + "[exit 0, 0.2s]"
        a.items = pair(1, result)
        self.assertIsNone(policy.overlap(a, s, "later"))

    def test_routing(self):
        a = self.a
        a.items = [message("test prefix")]
        a.save_transcript()
        a.save_meta()
        key = a.meta["session_id"]
        seen = []

        def capture(obj, url, headers, body, read):
            seen.append((headers.get("session_id"), body.get("prompt_cache_key"), body["input"]))
            return mock_reply()

        for step in range(3):
            if step:
                a = agent.Agent(self.root)
                self.assertTrue(a.start())
            a.items.append(message("next"))
            a.save_transcript()
            a.save_meta()
            with (
                patch.object(providers, "_post", side_effect=capture),
                patch.object(providers.Responses, "steerable", return_value=False),
            ):
                a.provider.send(a, None, "chatgpt")
        for h, k, b in seen:
            self.assertTrue(h == str(uuid.UUID(key)) and k == key and (h, k) == seen[0][:2])
            self.assertEqual(b[: len(seen[0][2])], seen[0][2])
