## Why

MCP skills (SEP-2640) are the other half of the same idea as MCP Apps: instructions a server offers rather than
Freehand ships. A server answers `skills/list` with names and descriptions, and the host reads a skill's `SKILL.md`
only when it is needed. That is the progressive disclosure Freehand already relies on — nothing is in the context
until the model asks — so it fits the bash-first design without a new tool.

Freehand has skills on the person's own filesystem (`session.skills`, listed in the first message), and MCP servers
reached only from bash. It cannot see a server's skills at all: `src/freehand/mcp.py` sends no skills capability and
has no `skills/list` or `skills/get`. The `resources/read` plumbing and the `read-resource` verb already landed with
MCP Apps, so this change adds only the skills protocol surface on top of what `main` has.

## What Changes

- `src/freehand/mcp.py`: declare the `io.modelcontextprotocol/skills` extension in `initialize`, alongside the `ui`
  extension; add `list_skills` and `get_skill`; check size and SHA-256 of what `resources/read` returns against the
  manifest, skipping resources marked `dynamic`; refuse a skill over SEP-2640's 512-file and 16 MiB limits before any
  file is read. Caching is in-process, within one command run — nothing persists except the trust entries below.
- `src/freehand/cli.py`: `freehand mcp skills [server]`, `freehand mcp skill-load <server> <skill-uri>` and
  `freehand mcp trust-skills <server>` with `--revoke`. A load prints an origin header (server, URI, digest), then
  the verbatim `SKILL.md`, then the manifest's file list. Nothing is written to disk; supporting files arrive through
  the existing `read-resource`, so a script runs only if the model chooses to redirect verified bytes itself.
- Trust instead of prompts: server-level entries under `mcp_skill_trust` in `~/.freehand/config.json`, each holding
  the SHA-256 pins of the skills seen since it was granted. A digest mismatch refuses the load and quarantines that
  skill until the grant is made again; `--revoke` clears the server and its pins. Reading a `skill://` URI off
  another server needs that server's own entry, and a refusal names the server and the remedy.
- One sentence appended to the first message's `<mcp_servers>` note: skills exist, where to list them, and that the
  person trusts a server first. No other text the model sees changes.

Out of scope: turning skills into tools, `resources/directory/read` (the manifest lists every file, so `directoryRead`
stays at its default `false`), any special handling or bounding of skill scripts, nested-skill recursion machinery
(listed nested skills load like any other entry), and anything in `src/freehand/runtime/`.

The two decisions an earlier draft left to maintainers are settled:

1. Listing every skill in the first message was rejected as too much context for servers whose skills may never
   apply. The addition is one clause in the existing MCP note, which keeps the progressive disclosure this proposal
   argues for: the model learns skills exist, and nothing sits in context until it runs `freehand mcp skills`.
2. SEP-2640 asks a host for fresh per-skill consent before activation. `AGENTS.md` rules out approval prompts and
   Freehand's bash is unsandboxed, so consent moves to the person's side: `freehand mcp trust-skills` is granted
   outside any session, on a TTY, with the security caveat printed. Recorded deviation: consent is per server rather
   than per skill, and every skill's digest is pinned and verified on each load instead of re-asked.

## Impact

- Affected specs: `mcp-skills` (new capability). Its dependency on `add-mcp-apps-ui` is satisfied: the `resources/read`
  client method and the `read-resource` verb are on `main`, so nothing here waits on further apps work.
- Affected code: `src/freehand/mcp.py`, `src/freehand/cli.py`, `src/freehand/session.py` (settings only), `tests/`.
