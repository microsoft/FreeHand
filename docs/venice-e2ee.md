# Venice E2EE

```
freehand models --provider venice-e2ee
freehand --provider venice-e2ee --model e2ee-qwen3-6-35b-a3b
```

The provider is opt-in and does not change the default service. The public list does not require credentials. To run, use the local
`VENICE_API_KEY` environment variable or the saved key under that name. The connection preset is a
separate provider, not an OpenAI-compatible base URL. The `.invalid` address is intentional. No custom
route, cross-provider transcript conversion or fallback. Start a new session.

The helper in `venice/` talks only to the fixed Venice API and SDK evidence services. Every turn checks
for near-v4 and function calling, verifies a fresh nonce with gateway and worker evidence, requires
UpToDate TCB and verified GPU evidence, then seals the entire chat body with the NEAR SDK. HTTP 421
`e2ee_attestation_stale` gets one fresh attestation and reseal. A worker key echo is optional but must
match if present. SSE is buffered: no text or tool call before authenticated decryption, end of stream,
a single completion ID, and a `provider_tee` Ed25519 receipt for the actual request and response bytes.
A gateway-only receipt is insufficient. The SDK checks the signature against the attested signer.

This is not a pinned measurement allowlist or proof of what model weights ran. Routing, timing, billed
usage and padded sizes remain observable. Freehand transcripts, local files, tool traffic and the endpoint
host are outside E2EE. The Bash invocation removes `VENICE_API_KEY` from its initial environment; this
is not a sandbox. A shell startup file could set it again. Never put credentials in prompts.

## Set up the optional helper (macOS or Linux)

Freehand itself still uses the standard library for this provider. The separate helper requires
Bun 1.3.14 and the locked NEAR inference SDK. No server listens for requests. From a source checkout
with a dedicated virtual environment and Vite+ (`vp`) and Bun on PATH:

```sh
uv sync --extra dev
helper="$PWD/.venv/share/freehand/venice"
mkdir -p "$helper"
cp venice/*.mjs venice/package.json venice/bun.lock "$helper/"
(
  cd "$helper"
  vp install --frozen-lockfile --ignore-scripts
  ln -sf "$(bun -e 'console.log(process.execPath)')" bun
  vp run check
  vp run probe
)
.venv/bin/freehand models --provider venice-e2ee
```

The helper is looked up relative to the active Python `sys.prefix`, never the project working directory.
Reinstall it after recreating the environment. `check` uses synthetic HTTP, attestation and response
fixtures with real SDK sealing and receipt verification. `probe` verifies public evidence and seals a
test message locally; neither bills a completion. Only `chat/completions` receives the API key.

`venice/gate.mjs` is generated JavaScript, not a runtime dependency on the Bend toolchain.
To verify or regenerate the five policy functions with b2r 0.7.0 and Bend:

```sh
b2r verify policy/venice/kernel.bend --proof antt --require-core --mutations policy/venice/mutants \
  --compare native,wasm,rust --workers 3 --release --receipt /tmp/venice-release.json
bend policy/venice/kernel.bend -o /tmp/gate.mjs
tail -n +2 venice/gate.mjs | diff - /tmp/gate.mjs
```

These checks cover the policy predicates, not the SDK, evidence services, or network bindings.
See [Venice migration](https://docs.venice.ai/guides/features/e2ee-migration).
