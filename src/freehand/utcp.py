"""UTCP manuals reached from the command line.

UTCP is optional: importing Freehand never imports its plugin packages. A manual is configured under
``utcp_servers`` in config.json and is passed to the official ``utcp`` client unchanged, with its name added.
"""
from __future__ import annotations

import asyncio
import json
import os
from typing import Any

INSTALL = "Install UTCP support with `uv tool install --with utcp --with utcp-http freehand-ai`."


class UtcpError(Exception):
    """A user-facing UTCP error."""


def expand(value: Any) -> Any:
    """Expand ${NAME} in configuration values without persisting the resulting secret."""
    if isinstance(value, str):
        import re
        return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", lambda m: os.environ.get(m.group(1), ""), value)
    if isinstance(value, dict):
        return {str(k): expand(v) for k, v in value.items()}
    if isinstance(value, list):
        return [expand(v) for v in value]
    return value


def servers(settings: dict[str, Any]) -> dict[str, dict[str, Any]]:
    found = settings.get("utcp_servers")
    return {str(k): v for k, v in found.items() if isinstance(v, dict)} if isinstance(found, dict) else {}


def describe(spec: dict[str, Any]) -> str:
    kind = spec.get("call_template_type") or "manual"
    target = spec.get("url") or spec.get("file_path") or spec.get("working_dir") or ""
    return f"{kind}{': ' + str(target) if target else ''}"


def _run(awaitable: Any) -> Any:
    try:
        return asyncio.run(awaitable)
    except RuntimeError as exc:
        raise UtcpError("UTCP cannot run while another event loop is active.") from exc


def _client_config(name: str, spec: dict[str, Any]) -> dict[str, Any]:
    if "manual_call_templates" in spec:
        config = dict(spec)
        templates = config.get("manual_call_templates")
        if not isinstance(templates, list):
            raise UtcpError(f"{name}: manual_call_templates must be a list")
        return {"manual_call_templates": [expand(t) for t in templates]}
    manual = expand(spec)
    manual["name"] = name
    return {"manual_call_templates": [manual]}


class Client:
    """Synchronous facade over UTCP's asynchronous client for Freehand's CLI and web handlers."""

    def __init__(self, name: str, spec: dict[str, Any]) -> None:
        self.name, self.spec = name, spec
        self.client: Any = None

    def __enter__(self) -> "Client":
        try:
            from utcp.utcp_client import UtcpClient
        except ImportError as exc:
            raise UtcpError(INSTALL) from exc
        self.client = _run(UtcpClient.create(config=_client_config(self.name, self.spec)))
        return self

    def __exit__(self, *exc: Any) -> None:
        if self.client is not None:
            _run(self.client.close())

    def tools(self) -> list[dict[str, Any]]:
        found = _run(self.client.search_tools("", limit=0))
        return [tool.model_dump(mode="json") if hasattr(tool, "model_dump") else dict(tool) for tool in found]

    def call(self, tool: str, arguments: dict[str, Any]) -> Any:
        qualified = tool if "." in tool else f"{self.name}.{tool}"
        return _run(self.client.call_tool(qualified, arguments))


def result_text(result: Any) -> str:
    if isinstance(result, str):
        return result
    return json.dumps(result, ensure_ascii=False, indent=1, default=str)


def note(names: list[str], command: str) -> str:
    return ("<utcp_servers>\nUTCP manuals the person has set up, reached from bash. "
            f"List tools with `{command} tools <manual>` and call one with "
            f"`{command} call <manual> <tool> '<JSON arguments>'`.\n"
            + "\n".join(f"- {n}" for n in names) + "\n</utcp_servers>")
