"""Entry point for the self-contained CLI shipped in desktop resources."""
import hashlib
import os
import plistlib
import re
import ssl
import subprocess
import sys
import tempfile
import xml.parsers.expat

# Where Linux distributions keep their CA bundle: Debian/Ubuntu/Arch, Fedora/RHEL, openSUSE, RHEL 7, Alpine/Omarchy.
LINUX_CA_FILES = ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt", "/etc/ssl/ca-bundle.pem",
                  "/etc/pki/ca-trust/extracted/pem/tls-ca-bundle.pem", "/etc/ssl/cert.pem")
MACOS_CA_FILE = "/etc/ssl/cert.pem"
MACOS_SYSTEM_KEYCHAIN = "/Library/Keychains/System.keychain"
MACOS_SECURITY = "/usr/bin/security"
MACOS_SECURITY_TIMEOUT_S = 10

# SecTrustSettingsResult (Security/SecTrustSettings.h): 1=TrustRoot, 2=TrustAsRoot, 3=Deny, 4=Unspecified.
_TRUST_RESULTS = (1, 2)
_DENY_RESULT = 3
# Apple SSL server trust policy OIDs (1.2.840.113635.100.1.3 and .3.1, DER value bytes or dotted string).
_SSL_POLICY_OIDS = (
    b"\x2a\x86\x48\x86\xf7\x63\x64\x01\x03",
    b"\x2a\x86\x48\x86\xf7\x63\x64\x01\x03\x01",
    "1.2.840.113635.100.1.3",
    "1.2.840.113635.100.1.3.1",
)
_PEM_CERT_RE = re.compile(r"-----BEGIN CERTIFICATE-----\s+.*?\s+-----END CERTIFICATE-----", re.S)


def _cert_sha1(pem):
    try:
        return hashlib.sha1(ssl.PEM_cert_to_DER_cert(pem)).hexdigest().upper()
    except ValueError:
        return None


def _is_loadable_pem(pem):
    try:
        ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=pem)
        return True
    except (ssl.SSLError, ValueError):
        return False


def _ssl_trust_verdict(entry):
    """Return 'trust', 'deny', or None (unspecified / non-SSL) for one macOS trustList entry."""
    if not isinstance(entry, dict):
        return None
    if "trustSettings" not in entry:
        # security trust-settings-export omits trustSettings (or writes []) for unconditional "Always Trust".
        return "trust"
    settings = entry["trustSettings"]
    if not isinstance(settings, list):
        return None
    if not settings:
        return "trust"
    trusted = False
    for item in settings:
        if not isinstance(item, dict):
            continue
        # Skip constraints scoped to a single app or hostname because OpenSSL's CA file applies globally.
        if item.get("kSecTrustSettingsApplication") or item.get("kSecTrustSettingsPolicyString"):
            continue
        policy_name = item.get("kSecTrustSettingsPolicyName")
        if policy_name is not None and policy_name != "sslServer":
            continue
        policy = item.get("kSecTrustSettingsPolicy")
        if policy is not None and policy not in _SSL_POLICY_OIDS:
            continue
        key_usage = item.get("kSecTrustSettingsKeyUsage")
        if isinstance(key_usage, int) and not isinstance(key_usage, bool):
            if key_usage not in (-1, 0xFFFFFFFF) and not (key_usage & 0x08):
                continue
        # Per SecTrustSettings.h, an omitted kSecTrustSettingsResult defaults to TrustRoot (1).
        result = item.get("kSecTrustSettingsResult", 1)
        if result == _DENY_RESULT:
            return "deny"
        if result in _TRUST_RESULTS:
            trusted = True
    return "trust" if trusted else None


def _export_trust_domain(tmp_dir, name, extra_args):
    path = os.path.join(tmp_dir, f"{name}.plist")
    try:
        done = subprocess.run([MACOS_SECURITY, "trust-settings-export", *extra_args, path],
                              capture_output=True, timeout=MACOS_SECURITY_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return {}
    if done.returncode != 0:
        return {}
    try:
        with open(path, "rb") as handle:
            data = plistlib.load(handle)
    except (OSError, plistlib.InvalidFileException, xml.parsers.expat.ExpatError, ValueError):
        return {}
    trust_list = data.get("trustList") if isinstance(data, dict) else None
    if not isinstance(trust_list, dict):
        return {}
    return {key.upper(): _ssl_trust_verdict(val) for key, val in trust_list.items() if isinstance(key, str)}


def _macos_trust_overrides():
    """Return (trusted_sha1s, denied_sha1s) from user and admin Keychain trust settings (user overrides admin)."""
    try:
        with tempfile.TemporaryDirectory(prefix="freehand-trust-") as tmp_dir:
            admin = _export_trust_domain(tmp_dir, "admin", ["-d"])
            user = _export_trust_domain(tmp_dir, "user", [])
    except OSError:
        return set(), set()
    trusted, denied = set(), set()
    for sha1 in set(admin) | set(user):
        verdict = user.get(sha1)
        if verdict is None:
            verdict = admin.get(sha1)
        if verdict == "trust":
            trusted.add(sha1)
        elif verdict == "deny":
            denied.add(sha1)
    return trusted, denied


def _find_keychain_certs(needed):
    """Export PEM certificates from System and user keychains matching *needed* SHA-1 digests."""
    found = {}
    for keychain_args in ([MACOS_SYSTEM_KEYCHAIN], []):
        if needed.issubset(found):
            break
        try:
            done = subprocess.run([MACOS_SECURITY, "find-certificate", "-a", "-p", *keychain_args],
                                  capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  timeout=MACOS_SECURITY_TIMEOUT_S)
        except (OSError, subprocess.SubprocessError):
            continue
        if done.returncode != 0 or not done.stdout:
            continue
        for pem in _PEM_CERT_RE.findall(done.stdout):
            sha1 = _cert_sha1(pem)
            if sha1 and sha1 in needed and sha1 not in found and _is_loadable_pem(pem):
                found[sha1] = pem
    return [found[sha1] for sha1 in sorted(found)]


def _write_bundle(bundle_path, content):
    """Write *content* atomically to *bundle_path*, skipping disk writes when it already matches."""
    try:
        with open(bundle_path, "r", encoding="utf-8") as handle:
            if handle.read() == content:
                return bundle_path
    except OSError:
        pass
    home = os.path.dirname(bundle_path)
    tmp_path = None
    try:
        os.makedirs(home, mode=0o700, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".macos-ca-bundle.", suffix=".tmp", dir=home)
        try:
            handle = os.fdopen(fd, "w", encoding="utf-8")
        except BaseException:
            os.close(fd)
            raise
        with handle:
            handle.write(content)
        os.replace(tmp_path, bundle_path)
        return bundle_path
    except OSError:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        return None


def _macos_ca_file():
    """Return a CA bundle combining /etc/ssl/cert.pem with trusted macOS Keychain roots, or /etc/ssl/cert.pem."""
    if not os.path.isfile(MACOS_CA_FILE):
        return None
    trusted, denied = _macos_trust_overrides()
    if not trusted and not denied:
        return MACOS_CA_FILE
    try:
        with open(MACOS_CA_FILE, "r", encoding="utf-8", errors="replace") as handle:
            base_text = handle.read()
    except OSError:
        return MACOS_CA_FILE
    base_pems = _PEM_CERT_RE.findall(base_text)
    base_hashes = set()
    kept_base = []
    removed_base = False
    for pem in base_pems:
        sha1 = _cert_sha1(pem)
        if sha1:
            base_hashes.add(sha1)
            if sha1 in denied:
                removed_base = True
                continue
        kept_base.append(pem)
    needed = trusted - base_hashes
    extra = _find_keychain_certs(needed) if needed else []
    if not extra and not removed_base:
        return MACOS_CA_FILE
    if removed_base:
        parts = kept_base + extra
        if not parts:
            return MACOS_CA_FILE
        content = "\n".join(parts) + "\n"
    else:
        content = base_text.rstrip() + "\n" + "\n".join(extra) + "\n"
    home = os.environ.get("FREEHAND_HOME") or os.path.join(os.path.expanduser("~"), ".freehand")
    bundle_path = os.path.join(home, "macos-ca-bundle.pem")
    return _write_bundle(bundle_path, content) or MACOS_CA_FILE


def system_ca_file():
    """The system CA file for the bundled OpenSSL when its built-in paths do not fit this machine, else None."""
    if "SSL_CERT_FILE" in os.environ or "SSL_CERT_DIR" in os.environ:
        return None
    if sys.platform == "darwin":
        # The bundled OpenSSL can point at the build machine's Homebrew CA path, and /etc/ssl/cert.pem alone
        # omits corporate or internal CAs trusted in macOS Keychains (#524).
        return _macos_ca_file()
    if sys.platform.startswith("linux"):
        # The bundled OpenSSL looks under the build machine's /usr/lib/ssl, which many distributions do not have.
        # A missing path is reported as None, so a machine where the defaults work is left alone.
        defaults = ssl.get_default_verify_paths()
        if defaults.cafile or defaults.capath:
            return None
        candidates = LINUX_CA_FILES
    else:
        return None
    return next((path for path in candidates if os.path.isfile(path)), None)


def use_system_libraries():
    # Linux's loader already has the search path it needs for this process. Do not pass PyInstaller's
    # private readline (and other bundled libraries) to system programs such as Bash.
    bundle = getattr(sys, "_MEIPASS", None)
    if sys.platform != "linux" or not getattr(sys, "frozen", False) or not bundle:
        return
    paths = os.environ.get("LD_LIBRARY_PATH", "").split(":")
    if bundle in paths:
        remaining = [path for path in paths if path != bundle]
        if remaining:
            os.environ["LD_LIBRARY_PATH"] = ":".join(remaining)
        else:
            del os.environ["LD_LIBRARY_PATH"]


if __name__ == "__main__":
    use_system_libraries()
    if sys.argv[1:2] == ["__terminal__"]:
        from freehand.terminal_child import main
        main()
    elif sys.argv[1:2] == ["__acp_mcp__"]:              # a session MCP worker of `freehand acp` (acp_mcp.Slot)
        from freehand.acp_mcp import main
        main()
    else:
        ca_file = system_ca_file()
        if ca_file:
            os.environ["SSL_CERT_FILE"] = ca_file

        from freehand.cli import main
        raise SystemExit(main())
