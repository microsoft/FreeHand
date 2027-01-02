# Claude Agent (experimental)

This experimental terminal provider uses the installed `claude` binary through the Claude Agent SDK. It is not the
`anthropic` Messages API provider. Results are not directly comparable with Freehand’s API benchmarks.

Use an up-to-date Claude Code CLI and install the `claude-agent` extra. Claude Code 2.1.248 or newer is required
for verbatim prompts. The CLI must also support blocking failed tool hooks. Sign in through Claude Code:

```sh
uv tool install 'freehand-ai[claude-agent]'
claude auth login
freehand login claude-agent
freehand models --provider claude-agent
freehand check --provider claude-agent --model opus
freehand --provider claude-agent --model opus
```

`freehand login claude-agent` verifies the existing subscription; add `--default` to select it for new sessions.
The terminal `/login` menu can also verify and select Claude Code. Freehand never asks for a Claude token.
`check` sends a short task and executes a shell tool in a temporary directory. It consumes subscription usage.
`/model` lists the models Claude Code reports. You can also specify an exact model ID. The available models and
reasoning levels depend on Claude Code and your plan. Log out with `claude auth logout`.

Freehand runs the SDK in a separate Python process. The adapter checks Claude Code's account metadata before
sending a prompt. It does not read or store a Claude credential. The adapter strips Anthropic API environment
variables and rejects custom endpoints, API keys, gateways, and `request_extra`. `max_output_tokens` is forwarded as
`CLAUDE_CODE_MAX_OUTPUT_TOKENS`, including during compaction. Claude Code controls the effective limit.

Claude Code runs in a temporary directory with built-in tools, project settings and session persistence disabled.
Freehand's tool is registered with the SDK as an in-process MCP tool. Its callback waits for the result from
Freehand; it does not run a shell. **Freehand still runs commands with your permissions**, as with other providers.

A tool result and accompanying status notes can continue the pending SDK query when the transcript prefix, tools,
model, prompt and effort still match. Follow-up messages also reuse the SDK client while it is warm.
A transcript edit, model change or expired worker requires replay. Claude Code
accepts a user prompt rather than a Messages array, so previous text messages are serialized with role labels on
replay. This is not equivalent to native message history. Inline PNG, JPEG, WebP and GIF images are sent as
SDK image blocks. Remote image URLs are rejected. Freehand still saves its own
session history and traces. The SDK may add its own instructions or manage context separately.

## Side questions and next-message suggestions

Use `/btw QUESTION` in the terminal or web conversation, even while the main turn is running. No API key is
needed. When the live SDK session matches the conversation, Freehand sends Claude Code a native `side_question`
control request. Claude answers from that session without tools. The answer arrives in one piece. Esc cancels just
that question. Neither the question nor the answer goes into the main conversation.

A restored conversation, an edit, or a worker that is no longer available may leave no matching live session.
For an explicit `/btw` only, Freehand can then replay a snapshot in a separate, temporary SDK worker with no
built-in or MCP tools. That answer streams. Replay may use the full context against your subscription. Freehand
never retries a dispatched native question as a replay.

[Next-message suggestions](config.md#optional-next-message-suggestions) are off by default. They use only a
matching live session with a recent cached request, never a replay. The native response does not include usage,
so Freehand checks the change in Claude Code's rounded cache-read totals. It skips suggestions if those totals
are unavailable before the request. A miss or missing evidence afterwards stops further suggestions for those
settings. Both features can consume subscription usage outside Freehand's main conversation totals.
