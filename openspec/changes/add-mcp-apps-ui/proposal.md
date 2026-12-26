## Why

MCP servers increasingly answer a tool call with something meant to be looked at rather than read: a chart, a form, a
map, a small dashboard. The `io.modelcontextprotocol/ui` extension (MCP Apps, SEP-1865) delivers that as an HTML
resource the host renders. Freehand cannot ask for it today: `src/freehand/mcp.py` sends `"capabilities": {}` in
`initialize`, has no `resources/read`, and keeps only what `tools/list` and `tools/call` return. A server that ships a
widget therefore degrades to text in the terminal and to nothing at all in `freehand web`.

The host half has a shape here already. `src/freehand/html_preview.py` serves untrusted HTML from a second loopback
server on its own port, away from the authenticated application origin, behind a restrictive `Content-Security-Policy`.
What is missing is the MCP half — capability negotiation, a resource reader — and the bridge SEP-1865 requires of
a web
host: a sandbox proxy between the page and the widget.

## What Changes

- `src/freehand/mcp.py`: declare the extension under SEP-1724's mechanism,
  `capabilities.extensions["io.modelcontextprotocol/ui"] = {"mimeTypes": ["text/html;profile=mcp-app"]}`, keeping
  `PROTOCOL` at `2025-06-18`; keep `_meta.ui` (`resourceUri`, `csp` and the rest) on every tool listing; add
  `Client.read(uri)` on top of the existing `Client.request`; add a shared helper that reports a called
  tool's UI metadata beside its result, reading the tool's listing even when the server never acknowledged the
  extension — a server can declare a UI resource without acking it, and a listing the server refuses costs the
  call nothing but the attempt.
- `src/freehand/mcp.py`, settings: a global `mcp_app_max_bytes` key beside `mcp_servers`, default 15,000,000,
  surfaced in the MCP settings pane, applied to every resource read. It is a ceiling against runaway memory, not a
  target: no real widget is anywhere near it.
- `src/freehand/mcp.py`, settings: a global `mcp_app_view_same_origin` key beside it, off by default, surfaced in
  the MCP settings pane beside the ceiling. Off, a widget's view is opaque, which is what the proxy pattern asks
  for; on, the view keeps its origin on the previews origin, which is what a view framing pages of its own —
  open-artifacts' Shell — needs to boot. It widens the sandbox and nothing else: declared domains stay the only
  sources, and the view's URL still holds no token.
- `src/freehand/cli.py`: `freehand mcp read-resource <server> <uri>`, where a `ui://` resource prints its size and mime
  type and gives its bytes only to `--out <path>`, so a widget never lands in the model's context. A tool's resource
  URI and declared domains appear in `freehand mcp tools <server> <tool>`. `freehand mcp call` ends with one
  machine-readable `mcp-ui:` line, and `--json` carries the same fields inside the object with no marker line.
- `src/freehand/html_preview.py`: the previews origin grows a widget registry — one grant per mounted widget, capped,
  dropped when its frame closes and at shutdown — and two dynamic routes: a sandbox proxy page, and the view document
  served with the CSP composed from the domains the server declared.
- `src/freehand/server.py` / `control.py`: `GET /api/mcp/resource?server=&uri=` and `POST /api/mcp/call`, behind the
  page's existing auth and CSRF check, limited to this person's servers, with the rule that a widget may only call the
  server it came from — unless the person allows more — enforced here rather than in the page.
- `src/freehand/web/`: a plain-JS MCP Apps host. It mounts the previews-origin proxy for a turn carrying a UI payload,
  answers `ui/initialize` with `hostContext`, pushes tool input and result after the view's `initialized`, forwards a
  view's `tools/call` to `POST /api/mcp/call`, puts a view's `ui/message` in the composer, resizes on
  `ui/notifications/size-changed`, and checks the source of every inbound `postMessage`.
- `src/freehand/web/`: a collapsed card in the transcript per widget, mounting its frame on first expand and finding
  it again after a reload from the marker line in the replayed output, plus a titlebar clip button that moves the one
  live frame into a preview-drawer tab.
- `tests/`: a mock stdio server advertising the extension and serving `_meta.ui` and HTML; no real API.

Out of scope: any npm package or bundler, and anything in `src/freehand/runtime/` (it stays stdlib-only Python 3.9).
Freehand keeps one model tool, bash: a widget's `tools/call` is proxied to `freehand mcp call`, never turned into a
native tool schema. Also out of scope, answered `-32601 not supported` and written down in the design:
`ui/open-link`, `ui/request-display-mode`, `notifications/message`, `ui/notifications/tool-input-partial`,
`_meta.ui.permissions`, `_meta.ui.domain` and `resources/list`.

## Impact

- Affected specs: `mcp-apps` (new capability).
- Affected code: `src/freehand/mcp.py`, `src/freehand/cli.py`, `src/freehand/server.py`, `src/freehand/control.py`,
  `src/freehand/html_preview.py`, `src/freehand/web/app.js`, `src/freehand/web/index.html`,
  `src/freehand/web/app.css`, `tests/`. `desktop/` needs nothing: it guards only top-level navigation, so a frame from
  the previews origin loads there unchanged.
- Security: the widget is untrusted HTML. It runs in a frame that cannot reach Freehand's origin, holds no Freehand
  token in its URL, is served from its own loopback origin with a CSP composed from the domains the server declared,
  and its `tools/call` is refused unless it names the server it came from or the person allowed that server this
  session. The previews origin never contacts the app origin, an MCP server or the filesystem.
- Two departures from `AGENTS.md`, both deliberate and both about the widget surface rather than the agent loop:
  `freehand mcp call` gains a line the model reads from bash (CLI output is not one of the protected model-visible
  surfaces), and a widget asking to call another server raises a confirmation, which is an approval prompt of a kind
  the rule says not to add for the model's own tools.
- Depends on nothing; `add-mcp-skills` builds on the resource reader added here.
