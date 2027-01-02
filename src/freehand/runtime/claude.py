# not Bend: launch the official Claude Code CLI through the optional SDK.
"""Claude Code owns the login. Only the adapter imports Anthropic's optional Agent SDK."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import queue
import shutil
import sys
import threading
import uuid
from typing import Any, Callable

try:
    from . import copilot
except ImportError:
    import copilot

INSTALL = 'Install Claude Code and "freehand-ai[claude-agent]", then run `claude auth login`.'
CONFIG_ERROR = "Claude Agent uses Claude Code sign-in, not an API key, gateway or request overrides."


def valid(cfg: dict) -> bool:
    cap = cfg.get("max_output_tokens")
    return (cfg.get("auth") in (None, "auto") and not cfg.get("api_key_env") and not cfg.get("gateway")
            and not cfg.get("request_extra") and (cap is None or (type(cap) is int and cap > 0))
            and (cfg.get("api_base") or "https://claude.ai").rstrip("/") == "https://claude.ai")


def problem(cfg: dict) -> str | None:
    if not valid(cfg):
        return CONFIG_ERROR
    if not shutil.which("claude") or importlib.util.find_spec("claude_agent_sdk") is None:
        return INSTALL
    return None


def context_key(body: dict, output: dict | None = None) -> str:
    """Compare the exact SDK inputs, including expanded images, only when someone asks a side question."""
    frame = {k: body.get(k) for k in ("model", "prompt", "tools", "effort", "max_output_tokens")}
    frame["items"] = body["items"] if output is None else [*body["items"], output]
    return hashlib.sha256(json.dumps(frame, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


class Bridge(copilot.Bridge):
    module = "freehand.claude_bridge"
    label = "Claude Agent"
    install = INSTALL
    supports_interrupt = True
    default_error_status = 502
    idle_seconds = 600  # Long shell commands can keep an MCP result pending between model requests.

    def __init__(self) -> None:
        super().__init__()
        self._side_lock = threading.Lock()
        self._sides: dict[str, queue.Queue] = {}

    def _deliver(self, events: Any, message: Any) -> None:
        # Even late or cancelled answers must never enter the main request's queue.
        if isinstance(message, dict) and "side_id" in message:
            with self._side_lock:
                target = self._sides.get(message["side_id"])
                if target is not None:
                    target.put(message)
            return
        super()._deliver(events, message)

    def side_question(self, context: str, question: str, automatic: bool, check: Callable[[], None]) -> dict | None:
        """None means the worker declined *before* sending. Never start, interrupt or close the main worker."""
        proc = self.process
        if proc is None or proc.poll() is not None:
            return None
        key = uuid.uuid4().hex
        inbox: queue.Queue = queue.Queue()
        with self._side_lock:
            self._sides[key] = inbox
        try:
            check()
            self._write(proc, json.dumps({"operation": "side", "side_id": key, "context": context,
                                          "question": question, "automatic": automatic}) + "\n")
            while True:
                try:
                    check()
                except BaseException:
                    self._write(proc, json.dumps({"operation": "cancel_side", "side_id": key}) + "\n")
                    raise
                try:
                    msg = inbox.get(timeout=0.1)
                    return None if msg.get("unavailable") else msg
                except queue.Empty:
                    if self.process is not proc or proc.poll() is not None:
                        raise ConnectionError("Claude Code stopped during the side question.")
        finally:
            with self._side_lock:
                self._sides.pop(key, None)

    def account_identity(self) -> None:
        return None  # No Freehand credential or login cache to watch.

    def launch(self) -> tuple[str, dict[str, str]]:
        if problem({}):
            raise copilot.CopilotError(INSTALL)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "CLAUDE_CODE_USE_",
                                                                      "CLAUDE_CODE_OAUTH_TOKEN"))}
        return sys.executable, env


_efforts: dict[str, list[str]] = {}


def efforts(model: str) -> list[str]:
    return list(_efforts.get(model, ["low", "medium", "high", "xhigh", "max"]))


def models() -> list[str]:
    bridge = Bridge()
    try:
        records = bridge.request("models", timeout=30)
        for row in records:
            levels = row.get("efforts")
            if isinstance(levels, list):
                supported = [k for k in ("low", "medium", "high", "xhigh", "max") if k in levels]
                _efforts[row["slug"]] = _efforts[row["alias"]] = supported
        return list(dict.fromkeys(row["slug"] for row in records))
    finally:
        bridge.close()
