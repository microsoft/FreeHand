# MCP Skills: instructions a server offers

An MCP server may hand Freehand instructions rather than tools: a workflow it wrote, served as resources the host
reads when they are needed. The model still decides everything — a skill is markdown, never a tool schema — and
nothing of a skill reaches the context before the model asks for it. This is the progressive disclosure Freehand
already uses for its own skills, extended to the servers the person has set up.

This is [SEP-2640](https://modelcontextprotocol.io/seps/2640-skills-extension), the
`io.modelcontextprotocol/skills` extension, implemented against the published spec rather than an SDK: the client is
standard library and speaks the JSON-RPC methods itself.

## The path a skill takes

1. `initialize` declares the extension beside the apps one, and a server that answers it appears under
   `freehand mcp skills`. Listing sends one `skills/list` request and reads no files: name, description and URI,
   tagged with the server that offered them.
2. Loading is `freehand mcp skill-load NAME URI`. The manifest comes first (`skills/get`), checked against the
   protocol's ceilings — 512 resources and 16 MiB per skill — before any file is read.
3. The `SKILL.md` itself is then read and verified byte for byte: its size and SHA-256 against the manifest entry,
   skipping resources the manifest marks `dynamic`. What passes prints with an origin header naming the server, the
   URI and the digest, then the instructions verbatim, then the supporting files by name and size. A file arrives
   through `freehand mcp read-resource NAME URI`, which checks it the same way against that server's listing.
4. Nothing is ever written to disk. A skill's scripts run only if the model chooses to redirect verified bytes
   somewhere itself, and there is no execution path of its own.

## The grant, not a prompt

SEP-2640 asks a host for fresh consent before a skill's instructions land in a model. Freehand's rule is that no
approval prompt appears inside a session, and its bash is unsandboxed, so consent happens on the person's side
instead, at their own command:

```bash
freehand mcp trust-skills review            # the grant: this server's skills may load without asking
freehand mcp skills review                  # marked trusted or untrusted, whether or not
freehand mcp trust-skills review --revoke   # withdrawn, along with every pin under it
```

Granting first asks the server once that it answers skills, prints what granting means, and stores the entry under
`mcp_skill_trust` in `~/.freehand/config.json`. Each loaded skill's digest is pinned beneath the grant, so a swap
is tellable from the word given: a file whose bytes stop matching its manifest refuses the load and quarantines
that skill until the grant is made again. Reads bound to the server that offered them: a `skill://` URI read from
another server needs that server's own grant, and a refusal names the server and the remedy rather than passing
silently. One deviation from the SEP is recorded here and in the change: consent is per server, verified per file,
where the spec asks per skill.

## Where each piece lives

- `src/freehand/mcp.py` — the capability in `initialize`, `Client.list_skills` and `Client.get_skill`, the ceilings,
  `verify_skill_file`, and the trust store (`grant`, `revoke`, `pin_skill`, `hold_skill`) behind
  `~/.freehand/config.json`.
- `src/freehand/cli.py` — `freehand mcp skills`, `skill-load`, `trust-skills`, and the `skill://` branch of
  `read-resource`; also the one sentence a session's first message adds about all of it.
- `tests/test_mcp_skills.py` — fake servers covering the declaration, listings that read nothing, the grant flow,
  quarantine and lifting, oversized manifests, and cross-server refusals.

## Nested and dynamic skills

A skill may contain further skills below it; what a server lists is what loads, whatever its depth, and the digest
checks apply the same way — there is no recursion machinery of its own. A skill served dynamically carries
`"resources": "dynamic"` instead of a manifest: its files load unchecked, and the output says so, because there is
nothing to check against.
