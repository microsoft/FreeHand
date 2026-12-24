"""System CA bundles for Python installations whose compiled-in OpenSSL paths are missing."""
from __future__ import annotations

import os
import ssl
import sys

# Where Linux distributions keep their CA bundle: Debian/Ubuntu/Arch, Fedora/RHEL, openSUSE, RHEL 7, Alpine/Omarchy.
LINUX_CA_FILES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/ca-bundle.pem",
                  "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem", "/etc/ssl/cert.pem")


def system_ca_file(*, bundled: bool = False) -> str | None:
    if "SSL_CERT_FILE" in os.environ or "SSL_CERT_DIR" in os.environ:
        return None
    if sys.platform == "darwin":
        candidates = ("/etc/ssl/cert.pem",)
    elif sys.platform.startswith("linux"):
        candidates = LINUX_CA_FILES
    else:
        return None
    # The macOS desktop bundle may point at the build machine's Homebrew installation.
    if not (bundled and sys.platform == "darwin"):
        defaults = ssl.get_default_verify_paths()
        if defaults.cafile or defaults.capath:
            return None
    return next((path for path in candidates if os.path.isfile(path)), None)


def default_context() -> ssl.SSLContext:
    return ssl.create_default_context(cafile=system_ca_file())


def https_context() -> ssl.SSLContext | None:
    """Leave urllib in charge of HTTPS unless we need a different CA file."""
    ca_file = system_ca_file()
    if not ca_file:
        return None
    context = ssl.create_default_context(cafile=ca_file)
    # http.client only configures these when it creates the context itself.
    if ssl.HAS_ALPN:
        context.set_alpn_protocols(["http/1.1"])
    if context.post_handshake_auth is not None:
        context.post_handshake_auth = True
    return context
