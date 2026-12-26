## 1. MCP client (src/freehand/mcp.py)

- [x] 1.1 Advertise the extension as `capabilities.extensions["io.modelcontextprotocol/ui"]` with `mimeTypes`
      `["text/html;profile=mcp-app"]`, leaving `PROTOCOL` at `2025-06-18`
- [x] 1.2 Add `Client.read(uri)` sending `resources/read`, with the same error handling as `Client.call`
- [x] 1.3 Keep `_meta.ui` (`resourceUri`, `csp` and the rest) on every entry `Client.tools()` and
      `PersistentClient.tools()` return
- [x] 1.4 Add a shared helper reporting a called tool's `_meta.ui` next to its result
- [x] 1.5 Refuse a read past `mcp_app_max_bytes`, naming the ceiling in the error

## 2. Size ceiling setting

- [x] 2.1 Add the global `mcp_app_max_bytes` key beside `mcp_servers` in `~/.freehand/config.json`, default 15,000,000
- [x] 2.2 Surface it in the existing MCP settings pane, in the "Tools" group

## 3. Command line (src/freehand/cli.py)

- [x] 3.1 Add `freehand mcp read-resource <server> <uri>`, printing an ordinary resource's text and mime type
- [x] 3.2 For a `ui://` resource, print only its size and mime type, and write the bytes only to `--out <path>`
- [x] 3.3 Show a tool's resource URI and declared domains in `freehand mcp tools <server> <tool>`
- [x] 3.4 End `freehand mcp call` output with the `mcp-ui:` line when the tool declared a resource, and carry the same
      fields under `--json` with no marker line
- [x] 3.5 Keep exit statuses unchanged: non-zero on `isError` and on MCP errors

## 4. Previews origin (src/freehand/html_preview.py)

- [x] 4.1 Add a widget registry beside the file-preview roots: one grant per mounted widget, capped, dropped when the
      frame closes and at `close()`
- [x] 4.2 Add a route serving the sandbox proxy page, and a route serving a widget's document with its composed CSP
- [x] 4.3 Compose the policy from `resourceDomains`, `connectDomains`, `frameDomains` and `baseUriDomains`, defaulting
      every absent directive to `'none'` and never widening to `'unsafe-*'` or `*`
- [x] 4.4 Refuse a document past `mcp_app_max_bytes`, and keep the previews origin free of any contact with the app
      origin, an MCP server or the filesystem

## 5. Local web API (src/freehand/server.py, src/freehand/control.py)

- [x] 5.1 Add `GET /api/mcp/resource?server=&uri=` returning the document, its mime type and the declared domains,
      behind the page auth
- [x] 5.2 Add `POST /api/mcp/call` proxying `{server, tool, arguments}`, with the same auth and CSRF check
- [x] 5.3 Refuse a server that is not in this person's `mcp_servers`
- [x] 5.4 Enforce the owning-server rule here, from the page's mount record: a server other than the widget's own is
      refused unless the person allowed it this session, and the allowance is held by the server, not the page
- [x] 5.5 Cap response and request sizes the way the other API routes do

## 6. Host bridge (src/freehand/web/)

- [x] 6.1 Detect the `mcp-ui:` line in a turn's output and draw a collapsed card naming the server and tool
- [x] 6.2 Mount the previews-origin proxy on first expand, pushing the document to it under the widget's grant
- [x] 6.3 Implement the plain-JS host: answer `ui/initialize` with protocol version, name, version and `hostContext`
      (tool info, theme, `containerDimensions` height ceiling)
- [x] 6.4 Send the view nothing before its `initialized`, then push `ui/notifications/tool-input` and
      `ui/notifications/tool-result`
- [x] 6.5 Forward a view's `tools/call` to `POST /api/mcp/call` and return the response, asking the person first when
      the server is not the widget's own
- [x] 6.6 Place a view's `ui/message` in the composer for role `user` only, and answer a JSON-RPC error otherwise
- [x] 6.7 Handle `ui/notifications/size-changed` up to the ceiling, and honour `prefersBorder`
- [x] 6.8 Answer `-32601 not supported` for `ui/open-link`, `ui/request-display-mode`, `notifications/message` and
      `ui/notifications/tool-input-partial`
- [x] 6.9 Check the source of every inbound `postMessage` before acting on it
- [x] 6.10 Keep the host free of dependencies and build steps: no bundler, no npm package in `src/freehand/web/`

## 7. Conversation and preview tab (src/freehand/web/)

- [x] 7.1 Find a widget again after a reload from the replayed output, and leave the turn's text alone when the
      resource no longer reads
- [x] 7.2 Add the clip control, moving the one live frame into a preview-drawer tab keyed by the widget rather than a
      path, and putting it back when the tab closes

## 8. Tests

- [x] 8.1 Add a mock stdio server under `tests/` advertising the extension and serving `_meta.ui` and HTML
- [x] 8.2 Test that `initialize` carries the extensions capability, and that a server ignoring it still works
- [x] 8.3 Test `read-resource` for an ordinary resource, a `ui://` resource, `--out`, an unknown server and a missing
      resource
- [x] 8.4 Test the `mcp call` marker and its `--json` envelope, including that nothing follows the marker
- [x] 8.5 Test the size ceiling on both the read and the serve, with the setting changed
- [x] 8.6 Test both web endpoints: success, foreign origin 403, unconfigured server refused, and a foreign server
      refused until allowed
- [x] 8.7 Test the composed CSP for each declared-domain combination, and the default when a server declares nothing
- [x] 8.8 Add a browser test, needing no real model, asserting the proxy's origin differs from the app's, the
      `sandbox` attributes of both frames, and the document's CSP header
- [x] 8.9 Run `uv run pyflakes src tests` and the affected test files while iterating

## 9. Release checks

- [x] 9.1 Confirm `src/freehand/runtime/` was not touched, so the stdlib-only Python 3.9 check still passes
- [x] 9.2 Confirm no dependency was added to `pyproject.toml`, and nothing was added to `desktop/`

## 10. What building it turned up

Every task above was in the plan. These were not, and each shipped with the test that would have caught it.

- [x] 10.1 Fix the bridge's constructor, which assigned its fields the Python way and left `this.frame` unset
- [x] 10.2 Relay the host's messages into the view, so a widget receives its `ui/initialize` answer and its call
- [x] 10.3 Assert the handshake completes in the browser test, not only the frames' origins and `sandbox` attributes
- [x] 10.4 Make the card's clip control a way back to the widget, and give the frame back when its tab closes
- [x] 10.5 Put the frame back in its card when the preview drawer closes, so no widget is left where nobody can see it
- [x] 10.6 Install the branch locally and drive a real widget through the page, which is what found 10.1 and 10.2
- [x] 10.7 Let a tool's declared UI resource carry the marker even when the server never acked the extension: the
      ack had gated the listing lookup, so servers that declare `_meta.ui` without acking — open-artifacts 0.31.2
      among them — shipped widgets no page would mount. The declaration is what the spec asks for, and a listing
      a server refuses loses the marker and nothing else
- [x] 10.8 Ride a JSON answer to the view as `structuredContent`, not text alone: a view that renders from it
      (open-artifacts' 0.31.2) waits for it and never falls back to text, so the widget sat on Loading… forever
- [x] 10.9 Let the person grant a widget's view its own origin: `mcp_app_view_same_origin`, off by default beside
      the ceiling in the MCP settings, widens the proxy's view frame and the view document's sandbox directive to
      `allow-scripts allow-same-origin` and nothing else. An opaque view cannot boot a page that frames pages of
      its own — open-artifacts' Shell fetches same-origin, and an opaque origin sends `Origin: null`, which is
      refused — so the grant is the person's to make
- [x] 10.10 Find the answer inside messy output: a command chained before the call, or clipped by a pipe, leaves
      text around the call's JSON answer, the whole-text parse failed, and the view sat on Loading… again. The
      bridge now rides the last complete JSON object in the printed text as `structuredContent`; a fragment with
      no whole object stays content alone

## Recovering a call's arguments from its command

- [x] 1. Read the arguments from a command that quotes its JSON in double quotes, unescaping what the shell needed
- [x] 2. Say on the card when the command carries no arguments the page can read, rather than leaving a blank frame
- [x] 3. Write both as scenarios, and test them against a widget that hands back the argument it was given

## Keeping a widget's answer out of the model's turn

- [x] 1. Keep a call's structured content aside under a grant when its tool declared a resource, and name the grant
        in the marker instead of printing the payload
- [x] 2. Serve that answer to the page by grant alone: a grant is the whole of a file's name, so no path a server or
        a page supplies can aim the reader anywhere
- [x] 3. Prefer the fetched answer over the command's printed text, and fall back to it when the answer is gone
- [x] 4. Write the answers to a temporary directory the OS reclaims, and keep a test's own out of the shared one

## A turn's widgets in the conversation

- [x] 1. Put a turn's widgets in a card of their own, in the conversation, so they are seen without opening the call
        that drew them, and leave the call a line pointing at them
- [x] 2. Give that card a horizontal strip of the turn's widgets along its top, styled after the conversation's
        vertical rail, and mount only the selected one
- [x] 3. Stop a widget that is no longer selected from answering, so a removed frame cannot post into the composer

## A widget can ask for a tab of its own

- [x] Advertise that the host can open links, which is what lets a view send the ask at all
- [x] Answer a view's ask by opening the address on the desktop, and refuse anything that is not a page
- [x] Show a widget in the turn's body, where the fold keeps it, rather than inside the turn's disclosure

## A widget can ask for the file it made

- [x] Advertise that the host can save a file, which is what lets a view show its own download control
- [x] Save what the view carries, under a name the view cannot turn into a path
- [x] Refuse an ask that carries no file, rather than saving an empty one

## A widget can ask for more room

- [x] Answer a view's ask for a size, and say which size it is in when it first asks
- [x] Lift the card over the conversation rather than moving the frame, which would reload the view
- [x] Let Escape bring a widget back, and refuse a size Freehand has not got

## The panel a widget takes keeps its size

- [x] Not stamp a height the view measured for the card over the panel, which came the widget down to a bar
- [x] Size the frame from the viewport rather than as a flex child, which a details box would not honour
- [x] Put the card's own sizing back when the widget returns to the conversation
