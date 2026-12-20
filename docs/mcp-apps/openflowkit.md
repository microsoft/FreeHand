# OpenFlowKit: a diagram as a widget in the conversation

OpenFlowKit draws diagrams and hands them to Freehand as an MCP App widget: a card in the conversation with the
drawing in it, its own zoom and pan, and buttons of its own. The server is `openflowkit` on npm; it is reached from
bash, like every MCP server, and the card appears because the call printed an `mcp-ui` marker.

```bash
freehand mcp call openflowkit create_diagram '{"documentId":"<id>","dsl":"flowchart TD\n  a --> b\n"}'
```

## Two version lines, not one

OpenFlowKit ships the **app** — the editor, a static web app — and the **MCP server** separately, with their own
versions. As of writing: app 2.2.0, server 0.3.0, both released 2026-11-07. The docs' self-hosting page is about the
app; the server has no self-hosted editor and never did.

That split is why links leave the machine by default, and why the patch below is worth keeping.

## Why the stock server needs a patch

Two things stand between a self-hosted copy of the app and a diagram that opens in it.

1. **The server builds every link against the hosted app.** `mcp-server/src/tools/ops.ts` calls `openUrl(dsl)` with
   no origin, in two places, so the link is always `https://app.openflowkit.com/...`. The HTTP transport already read
   `APP_ORIGIN` for the same purpose; stdio did not.
2. **The viewer refuses a link that is not https.** `mcp-server/src/viewer/viewer.html` checks
   `OPEN_URL = /^https:\/\//…` before enabling its own "Open in OpenFlowKit" button, so a self-hosted copy on
   `http://localhost` leaves the button disabled. OpenFlowKit's own documented self-hosting route — nginx on
   `http://localhost:3045` — is blocked by that rule too.

`OPENFLOWKIT_APP_URL`, which some write-ups describe, **does not exist** in 0.3.0: it appears neither in the package
nor in the repository. The variable that does is `APP_ORIGIN`.

## The patch

Three files in `mcp-server`. All three are against 0.3.0 and will need redoing after an upgrade.

**`src/lib/openLink.ts`** — read the origin once, so every link agrees:

```ts
export const APP_ORIGIN = process.env.OPENFLOWKIT_APP_URL || process.env.APP_ORIGIN || DEFAULT_APP_ORIGIN;
```

**`src/tools/ops.ts`** — use it at both sites:

```ts
import { APP_ORIGIN, openUrl } from '../lib/openLink.js';
// …
    title: output.title || 'Diagram', svg, dsl: drawnDsl(input, output), appOrigin: APP_ORIGIN,
// …
const link = DRAWING_OPS.has(op.name) ? openUrl(drawnDsl(input, result.output as DrawnOutput), APP_ORIGIN) : null;
```

**`src/viewer/viewer.html`** — allow http on the machine itself, and nowhere else:

The two alternatives, joined with `|` into one line in the source:

```js
/^https:\/\/[^/]+\/#\/from\/dsl\?d=[A-Za-z0-9_-]+$/
/^http:\/\/(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?\/#\/from\/dsl\?d=[A-Za-z0-9_-]+$/
```

The shape of the link is what the decoder needs; the scheme is what keeps an insecure link from being pointed at
anyone's network. Loopback only matters: `http://localhost.evil.com/…` must not pass, and the alternation above does
not let it.

## Run it

```bash
git clone https://github.com/openflowkit/openflowkit ~/git/openflowkit
cd ~/git/openflowkit
npm ci                              # at the repository root, not inside mcp-server
npm run dev                         # the app, on http://localhost:3000
```

**`npm ci` inside `mcp-server` is a trap.** It is a workspace member, and installing there prunes the app's own
dependencies from the shared `node_modules`, which breaks the app's dev server and the icon build. If it has happened,
`npm ci` at the root puts it right.

Running the server from source needs three generated files, and the fourth build step needs a plugin the server does
not ship:

```bash
cd ~/git/openflowkit/mcp-server
npm run build:icons && npm run build:grammar && npm run build:agent     # src/generated/, and data/icons.json
```

`build:map-viewer` fails without `@vitejs/plugin-react`; skipping it still runs the server with 34 tools. Note that
`build:icons` **rewrites `data/icons.json`**, and with the icon pack missing it writes a manifest without the tabler
icons — `git checkout mcp-server/data/icons.json` puts the full one back.

## Point Freehand at it

```bash
freehand mcp add --persistent --env OPENFLOWKIT_APP_URL=http://localhost:3000 openflowkit -- \
  ~/git/openflowkit/node_modules/.bin/tsx ~/git/openflowkit/mcp-server/src/index.ts
```

**`--persistent` is not optional here.** OpenFlowKit holds file-mode documents in the server process's memory:
without a persistent process, every `freehand mcp call` starts a fresh one and the next call fails with
`Document "<id>" is not open`.

The stock server is one command away if you would rather have it:

```bash
freehand mcp add --persistent openflowkit -- npx -y openflowkit@latest mcp
```

## What Freehand brings to a widget

- **The card lands in the turn**, under a strip when several widgets fired in one turn, and opens the turn so it
  cannot arrive inside a disclosure that is shut.
- **The view's arguments are read from the call**, which means the JSON has to be inline and quoted in the command:
  `freehand mcp call <server> <tool> '{…}'`. Piping a file in through stdin leaves the view with no arguments, and the
  card says so.
- **The answer is kept aside under a grant** rather than printed for the model, so a large result costs nothing in the
  turn; the view fetches it from `/api/mcp/answer?grant=…`.
- **Three host capabilities are advertised**: `openLinks` (its "open in browser" button), `downloadFile` (its
  download button, saved through the browser so no path from a widget reaches the disk) and
  `availableDisplayModes` (its expand button). A view shows a control only when it is told the host can do it, so a
  missing capability is a dead button, not an error.

## Check it works

```bash
freehand mcp tools openflowkit | head          # the server answers
freehand mcp call openflowkit openflow_create '{}'
freehand mcp call openflowkit create_diagram '{"documentId":"<id>","dsl":"…"}'
```

The last one should end in a marker, and the result should carry a link at your own origin:

```
"openUrl": "http://localhost:3000/#/from/dsl?d=…"
mcp-ui: {"server": "openflowkit", "tool": "create_diagram", "uri": "ui://openflowkit/viewer.html", "answer": "…"}
```

In the page, the card should show the drawing, and "Open in OpenFlowKit" should be live.

## When it stops working

- **After an OpenFlowKit upgrade** the patch is gone: `npx -y openflowkit@latest` fetches a fresh copy. Re-run it
  against the new source, or go back to the stock server and accept hosted links.
- **After `freehand update`** the installed `freehand` is the published one, without local changes to it. Reinstall
  with `uv tool install --reinstall --python 3.12 <checkout>` — `--upgrade` alone reuses a cached build and silently
  keeps the old files.
- **If the app is not answering**, `curl -s -o /dev/null -w '%{http_code}' http://localhost:3000/` is the quickest
  check. The dev server does not survive a reboot; `npm run dev` brings it back.
