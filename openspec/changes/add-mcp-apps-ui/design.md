# Design: MCP Apps in Freehand

## What SEP-1865 asks of a web host

Three things in the extension decide the shape here, and two of them contradict the first draft of this change:

- The capability is declared through SEP-1724's extensions mechanism, as
  `capabilities.extensions["io.modelcontextprotocol/ui"] = {"mimeTypes": ["text/html;profile=mcp-app"]}`, not as a
  bare key in `capabilities`.
- A web host MUST put a sandbox proxy between the page and the view: host and sandbox have different origins, the
  sandbox carries `allow-scripts` and `allow-same-origin`, the sandbox loads the view's raw HTML with the CSP the
  server declared, and the host sends the view nothing before the view's `initialized` notification.
- Sizing is a `hostContext.containerDimensions` the host sets, answered by `ui/notifications/size-changed` — with a
  `d`, not `size-change`.

## Where the pieces go

`src/freehand/mcp.py` already owns every JSON-RPC conversation with a server: `Client.request` sends one message and
answers anything it cannot with "not supported". `resources/read` needs no new transport, only one more `request`. The
capability is one more nested dict in the `initialize` params `Client.__enter__` sends today, so a server that has not
heard of the extension answers exactly what it answers now. `PROTOCOL` stays `2025-06-18`: the extension is optional
and a server that does not implement it ignores the key.

The MCP client is not part of the agent loop, so nothing here touches `src/freehand/runtime/`.

## Why the widget lives on the previews origin

The first draft of this change said Freehand's HTML preview is served from a same-origin URL and mounted in a frame
with `sandbox="allow-scripts"`. It is not. `src/freehand/html_preview.py` starts a second `127.0.0.1` server on an
ephemeral port, hands out a random grant per directory root, serves every document with
`Content-Security-Policy: sandbox allow-scripts; default-src 'none'; …`, and never touches the authenticated origin.
That separation is what SEP-1865 demands of a web host, so the widget goes there rather than beside `index.html`, and
the claim in the earlier draft is corrected here rather than coded around.

The previews server serves static files from a directory today. It grows a second, separate registry for widgets: one
grant per mounted widget instance, capped, dropped when its frame closes and at server shutdown, never shared with a
file-preview grant. Per instance means a stale or hostile widget keeps no live URL after the person closes it.

Two dynamic routes serve the widget. A proxy page, loaded in a frame with `allow-scripts allow-same-origin` on the
previews origin, is what the app page talks to. The view document is loaded from its own URL in a nested frame with
`sandbox="allow-scripts"`, so its CSP arrives as a real response header rather than a `<meta>` injected into untrusted
markup — a header is the only enforcement that cannot be edited away by the document itself.

The nested frame's sandbox is where the person's setting lands. An opaque view cannot boot a page that frames pages
of its own: open-artifacts' Shell fetches its boot API and assets same-origin, and from an opaque origin every fetch
leaves as `Origin: null`, which the daemon refuses. `mcp_app_view_same_origin`, off by default, is the one grant:
the proxy's view iframe and the view document's own sandbox directive both widen to `allow-scripts
allow-same-origin`, and nothing else changes. The view's origin becomes the previews origin — never Freehand's — and
it still holds no token, so the risk below names what the grant costs and the spec keeps the default.

The previews origin is a passive store. The app page pushes a widget's bytes once, under the grant; the proxy reads
them back. The previews server never contacts Freehand's app origin, never contacts an MCP server, and never reads the
filesystem. That is what makes "no Freehand token in its URL" true rather than aspirational: the untrusted origin holds
no credential and makes no request we did not already authorise.

## How the CSP is composed

`_meta.ui.csp` is not a policy. It is a set of declared domains — `connectDomains`, `resourceDomains`, `frameDomains`,
`baseUriDomains` — and the host builds the header from them, in one Python place, never from a string a server sent:

```
default-src 'none'; object-src 'none'; base-uri <baseUriDomains or 'none'>; frame-src <frameDomains or 'none'>;
script-src 'unsafe-inline' <resourceDomains + previews origin>; style-src …; img-src data: blob: …;
connect-src <connectDomains + previews origin>; …
```

A server that declares nothing gets the previews server's existing restrictive default, so an absent declaration is a
floor rather than an open door. No declared domain is ever widened to `'unsafe-*'` or `*`, and a domain the server
names cannot reach Freehand's origin: the frame is opaque to it either way.

The size ceiling `mcp_app_max_bytes` (default 15,000,000) is applied twice, on the read and again on the serve, so a
runaway resource cannot fill memory on either side of the bridge.

## The postMessage bridge

One listener per mounted proxy, filtered on `event.source === proxy.contentWindow`. Every inbound message is
JSON-RPC 2.0. The host answers `ui/initialize` with its protocol version, `freehand` and its version, and a
`hostContext` of `toolInfo`, the app's current `theme`, and `containerDimensions` with a `maxHeight` so a flexible view
knows to size itself. Nothing is sent to the view before its `initialized` notification; after it, the call's arguments
and then its result follow, and `ui/notifications/size-changed` resizes the frame up to the ceiling.

The page holds the call's result as the text the command printed. A view that renders from `structuredContent` —
open-artifacts' 0.31.2 view waits for it and never falls back to text — would sit on its loading notice forever,
so when the text carries a JSON object the host rides the last complete one along as `structuredContent` as
well: a command chained before the call leaves its own document in the text, and the call's answer is the last
object in it. Text with no complete JSON object stays content alone; the view loses nothing it could have rendered.

A view's `tools/call` is proxied to the same MCP client the CLI uses, so a widget cannot reach a server the model could
not — and, more strictly, not to a server other than the one the widget came from. That rule is enforced on the app
origin, where the credentials are, from the page's own mount record; the page never takes the owning server from a
frame's message, because a frame that can postMessage can also lie. Calling any other configured server needs the
person's confirmation, offered once per call with "Allow once" and "Always allow for `<server>` in this session".

A view's `ui/message` goes to the composer, not to the turn. Its text appears in the input for the person to send, and
only `role: "user"` is accepted. A widget therefore cannot make the agent act in the person's name without a
keystroke, which is the one place SEP-1865's "host MAY request user consent" is read as a requirement rather than an
option. Everything else the extension allows and this change does not build — `ui/open-link`,
`ui/request-display-mode`, `notifications/message`, `tool-input-partial`, `_meta.ui.permissions`, `_meta.ui.domain` —
is answered `-32601 not supported`, the same answer `Client.request` already gives a server's own requests.
`prefersBorder` is the one exception worth honouring: it decides whether the host draws its own border around the
frame.

## What the model sees

The model still reaches servers from bash, and one tool schema never appears in its context because of this. A call
whose tool declared a resource ends with a single line — `mcp-ui: {"server":…,"tool":…,"uri":…}` — printed last,
after the result text, and nothing follows it. Printed last is deliberate: `control.py`'s `clip()` keeps the head
and the tail of a long output, and the live view keeps the last 6000 characters, so a trailing marker survives both,
and the page can find the widget again when it replays the turn after a reload. `--json` carries the same fields
inside the object and prints no marker, so it stays one `json.loads`.

The declaration is the evidence, not the acknowledgement. The first build consulted the tool listing only for a
server that acknowledged the extension in its `initialize` answer — an optimisation that misread the ack as
permission. Servers in the wild, open-artifacts 0.31.2 among them, declare `_meta.ui.resourceUri` on their tools
and serve the `ui://` document while never acking the extension, and their widgets stayed cards no page would
mount. A call whose result carries no `_meta.ui` therefore consults the listing whatever the ack said; one whose
result carries `_meta.ui` pays no extra lookup, and a listing a server refuses or cannot answer loses the marker
and nothing else — the call already succeeded.

`freehand mcp read-resource` prints an ordinary resource's text, and for a `ui://` resource only its size and mime
type, giving the bytes to `--out <path>`. Without that rule a model that followed a marker to its source would pull
megabytes of markup into its context for nothing.

## Decisions

- No `@modelcontextprotocol/ext-apps` npm package. `src/freehand/web/` has no build step and no dependency; the bridge
  is plain JavaScript against a pattern this repository already has.
- Nothing in `src/freehand/runtime/`. The MCP client is not part of the agent loop, and that directory is
  stdlib-only Python 3.9 because it is copied into benchmark containers.
- The widget appears as a collapsed card in the transcript, mounting its frame on first expand, and the titlebar clip
  button *moves* that one frame into a preview-drawer tab rather than mounting a second one: one widget is one frame
  with one `tools/call` authority, and two frames would double the surface and desynchronise its state. A tab's
  identity is `mcp:<server>/<uri>` plus the call id, since `fileTabs` is keyed by path and is not persisted.
- `desktop/` is untouched. It guards top-level navigation only and compares `event.sender` on IPC, so a frame from the
  previews origin loads unchanged.

## Risks

- Server-declared HTML is untrusted. The opaque inner frame by default, the CSP composed from declared domains, the
  passive separate origin and the source check on every inbound message are what stand between it and this person's
  machine; each has a scenario in the spec so a test can pin it. `mcp_app_view_same_origin` trades the opacity for
  the person's own say-so: a granted view sits on the previews origin with its storage and can read what that origin
  holds — other widgets' grants included — so it stays off unless a widget needs it.
- Finding widgets after a reload depends on the marker surviving output clipping. If a future change clips the tail
  differently, widget cards stop reappearing; nothing breaks and no text is lost.
- `freehand mcp call` output changes shape for tools with a UI resource. The marker is additive and the exit status is
  unchanged, so a model reading it today keeps working.
- A widget can call its own server's tools with arguments it chooses, with no model in the loop. The confirm dialog
  covers every other server; the owning server's tools remain reachable, which is the risk this change accepts.

## What the implementation found

Two things only became clear in the code, and both are recorded here rather than left in a commit message.

A view's `tools/call` names a *tool*, not a server: in MCP Apps the view talks to the server that owns its resource,
and the host chooses which server that is. So the confirm dialog for another server has no trigger from a
spec-compliant widget. It is still wired — if the application origin ever refuses a call, the page asks the person and
retries once — and the refusal itself stays on the server, where the credentials are, as the defence it was designed
to be.

`GET /api/mcp/resource` returns the document, its mime type, the declared domains *and* the previews-origin URL, since
minting the grant is what the page needs to mount the frame. The page never uses the document itself.

Two faults in the first cut of the host were found only by driving a widget in a real browser, and both are worth
writing down because neither was visible from the page's own code.

The bridge wrote its constructor's fields the way Python writes a tuple, `this.a, this.b = a, b`, which in JavaScript
assigns only the last. Every inbound message then threw on a frame that had never been set, so the host was deaf and
the widget sat in a blank frame. The second: the proxy relayed a view's messages out to the page and nothing back in,
so a widget never saw the host's answer to its `ui/initialize` and never sent `initialized`. The browser test now
asserts the handshake completes — the frame resizes and the widget's message reaches the composer — the only
part of a mounted widget the page can observe, since the view is on another origin.

The clip control was also wrong in a way the person noticed before the tests did. Closing the preview drawer left the
widget in a tab nobody could see while the card still claimed a preview, and closing the tab left the card's control
dead. A widget belongs to the conversation it came from, so the drawer is somewhere it can visit rather than somewhere
it can be left: closing the drawer, as closing the tab, hands the frame back to its card.
