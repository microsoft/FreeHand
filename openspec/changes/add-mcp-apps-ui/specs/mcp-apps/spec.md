## ADDED Requirements

### Requirement: The client declares the MCP Apps capability

Freehand's MCP client SHALL declare the `io.modelcontextprotocol/ui` extension in the `capabilities.extensions` of its
`initialize` request, with the mime types it can render, and SHALL connect unchanged to a server that does not answer
it.

#### Scenario: A server that understands the extension

- **WHEN** Freehand connects to a server whose `initialize` result acknowledges `io.modelcontextprotocol/ui`
- **THEN** the connection is usable for `tools/list` and `tools/call` exactly as before
- **AND** the session knows the server may return UI resources

#### Scenario: The declared capability is the extensions shape

- **WHEN** the client sends `initialize`
- **THEN** `capabilities.extensions["io.modelcontextprotocol/ui"]` carries
  `mimeTypes` naming `text/html;profile=mcp-app`
- **AND** the MCP `protocolVersion` is unchanged from what Freehand sends today

#### Scenario: A server that ignores the extension

- **WHEN** Freehand connects to a server whose `initialize` result does not mention the extension
- **THEN** `freehand mcp tools <server>` lists its tools with no change in output
- **AND** no error or warning is printed about the capability

### Requirement: A tool's UI metadata survives the tool listing

`freehand mcp tools <server> <tool>` SHALL show the tool's `_meta.ui.resourceUri` and the domains its `_meta.ui.csp`
declares, and SHALL print the same output as today for a tool that declares none.

#### Scenario: A tool that declares a resource

- **WHEN** the model runs `freehand mcp tools widget charts` against a tool carrying `_meta.ui.resourceUri`
- **THEN** the printed schema includes the resource URI and the domains the server declared
- **AND** the rest of the tool's description and input schema is printed unchanged

#### Scenario: A tool that declares nothing

- **WHEN** the model runs `freehand mcp tools widget plain` against a tool with no `_meta`
- **THEN** the output is byte-for-byte what it is today

### Requirement: Resources are read by URI from one named server, under a size ceiling

`Client.read` SHALL send a `resources/read` request to one named server and SHALL refuse a server Freehand has not been
configured with. No read SHALL return more than the `mcp_app_max_bytes` setting allows.

#### Scenario: Reading a resource

- **WHEN** Freehand reads a URI from `widget`
- **THEN** it sends `resources/read` with that URI to `widget` only
- **AND** the returned contents are handed back with their mime type

#### Scenario: Reading from the wrong server

- **WHEN** a URI is read from a server that does not serve it
- **THEN** the read raises with the server's JSON-RPC error in words
- **AND** no request is made to any other configured server

#### Scenario: A resource past the ceiling

- **WHEN** a resource is larger than `mcp_app_max_bytes`, whose default is 15,000,000 bytes
- **THEN** the read fails with a message naming the ceiling
- **AND** the setting is read from the person's configuration beside `mcp_servers`

### Requirement: The command line reads resources without pouring them into the model's context

`freehand mcp read-resource <server> <uri>` SHALL print an ordinary resource's text and mime type. For a `ui://`
resource it SHALL print only the document's size and mime type, and SHALL write the bytes to a file only when
`--out <path>` is given.

#### Scenario: Reading an ordinary resource

- **WHEN** the model runs `freehand mcp read-resource widget notes://today`
- **THEN** the returned text is printed and its mime type is named

#### Scenario: Reading a UI resource

- **WHEN** the model runs `freehand mcp read-resource widget ui://charts/main`
- **THEN** the output names the document's size and its `text/html;profile=mcp-app` mime type
- **AND** no markup is printed

#### Scenario: Asking for the markup

- **WHEN** the same command is run with `--out widget.html`
- **THEN** the document is written to that path and the printed summary says so

### Requirement: A call that carries a UI resource says so

`freehand mcp call` SHALL print the tool's result text as today and, when the tool declared `_meta.ui.resourceUri`,
SHALL end its output with one machine-readable line naming the server, the tool and the resource URI. Nothing SHALL
follow that line. The tool's declaration in its listing SHALL suffice whether or not the server acknowledged the
extension in its `initialize` answer.

#### Scenario: Calling a tool with a widget

- **WHEN** the model runs `freehand mcp call widget charts '{"range":"week"}'` on a tool with a declared resource
- **THEN** the result text is printed first, as today
- **AND** the last line is `mcp-ui:` with the server, the tool and the resource URI as JSON

#### Scenario: Asking for JSON

- **WHEN** the same call is made with `--json`
- **THEN** the result and its UI metadata are reported as one JSON object
- **AND** no marker line is printed, so the output is one `json.loads`
- **AND** the exit status still follows the tool's `isError`

#### Scenario: A server that never acknowledged the extension

- **WHEN** the called tool's server declared the resource in its tool listing but its `initialize` answer never
  mentioned the extension
- **THEN** the marker is printed exactly as it is for a server that acknowledged the extension
- **AND** the same fields ride in the `--json` envelope

#### Scenario: A server that cannot answer the tool listing

- **WHEN** a call's server refuses `tools/list` and the call's result carries no `_meta.ui`
- **THEN** the call stands, with its result text as today
- **AND** no marker is printed and no error is raised about the listing

### Requirement: The web server exposes UI resources and proxies widget calls

`freehand web` SHALL serve `GET /api/mcp/resource?server=<name>&uri=<uri>` and accept `POST /api/mcp/call`, both
behind the existing page auth and CSRF check and both limited to the servers this person configured.

#### Scenario: The page asks for a widget's HTML

- **WHEN** an authenticated request arrives for `GET /api/mcp/resource?server=widget&uri=ui%3A%2F%2Fcharts%2Fmain`
- **THEN** the response carries the document, its mime type and the domains the server declared
- **AND** the server named in the query is the only one contacted

#### Scenario: A request that is not from Freehand's page

- **WHEN** a POST to `/api/mcp/call` arrives without the page's token or from a foreign origin
- **THEN** it is refused with the same 403 the other API routes return
- **AND** no MCP server is contacted

#### Scenario: A widget calls a server it did not come from

- **WHEN** a frame's `tools/call` names a server other than the one its widget was mounted from, and the person has
  not allowed that server this session
- **THEN** the request is refused on the server, before any MCP call is made
- **AND** the refusal does not depend on what the frame said about its own origin

#### Scenario: The person allows another server

- **WHEN** the person chooses "Always allow" for a server a widget asked to call
- **THEN** that server is reachable from this widget for the rest of the session
- **AND** the allowance is not remembered after the session ends

### Requirement: A widget's document is served from its own origin under a composed policy

The widget's HTML SHALL be served from the previews loopback origin, never from the authenticated application origin,
with a `Content-Security-Policy` header composed from the domains the server declared. The page SHALL hold no widget
markup of its own.

#### Scenario: The document is served

- **WHEN** the proxy frame loads the view document from its own origin
- **THEN** the response carries a `Content-Security-Policy` header built from `resourceDomains`, `connectDomains`,
  `frameDomains` and `baseUriDomains`
- **AND** `object-src` is `'none'` and a directive with no declared domain is `'none'`

#### Scenario: The server declares nothing

- **WHEN** a widget's `_meta.ui.csp` is absent
- **THEN** the document is served under the previews origin's existing restrictive default
- **AND** no directive is widened to `'unsafe-*'` or `*` by anything a server declared

#### Scenario: The previews origin reaches out

- **WHEN** a widget's document is served
- **THEN** the previews server has contacted no other origin, no MCP server and read no file
- **AND** the bytes it serves are the ones the app page pushed under that widget's grant

#### Scenario: The document is past the ceiling

- **WHEN** a document larger than `mcp_app_max_bytes` is asked for
- **THEN** it is refused rather than served

### Requirement: The page and the widget are separated by a sandbox proxy

Freehand's page SHALL be a web host in the sense of SEP-1865: it SHALL talk to the widget through a proxy on a
different origin, and the widget's frame SHALL be unable to reach Freehand's origin.

#### Scenario: A widget appears in a session

- **WHEN** a session's turn carries a UI resource and the person expands its card
- **THEN** a proxy frame from the previews origin is mounted, with `allow-scripts allow-same-origin`
- **AND** inside it the view's frame carries `sandbox="allow-scripts"` and no `allow-same-origin`, unless the
  `mcp_app_view_same_origin` setting is on
- **AND** the view's URL holds no Freehand token and no referrer

#### Scenario: The widget tries to read the page

- **WHEN** a widget's script attempts to reach Freehand's origin, cookies or storage
- **THEN** the frame has no access to them, because it is opaque to that origin
- **AND** any request it makes without the session token is refused by the server

#### Scenario: The person lets a view keep its own origin

- **WHEN** `mcp_app_view_same_origin` is on and a widget is mounted
- **THEN** the proxy's view frame carries `sandbox="allow-scripts allow-same-origin"` and the view document's
  policy opens with the same sandbox directive
- **AND** the rest of the policy is unchanged: declared domains stay the only sources, and the view's URL still
  holds no Freehand token

#### Scenario: A message arrives from somewhere else

- **WHEN** a `postMessage` reaches the page from a source other than the proxy it mounted
- **THEN** the page ignores it
- **AND** no MCP call and no session message results from it

### Requirement: The widget and the host speak the MCP Apps protocol

The host SHALL answer `ui/initialize` with its protocol version, its name and version and a `hostContext`, SHALL send
the view nothing before the view's `initialized` notification, SHALL push the call's arguments and result after it,
SHALL forward a view's `tools/call` to Freehand's MCP call, and SHALL resize on `ui/notifications/size-changed`.

#### Scenario: A widget starts up

- **WHEN** the view requests `ui/initialize`
- **THEN** the host replies with the extension's protocol version, `freehand`, its version, and a `hostContext`
  carrying the tool's information, the current theme and a `containerDimensions` height ceiling
- **AND** the host then sends `ui/notifications/tool-input` and `ui/notifications/tool-result`

#### Scenario: Nothing precedes the handshake

- **WHEN** a proxy reports it is ready and the host has the widget's document
- **THEN** the document is handed to the proxy for it to load
- **AND** no request or notification is sent to the view before its `initialized` notification

#### Scenario: The printed text carries more than the JSON answer

- **WHEN** the command's printed text carries another document before the call's JSON answer, or a log line after it
- **THEN** the host rides the last complete JSON object in the text as `structuredContent`
- **AND** text holding no complete JSON object rides as content alone, with no `structuredContent`

#### Scenario: A widget resizes

- **WHEN** the view sends `ui/notifications/size-changed` with a height
- **THEN** the frame's height is updated up to the ceiling the host declared
- **AND** the widget fits in the conversation

#### Scenario: A method this change does not build

- **WHEN** a view asks for `ui/open-link`, `ui/request-display-mode` or logs with `notifications/message`
- **THEN** the host answers a JSON-RPC error saying the method is not supported
- **AND** nothing else happens

### Requirement: A widget's message reaches the composer, not the turn

The host SHALL place a view's `ui/message` in the session's composer for the person to send, and SHALL accept only a
message whose role is `user`. The host SHALL NOT send it to the model on the widget's behalf.

#### Scenario: A widget sends a message

- **WHEN** the frame sends `ui/message` with text and role `user`
- **THEN** that text appears in the composer, unsent
- **AND** the turn runs only if the person sends it

#### Scenario: A widget sends something else

- **WHEN** a `ui/message` arrives with a role other than `user`, or without text
- **THEN** the host answers a JSON-RPC error
- **AND** nothing is placed in the composer

### Requirement: A widget appears in the conversation and can be clipped to a preview tab

The web interface SHALL show a card per UI resource in the turn that produced it, SHALL mount the frame when the card
is expanded, SHALL find the resource again when the session is replayed, and SHALL offer a clip control that moves the
frame into a preview-drawer tab.

#### Scenario: A widget appears in the conversation

- **WHEN** a turn's command output ends with the `mcp-ui:` line
- **THEN** a card for it appears in that turn's rail, open, naming the server and tool, without the call being opened
- **AND** the call keeps a line pointing at the turn's rail rather than a second copy of the widget

#### Scenario: A turn's widgets share one card

- **WHEN** several calls in one turn drew a widget
- **THEN** one card holds a strip of them along its top, and the selected widget's frame below it
- **AND** choosing another in the strip mounts that one and unmounts the one before it, so a widget owns one frame

#### Scenario: A widget asks for its page in a browser tab

- **WHEN** a view the person can see asks the host to open a page in a browser, and the address is an http or
  https one
- **THEN** the host tells the view in its `ui/initialize` reply that it can open links, so a view holding to the
  protocol sends the ask at all
- **AND** the host opens the address on the desktop and answers the view with a result
- **AND** the page the view is showing is never the thing opened: it is the address the view asked for

#### Scenario: A widget asks for more room than the conversation gives it

- **WHEN** a view asks the host for a size it can show
- **THEN** the host answers with the size it put the view in, and the view is told which size it is already in when
  it first asks what the host can do
- **AND** the frame is left where it is, because a frame moved out of the document is a fresh frame and the view
  would lose whatever it was showing
- **AND** Escape brings a view that has taken the whole screen back to the conversation

#### Scenario: A widget that has taken the whole screen keeps it

- **WHEN** a view in the whole screen reports the size it has — which it does whenever its shape changes, and the
  change of shape is what started the report
- **THEN** the panel keeps the size it was given, rather than taking the reported height over it
- **AND** the widget is still readable: it does not come down to the bar the view was measuring

#### Scenario: A widget that comes back to the conversation is sized by the card again

- **WHEN** a view in the whole screen comes back to the conversation
- **THEN** the height it reports for the card is the one that stands, and the widget is not left at the height it
  took in the panel

#### Scenario: A widget asks for a size the host has not got

- **WHEN** a view asks for a size the host cannot show
- **THEN** the host says so, rather than leaving the view waiting for room that never arrives

#### Scenario: A widget asks for the file it made to be saved

- **WHEN** a view the person can see asks the host to save a file it carries, and the host can save
- **THEN** the host told the view in its `ui/initialize` reply that it can save, so a view holding to the protocol
  shows its own download control at all
- **AND** the file is saved by the browser, under the name the view suggested, in whatever place the person's own
  browser saves to
- **AND** no path from the view is used to decide where the file goes, and the view is answered with a result

#### Scenario: A widget's name for the file tries to be a path

- **WHEN** a view asks for a file under a name that carries separators or leads with dots
- **THEN** the file is saved under a plain name, and the ask decides neither the place nor the shape of a path

#### Scenario: A widget asks to save a file it did not send

- **WHEN** a view asks the host to save a file and carries none of it
- **THEN** the host refuses rather than saving an empty file, and answers the view with an error

#### Scenario: A view asks the host to open something that is not a page

- **WHEN** a view asks the host to open an address that is not an http or https one
- **THEN** the host refuses it and answers the view with an error, which is how the view comes to offer the
  address for the person to copy instead
- **AND** nothing is handed to the desktop

#### Scenario: The turn it belongs to is shut

- **WHEN** a turn's widget arrives and that turn's disclosure is shut
- **THEN** the turn is opened, and the rail is inside the body foldRun manages rather than the disclosure itself
- **AND** the widget is on screen without the call that drew it being opened

#### Scenario: A widget that is no longer the selected one

- **WHEN** a widget stops being the selected one in its turn's strip
- **THEN** its frame is removed and it stops answering, so it cannot post into the composer from nowhere

#### Scenario: The command quotes its arguments in double quotes

- **WHEN** the command carries the call's JSON in double quotes, as a shell requires when the JSON holds them
- **THEN** the view is given those arguments, the same as it would be for single quotes
- **AND** the escapes the shell needs are removed before the JSON is read

#### Scenario: The command carries no arguments the page can read

- **WHEN** the command pipes its JSON in, or carries no JSON at all
- **THEN** the card says the view starts without the call's arguments, and names single quotes as the way to give them
- **AND** the frame still mounts, so a widget that needs no arguments is not held up by the note

#### Scenario: The session is reopened

- **WHEN** a session is reloaded and its replayed output still carries the marker
- **THEN** the card appears again and its frame is fetched when expanded
- **AND** a resource that no longer reads leaves the turn's text untouched

#### Scenario: The person clips a widget

- **WHEN** the person presses the card's clip control
- **THEN** the one live frame moves into a preview-drawer tab and the card's control says the widget is shown there
- **AND** pressing that control again brings the drawer back to the widget, rather than mounting a second frame

#### Scenario: The preview is closed

- **WHEN** the person closes the widget's tab, or the preview drawer itself
- **THEN** the frame goes back to its card and the card's control offers to clip it again
- **AND** no frame is left in a drawer nobody can see, and the card never claims a preview that is no longer open

### Requirement: A widget's structured answer reaches the view without passing through the model's turn

A call whose tool declares a resource SHALL keep its `structuredContent` aside, SHALL name it in the marker by a
grant, and SHALL NOT print it: the model's turn is not the route a view's payload takes to the view.

#### Scenario: A call keeps its answer aside

- **WHEN** a call's tool declared a resource and the result carries structured content
- **THEN** the printed text is what it always was, and the marker names the answer by a grant of 32 or more
  unpaired characters
- **AND** the payload is not in the printed text

#### Scenario: The view fetches the answer by its grant

- **WHEN** the page mounts the view and the marker names an answer
- **THEN** the page fetches it and sends it to the view as `structuredContent`
- **AND** a call with no grant falls back to the JSON in the command's printed text

#### Scenario: A grant names one file and nothing else

- **WHEN** a grant that was never minted, or one holding a path, is asked for
- **THEN** it is refused, and no file outside the answers directory can be read this way

#### Scenario: The answer is gone

- **WHEN** the OS has reclaimed the answer the marker names
- **THEN** the view is sent the printed text alone, and the card still shows

### Requirement: A widget cannot reach Freehand's credentials or another session

A rendered widget SHALL be unable to read Freehand's token, its local storage, or another session's data, whatever
HTML a server sends.

#### Scenario: The widget asks for another session's data

- **WHEN** a frame's request names a session, a path or a server outside what the host allows
- **THEN** the host answers with a JSON-RPC error rather than proxying it

#### Scenario: A widget is closed

- **WHEN** its card or tab is closed
- **THEN** the frame is removed and its grant on the previews origin stops resolving
