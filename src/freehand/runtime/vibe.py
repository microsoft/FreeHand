# not Bend: Freehand requires a stdlib-only Python launcher and model list for Vibe ACP.
from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys

try:
    from . import copilot
except ImportError:
    import copilot

API_BASE = 'https://vibe.mistral.ai'
INSTALL = 'Install mistral-vibe 3.2.9 or 3.2.10 and run `vibe-acp --setup`.'
CONFIG_ERROR = 'Mistral Vibe manages its own login. Do not pass an API key, gateway or request overrides.'
_efforts: dict[str, list[str]] = {}


def client_only() -> bool:
    value = os.getenv("VIBE_ACP_CLIENT_ONLY", "0")
    if value not in ("0", "1"):
        raise copilot.CopilotError("VIBE_ACP_CLIENT_ONLY must be 0 or 1.", 422)
    return value == "1"


def find_cli() -> str | None:
    explicit = os.getenv('FREEHAND_VIBE_BIN')
    for path in ([explicit] if explicit else [str(Path.home() / '.local/bin/vibe-acp'), shutil.which('vibe-acp')]):
        if path and os.path.isabs(path) and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    return None


def valid(cfg: dict) -> bool:
    base = API_BASE
    cap = cfg.get("max_output_tokens")
    return (
        cfg.get("auth") in (None, "auto")
        and not cfg.get("api_key_env")
        and not cfg.get("gateway")
        and not cfg.get("request_extra")
        and (cap is None or (type(cap) is int and cap > 0))
        and (cfg.get("api_base") or base).rstrip("/") == base
    )


def problem(cfg: dict) -> str | None:
    if not valid(cfg):
        return CONFIG_ERROR
    return None if find_cli() else INSTALL


class Bridge(copilot.Bridge):
    module = 'freehand.vibe_bridge'
    label = 'Mistral Vibe'
    install = INSTALL

    supports_interrupt = True
    default_error_status = 502
    idle_seconds = 600

    def account_identity(self):
        # Never reuse a warm legacy process after the operator opts in. Vibe owns its login.
        return find_cli(), client_only()

    def launch(self):
        cli = find_cli()
        if not cli:
            raise copilot.CopilotError(INSTALL)
        env = {k: v for k, v in os.environ.items() if k in {
            'PATH', 'HOME', 'LANG', 'LC_ALL', 'TMPDIR', 'USER', 'FREEHAND_HOME', 'VIBE_HOME',
            'XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'DBUS_SESSION_BUS_ADDRESS', 'SSL_CERT_FILE', 'SYSTEMROOT',
        }}
        if client_only():
            env["VIBE_ACP_CLIENT_ONLY"] = "1"
        env.update(FREEHAND_VIBE_BIN=cli, VIBE_ENABLE_AUTO_APPROVE='false', VIBE_DEFAULT_APPROVAL_POLICY='ask',
                   VIBE_ENABLED_TOOLS='["freehand_*"]', VIBE_DISABLE_CLIENT_HOOKS='1',
                   VIBE_DISABLE_EXTERNAL_MONITORING='1', VIBE_SESSION_LOGGING__ENABLED='false',
                   VIBE_SESSION_LOGGING__GENERATE_TITLES='false')
        return sys.executable, env


def models() -> list[str]:
    bridge = Bridge()
    try:
        # Discovery must exercise the same contract, but never sends a prompt or enables grants.
        data = {}
        if client_only():
            try:
                from . import agent
            except ImportError:
                import agent
            data = {"prompt": "Model discovery only.", "tools": agent.TOOLS}
        records = bridge.request("models", data, timeout=60)
        _efforts.update({r['slug']: r['efforts'] for r in records})
        return [r['slug'] for r in records]
    finally:
        bridge.close()


def efforts(name: str) -> list[str]:
    return _efforts.get(name, ['none', 'low', 'medium', 'high'])
