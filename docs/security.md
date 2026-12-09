# Security model

Freehand is a local tool that acts with your permissions. It has no built-in sandbox. In interactive terminal and
web/desktop sessions, the optional TraceGuard gate can pause selected Bash calls for a one-time human approval; it is
off by default. Without that gate, commands run under your account permissions. Draw the boundary around Freehand,
and use an OS container or VM for untrusted code.

- **Commands run as you.** Every command the model runs can read and write any file your account can, use the
  network, and use your credentials (SSH keys, git, cloud CLIs). Without the optional TraceGuard gate, no built-in
  approval prompt pauses a command. A `pre_bash` hook in `~/.freehand/config.json` sees each command first and can
  refuse it. TraceGuard can additionally apply actor/tool/operation/workspace policies, require one-time human approval
  in interactive terminal/web/desktop sessions, and keep a hash-linked audit log; see
  [TraceGuard integration](#traceguard-integration). Headless/ACP approval-required calls fail closed.
- **For code you do not trust, use a container or a VM.** [container.md](container.md) has a Dockerfile
  and the commands to run Freehand in it on your project, signed in, without the rest of your home directory.
- **Repository content is untrusted input.** The first time you start Freehand in a folder it asks whether you trust
  it. `AGENTS.md` (or `CLAUDE.md`) and project skills are loaded into the first message of a session **only** in a
  folder you have trusted. The model still reads whatever files and command output it asks for, and a hostile file
  or web page can try to steer it (prompt injection); without a sandbox, a steered model can do anything a command
  can.
- **Opening a folder runs nothing from it.** Freehand reads a folder (git's file list for `@` mentions, the snapshots
  `/undo` uses) without running hooks or commands a repository's own `.git/config` names.
- **Your environment is passed on.** Commands inherit your environment variables, API keys among them, unless
  `shell_environment_policy` in `config.json` leaves them out (`{"ignore_default_excludes": false}` drops every
  `*KEY*`, `*SECRET*` and `*TOKEN*` variable).
- **Undo is a convenience, not a backup.** `/undo` restores files in the working directory from per-turn snapshots.
  Files your `.gitignore` excludes, files over 1 MB, dependency and cache folders (`node_modules`, `.venv`, ...),
  anything outside the working directory and anything sent over the network are not covered.
- **Local files.** `~/.freehand` is private to you (mode 0700). Credentials (the sign-in and saved API keys) are
  stored in `~/.freehand/auth.json` (mode 0600). Commands run as you, so they can read it too. Sessions in `~/.freehand/sessions/` are plain text and contain
  everything the model saw, including any secret a command printed.
- **The browser interface is local.** `freehand web` listens on 127.0.0.1 and answers only requests that carry the
  token in the address it prints. Whoever has that address while it runs can run commands as you.
- **MCP servers are yours.** They come from your own `config.json` or, in ACP sessions, from the connected client,
  never automatically from a repository. A call runs with your permissions like any other command. Client-supplied
  MCP connection details remain session-local; tool results can still contain secrets and become part of history.
- **ACP clients are trusted local applications.** `freehand acp` accepts commands and session MCP servers from the
  client that started it. It adds no sandbox and does not use ACP permission prompts or a client's filesystem and
  terminal tools. Client-injected stdio MCP servers execute as you; an editor's approval UI is not a boundary around
  Freehand commands. See [acp.md](acp.md) for the supported capabilities and connection lifetime.
- **No telemetry.** Freehand sends no analytics or usage reports. Beyond the model service you configure and the MCP
  servers you add, the only external requests are:
  - in the web and desktop interfaces, public web links in replies load site favicons from Google's favicon service
    (`https://www.google.com/s2/favicons`, sent with `no-referrer`; private/internal hosts, IP addresses and major code
    hosts are never sent, and model brand icons are bundled locally);
  - `freehand models --sync`, when you run it, reads `model_catalog_url` (default `https://models.dev/api.json`; set it
    to `null` in `config.json` to disable);
  - installed desktop releases check GitHub Releases for updates (disabled in development builds).
- **Safety refusals stop the turn.** When a provider's safety classifier stops a response, nothing from that response
  is kept or run, and the request is not retried on another model.

To report a vulnerability, see [SECURITY.md](../SECURITY.md).


## TraceGuard integration

Freehand vendors the dependency-free TraceGuard policy core and can apply it before each model-issued bash call.
It is **off by default**. Enable it in your personal `~/.freehand/config.json`, not in a repository:

```json
{
  "traceguard": {
    "enabled": true,
    "actor": "freehand-agent",
    "policy": "/absolute/path/to/traceguard-policy.json",
      "audit_db": "/absolute/path/to/traceguard/audit.sqlite3",
    "approval_patterns": ["\\bterraform\\s+apply\\b", "\\bmy-deploy-script\\b"]
  }
}
```

Example policy (replace the path with the exact absolute working-directory path):

```json
{
  "version": "freehand-local-v1",
  "rules": [
    {
      "effect": "allow",
      "actor": "freehand-agent",
      "tool": "bash",
      "operation": "execute",
      "resource": "/absolute/path/to/your/project",
      "rule_id": "allow-this-workspace"
    }
  ]
}
```

No matching rule means **deny**. A `require_approval` decision pauses the command and asks the person in the active
Freehand terminal, web or desktop interface. In the terminal, enter `/approve` or `/deny`; in web/desktop, choose
**Approve once** or dismiss the dialog to deny. The decision applies to that exact command once, expires after five
minutes, and is denied if the session is interrupted or no answer arrives. Headless/ACP paths without a human approval
interface fail closed.

Freehand also asks for confirmation for a conservative list of high-risk command names (including `rm`, `sudo`,
permission/ownership changes, destructive Git operations, container and Kubernetes deletion, cloud resource deletion,
disk tools, service termination, remote-script piping to a shell, and destructive SQL), even when the workspace policy
otherwise allows the command. You can add trusted, case-insensitive regular expressions in `approval_patterns`; these
only add approval prompts and can never override a policy deny. The list is limited to 64 patterns of at most 256
characters each. Invalid patterns fail closed. This is a convenience warning heuristic,
not a shell parser: aliases, scripts, indirection, obfuscation and other forms can evade it. It may also ask for
confirmation for harmless commands containing those names. Use explicit `require_approval` policy rules when every
command in a workspace must be manually approved.

The approval grant is bound to the exact immutable action request, signed and consumed once. Its signing key is
created in process memory and is not written to disk; a local SQLite nonce store prevents replay within that store.
If the policy cannot be read, the audit database cannot be written, or the audit chain is invalid, Freehand fails
closed and does not start the command. The audit database stores command argument digests, not raw command text.

**Important limits:** the current TraceGuard policy model scopes decisions by actor, tool, operation and working-directory
resource. It does not inspect shell syntax or individual command arguments. An allow rule for a workspace therefore
allows any bash command in that session's working directory; a command can still access paths outside it, spawn
processes or use the network. The gate is not a sandbox, filesystem boundary, OS permission system or replacement for
a container/VM. It runs only in sessions whose Freehand host process attaches the lifecycle hooks; a standalone copied
runtime or another integration path that does not attach those hooks is not covered. Keep the policy and audit files
outside the model's working directory and protect them with OS permissions. Freehand's own session journal and call
trace may still contain the command text. Keep using an OS-level container or VM for untrusted code.
