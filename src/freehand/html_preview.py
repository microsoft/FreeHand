"""Read-only web documents on a separate loopback origin, never on the authenticated application origin.

MCP Apps widgets live here too: SEP-1865 asks a web host to put a sandbox proxy between the page and a view on a
different origin, and this origin already is that different origin. Nothing here contacts the application, an MCP
server or the filesystem: the application pushes a widget's bytes in, and this origin serves them back.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import secrets
import threading
from typing import Any
from urllib.parse import quote, unquote, urlsplit


HTML_FILES = {".html", ".htm"}
TYPES = {".html": "text/html; charset=utf-8", ".htm": "text/html; charset=utf-8",
         ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".mjs": "text/javascript; charset=utf-8", ".json": "application/json",
         ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif",
         ".webp": "image/webp", ".svg": "image/svg+xml", ".ico": "image/x-icon", ".avif": "image/avif",
         ".woff": "font/woff", ".woff2": "font/woff2", ".ttf": "font/ttf", ".otf": "font/otf",
         ".mp4": "video/mp4", ".webm": "video/webm", ".mp3": "audio/mpeg", ".wav": "audio/wav"}
ASSET_MAX = 30_000_000
WIDGET_MAX = 64                      # widgets held here at once; the oldest stops resolving when it overflows
# A domain a server declared becomes a CSP source, so it must not be able to end the directive: no quotes, spaces,
# semicolons or wildcards survive this.
_DECLARED = re.compile(r"""^https?://[^/\s'"`;*]+$""")

# The proxy SEP-1865 asks a web host for. It carries `allow-same-origin` because it is on this origin and the view's
# document has to arrive from it with a real Content-Security-Policy header; the view inside it stays opaque unless
# the person's setting lets it keep its own origin, which is what a view framing pages of its own needs.
PROXY_PAGE = """<!doctype html><html><head><meta charset="utf-8"><title>widget</title>
<style>html, body { margin: 0; height: 100%; } iframe { border: 0; width: 100%; height: 100%; }</style>
</head><body><script>
const view = document.createElement("iframe");
view.setAttribute("sandbox", "__VIEW_SANDBOX__");
view.setAttribute("referrerpolicy", "no-referrer");
document.body.append(view);
window.parent.postMessage({ jsonrpc: "2.0", method: "ui/notifications/sandbox-proxy-ready" }, "*");
window.addEventListener("message", (event) => {
  if (event.source === view.contentWindow) {          // the view, on its way out to the page
    const method = event.data && typeof event.data === "object" ? String(event.data.method || "") : "";
    if (method.startsWith("ui/notifications/sandbox-")) return;
    window.parent.postMessage(event.data, "*");
  } else if (event.source === window.parent) {        // the page, on its way in to the view
    const params = (event.data && typeof event.data === "object" ? event.data.params : null) || {};
    if (event.data && event.data.method === "ui/notifications/sandbox-resource-ready" && params.url) {
      view.src = new URL(String(params.url), location.href).href;
    }
    // Everything the host says goes to the view: the answer to its initialize, then the call's arguments and
    // result. Only the proxy's own notifications stay here, above.
    view.contentWindow?.postMessage(event.data, "*");
  }
});
</script></body></html>"""


def widget_csp(declared: Any, origin: str, same_origin: bool = False) -> str:
    """The policy a widget's document is served under: the domains its server declared, and 'none' for everything
    else. A server that declared nothing gets the floor, not an open door. The view stays opaque unless the person's
    setting lets it keep its own origin, which only widens the sandbox directive, never the rest."""
    domains = declared if isinstance(declared, dict) else {}

    def listed(key: str) -> list[str]:
        found = domains.get(key)
        if not isinstance(found, list):
            return []
        return [str(d).strip() for d in found if isinstance(d, str) and _DECLARED.fullmatch(str(d).strip())]

    def sources(key: str) -> str:
        return " ".join([*listed(key), origin])

    def only(key: str) -> str:
        return " ".join(listed(key)) or "'none'"

    sandbox = "sandbox allow-scripts allow-same-origin allow-forms" if same_origin else "sandbox allow-scripts allow-forms"
    return (f"{sandbox}; default-src 'none'; object-src 'none'; "
            f"script-src 'unsafe-inline' {sources('resourceDomains')}; "
            f"style-src 'unsafe-inline' {sources('resourceDomains')}; "
            f"img-src data: blob: {sources('resourceDomains')}; font-src data: {sources('resourceDomains')}; "
            f"media-src {sources('resourceDomains')}; connect-src {sources('connectDomains')}; "
            f"frame-src {only('frameDomains')}; base-uri {only('baseUriDomains')}")


class HTMLPreviews:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.roots: dict[str, Path] = {}
        self.widgets: dict[str, dict[str, Any]] = {}
        self.httpd: ThreadingHTTPServer | None = None

    def origin(self) -> str:
        self._start()
        assert self.httpd is not None
        return f"http://127.0.0.1:{self.httpd.server_port}"

    def _start(self) -> None:
        if self.httpd is None:
            handler = type("DocumentHandler", (PreviewHandler,), {"previews": self})
            self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            self.httpd.daemon_threads = True
            threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": .1}, daemon=True).start()

    def widget(self, html: bytes, csp: Any, cap: int, same_origin: bool = False) -> str:
        """Mint a widget on this origin: its document is stored here and served back under a policy built from the
        domains its server declared. One grant per mounted widget, so a closed one stops resolving at once. The view
        inside the proxy stays opaque unless the person's setting lets it keep its own origin."""
        if len(html) > cap:
            raise ValueError(f"the resource is {len(html):,} bytes, past the {cap:,}-byte ceiling")
        with self.lock:
            self._start()
            grant = secrets.token_urlsafe(24)
            self.widgets[grant] = {"html": html, "csp": widget_csp(csp, self.origin(), same_origin),
                                   "sandbox": "allow-scripts allow-same-origin allow-forms" if same_origin else "allow-scripts allow-forms"}
            while len(self.widgets) > WIDGET_MAX:
                self.widgets.pop(next(iter(self.widgets)))
            return f"{self.origin()}/w/{grant}/"

    def drop_widget(self, url: str) -> None:
        """Stop a widget resolving, when the person closes the card or the tab holding it."""
        pieces = [piece for piece in unquote(urlsplit(url).path).split("/") if piece]
        with self.lock:
            self.widgets.pop(pieces[1] if len(pieces) > 1 else "", None)

    def url(self, path: Path) -> str:
        # Only the authenticated file endpoints mint a grant, after resolving the session's allowed roots.
        with self.lock:
            self._start()
            root = path.parent
            grant = next((key for key, value in self.roots.items() if value == root), None)
            if grant is None:
                grant = secrets.token_urlsafe(24)
                if len(self.roots) >= 128:
                    self.roots.pop(next(iter(self.roots)))
                self.roots[grant] = root
            return f"http://127.0.0.1:{self.httpd.server_port}/{grant}/{quote(path.name, safe='')}"

    def close(self) -> None:
        with self.lock:
            httpd, self.httpd = self.httpd, None
            self.roots.clear()
            self.widgets.clear()
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()


class PreviewHandler(BaseHTTPRequestHandler):
    previews: HTMLPreviews

    def log_message(self, *args: object) -> None:
        pass

    def respond(self, status: int, body: bytes, kind: str = "text/plain; charset=utf-8", grant: str = "",
                csp: str = "") -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        # The opaque sandbox can read its own static assets, including ES modules, but carries no app authority.
        self.send_header("Access-Control-Allow-Origin", "*")
        if not csp:
            source = f"http://127.0.0.1:{self.server.server_port}/{grant}/" if grant else "'none'"
            csp = ("sandbox allow-scripts allow-forms; default-src 'none'; "
                   f"script-src 'unsafe-inline' {source}; style-src 'unsafe-inline' {source}; "
                   f"img-src data: blob: {source}; font-src data: {source}; media-src {source}; "
                   f"connect-src {source}; base-uri 'none'; form-action 'none'; object-src 'none'")
        self.send_header("Content-Security-Policy", csp)
        self.end_headers()
        self.wfile.write(body)

    def widget_response(self, parts: list[str]) -> None:
        pieces = [piece for piece in parts if piece]         # "/w/<grant>/" ends in an empty piece
        with self.previews.lock:
            entry = dict(self.previews.widgets.get(pieces[1] if len(pieces) > 1 else "") or {})
        if not entry or len(pieces) > 3 or (len(pieces) == 3 and pieces[2] != "view"):
            self.respond(404, b"Widget not found.")
        elif len(pieces) == 2:                               # the proxy the page mounts and talks to
            page = PROXY_PAGE.replace("__VIEW_SANDBOX__", str(entry.get("sandbox") or "allow-scripts"))
            self.respond(200, page.encode("utf-8"), "text/html; charset=utf-8", csp=(
                "sandbox allow-scripts allow-same-origin allow-forms; default-src 'none'; script-src 'unsafe-inline'; "
                "style-src 'unsafe-inline'; frame-src 'self'; base-uri 'none'; form-action 'none'; "
                "object-src 'none'"))
        else:                                                # the view's document, under the policy it declared
            self.respond(200, bytes(entry["html"]), "text/html; charset=utf-8", csp=str(entry["csp"]))

    def do_GET(self) -> None:
        if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
            self.respond(403, b"Not a local preview address.")
            return
        try:
            parts = unquote(urlsplit(self.path).path).split("/")
            if len(parts) > 2 and parts[1] == "w":           # a widget: its proxy page, or the document it holds
                self.widget_response(parts)
                return
            grant = parts[1] if len(parts) > 2 else ""
            relative = parts[2:]
            with self.previews.lock:
                root = self.previews.roots.get(grant)
            # Hidden folders may hold credentials, not page assets. Recheck symlinks after files change on disk.
            if (root is None or not relative or any(not p or p.startswith(".") or "\\" in p
                                                    or any(ord(c) < 32 for c in p) for p in relative)):
                self.respond(404, b"Preview file not found.")
                return
            path = root.joinpath(*relative).resolve()
            if root not in path.parents or path.suffix.lower() not in TYPES or not path.is_file():
                self.respond(404, b"Preview file not found.")
                return
            with path.open("rb") as stream:
                if path.stat().st_size > ASSET_MAX:
                    self.respond(413, b"This preview asset is too large.")
                    return
                body = stream.read(ASSET_MAX + 1)
            if len(body) > ASSET_MAX:
                self.respond(413, b"This preview asset is too large.")
                return
            self.respond(200, body, TYPES[path.suffix.lower()], grant)
        except (OSError, ValueError, RuntimeError):
            self.respond(404, b"Preview file not found.")
