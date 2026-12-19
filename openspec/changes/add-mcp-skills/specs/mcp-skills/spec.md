## ADDED Requirements

### Requirement: The client declares the skills extension

Freehand's MCP client SHALL declare `io.modelcontextprotocol/skills` in the `capabilities` of its `initialize`
request, alongside the apps extension, and SHALL connect unchanged to a server that does not answer it. It SHALL NOT
declare `directoryRead`.

#### Scenario: A server that offers skills

- **WHEN** Freehand connects to a server whose `initialize` result acknowledges the skills extension
- **THEN** `freehand mcp skills <server>` can ask that server for its skill list
- **AND** the connection works as before for tools

#### Scenario: A server with no skills

- **WHEN** Freehand connects to a server that does not answer the capability
- **THEN** `freehand mcp skills <server>` reports that the server offers no skills and exits zero

### Requirement: A server's skills are listed by name and description

`freehand mcp skills [server]` SHALL list each skill with its server, name, description and `skill://` URI, mark each
server trusted or untrusted for skills, and SHALL show only that metadata: it SHALL NOT read a skill's files while
listing.

#### Scenario: Listing one server

- **WHEN** the model runs `freehand mcp skills review`
- **THEN** each skill of that server is printed as its name, description and URI
- **AND** the server is marked trusted or untrusted for skills
- **AND** no `resources/read` request is sent for any skill

#### Scenario: Listing every server

- **WHEN** the model runs `freehand mcp skills` with two servers configured
- **THEN** every entry is tagged with the server that offered it
- **AND** a server that fails is reported as such without losing the others

### Requirement: Skills are named by the server that offered them

A skill from one server SHALL NOT shadow, replace or be confused with a skill of the same name from another server
or from the person's own files. Every `skills/list` entry is treated alike whatever its depth: a nested skill loads
like any other, with no recursion machinery of its own.

#### Scenario: Two servers use the same name

- **WHEN** `review` is a skill on two configured servers
- **THEN** both appear, each with its own server and URI
- **AND** loading one never reads the other's files

### Requirement: Loading a skill needs this person's trust

Freehand SHALL load a skill's instructions or supporting files only from a server the person has granted with
`freehand mcp trust-skills <server>`, and SHALL print, before the instructions, an origin header naming the server,
the skill URI and the manifest digest. An untrusted server's skills SHALL be refused in words that name the trust
verb, with nothing of the skill printed. Granting prints the security caveat; `--revoke` withdraws a grant.

#### Scenario: Loading from an untrusted server

- **WHEN** the model runs `freehand mcp skill-load draft skill://draft/SKILL.md` for a server not granted for skills
- **THEN** the command exits non-zero saying the server is untrusted and how to grant it
- **AND** no file content of the skill is printed

#### Scenario: Loading a trusted skill

- **WHEN** the model runs `freehand mcp skill-load review skill://review/SKILL.md` from a granted server
- **THEN** the manifest is checked first and the origin header, then the verbatim `SKILL.md`, then the manifest's
  file list are printed
- **AND** no prompt appears and nothing is written to disk

#### Scenario: An unknown URI

- **WHEN** the manifest request answers `-32602`
- **THEN** the command exits non-zero with the server's error in words
- **AND** no file content is printed

### Requirement: What a server sends is checked against its manifest

Freehand SHALL verify a skill file's size and SHA-256 against the manifest before using it, SHALL skip the check for
a resource the manifest marks as dynamic, SHALL refuse a skill over SEP-2640's 512-file and 16 MiB limits before any
file is read, and SHALL pin each verified skill's digest under the server's trust entry in `~/.freehand/config.json`.
A digest that stops matching SHALL refuse the load and quarantine that skill until the grant is made again.

#### Scenario: A file that does not match

- **WHEN** `resources/read` returns bytes whose digest differs from the manifest
- **THEN** the skill is not loaded, the mismatch is reported, and the skill is quarantined
- **AND** granting `freehand mcp trust-skills` for that server again lifts the quarantine

#### Scenario: A skill that is too large

- **WHEN** a skill's manifest declares more than 512 resources or more than 16 MiB in total
- **THEN** the skill is refused with a message saying why
- **AND** none of its files are read

### Requirement: A skill's files come from the server that declared it

Reading a file named inside `SKILL.md` SHALL go through `freehand mcp read-resource` bound to the server that offered
the skill, and SHALL require that server's own trust entry; a refusal names the server and the remedy rather than
being silently skipped. Scripts are ordinary supporting files with no special execution path.

#### Scenario: A supporting file

- **WHEN** `SKILL.md` names `references/GUIDE.md`
- **THEN** `freehand mcp read-resource review skill://review/references/GUIDE.md` reads it from `review`
- **AND** the file is printed for the model to follow, verified against its manifest digest

#### Scenario: A file from another server

- **WHEN** a skill's instructions point at a URI on a different server that is not granted for skills
- **THEN** Freehand refuses the read, naming that server and how to grant it
- **AND** the refusal is reported to the model rather than silently skipped
