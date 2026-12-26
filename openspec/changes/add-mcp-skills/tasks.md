## 1. MCP client (src/freehand/mcp.py)

- [x] 1.1 Declare `io.modelcontextprotocol/skills` in `initialize`, alongside the apps capability; leave
      `directoryRead` undeclared so it stays at its default `false`
- [x] 1.2 Add `Client.list_skills()` for `skills/list`, keeping name, description, uri and manifest digests
- [x] 1.3 Add `Client.get_skill(uri)` for `skills/get`, with a clean `-32602` for an unknown URI
- [x] 1.4 Check size and SHA-256 of what `resources/read` returns, skipping resources marked `dynamic`
- [x] 1.5 Refuse a manifest over SEP-2640's limits — more than 512 resources or more than 16 MiB
      total — before any file is read
- [x] 1.6 Cache skill entries per server for the lifetime of one command run; persist nothing but trust entries

## 2. Command line (src/freehand/cli.py)

- [x] 2.1 Add `freehand mcp skills [server]`: server, name, description and URI, plus whether that server is trusted
      for skills, with no file reads
- [x] 2.2 Add `freehand mcp skill-load <server> <skill-uri>`: check trust, fetch the manifest, print the origin header
      (server, URI, digest), then the verbatim `SKILL.md`, then the manifest's file list; write nothing to disk
- [x] 2.3 Leave supporting files, scripts included, to the existing `read-resource` verb with no special execution path
- [x] 2.4 Report an untrusted, unknown, mismatched, oversized or quarantined skill in words and exit non-zero

## 3. Trust (config.json, never a session file)

- [x] 3.1 Add `freehand mcp trust-skills <server>`, granting and printing the security caveat, and `--revoke`, which
      withdraws the grant and its pins
- [x] 3.2 Store grants under `mcp_skill_trust` in `~/.freehand/config.json`, each pinning the verified digests of the
      skills seen since it was granted
- [x] 3.3 Quarantine a skill whose digest stops matching, refusing it until the grant is made again
- [x] 3.4 Require the target server's own entry before reading a `skill://` URI off another server, and name that
      server and the remedy in the refusal
- [x] 3.5 Keep every part of this out of `src/freehand/runtime/`

## 4. Tests

- [x] 4.1 Add a mock stdio server under `tests/` advertising skills with manifests and supporting files
- [x] 4.2 Test that listing sends no `resources/read`
- [x] 4.3 Test two servers with the same skill name stay distinct, and that a nested entry loads like any other
- [x] 4.4 Test the origin header precedes the instructions, and that loading writes nothing to disk
- [x] 4.5 Test an untrusted server refuses with the trust verb named and prints no content
- [x] 4.6 Test a digest mismatch refuses, quarantines the skill, and a fresh grant lifts the quarantine
- [x] 4.7 Test an oversized skill is refused before any read
- [x] 4.8 Test a cross-server read without that server's entry refuses, naming the server
- [x] 4.9 Run `uv run pyflakes src tests` and the affected test files while iterating

## 5. Release checks

- [x] 5.1 Confirm `src/freehand/runtime/` was not touched, so the stdlib-only Python 3.9 check still passes
- [x] 5.2 Confirm no dependency was added to `pyproject.toml`

## 7. What implementing it found

- `McpError` now carries the server's JSON-RPC error number, which is how `skill-load` tells `-32602` (an unknown
  URI) from any other failure.
- A persistent stdio server keeps skills working: the daemon passes `skills/list` and `skills/get` through, so
  `persistent: true` costs nothing here.
- `read-resource` of a `skill://` URI checks the file against the target server's own listing when its skills name
  it; a file no skill lists is still served, marked unverified rather than refused, because the grant already covers
  everything that server serves.
