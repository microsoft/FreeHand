# Through a gateway

A gateway that serves GPT through the Responses API and Claude through the Messages API with one key (for example
[LiteLLM](https://docs.litellm.ai/)) is set once in `~/.freehand/config.json`:

```json
{"gateway": {"api_base": "http://127.0.0.1:4000/v1", "api_key_env": "GATEWAY_API_KEY"},
 "model": "gw-gpt-6-astra", "reasoning_effort": "high"}
```

`/model` lists the models the gateway serves. Unless you override it, Freehand picks the API by model name:

- **Anthropic Messages** for names containing `claude-`. It uses `gateway.anthropic_api_base` or the base without `/v1`.
- **Chat Completions** for Gemini, DeepSeek, Kimi, Moonshot, Qwen, QwQ, GLM, ChatGLM, MiniMax, Grok, GPT-OSS,
  Llama, Gemma, Phi and the Mistral family (including Mixtral, Codestral, Devstral, Ministral and Pixtral).
- **Responses** for other names, including standard GPT models and unknown deployments.

Both OpenAI APIs use the base as supplied. Family matching ignores case and recognizes names like
`gw-prod-kimi-k3.1-pro` and `team/Qwen3-Coder`. These are defaults, not a probe of what your gateway supports.

## Choosing an API by model

If your gateway serves a model through a different API, set `model_providers` in its **Gateway (JSON)** field
or in `gateway` in `config.json`. For example, this gateway serves a group of private models through Chat
Completions, except for one that uses Responses. Another model uses Messages under a custom name:

```json
{
  "api_base": "http://127.0.0.1:4000/v1",
  "api_key_env": "GATEWAY_API_KEY",
  "model_providers": {
    "private-*": "openai-chat",
    "private-large": "openai-responses",
    "team-writer": "anthropic"
  }
}
```

Use the full, case-sensitive model ID shown in the picker, before any account pinning. An exact ID wins, then
the longest matching prefix ending in `*`, then the defaults above. `*` alone sets a default for all remaining
models. To keep a model on a gateway that translates Responses, set its ID to `openai-responses`.
Freehand picks one API before sending the request; it does not try another API on a failed request.

New sessions use the edited rules. Existing sessions keep their saved gateway settings. Switching APIs with
`/model` in a running session converts `transcript.json` to the new format and tells the model. Earlier
reasoning is left out, because it only verifies for the model that wrote it.

A gateway prefix such as `gw-` is ignored when looking up built-in prices and context windows.

## Pinning an account

`"accounts": {"gw-": "team-a"}` in `gateway` sends every `gw-` model to that one account behind the gateway, using
LiteLLM's deployment names: `gw-gpt-6-astra` goes out as `gw/gpt-6-astra@team-a`. This keeps the prompt cache on one
account instead of a random one per request. The session still shows and prices the model under its own name; other
models are not affected.

## A gateway with its own sign-in

A gateway that signs people in with its own identity provider through the OAuth device flow, and takes the access
token as a Bearer (for example Anthropic's
[Claude apps gateway](https://code.claude.com/docs/en/claude-apps-gateway)), needs no key:

```bash
freehand login oauth --api-base https://gateway.example.com --default
```

The gateway's endpoints are read from `/.well-known/oauth-authorization-server` at its address and must be on the same
origin. The tokens are kept in `~/.freehand/auth.json` under that origin, refreshed automatically, and sent nowhere
else (never your `ANTHROPIC_API_KEY`). `--provider` picks the API the gateway serves (default `anthropic`), and
`--model` the model of new sessions. In `config.json` this is `"auth": "oauth"` with the gateway as `api_base`.
`freehand logout oauth --api-base <address>` forgets the sign-in. The device flow sends nothing back to this machine,
so it also works over SSH and in a container.
