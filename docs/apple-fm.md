# Apple Intelligence through `fm serve` (experimental)

macOS 27 ships `fm`, Apple's Foundation Models command-line tool. `fm serve` runs a local OpenAI-compatible Chat
Completions server, so Freehand reaches Apple's model on **Private Cloud Compute (PCC)** through its ordinary
`openai-chat` provider. Freehand needs no extra provider, dependency or sign-in: the Mac's Apple Account is used.

PCC is a mid-size model with a 32,768-token context and a daily quota. It suits interactive use, not benchmarks or
long autonomous runs.

## Use it

1. In **Terminal.app**, start the server and leave it running:

   ```bash
   fm serve            # listens on 127.0.0.1:1976
   ```

   PCC answers only when the server was started from Terminal.app. Started from another app (an editor's terminal,
   the Freehand desktop app, a launch agent), the server still runs but rejects `pcc` with HTTP 503: "Private Cloud
   Compute is not available in this context. Please use the Terminal app." Any client can use a server started
   from Terminal, including Freehand running elsewhere.

2. Connect Freehand:
   - **Browser or desktop app:** Settings → Models → Add a connection → **Apple Intelligence (fm serve)**. This sets
     the model to `pcc` and the context window to 32,768. The option appears only on macOS.
   - **Command line:**

     ```bash
     freehand --provider openai-chat --api-base http://127.0.0.1:1976/v1 --model pcc
     ```

     Add `"context_window": 32768` to the session's settings to see context use against the right window.

`curl -s 127.0.0.1:1976/health` shows whether `pcc` is available and whether its quota is near or at the limit.

## What Freehand sends and gets back

- Tools are native: `fm serve` accepts `tools` and returns `tool_calls`, including several in one reply. The model
  sees the same system prompt and `bash` tool as with any other Chat Completions service.
- **Reasoning effort:** `low`, `medium` and `high` are forwarded as `reasoning_effort`. `fm` rejects other levels with
  HTTP 400, so Freehand sends nothing for them and the server uses its default.
- **Output limit:** `fm serve` ignores `max_tokens`.
- **Usage:** token counts are reported (and cached-token counts). There is no price, so no cost is shown.
- **Images:** `data:` URLs in `image_url` parts work.
- **Context overflow:** `fm` reports it as a server error: HTTP 500 without streaming, or an `error` event after
  HTTP 200 when streaming. Either way the message is "The session's transcript exceeded the model's context size."
  Freehand ends the turn as *context full* and does not resend the request: each retry would count against the
  daily quota. Nothing is trimmed or compacted on the model's behalf, unless you turned compaction on yourself.

## Spike findings (macOS 27.2.1, build 26B131)

| Question | Finding |
| --- | --- |
| Server mode | `fm serve [--host] [--port] [--socket]`: `GET /health`, `GET /v1/models`, `POST /v1/chat/completions` |
| PCC from a subprocess | Only if the `fm` process belongs to Terminal.app; otherwise "not available in this context" |
| Tools | Native `tools` / `tool_calls`; parallel calls returned; tool results as `role: "tool"` messages |
| Streaming | SSE, with `stream_options.include_usage`. A request without `stream` is streamed too |
| `reasoning_effort` | `pcc` only: `low`/`medium`/`high`; other values → 400. `system` rejects the field |
| `max_tokens`, `temperature` | Accepted; `max_tokens` has no effect |
| Context window | `pcc`: 32,446 prompt tokens accepted, ~33,200 rejected → 32,768 |
| Overflow | 500 `server_error`, "The session's transcript exceeded the model's context size." |
| Guardrail | 500 `server_error`, "The model's safety guardrails were triggered." |
| Unknown model | 400 `invalid_request_error`, lists `system, pcc` |
| Quota | `/health` reports `approaching_limit` / `limit_reached`; the error at the limit was not observed |

`fm respond` (one-shot, `--schema`, `--resume`) was not needed: the server covers tools and history directly.

## Limits and risks

- `fm` is a user tool, not a documented API; its flags and output may change between macOS releases.
- A guardrail refusal arrives as HTTP 500 and is retried like other server errors before it is shown.
- The quota-limit response has not been captured yet, so how Freehand reports it is untested.
