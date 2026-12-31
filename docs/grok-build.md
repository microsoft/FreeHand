# Grok Build (opt-in provider)

`freehand --provider grok-build --model <id>` uses an existing Grok Build sign-in through `grok agent stdio` (ACP).
Grok Build remains installed and signed in with its own `grok` command. Freehand does not read or copy its login,
and this provider has no API-key, custom endpoint or billed fallback.

```sh
grok                               # sign in with the official CLI, once
freehand models --provider grok-build
freehand --provider grok-build --model grok-4.7
```

Use an exact model ID reported by that command. The model is checked before the prompt and again when the turn ends.
A missing or changed ID stops the turn; Freehand never chooses another one. Setting `"provider": "grok-build"` and a
model in `config.json` makes it the default for new sessions. Existing sessions and providers are unchanged.

## What Grok can do

Freehand owns the transcript and the tools. For each model call it starts a new Grok Build session from the
transcript being sent, so editing, rewinding or restarting a conversation never resumes stale Grok history. Grok
receives the transcript as embedded text and the Freehand bash tool through a private, turn-scoped MCP server.
When Grok asks for bash, Freehand runs it in the workspace and returns the result to that session. A repeated tool
request returns the recorded result instead of running the command again. If delivery is lost after a command may
have run, the turn stops; it is not retried automatically.

Grok's built-in tools, project instructions, skills, managed MCP servers and subagents are disabled in the explicit
agent profile. Native tool calls, permission requests and unsupported client requests stop the turn at once, interrupt
the pending prompt and refuse further Freehand tool calls. A response cut off by the output limit is kept and marked,
not resumed. Cancellation sends ACP's `session/cancel`; late messages from the discarded session are rejected.

The official CLI is trusted to honour that profile. Freehand does not sandbox it, so this is a verified boundary for
supported Grok Build builds, not a guarantee against a changed or hostile CLI. Test with a local offline peer:

```sh
uv run pytest -q tests/test_grok_build.py
```
