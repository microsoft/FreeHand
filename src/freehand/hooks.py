"""Human-side lifecycle hooks, configured only in ~/.freehand/config.json (never from a repository).

Hooks let the person wire notifications, audit logs or policy checks without changing the model's tools or prompt:

    {"hooks": {
        "pre_bash":  [{"command": "~/.freehand/hooks/check.sh", "timeout_s": 10}],
        "post_bash": ["~/.freehand/hooks/log.sh"],
        "post_turn": ["~/.freehand/hooks/notify.sh"]
    }}

Each hook receives a JSON event object on stdin. A non-zero exit from `pre_bash` blocks the command and returns its
stderr (or stdout) to the model as the refusal reason; other hooks are observational and never fail a turn.
Freehand waits for the hook command itself; processes it starts in the background keep running after it exits.
"""
from __future__ import annotations

import json
import re
import secrets
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from freehand import session
from freehand.runtime import auth

EVENTS = ("on_session_start", "pre_bash", "post_bash", "post_turn")
DEFAULT_TIMEOUT_S = 15.0
MAX_TIMEOUT_S = 120.0


def configured(event: str) -> list[dict[str, Any]]:
    """Hook specs for *event* from user config.json: [{"command": str, "timeout_s": float}, ...]."""
    raw = session.load_settings().get("hooks")
    if not isinstance(raw, dict):
        return []
    entries = raw.get(event)
    if isinstance(entries, (str, dict)):
        entries = [entries]
    if not isinstance(entries, list):
        return []
    out: list[dict[str, Any]] = []
    for item in entries:
        if isinstance(item, str) and item.strip():
            out.append({"command": item.strip(), "timeout_s": DEFAULT_TIMEOUT_S})
        elif isinstance(item, dict) and isinstance(item.get("command"), str) and item["command"].strip():
            raw_t = item.get("timeout_s", DEFAULT_TIMEOUT_S)
            try:
                t = max(1.0, min(float(raw_t), MAX_TIMEOUT_S))
            except (TypeError, ValueError):
                t = DEFAULT_TIMEOUT_S
            out.append({"command": item["command"].strip(), "timeout_s": t})
    return out


def _hook_reason(stderr: Any, stdout: Any) -> str:
    """The refusal reason from a non-zero hook: stderr if it has anything, else stdout (at most 64 KiB each)."""
    for stream in (stderr, stdout):
        try:
            stream.seek(0)
            text = stream.read(64 * 1024).decode("utf-8", "replace").strip()
        except OSError:
            text = ""
        if text:
            return text[:1000]
    return ""


def run_event(event: str, payload: dict[str, Any], cwd: Path | None = None, *, blocking: bool = False) -> str | None:
    """Run all configured hooks for *event*. When *blocking* is True, the first non-zero exit returns its reason."""
    specs = configured(event)
    if not specs:
        return None
    body = (json.dumps({"event": event, **payload}, ensure_ascii=False) + "\n").encode("utf-8")
    for spec in specs:
        # Files, not pipes: run() waits for EOF on captured pipes, which a background process the hook started
        # keeps open long after the hook itself exited, so the hook would be waited on until its timeout.
        try:
            with tempfile.TemporaryFile() as stdin, \
                    tempfile.TemporaryFile() as stdout, \
                    tempfile.TemporaryFile() as stderr:
                stdin.write(body)
                stdin.seek(0)
                done = subprocess.run(
                    spec["command"], shell=True, stdin=stdin, stdout=stdout, stderr=stderr,
                    timeout=spec["timeout_s"], cwd=str(cwd) if cwd and cwd.is_dir() else None,
                )
                reason = _hook_reason(stderr, stdout) if blocking and done.returncode != 0 else ""
        except subprocess.TimeoutExpired:
            if blocking:
                return f"hook timed out after {spec['timeout_s']:g}s"
            continue
        except OSError as exc:
            if blocking:
                return f"hook could not run ({exc})"
            continue
        if blocking and done.returncode != 0:
            return reason or f"hook exited with status {done.returncode}"
    return None


_DANGEROUS_COMMANDS = (
    re.compile(r"\brm\b", re.I),
    re.compile(r"\bsudo\b|\bsu\s+-", re.I),
    re.compile(r"\b(chmod|chown)\b", re.I),
    re.compile(r"\bgit\s+(push|reset|clean|rebase)\b", re.I),
    re.compile(r"\b(docker|podman)\s+(rm|system\s+prune)\b", re.I),
    re.compile(r"\bkubectl\s+delete\b|\bterraform\s+destroy\b", re.I),
    re.compile(r"\b(mkfs|dd)\b", re.I),
    re.compile(r"\b(shutdown|reboot|poweroff)\b", re.I),
    re.compile(r"(curl|wget)[^\n|]*\|\s*(sh|bash)\b", re.I),
    re.compile(r"\b(drop\s+(database|table|schema|index)|truncate\s+table|delete\s+from)\b", re.I),
    re.compile(r"\b(git\s+(branch\s+-D|checkout\s+--|restore)|find\b[^\n]*\s-delete)\b", re.I),
    re.compile(r"\b(wipefs|fdisk|parted|lvremove|vgremove|pvremove|shred)\b", re.I),
    re.compile(r"\b(systemctl\s+(stop|disable|mask)|launchctl\s+unload|killall|pkill)\b", re.I),
    re.compile(r"\b(aws|az|gcloud)\b[^\n]*(delete|destroy|remove|rm)\b", re.I),
    re.compile(r"\b(helm\s+uninstall|kubectl\s+(delete|drain))\b", re.I),
)


def _needs_human_approval(command: str, extra_patterns: list[str] | None = None) -> bool:
    """Conservative command heuristic plus trusted, user-configured regexes; never a shell parser."""
    patterns = list(_DANGEROUS_COMMANDS)
    if extra_patterns is not None:
        if (not isinstance(extra_patterns, list) or len(extra_patterns) > 64
                or any(not isinstance(item, str) or not item or len(item) > 256 for item in extra_patterns)):
            raise ValueError("traceguard.approval_patterns must be a list of at most 64 non-empty regex strings (256 chars max)")
        try:
            patterns.extend(re.compile(item, re.I) for item in extra_patterns)
        except re.error as exc:
            raise ValueError(f"invalid traceguard.approval_patterns regex: {exc}") from exc
    return any(pattern.search(command) for pattern in patterns)


def traceguard_check(command: str, cwd: Path, approval_callback: Any = None) -> str | None:
    """Apply TraceGuard and require a human decision for policy approvals and common high-risk commands.

    The command-name detector is intentionally conservative but incomplete: it is not a shell parser or sandbox.
    """
    settings = session.load_settings().get("traceguard")
    if not isinstance(settings, dict) or settings.get("enabled") is not True:
        return None

    try:
        from freehand.security.traceguard import (
            ActionRequest, ApprovalAuthority, ApprovalRequired, Guard, PolicyDenied,
            PolicyEngine, PolicyRule, SQLiteAuditLog, load_policy,
        )

        raw_policy = settings.get("policy")
        if not isinstance(raw_policy, str) or not raw_policy.strip():
            raise ValueError("traceguard.policy must be an absolute path to a JSON policy file")
        policy_path = Path(raw_policy).expanduser()
        if not policy_path.is_absolute():
            raise ValueError("traceguard.policy must be an absolute path")

        raw_audit = settings.get("audit_db")
        audit_path = (Path(raw_audit).expanduser() if isinstance(raw_audit, str) and raw_audit.strip()
                      else auth.home() / "traceguard" / "audit.sqlite3")
        if not audit_path.is_absolute():
            raise ValueError("traceguard.audit_db must be an absolute path")
        audit_path.parent.mkdir(parents=True, exist_ok=True)

        actor = settings.get("actor", "freehand-agent")
        if not isinstance(actor, str) or not actor.strip():
            raise ValueError("traceguard.actor must be a non-empty trusted identity")
        request = ActionRequest(
            actor=actor, tool="bash", operation="execute", resource=str(cwd.resolve()),
            arguments={"command": command},
        )
        policy = load_policy(policy_path)
        decision = policy.evaluate(request)
        extra_patterns = settings.get("approval_patterns", [])

        # A deny always wins. The heuristic only upgrades an otherwise-allowed action to approval-required.
        if decision.effect == "allow" and _needs_human_approval(command, extra_patterns):
            used = {rule.rule_id for rule in policy.rules}
            rule_id = "freehand-dangerous-command-approval"
            while rule_id in used:
                rule_id += "-1"
            policy = PolicyEngine(
                [*policy.rules, PolicyRule(
                    effect="require_approval", actor=actor, tool="bash", operation="execute",
                    resource=request.resource, rule_id=rule_id,
                )],
                version=policy.version,
            )
            decision = policy.evaluate(request)

        audit = SQLiteAuditLog(audit_path)
        guard = Guard(policy, audit)
        if decision.effect == "deny":
            try:
                guard.execute_bound(request, lambda _checked: None)
            except PolicyDenied as exc:
                return f"TraceGuard blocked the command (deny): {exc}"
            return "TraceGuard blocked the command (deny)"

        if decision.effect == "require_approval":
            approval = {
                "action_id": request.action_id, "actor": request.actor, "tool": request.tool,
                "operation": request.operation, "resource": request.resource, "command": command,
                "reason": decision.reason, "matched_rules": list(decision.matched_rules),
                "policy_version": decision.policy_version,
            }
            guard.check(request)  # persist the pending decision before asking the person
            if not callable(approval_callback) or approval_callback(approval) is not True:
                return f"TraceGuard approval was not granted: {decision.reason}"
            # The signing key exists only in this process, never in the agent's working tree or config.
            authority = ApprovalAuthority(
                secrets.token_bytes(32), audit_path.parent / "approval-nonces.sqlite3",
            )
            token = authority.issue(request, decision)
            try:
                Guard(policy, audit, approval_authority=authority).execute_bound(
                    request, lambda _checked: None, approval_token=token,
                )
            except Exception as exc:
                return f"TraceGuard approval could not be verified: {exc}"
            return None

        try:
            guard.execute_bound(request, lambda _checked: None)
        except (PolicyDenied, ApprovalRequired) as exc:
            return f"TraceGuard blocked the command: {exc}"
        return None
    except Exception as exc:  # noqa: BLE001 -- invalid policy/audit/approval must never permit execution
        return f"TraceGuard failed closed; command was not run ({exc.__class__.__name__}: {exc})"


def attach(agent: Any, session_dir: Path, cwd: Path, approval_callback: Any = None) -> None:
    """Wire user hooks onto *agent* without making runtime/ depend on hooks.py."""
    sid = session_dir.name

    def pre_bash(command: str) -> str | None:
        blocked = traceguard_check(command, cwd, approval_callback)
        if blocked:
            return blocked
        return run_event("pre_bash", {"session": sid, "cwd": str(cwd), "command": command}, cwd=cwd, blocking=True)

    def post_bash(command: str, exit_code: int, duration_s: float) -> None:
        run_event("post_bash", {"session": sid, "cwd": str(cwd), "command": command, "exit_code": exit_code,
                                "duration_s": round(duration_s, 3)}, cwd=cwd, blocking=False)

    agent.pre_bash_hook = pre_bash
    agent.post_bash_hook = post_bash
    run_event("on_session_start", {"session": sid, "cwd": str(cwd)}, cwd=cwd, blocking=False)
