"""Release plumbing: one version everywhere, and `freehand update` picks the tool that installed Freehand."""
from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import plistlib
import runpy
import shlex
import ssl
import subprocess
import sys
from pathlib import Path

import pytest

import freehand
from freehand import acp_mcp, cli, mcp, session
from freehand.runtime import agent
from test_mcp import STDIO_SERVER


def test_runtime_and_desktop_versions_match_the_package():
    assert agent.VERSION == freehand.__version__
    desktop = Path(__file__).resolve().parents[1] / "desktop"
    package = json.loads((desktop / "package.json").read_text())
    lock = json.loads((desktop / "package-lock.json").read_text())
    assert package["version"] == freehand.__version__
    assert lock["version"] == freehand.__version__
    assert lock["packages"][""]["version"] == freehand.__version__


DEBIAN_CA = "/etc/ssl/certs/ca-certificates.crt"


@pytest.mark.parametrize("platform,present,defaults_exist,overrides,expected_file", [
    ("darwin", {"/etc/ssl/cert.pem"}, True, {}, "/etc/ssl/cert.pem"),
    ("darwin", {"/etc/ssl/cert.pem"}, True, {"SSL_CERT_FILE": "/custom/roots.pem"}, "/custom/roots.pem"),
    ("darwin", {"/etc/ssl/cert.pem"}, True, {"SSL_CERT_DIR": "/custom/roots"}, None),
    ("darwin", set(), True, {}, None),
    # #277: the AppImage's OpenSSL looks under /usr/lib/ssl, which Arch-based systems such as Omarchy lack.
    ("linux", {"/etc/ssl/cert.pem"}, False, {}, "/etc/ssl/cert.pem"),
    ("linux", {DEBIAN_CA, "/etc/ssl/cert.pem"}, False, {}, DEBIAN_CA),
    ("linux", {"/etc/ssl/cert.pem"}, True, {}, None),
    ("linux", {"/etc/ssl/cert.pem"}, False, {"SSL_CERT_FILE": "/custom/roots.pem"}, "/custom/roots.pem"),
    ("linux", {"/etc/ssl/cert.pem"}, False, {"SSL_CERT_DIR": "/custom/roots"}, None),
    ("linux", set(), False, {}, None),
    ("win32", {"/etc/ssl/cert.pem"}, False, {}, None),
])
def test_desktop_cli_ca_bundle(monkeypatch, platform, present, defaults_exist, overrides, expected_file):
    entry = Path(__file__).resolve().parents[1] / "desktop" / "bundle_entry.py"
    isfile = os.path.isfile
    known = {"/etc/ssl/cert.pem", DEBIAN_CA}
    monkeypatch.setattr(os.path, "isfile", lambda p: p in present if p in known else isfile(p))
    found = "/usr/lib/ssl/cert.pem" if defaults_exist else None
    monkeypatch.setattr(ssl, "get_default_verify_paths", lambda: ssl.DefaultVerifyPaths(
        found, found and "/usr/lib/ssl/certs", "SSL_CERT_FILE", "/usr/lib/ssl/cert.pem", "SSL_CERT_DIR",
        "/usr/lib/ssl/certs"))
    # Keep the platform fallback table offline even on macOS hosts that have custom Keychain CAs installed.
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 1, "", ""))
    monkeypatch.setattr(os, "environ", dict(overrides))
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(sys, "argv", ["freehand", "models"])

    def check_cli_environment():
        assert os.environ.get("SSL_CERT_FILE") == expected_file
        assert os.environ.get("SSL_CERT_DIR") == overrides.get("SSL_CERT_DIR")
        return 0

    monkeypatch.setattr(cli, "main", check_cli_environment)
    with pytest.raises(SystemExit) as exit_info:
        runpy.run_path(str(entry), run_name="__main__")
    assert exit_info.value.code == 0


def _der_tlv(tag: int, value: bytes) -> bytes:
    n = len(value)
    length = bytes([n]) if n < 0x80 else bytes([0x80 | ((n.bit_length() + 7) // 8)]) + n.to_bytes(
        (n.bit_length() + 7) // 8, "big")
    return bytes([tag]) + length + value


def _test_ca_pem(cn: str) -> tuple[str, str]:
    """Build a minimal valid X.509 v3 CA certificate (PEM, uppercase SHA-1) accepted by OpenSSL."""
    raw_serial = bytearray(hashlib.sha256(cn.encode("utf-8")).digest()[:8])
    raw_serial[0] = (raw_serial[0] & 0x7F) or 1
    serial = _der_tlv(0x02, bytes(raw_serial))
    alg = _der_tlv(0x30, _der_tlv(0x06, b"\x2a\x86\x48\xce\x3d\x04\x03\x02"))
    name = _der_tlv(0x30, _der_tlv(0x31, _der_tlv(0x30, _der_tlv(0x06, b"\x55\x04\x03")
                                                  + _der_tlv(0x0C, cn.encode("utf-8")))))
    validity = _der_tlv(0x30, _der_tlv(0x17, b"250101000000Z") + _der_tlv(0x17, b"450101000000Z"))
    ec_alg = _der_tlv(0x30, _der_tlv(0x06, b"\x2a\x86\x48\xce\x3d\x02\x01")
                      + _der_tlv(0x06, b"\x2a\x86\x48\xce\x3d\x03\x01\x07"))
    pub_g = bytes.fromhex(
        "046b17d1f2e12c4247f8bce6e563a440f277037d812deb33a0f4a13945d898c296"
        "4fe342e2fe1a7f9b8ee7eb4a7c0f9e162bce33576b315ececbb6406837bf51f5")
    spki = _der_tlv(0x30, ec_alg + _der_tlv(0x03, b"\x00" + pub_g))
    basic_ca = _der_tlv(0x30, _der_tlv(0x06, b"\x55\x1d\x13") + _der_tlv(0x01, b"\xff")
                        + _der_tlv(0x04, _der_tlv(0x30, _der_tlv(0x01, b"\xff"))))
    exts = _der_tlv(0xA3, _der_tlv(0x30, basic_ca))
    tbs = _der_tlv(0x30, _der_tlv(0xA0, _der_tlv(0x02, b"\x02")) + serial + alg + name + validity + name + spki + exts)
    sig = _der_tlv(0x03, b"\x00" + _der_tlv(0x30, _der_tlv(0x02, b"\x01") + _der_tlv(0x02, b"\x01")))
    der = _der_tlv(0x30, tbs + alg + sig)
    body = base64.encodebytes(der).decode("ascii").strip()
    return f"-----BEGIN CERTIFICATE-----\n{body}\n-----END CERTIFICATE-----", hashlib.sha1(der).hexdigest().upper()


def _load_bundle_entry(monkeypatch, tmp_path, base_pems, *, admin_trust=None, user_trust=None,
                       system_pems=(), login_pems=(), env_overrides=None, security_hook=None):
    entry = Path(__file__).resolve().parents[1] / "desktop" / "bundle_entry.py"
    base_ca = tmp_path / "cert.pem"
    base_ca.write_text("\n".join(base_pems) + "\n", encoding="utf-8")
    home = tmp_path / "freehand-home"
    env = {"FREEHAND_HOME": str(home), **(env_overrides or {})}
    monkeypatch.setattr(os, "environ", env)
    monkeypatch.setattr(sys, "platform", "darwin")
    calls = []

    def fake_run(args, **kwargs):
        calls.append(list(args))
        if security_hook is not None:
            result = security_hook(args, **kwargs)
            if result is not None:
                return result
        if args[1] == "trust-settings-export":
            if "-d" in args:
                trust = admin_trust
            else:
                trust = user_trust
            if trust is None:
                return subprocess.CompletedProcess(args, 1, b"", b"No Trust Settings were found.")
            with open(args[-1], "wb") as handle:
                plistlib.dump({"trustVersion": 1, "trustList": trust}, handle)
            return subprocess.CompletedProcess(args, 0, b"", b"")
        if args[1] == "find-certificate":
            pems = system_pems if "/Library/Keychains/System.keychain" in args else login_pems
            return subprocess.CompletedProcess(args, 0, "\n".join(pems) + ("\n" if pems else ""), "")
        raise AssertionError(f"unexpected subprocess command: {args}")

    monkeypatch.setattr(subprocess, "run", fake_run)
    spec = importlib.util.spec_from_file_location("_test_bundle_entry", entry)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "MACOS_CA_FILE", str(base_ca))
    return mod, base_ca, home, calls


@pytest.mark.parametrize("overrides", [{"SSL_CERT_FILE": "/custom/ca.pem"}, {"SSL_CERT_DIR": "/custom/certs"}])
def test_macos_keychain_ca_respects_ssl_env_overrides(monkeypatch, tmp_path, overrides):
    base_pem, _ = _test_ca_pem("Apple Builtin Root")
    corp_pem, corp_sha1 = _test_ca_pem("Corp Root")
    mod, _, home, calls = _load_bundle_entry(
        monkeypatch, tmp_path, [base_pem], admin_trust={corp_sha1: {}}, system_pems=[corp_pem], env_overrides=overrides)
    assert mod.system_ca_file() is None
    assert calls == []
    assert not (home / "macos-ca-bundle.pem").exists()


def test_macos_keychain_ca_without_extra_certs_uses_system_file(monkeypatch, tmp_path):
    base_pem, base_sha1 = _test_ca_pem("Apple Builtin Root")
    # Case 1: neither admin nor user domain has trust settings.
    mod, base_ca, home, calls = _load_bundle_entry(monkeypatch, tmp_path, [base_pem])
    assert mod.system_ca_file() == str(base_ca)
    assert [c[1] for c in calls] == ["trust-settings-export", "trust-settings-export"]
    assert not (home / "macos-ca-bundle.pem").exists()

    # Case 2: trusted hash is already inside /etc/ssl/cert.pem, so no bundle file is needed.
    mod, base_ca, home, calls = _load_bundle_entry(
        monkeypatch, tmp_path, [base_pem], admin_trust={base_sha1: {"trustSettings": []}}, system_pems=[base_pem])
    assert mod.system_ca_file() == str(base_ca)
    assert [c[1] for c in calls] == ["trust-settings-export", "trust-settings-export"]
    assert not (home / "macos-ca-bundle.pem").exists()


def test_macos_keychain_ca_includes_trusted_admin_and_user_roots(monkeypatch, tmp_path):
    ssl_oid = b"\x2a\x86\x48\x86\xf7\x63\x64\x01\x03"
    base_pem, _ = _test_ca_pem("Apple Builtin Root")
    admin_omitted_pem, admin_omitted_sha1 = _test_ca_pem("Admin Omitted TrustSettings Root")
    admin_empty_pem, admin_empty_sha1 = _test_ca_pem("Admin Empty TrustSettings Root")
    user_root_pem, user_root_sha1 = _test_ca_pem("User TrustRoot CA")
    user_as_root_pem, user_as_root_sha1 = _test_ca_pem("User SSL TrustAsRoot CA")
    default_res_pem, default_res_sha1 = _test_ca_pem("SSL Default Result CA")

    admin_trust = {
        admin_omitted_sha1: {"serialNumber": b"\x01"},               # real macOS admin export omits trustSettings
        admin_empty_sha1: {"trustSettings": []},                     # explicit empty list also means Always Trust
    }
    user_trust = {
        user_root_sha1: {"trustSettings": [{"kSecTrustSettingsResult": 1}]},
        user_as_root_sha1: {"trustSettings": [{
            "kSecTrustSettingsPolicy": ssl_oid, "kSecTrustSettingsPolicyName": "sslServer",
            "kSecTrustSettingsResult": 2,
        }]},
        default_res_sha1: {"trustSettings": [{"kSecTrustSettingsPolicy": ssl_oid}]},  # omitted result -> TrustRoot (1)
    }
    mod, _, home, _ = _load_bundle_entry(
        monkeypatch, tmp_path, [base_pem], admin_trust=admin_trust, user_trust=user_trust,
        system_pems=[admin_omitted_pem, admin_empty_pem],
        login_pems=[user_root_pem, user_as_root_pem, default_res_pem])

    bundle = mod.system_ca_file()
    expected = home / "macos-ca-bundle.pem"
    assert bundle == str(expected)
    text = expected.read_text(encoding="utf-8")
    for pem in (base_pem, admin_omitted_pem, admin_empty_pem, user_root_pem, user_as_root_pem, default_res_pem):
        assert pem in text
    ctx = ssl.create_default_context(cafile=bundle)
    assert ctx.cert_store_stats()["x509_ca"] == 6

    # Re-running with identical Keychain state skips rewriting the bundle file.
    first_stat = expected.stat()
    assert mod.system_ca_file() == str(expected)
    second_stat = expected.stat()
    assert (second_stat.st_ino, second_stat.st_mtime_ns) == (first_stat.st_ino, first_stat.st_mtime_ns)

    # Once the custom trust settings are removed, fall back directly to the system file (never reuse a stale bundle).
    mod2, base_ca2, _, _ = _load_bundle_entry(monkeypatch, tmp_path, [base_pem])
    assert mod2.system_ca_file() == str(base_ca2)


def test_macos_keychain_ca_excludes_untrusted_denied_and_non_ssl_certs(monkeypatch, tmp_path):
    ssl_oid = b"\x2a\x86\x48\x86\xf7\x63\x64\x01\x03"
    smime_oid = b"\x2a\x86\x48\x86\xf7\x63\x64\x01\x08"
    eap_oid = b"\x2a\x86\x48\x86\xf7\x63\x64\x01\x09"
    basic_oid = b"\x2a\x86\x48\x86\xf7\x63\x64\x01\x02"

    base_keep_pem, _ = _test_ca_pem("Apple Kept Root")
    base_deny_pem, base_deny_sha1 = _test_ca_pem("Apple Denied Root")
    untrusted_pem, _ = _test_ca_pem("Untrusted Keychain Cert")
    user_denies_admin_pem, user_denies_admin_sha1 = _test_ca_pem("User Denies Admin CA")
    user_overrides_admin_deny_pem, user_overrides_admin_deny_sha1 = _test_ca_pem("User Trusts Admin Denied CA")
    fallthrough_pem, fallthrough_sha1 = _test_ca_pem("User Unspecified Falls Through To Admin CA")
    unspecified_only_pem, unspecified_only_sha1 = _test_ca_pem("Unspecified Only CA")
    mixed_deny_pem, mixed_deny_sha1 = _test_ca_pem("Same Domain Trust And Deny CA")
    smime_pem, smime_sha1 = _test_ca_pem("SMIME Only CA")
    eap_basic_pem, eap_basic_sha1 = _test_ca_pem("EAP And Basic Only Cert")
    ssl_client_pem, ssl_client_sha1 = _test_ca_pem("SSL Client Only CA")
    host_pinned_pem, host_pinned_sha1 = _test_ca_pem("Host Pinned SSL Cert")
    app_pinned_pem, app_pinned_sha1 = _test_ca_pem("App Pinned SSL Cert")
    bad_usage_pem, bad_usage_sha1 = _test_ca_pem("Encrypt Only KeyUsage CA")
    corrupt_der = b"not-valid-x509-asn1"
    corrupt_pem = ("-----BEGIN CERTIFICATE-----\n" + base64.encodebytes(corrupt_der).decode("ascii").strip()
                   + "\n-----END CERTIFICATE-----")
    corrupt_sha1 = hashlib.sha1(corrupt_der).hexdigest().upper()

    admin_trust = {
        user_denies_admin_sha1: {"trustSettings": []},
        user_overrides_admin_deny_sha1: {"trustSettings": [{"kSecTrustSettingsResult": 3}]},
        fallthrough_sha1: {"trustSettings": [{"kSecTrustSettingsResult": 1}]},
        corrupt_sha1: {"trustSettings": []},
    }
    user_trust = {
        base_deny_sha1: {"trustSettings": [{"kSecTrustSettingsResult": 3}]},
        user_denies_admin_sha1: {"trustSettings": [{"kSecTrustSettingsResult": 3}]},
        user_overrides_admin_deny_sha1: {"trustSettings": [{"kSecTrustSettingsResult": 1}]},
        fallthrough_sha1: {"trustSettings": [{"kSecTrustSettingsResult": 4}]},
        unspecified_only_sha1: {"trustSettings": [{"kSecTrustSettingsResult": 4}]},
        mixed_deny_sha1: {"trustSettings": [
            {"kSecTrustSettingsResult": 1},
            {"kSecTrustSettingsPolicy": ssl_oid, "kSecTrustSettingsResult": 3},
        ]},
        smime_sha1: {"trustSettings": [
            {"kSecTrustSettingsPolicy": smime_oid, "kSecTrustSettingsPolicyName": "smime",
             "kSecTrustSettingsResult": 1},
        ]},
        eap_basic_sha1: {"trustSettings": [
            {"kSecTrustSettingsPolicy": eap_oid, "kSecTrustSettingsPolicyName": "eapServer",
             "kSecTrustSettingsResult": 2},
            {"kSecTrustSettingsPolicy": basic_oid, "kSecTrustSettingsPolicyName": "basicX509",
             "kSecTrustSettingsResult": 2},
        ]},
        ssl_client_sha1: {"trustSettings": [
            {"kSecTrustSettingsPolicy": ssl_oid, "kSecTrustSettingsPolicyName": "sslClient",
             "kSecTrustSettingsResult": 1},
        ]},
        host_pinned_sha1: {"trustSettings": [
            {"kSecTrustSettingsPolicy": ssl_oid, "kSecTrustSettingsPolicyString": "internal.corp",
             "kSecTrustSettingsResult": 2},
        ]},
        app_pinned_sha1: {"trustSettings": [
            {"kSecTrustSettingsApplication": b"app-ref", "kSecTrustSettingsResult": 1},
        ]},
        bad_usage_sha1: {"trustSettings": [
            {"kSecTrustSettingsKeyUsage": 2, "kSecTrustSettingsResult": 1},
        ]},
    }
    all_kc_pems = [
        untrusted_pem, user_denies_admin_pem, user_overrides_admin_deny_pem, fallthrough_pem,
        unspecified_only_pem, mixed_deny_pem, smime_pem, eap_basic_pem, ssl_client_pem,
        host_pinned_pem, app_pinned_pem, bad_usage_pem, corrupt_pem,
    ]
    mod, _, home, _ = _load_bundle_entry(
        monkeypatch, tmp_path, [base_keep_pem, base_deny_pem],
        admin_trust=admin_trust, user_trust=user_trust, system_pems=all_kc_pems)

    bundle = mod.system_ca_file()
    assert bundle == str(home / "macos-ca-bundle.pem")
    text = Path(bundle).read_text(encoding="utf-8")
    for expected_pem in (base_keep_pem, user_overrides_admin_deny_pem, fallthrough_pem):
        assert expected_pem in text
    for excluded_pem in (base_deny_pem, untrusted_pem, user_denies_admin_pem, unspecified_only_pem, mixed_deny_pem,
                         smime_pem, eap_basic_pem, ssl_client_pem, host_pinned_pem, app_pinned_pem, bad_usage_pem,
                         corrupt_pem):
        assert excluded_pem not in text
    ctx = ssl.create_default_context(cafile=bundle)
    assert ctx.cert_store_stats()["x509_ca"] == 3


def test_macos_keychain_ca_skips_login_keychain_when_system_keychain_has_all_certs(monkeypatch, tmp_path):
    base_pem, _ = _test_ca_pem("Apple Builtin Root")
    corp_pem, corp_sha1 = _test_ca_pem("System Keychain Corp Root")
    mod, _, home, calls = _load_bundle_entry(
        monkeypatch, tmp_path, [base_pem], admin_trust={corp_sha1: {}}, system_pems=[corp_pem], login_pems=[corp_pem])
    assert mod.system_ca_file() == str(home / "macos-ca-bundle.pem")
    find_calls = [c for c in calls if c[1] == "find-certificate"]
    assert find_calls == [["/usr/bin/security", "find-certificate", "-a", "-p", "/Library/Keychains/System.keychain"]]


def test_macos_keychain_ca_falls_back_on_security_or_write_errors(monkeypatch, tmp_path):
    base_pem, _ = _test_ca_pem("Apple Builtin Root")
    corp_pem, corp_sha1 = _test_ca_pem("Corp Root")

    def raise_timeout(args, **kwargs):
        raise subprocess.TimeoutExpired(args, 10)

    mod, base_ca, _, _ = _load_bundle_entry(monkeypatch, tmp_path, [base_pem], security_hook=raise_timeout)
    assert mod.system_ca_file() == str(base_ca)

    def raise_missing(args, **kwargs):
        raise FileNotFoundError(args[0])

    mod, base_ca, _, _ = _load_bundle_entry(monkeypatch, tmp_path, [base_pem], security_hook=raise_missing)
    assert mod.system_ca_file() == str(base_ca)

    def write_corrupt_plist(args, **kwargs):
        if args[1] == "trust-settings-export":
            Path(args[-1]).write_bytes(b"<?xml version='1.0'?><plist><broken")
            return subprocess.CompletedProcess(args, 0, b"", b"")
        return None

    mod, base_ca, _, _ = _load_bundle_entry(monkeypatch, tmp_path, [base_pem], security_hook=write_corrupt_plist)
    assert mod.system_ca_file() == str(base_ca)

    # Unwritable FREEHAND_HOME (blocked by a regular file at that path) falls back cleanly to /etc/ssl/cert.pem.
    blocker = tmp_path / "blocked-home"
    blocker.write_text("not a directory", encoding="utf-8")
    mod, base_ca, _, _ = _load_bundle_entry(
        monkeypatch, tmp_path, [base_pem], admin_trust={corp_sha1: {}}, system_pems=[corp_pem],
        env_overrides={"FREEHAND_HOME": str(blocker)})
    assert mod.system_ca_file() == str(base_ca)


@pytest.fixture
def frozen_cli(tmp_path, monkeypatch):
    """Stand in for the desktop app's bundled CLI: sys.frozen set and sys.executable an executable that takes
    Freehand's arguments through desktop/bundle_entry.py, as the PyInstaller binary does. Returns this Python, for the
    MCP servers themselves."""
    if os.name != "posix":
        pytest.skip("POSIX launcher")
    entry = Path(__file__).resolve().parents[1] / "desktop" / "bundle_entry.py"
    launcher = tmp_path / "freehand-bundle"
    launcher.write_text(f"#!/bin/sh\nexec {shlex.quote(sys.executable)} {shlex.quote(str(entry))} \"$@\"\n")
    launcher.chmod(0o755)
    python = sys.executable
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(launcher))
    (tmp_path / "server.py").write_text(STDIO_SERVER)
    return python


def test_the_bundled_cli_starts_a_persistent_mcp_server(frozen_cli, tmp_path, capsys):
    assert cli.main(["mcp", "add", "fake", "--persistent", "--", frozen_cli, str(tmp_path / "server.py")]) == 0
    capsys.readouterr()
    sock = mcp._socket_path("fake", session.load_settings()["mcp_servers"]["fake"])
    try:
        assert cli.main(["mcp", "call", "fake", "echo", '{"text": "hi"}', "--timeout", "10"]) == 0
        assert capsys.readouterr().out.startswith("hi | ")
    finally:
        if sock.exists():
            try:
                mcp._sock_call(sock, {"op": "stop"}, timeout=2.0)
            except Exception:
                pass


def test_the_bundled_cli_runs_acp_session_mcp_servers(frozen_cli, tmp_path):
    spec = {"name": "host", "command": frozen_cli, "args": [str(tmp_path / "server.py")], "env": []}
    broker = acp_mcp.Broker(tmp_path, acp_mcp.validate([spec], tmp_path))
    try:
        client = mcp.open_client("host", acp_mcp.servers(session.load_settings(), tmp_path)["host"], 10)
        assert [tool["name"] for tool in client.tools()] == ["echo", "fail"]
    finally:
        broker.close()


def test_the_bundled_cli_tells_the_model_a_command_that_reaches_its_mcp_servers(frozen_cli, tmp_path, capsys):
    import subprocess
    assert cli.main(["mcp", "add", "fake", "--", frozen_cli, str(tmp_path / "server.py")]) == 0
    capsys.readouterr()
    command = session.own_command() + " mcp"
    assert f"`{command} call <server> <tool> '<JSON arguments>'`" in session.context_block(tmp_path)
    # as the model would from bash: the binary is Freehand itself, and it refuses the `-m freehand` of a Python
    done = subprocess.run(command + """ call fake echo '{"text": "hi"}' --timeout 10""", shell=True, cwd=tmp_path,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and done.stdout.startswith("hi | "), done.stderr


def test_update_uses_the_installer(tmp_path):
    pkg = tmp_path / "lib" / "python3.12" / "site-packages" / "freehand" / "__init__.py"
    pkg.parent.mkdir(parents=True)
    pip = [sys.executable, "-m", "pip", "install", "--upgrade", "--force-reinstall"]
    assert cli.update_command(tmp_path, pkg) == pip + ["git+https://github.com/microsoft/FreeHand"]
    (tmp_path / "pipx_metadata.json").write_text("{}")
    assert cli.update_command(tmp_path, pkg) == ["pipx", "upgrade", "freehand-ai"]
    (tmp_path / "uv-receipt.toml").write_text("")
    assert cli.update_command(tmp_path, pkg) == ["uv", "tool", "upgrade", "freehand-ai"]
    assert cli.update_command(tmp_path, Path(freehand.__file__)) is None     # this source checkout


@pytest.mark.skipif(os.name == "nt", reason="install.sh is for macOS and Linux; Windows has install.ps1")
def test_install_sh_says_how_to_reach_freehand_when_its_directory_is_not_on_path(tmp_path):
    # uv's installer puts its directory on PATH for new shells only; "next: freehand login" in this one would fail.
    import os
    import subprocess
    fake = tmp_path / "fake-bin"
    tools = tmp_path / "tools-bin"
    fake.mkdir()
    tools.mkdir()
    (tools / "env").write_text("export PATH=...\n")
    uv = fake / "uv"
    uv.write_text(f'#!/bin/sh\n[ "$1 $2" = "tool dir" ] && echo "{tools}"\nexit 0\n')
    uv.chmod(0o755)
    script = Path(__file__).resolve().parents[1] / "install.sh"
    run = lambda path: subprocess.run(["/bin/sh", str(script)], capture_output=True, text=True,
                                      env={**os.environ, "PATH": path}).stdout
    told = run(f"{fake}:/usr/bin:/bin")
    assert f'. "{tools}/env"' in told and "not on this shell's PATH yet" in told
    assert "not on" not in run(f"{fake}:{tools}:/usr/bin:/bin")


@pytest.mark.skipif(os.name == "nt", reason="install.sh is for macOS and Linux; Windows has install.ps1")
def test_install_sh_builds_from_the_github_source_unless_told_otherwise(tmp_path):
    # Freehand is not on PyPI yet, so the one-line install must not ask uv for a package it cannot find there.
    import os
    import subprocess
    fake = tmp_path / "fake-bin"
    fake.mkdir()
    log = tmp_path / "uv-args"
    uv = fake / "uv"
    uv.write_text(f'#!/bin/sh\necho "$@" >> "{log}"\n[ "$1 $2" = "tool dir" ] && echo "{tmp_path}"\nexit 0\n')
    uv.chmod(0o755)
    script = Path(__file__).resolve().parents[1] / "install.sh"
    env = {k: v for k, v in os.environ.items() if k != "FREEHAND_INSTALL_SPEC"}
    run = lambda **extra: subprocess.run(["/bin/sh", str(script)], capture_output=True, text=True, check=True,
                                         env={**env, "PATH": f"{fake}:/usr/bin:/bin", **extra})
    run()
    assert "tool install --upgrade --python 3.12 git+https://github.com/microsoft/FreeHand" in log.read_text()
    log.unlink()
    run(FREEHAND_INSTALL_SPEC=str(tmp_path / "checkout"))
    assert f"tool install --upgrade --python 3.12 {tmp_path / 'checkout'}" in log.read_text()


def test_powershell_install_adds_tool_bin_to_this_session_only():
    import shutil
    import subprocess
    shell = shutil.which('pwsh') or shutil.which('powershell')
    if not shell:
        pytest.skip('PowerShell is not installed')
    script = Path(__file__).resolve().parents[1] / 'install.ps1'
    # Model Windows' case-insensitive environment and semicolon-separated PATH on any PowerShell host.
    command = r'''
    $ErrorActionPreference = 'Stop'
    $env:Path = 'C:\Existing'
    $source = Split-Path -Parent $env:TEST_INSTALLER
    $global:LASTEXITCODE = 0
    function git {}
    function uv {
        if (($args -join ' ') -eq 'tool dir --bin') { return 'C:/Freehand Tools' }
        if ($args.Count -ne 6 -or $args[5] -ne $source -or $args[2] -ne '--reinstall') {
            throw 'Incorrect installation source'
        }
    }
    & $env:TEST_INSTALLER
    & $env:TEST_INSTALLER
    if ($env:Path -ne 'C:\Freehand Tools;C:\Existing') { throw 'Expected the new directory exactly once' }
    '''
    subprocess.run([shell, '-NoProfile', '-NonInteractive', '-Command', command], check=True,
                   env={**os.environ, 'TEST_INSTALLER': str(script), 'POWERSHELL_TELEMETRY_OPTOUT': '1'})


@pytest.mark.parametrize("installer", ["uv", "pipx", "pip", "source", "checkout", "desktop"])
def test_windows_update_respects_installer_without_replacing_a_running_exe(tmp_path, monkeypatch, capsys, installer):
    from importlib import metadata
    from types import SimpleNamespace

    origin = '{"url":"file:///C:/Test%20Folder", "dir_info":{}}' if installer == "checkout" else None
    monkeypatch.setattr(metadata, "distribution", lambda name: SimpleNamespace(read_text=lambda path: origin))
    root = tmp_path / "Freehand Tools"
    site = root / "Lib" / "site-packages" / "freehand"
    site.mkdir(parents=True)
    for key, marker in (("uv", "uv-receipt.toml"), ("pipx", "pipx_metadata.json")):
        if installer == key or (installer == "checkout" and key == "uv"):
            (root / marker).touch()
    if installer != "source":
        monkeypatch.setattr(freehand, "__file__", str(site / "__init__.py"))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "prefix", str(root))
    monkeypatch.setattr(sys, "frozen", installer == "desktop", raising=False)
    monkeypatch.setattr(sys, "executable", r"C:\User's Files\python.exe")
    monkeypatch.setattr(cli.subprocess, "call", lambda *a, **k: pytest.fail("must wait for freehand.exe to exit"))
    assert cli.cmd_update(None) == 0
    message = capsys.readouterr().out
    expected = {"uv": "uv tool upgrade freehand-ai", "pipx": "pipx upgrade freehand-ai",
                "pip": r"& 'C:\User''s Files\python.exe' -m pip install --upgrade freehand-ai",
                "source": "git pull", "checkout": r".\install.ps1", "desktop": "Desktop"}
    if installer == "checkout":
        assert "upgrade" not in message and "file:///" not in message
    assert expected[installer] in message
    assert "--force-reinstall" not in message


@pytest.mark.parametrize("platform,frozen,library_path,expected", [
    ("linux", True, "/bundle/_internal", None),
    ("linux", True, "/bundle/_internal:/user/lib:relative", "/user/lib:relative"),
    ("linux", True, "/bundle/_internal:/bundle/_internal-backup", "/bundle/_internal-backup"),
    ("linux", True, "/user/lib", "/user/lib"),
    ("linux", False, "/bundle/_internal", "/bundle/_internal"),
    ("darwin", True, "/bundle/_internal", "/bundle/_internal"),
])
@pytest.mark.parametrize("mode", ["__terminal__", "__acp_mcp__", "models"])
def test_desktop_children_use_system_libraries(monkeypatch, platform, frozen, library_path, expected, mode):
    from freehand import terminal_child

    entry = Path(__file__).resolve().parents[1] / "desktop" / "bundle_entry.py"
    # The simulated Darwin CLI must not query the host's Keychains.
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 1, "", ""))
    monkeypatch.setattr(os, "environ", {"LD_LIBRARY_PATH": library_path})
    monkeypatch.setattr(sys, "platform", platform)
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", "/bundle/_internal", raising=False)
    monkeypatch.setattr(sys, "argv", ["freehand", mode])

    def check_child():
        assert os.environ.get("LD_LIBRARY_PATH") == expected
        raise SystemExit(0)

    target = {"__terminal__": terminal_child, "__acp_mcp__": acp_mcp}.get(mode, cli)
    monkeypatch.setattr(target, "main", check_child)
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(entry), run_name="__main__")
    assert stopped.value.code == 0
