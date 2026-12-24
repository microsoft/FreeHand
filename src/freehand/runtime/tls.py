"""A system CA file for standard-library TLS clients when Python's own default paths do not exist.

The runtime is standard library only, so it cannot depend on certifi or truststore. Some Python installations ship no
CA file at their compiled-in path (python.org's macOS framework before `Install Certificates.command`, bare uv tool
environments, minimal containers). Fall back to the operating system's bundle, the way desktop/bundle_entry.py does
for the bundled desktop CLI.
"""
from __future__ import annotations

import os
import ssl
import sys

# Where Linux distributions keep their CA bundle: Debian/Ubuntu/Arch, Fedora/RHEL, openSUSE, RHEL 7, Alpine/Omarchy.
LINUX_CA_FILES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/ca-bundle.pem",
                  "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem", "/etc/ssl/cert.pem")


def system_ca_file() -> str | None:
    """The OS CA file when Python's built-in paths do not work, else None. Explicit SSL_CERT_FILE/SSL_CERT_DIR stays
    the ssl module's decision."""
    if "SSL_CERT_FILE" in os.environ or "SSL_CERT_DIR" in os.environ:
        return None
    defaults = ssl.get_default_verify_paths()
    if defaults.cafile or defaults.capath:
        return None
    if sys.platform == "darwin":
        candidates = ("/etc/ssl/cert.pem",)
    elif sys.platform.startswith("linux"):
        candidates = LINUX_CA_FILES
    else:
        return None
    return next((path for path in candidates if os.path.isfile(path)), None)


def default_context() -> ssl.SSLContext:
    """ssl.create_default_context() with the system CA fallback when the interpreter has no trust store of its own."""
    ca_file = system_ca_file()
    return ssl.create_default_context(cafile=ca_file) if ca_file else ssl.create_default_context()
