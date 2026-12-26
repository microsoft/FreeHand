# MCP Apps: a widget in the conversation

An MCP server may hand Freehand a document to draw: a chart, a diagram, a panel with buttons of its own. The model
still reaches every server from `bash`, and no widget ever becomes a tool of the model's. A widget is for the person,
and it is drawn where the conversation is.

This is [SEP-1865](https://github.com/modelcontextprotocol/ext-apps), the `io.modelcontextprotocol/ui` extension,
implemented against the published spec rather than an SDK: `src/freehand/web/` has no build step and no dependency, so
the bridge is plain JavaScript.

![A server's widget drawn in the conversation, with the message it suggested waiting in the composer](assets/mcp-apps-widget.png)

## The path a widget takes

1. A call prints its result, then one last line, `mcp-ui: {"server":…,"tool":…,"uri":…,"answer":…}`. Nothing follows
   it, so it survives output clipping and the page can find the widget again when a session is replayed.
2. The page reads that line from the turn's command output and puts the widget in that turn's rail, one frame per
   widget, mounted when it is first shown.
3. The page asks the application origin for the document: `GET /api/mcp/resource?server=…&uri=…`. The origin reads the
   resource from the server, checks it against the ceiling, mints a grant on the previews origin and returns the URL,
   the mime type and the domains the server declared.
4. The page mounts a frame on the **previews origin**. That origin runs a second loopback server
   (`src/freehand/html_preview.py`) which holds the document in memory under a random grant, serves a proxy page in
   the frame, and loads the widget's own document in a nested frame inside it.
5. The proxy and the page speak JSON-RPC over `postMessage`. The host answers `ui/initialize`, says nothing to the
   view before the view's `initialized`, and only then sends the call's arguments and its result.

Three origins are involved and none of them is the authenticated one: Freehand's page, the previews origin holding the
proxy and the document, and the view's frame, which is opaque unless the person says otherwise. No widget URL carries
Freehand's token, and the previews server never contacts an app origin, an MCP server or the filesystem.

## Where each piece lives

- `src/freehand/mcp.py` — the client's side of the extension: the capability in `initialize`, `tool_ui`/`call_ui`,
  `Client.read(uri)`, the ceiling, the marker, and the grant a structured answer waits behind.
- `src/freehand/cli.py` — `freehand mcp call` prints the marker; `freehand mcp read-resource NAME URI` reads a
  resource, and for a `ui://` one reports only its size and mime type unless `--out PATH` names a file.
- `src/freehand/html_preview.py` — the widget registry, the proxy page, and `widget_csp`, the one place a policy is
  built.
- `src/freehand/server.py` — `GET /api/mcp/resource`, `GET /api/mcp/answer`, `POST /api/mcp/call`,
  `POST /api/mcp/allow`, `POST /api/mcp/widget-drop`, and the owning-server rule.
- `src/freehand/web/app.js` — the rail, the card, `WidgetBridge`, and the clip that moves a widget to the preview
  drawer and back.

## What a policy is made of

`_meta.ui.csp` is not a policy. It is a set of declared domains — `connectDomains`, `resourceDomains`,
`frameDomains`, `baseUriDomains` — and the host composes a `Content-Security-Policy` **response header** from them.
Nothing a server sends is used verbatim, an absent directive becomes `'none'`, nothing is ever widened to `'unsafe-*'`
or `*`, and a header is used rather than a `<meta>` because a document can rewrite its own markup and not its headers.

The view's frame is `sandbox="allow-scripts"`: an opaque origin, so a widget holds no storage and its fetches leave as
`Origin: null`. `mcp_app_view_same_origin` in `~/.freehand/config.json` is the one grant that changes this, for servers
whose view fetches its own assets and refuses a null origin. It moves the view onto the previews origin — never
Freehand's — and it holds no token either way.

## What a widget may ask for

| Ask | What Freehand does |
| --- | --- |
| `tools/call` | Proxied to the server the widget came from. Another server is refused until the person allows it. |
| `ui/message` | Its text goes into the composer for the person to send. Never sent for them. |
| `ui/open-link` | The browser opens it, as any other link Freehand opens. |
| `ui/download-file` | The browser saves it, with the person's own download settings. |
| `ui/request-display-mode` | `inline` or `fullscreen`; the card changes under the widget. |
| `ui/notifications/size-changed` | The frame resizes, up to what the host told it. |

Everything else the extension allows is answered `-32601 not supported`: `notifications/message`,
`ui/notifications/tool-input-partial`, `_meta.ui.permissions`, `_meta.ui.domain`.

The owning-server rule is enforced on the application origin, from the page's own mount record, because a frame that
can postMessage can also lie about where it came from. A widget may call its own server's tools with arguments it
chooses, with no model in the loop; that is the risk this design accepts, and every other server needs the person's
confirmation, remembered for the session only.

## What the model sees

Only the marker, and only its shape. A call whose tool declared a resource ends with the marker line; the exit status
is unchanged, so a model reading the output today keeps working. A structured answer never enters the turn: it waits
in a private temporary directory under a grant, and the page fetches it with `GET /api/mcp/answer?grant=…`. Printing a
17 kB diagram would put it in the model's context for nothing. Nothing deletes a grant sooner than the OS reclaims the
directory, and the grant is the whole of a file's name, so no caller can reach a path a server or a page supplied.

The declaration is the evidence that a tool has a widget, not the server's acknowledgement of the extension. Servers
in the wild declare `_meta.ui.resourceUri` and serve the document while never acking the extension, so the tool
listing is consulted whatever the acknowledgement said.

Two settings live in `~/.freehand/config.json`, beside `mcp_servers`, and both are shown in the MCP settings pane:
`mcp_app_max_bytes` (default 15,000,000, applied on the read and again on the serve) and `mcp_app_view_same_origin`.

## Checking it

`tests/test_mcp_apps.py` runs fake stdio servers, so no test reaches a network or a real model.
`tests/test_web_mcp_apps.py` covers the endpoints, the owning-server rule and the composed policy, and one of its
tests drives a real headless Chromium: it asserts the widget's frame sits on another origin, that the two frames carry
different `sandbox` attributes, and that the handshake completes, since a widget that never received its
`ui/initialize` answer looks identical to one that rendered nothing.

Real servers are worth trying, and [docs/mcp-apps/openflowkit.md](mcp-apps/openflowkit.md) walks through one.
