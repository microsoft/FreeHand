# Mistral Vibe via ACP (experimental, terminal)

Freehand starts a local `vibe-acp` executable. There are two profiles:

- **Stock (default)**: official Vibe 3.2.9 or 3.2.10. The model sees Vibe's system instructions and built-in
  tools. Freehand's instructions are initial user text. Its tools are reached through `run_typescript` and HTTP
  MCP, not Vibe's native shell. This does **not** give the model the same interface as other Freehand providers.
- **Client-only (opt in)**: requires a compatible **fork**, not a newer stock installation. The model gets
  Freehand's exact system text and direct tools: `bash`, plus `request_user_input` when the host provides it.
  There is no TypeScript wrapper or Vibe tool prefix in the prompt. See the [protocol and build instructions][v1]
  and [upstream request][issue]. This is not a standard ACP capability or a Mistral-supported configuration.

[v1]: https://github.com/audreyt/mistral-vibe/blob/60b72ffc8ae3c1fd0aed591e716cededd909c6fc/docs/acp-client-only.md
[issue]: https://github.com/mistralai/mistral-vibe/issues/2122

## Run

Freehand has no new runtime dependency. Use a trusted Vibe CLI and profile (tested with Python 3.12). Freehand
looks for an absolute `FREEHAND_VIBE_BIN` override, then `~/.local/bin/vibe-acp`, then `vibe-acp` on PATH.
For stock, leave `VIBE_ACP_CLIENT_ONLY` unset or `0`. To try client-only, build the fork with its matching
Harness and set **both** variables in the shell running Freehand. Keep a separate Vibe home for the experiment.

```sh
export FREEHAND_VIBE_BIN=/absolute/path/to/fork/.venv/bin/vibe-acp
export VIBE_HOME=/absolute/path/to/isolated-vibe-home
export VIBE_ACP_CLIENT_ONLY=1
```

Set up the selected executable if needed (`vibe-acp --setup`, or `"$FREEHAND_VIBE_BIN" --setup` for an
override). Then, for either profile:

```sh
freehand login mistral-vibe          # verify without changing defaults
freehand models --provider mistral-vibe
freehand --provider mistral-vibe     # auto: keep the live Vibe model
```

Use `--model ALIAS` with an alias from the live list. Use `--effort` for models exposing thinking levels;
`none` maps to `off`. The interactive `/login` option or `freehand login mistral-vibe --default` switches
new sessions to Vibe. An active desktop app does not imply a signed-in Vibe CLI. Do not supply API keys,
gateways or extra request fields to Freehand. Vibe manages its own profile, backends, login and billing.

## Session and permission checks

Freehand launches Vibe in a temporary directory. It requires ACP v1 and recognizes the two tested Vibe versions.
The fork reports 3.2.10 too. With the flag set, Freehand requires both sides to advertise
`dev.freehand/client-only-v1` and checks the exact server, tool names and integer timeout in the `session/new`
receipt before the first turn. Missing or conflicting data stops the session; there is no stock fallback.
Model discovery opens a separate session without a conversation, a `session/prompt` call or tool approvals.

Turns require ask mode. A permission must match the active session, a live `tool_call` and an exposed
`mcp_freehand` route. Vibe 3.2.9 references the event by ID only; 3.2.10 must also supply the routed name,
effect type and the same typed JSON arguments. Freehand selects only the unique `allow_once` option. Client-only
also rejects offers of persistent access. Delivery must match the grant and consumes it once. The same RPC
number can legitimately occur on two MCP sessions. No Vibe permission request for a native tool is approved.
This is **not a sandbox for Vibe**. The receipt verifies names at open, not schemas or the model's actual request.
Use a trusted, stable local server. Usage and cost reporting depend on the provider.

## Tool handoffs and transcript edits

An ordinary result goes back to the original model call. When the transcript changes, Freehand retires the
prompt and reopens with the edited snapshot, completed call and result. This is ACP prompt content, not an
import of native assistant/tool roles. Replay never dispatches the historical calls. Freehand disables Vibe's
background title generation, which can otherwise send old text after cancellation.

Stock limits `run_typescript` to 60 seconds. Client-only negotiates 600 seconds for MCP execution instead.
Neither is Freehand's Bash timeout. The bridge retires a prompt if a tool handoff is outstanding at or after
50 seconds (stock) or 590 seconds (client-only) from prompt start. This conservative clock covers queued calls;
even a short command late in a prompt can trigger replay. Freehand waits for the actual result and resumes from
the transcript. A terminal tool update before handoff completes also prevents reuse. Undispatched effects and
the remainder of a stock TypeScript program do not resume. This is not an unlimited timeout or a guarantee
against an explicit model retry. A timeout alone does not show that an external command stopped.

## Offline checks

Run `pytest tests/test_mistral_vibe.py tests/test_acp_transport.py`. The Python stdio fixtures need no Vibe
account. The decision gates are generated with `audreyt/bend2rattle` at `0df6ebe`:

```sh
kernel=policy/acp
out=$(mktemp -d)
b2r verify "$kernel/kernel.bend" --proof antt --require-core --mutations "$kernel/mutants" \
  --compare native,wasm,rust,python --release --receipt "$out/receipt.json"
b2r --structural --python --read-back --require-core --kernel "$kernel/kernel.bend" --out "$out/generated"
cmp "$out/generated/python/kernel.py" src/freehand/acp_binding.py
```

Repeat in a fresh output directory for `policy/acp/turn` → `src/freehand/acp_turn.py` (shared turn gates)
and `policy/acp/vibe` → `src/freehand/acp_vibe.py` (profiles, tool lists, receipts, permissions and limits).
The AnTT laws apply to the Bend functions. Cross-target comparisons test execution, not the soundness of
the emitter, clocks, Python I/O or the external Vibe process.
