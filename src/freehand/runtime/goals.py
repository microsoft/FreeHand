"""An opt-in, persistent objective. Only the person starts or resumes work; the worker audits its own result."""
from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any

HELP = ("/goal <objective> starts work. /goal shows status, time and tokens. /goal edit revises the objective. "
        "/goal pause or Esc stops; /goal resume continues; /goal clear forgets the goal. "
        "No fixed cap. Optional: /goal --tokens 50000 --steps 300 <objective> or /goal resume --steps unlimited. "
        "Tokens are cumulative; steps are per run. Existing cost and usage limits apply.")
USAGE = ("Use /goal [--tokens N] [--steps N] <objective> or /goal resume [--tokens N] [--steps N]. "
         "N: positive integer or unlimited.")
RESUMABLE = {"active", "checking", "paused", "blocked", "budget_limited", "usage_limited"}
TOOLS = [
    {"type": "function", "name": "get_goal",
     "description": "Read the full session goal, status, active time, usage and optional budgets.",
     "parameters": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}},
    {"type": "function", "name": "update_goal",
     "description": ("End this goal only after auditing the full objective. Use complete only with current evidence "
                     "for all requirements, blocked only after the same impasse on three consecutive goal turns, "
                     "or paused only at the user's request. Call alone after tools finish. Never change budgets."),
     "parameters": {"type": "object", "properties": {
         "status": {"type": "string", "enum": ["complete", "blocked", "paused"]},
         "reason": {"type": "string", "description": "Brief verification evidence or the specific blocker."}},
         "required": ["status"], "additionalProperties": False}},
]


def argument(text: str) -> str | None:
    """Only parse a directly typed command, before any user command or context expansion."""
    if text.startswith("/goal") and (len(text) == 5 or text[5].isspace()):
        return text[5:].strip()
    return None


def prepare(arg: str, saved: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Validate before sending and again under the session lock. Never split or unquote the objective itself."""
    resume = arg == "resume" or bool(re.match(r"resume\s+--", arg))
    rest = arg[6:].lstrip() if resume else arg
    options: dict[str, int | None] = {}
    while rest.startswith("--"):
        match = re.match(r"--(tokens|steps)(?:=|\s+)(unlimited|[1-9][0-9]{0,14})(?:\s+|$)", rest)
        if not match:
            raise ValueError(USAGE)
        key = "token_budget" if match[1] == "tokens" else "step_budget"
        if key in options:
            raise ValueError(USAGE)
        options[key] = None if match[2] == "unlimited" else int(match[2])
        rest = rest[match.end():]
    if resume and rest:
        raise ValueError(USAGE)
    if resume or rest == "resume":
        if saved.get("status") not in RESUMABLE:
            raise ValueError("No unfinished goal to resume. Use /goal <objective>.")
        state = dict(saved)
        resume = True
    else:
        if not rest or rest in ("help", "pause", "clear", "edit", "status"):
            raise ValueError(USAGE)
        if saved.get("status") in RESUMABLE:
            raise ValueError("There is an unfinished goal. Use /goal resume, /goal edit, or /goal clear first.")
        state = {"objective": rest, "steps": 0}
    state.update(options)
    budget = state.get("token_budget")
    if budget and budget <= state.get("tokens_used", 0):
        raise ValueError(f"Already used {state['tokens_used']:,} tokens. Set a higher total with "
                         "/goal resume --tokens N or use /goal resume --tokens unlimited.")
    return state, resume


def usage(state: dict[str, Any]) -> str:
    tokens, budget = state.get("tokens_used", 0), state.get("token_budget")
    spent = f"{tokens:,}/{budget:,}" if budget else f"{tokens:,}"
    minutes, seconds = divmod(state.get("time_used_seconds", 0), 60)
    return f"{spent} tokens · {minutes}m {seconds:02d}s"


def describe(state: dict[str, Any]) -> str:
    if not state:
        return "No goal set. " + HELP
    steps = f"{state['steps']} step" + ("" if state["steps"] == 1 else "s")
    if state.get("step_budget"):
        steps += f" ({state.get('run_steps', 0)}/{state['step_budget']} this run)"
    status = state["status"].replace("_", " ")
    return (f"Goal {status} · {usage(state)} · {steps}\n{state['objective']}"
            + (f"\n{state['reason']}" if state.get("reason") else ""))


class Run:
    """A single user-authorized run. Counters persist; idle time and unrelated turns never count."""

    def __init__(self, agent: Any, arg: str) -> None:
        self.agent = agent
        self.state, self.resumed = prepare(arg, agent.read_goal())
        self.state.update(status="active", reason="")
        self.start = agent.meta["turn"]
        self.started = time.monotonic()
        self.prior_steps = self.state["steps"]
        self.prior_time = self.state.get("time_used_seconds", 0)
        self.prior_tokens = self.state.get("tokens_used", 0)
        self.initial_tokens = self.token_count()
        self.goal_turn = 1
        self.pending = False
        self.outcome: tuple[str, str] | None = None
        self.repeated = 0
        self.last = b""

    def token_count(self) -> int:
        m = self.agent.meta
        return m["input_tokens"] - m["cached_tokens"] + m["output_tokens"]

    def snapshot(self) -> dict[str, Any]:
        steps = self.agent.meta["turn"] - self.start
        tokens = self.prior_tokens + max(0, self.token_count() - self.initial_tokens)
        elapsed = self.prior_time + int(time.monotonic() - self.started)
        return dict(self.state, steps=self.prior_steps + steps, run_steps=steps, tokens_used=tokens,
                    time_used_seconds=elapsed)

    def token_limit(self) -> tuple[str, str] | None:
        token_limit = self.state.get("token_budget")
        if token_limit and self.snapshot()["tokens_used"] >= token_limit:
            return "stopped_goal_budget", "Token budget reached"
        return None

    def limit(self) -> tuple[str, str] | None:
        if stop := self.token_limit():
            return stop
        steps = self.state.get("step_budget")
        if steps and self.agent.meta["turn"] - self.start >= steps:
            return "stopped_goal_limit", f"Step budget reached ({steps})"
        return None

    def record(self, status: str, reason: str, note: str, *, receipt: bool = False) -> None:
        self.state.update(status=status, reason=reason)
        self.agent.save_goal(self.snapshot())
        self.agent.journal("goal", status=status, note=note)
        # Stopped turns already have a terminal/web receipt. The journal still needs the note for replay.
        if not receipt:
            self.agent.observe("goal", status=status, note=note)

    def begin(self) -> None:
        note = "Goal resumed" if self.resumed else "Goal started"
        if self.state.get("token_budget"):
            note += f" · {self.state['token_budget']:,} token budget"
        if self.state.get("step_budget"):
            note += f" · {self.state['step_budget']} steps this run"
        self.record("active", "", note)

    def finish(self, status: str, summary: str) -> tuple[str, str]:
        if self.outcome:
            result, reason = self.outcome
            if result == "complete":
                note = "Goal complete · " + usage(self.snapshot())
                if reason and (not summary or status != "replied"):
                    note += f" · {reason}"
                self.record(result, reason, note)
                return status, summary or reason
            status, summary = "stopped_goal_" + result, reason or summary
        result = {"stopped_goal_budget": "budget_limited", "stopped_usage_limit": "usage_limited",
                  "stopped_goal_blocked": "blocked", "stopped_refusal": "blocked"}.get(status, "paused")
        if result == "budget_limited":
            note = f"Goal token budget reached · {usage(self.snapshot())} · /goal resume --tokens <higher total>"
        else:
            note = "Goal " + result.replace("_", " ") + (f": {summary}" if summary else "")
            if status not in ("stopped_refusal", "error", "context_full"):
                note += " · /goal resume to continue"
        self.record(result, summary, note, receipt=True)
        return status, note

    def instruction(self) -> str:
        state = self.snapshot()
        budget = state.get("token_budget")
        left = f" {max(0, budget - state['tokens_used']):,} goal tokens remaining." if budget else ""
        return (f"Active goal (goal turn {self.goal_turn}).{left} While get_goal and update_goal are available, "
                "work toward the full user objective below. A reply alone leaves the goal active. Inspect current "
                "evidence against every requirement; call update_goal with status complete only when all are verified. "
                "Otherwise make concrete progress. A plan or status report alone is not progress. When waiting, "
                "confirm the specific job is live; a polling timeout is not a reason to restart it. Recheck blockers "
                "and try safe alternatives, respecting refusals and permissions. Mark blocked only for the same real "
                "impasse on three consecutive goal turns in this run. Use paused only if the user requests it. "
                "After a successful update give a concise final answer.\nUser objective: " + state["objective"])

    def tool(self, name: str, args: dict[str, Any], *, alone: bool) -> str:
        state = self.snapshot()
        if name == "get_goal":
            if state.get("token_budget"):
                state["remaining_tokens"] = max(0, state["token_budget"] - state["tokens_used"])
            return json.dumps(state, ensure_ascii=False)
        if not alone:
            return "Call update_goal alone after inspecting the other results. The goal is still active."
        status = args.get("status")
        if status not in ("complete", "blocked", "paused") or set(args) - {"status", "reason"}:
            return "Only complete, blocked or a user-requested pause (paused) is allowed. Do not change the goal."
        reason = args.get("reason", "")
        if not isinstance(reason, str):
            return "Use a short text reason."
        if self.token_limit() and status != "complete":
            return "Token budget reached. Do not start more work."
        if status == "blocked" and self.goal_turn < 3:
            self.pending = True
            return "The goal is still active. Recheck the blocker next turn without repeating unsafe actions."
        self.outcome = status, " ".join(reason.split())[:1000]
        # A lost connection during the optional final report must not undo an accepted update.
        self.state.update(status=status, reason=self.outcome[1])
        self.agent.save_goal(self.snapshot())
        return json.dumps({**state, "status": status, "reason": self.outcome[1],
                           "next": "Report the result to the user. No further work or tool calls."}, ensure_ascii=False)

    def continue_work(self) -> None:
        self.goal_turn += 1
        self.pending = False
        self.record("active", "", f"Continuing goal · turn {self.goal_turn}")
        self.agent.items.append(self.agent.provider.user([{"type": "input_text", "text": self.instruction()}]))
        self.agent.save_transcript()

    def reset_audit(self) -> None:
        self.pending = False
        self.goal_turn = 1
        self.repeated = 0
        self.last = b""

    def stalled(self, reply: str, results: list[tuple[str, str]]) -> bool:
        """Catch unchanged failures and repeated non-actions. Successful polls of live work may look identical."""
        if results:
            if any(re.search(r"\[exit 0, [\d.]+s\]$", out) for _, out in results):
                self.repeated = 0
                return False
            evidence = [(cmd, re.sub(r", [\d.]+s\]$", "]", out)) for cmd, out in results]
            key = json.dumps(evidence)
        else:
            key = " ".join(reply.casefold().split())
        digest = hashlib.sha256(key.encode()).digest()
        self.repeated = self.repeated + 1 if digest == self.last else 1
        self.last = digest
        return self.repeated >= 3
