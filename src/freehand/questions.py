"""Questions belong to the interactive host. A late answer is a user message, not a second tool result."""
from __future__ import annotations

import json
import threading
import uuid
from typing import Any, Callable


SPEC = {
    "type": "function",
    "name": "request_user_input",
    # Responses may otherwise require request_id even when asking a new question.
    "strict": False,
    "description": (
        "Ask the user only when missing information, preferences, or genuine ambiguity cannot be resolved "
        "by exploration and would materially affect the outcome. Prefer reasonable assumptions over routine "
        "confirmation. Send one to three short, self-contained questions together; each accepts one option "
        "or free text. Set wait=true to wait for the reply now, or leave wait=false (default) to get a "
        "request_id and keep working on independent steps while replies arrive as user messages. If you "
        "later need an answer from a pending request, pass only request_id and wait=true instead of asking "
        "again. Unanswered requests without a draft expire when you finish the turn. While questions are "
        "pending, use append=true only for new, independent questions."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "wait": {"type": "boolean", "description": "Wait for the answers instead of continuing. Default false."},
            "request_id": {
                "type": "string",
                "description": (
                    "Pending request ID from an earlier wait=false call. "
                    "Pass with wait=true and omit questions and append."
                ),
            },
            "append": {"type": "boolean", "description": "Ask a separate group without replacing pending questions."},
            "questions": {
                "type": "array", "minItems": 1, "maxItems": 3,
                "description": (
                    "Present independent questions together in display order. "
                    "Do not combine separate facts or decisions to ask fewer questions."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "title": {
                            "type": "string",
                            "description": (
                                "One clear, concise question about a single fact or decision. "
                                "Include the context needed to answer it."
                            ),
                        },
                        "options": {
                            "type": "array", "items": {"type": "string"}, "maxItems": 6,
                            "description": (
                                "Suggested single-select answers. Each must directly answer the question. "
                                "Keep choices concise, meaningful, and mutually exclusive. "
                                "Do not combine independent decisions or add assumptions. "
                                "Offer common answers when useful; omit options when free text alone is "
                                "more appropriate. Do not include Other or a free-text placeholder. "
                                "The UI provides free-text input automatically."
                            ),
                        },
                    },
                    "required": ["title"], "additionalProperties": False,
                },
            },
        },
        "additionalProperties": False,
    },
}


def validate(args: dict[str, Any]) -> None:
    questions = args.get("questions")
    if "request_id" in args:
        key = args["request_id"]
        if (set(args) != {"request_id", "wait"} or args["wait"] is not True
                or not isinstance(key, str) or not key.strip() or not key.isprintable()):
            raise ValueError("to wait for an existing request, provide only request_id and wait=true")
        return
    if set(args) - {"questions", "wait", "append"} or not isinstance(args.get("wait", False), bool):
        raise ValueError("expected questions and an optional boolean wait")
    if not isinstance(args.get("append", False), bool):
        raise ValueError("append must be a boolean")
    if not isinstance(questions, list) or not 1 <= len(questions) <= 3:
        raise ValueError("provide one to three questions")
    for q in questions:
        if not isinstance(q, dict) or set(q) - {"title", "options"}:
            raise ValueError("each question needs a title and optional options")
        options = q.get("options", [])
        if not isinstance(options, list) or len(options) > 6:
            raise ValueError("provide at most six options per question")
        for text in [q.get("title"), *options]:
            if not isinstance(text, str) or not text.strip() or len(text) > 500 or not text.isprintable():
                raise ValueError("use non-empty, single-line questions and options up to 500 characters each")


def receipt(result: str) -> tuple[str, str]:
    try:
        data = json.loads(result)
    except ValueError:
        return "", result
    if data.get("status") == "pending":
        return "Asked", "Sent to the conversation"
    if data.get("status") == "already_pending":
        return "Pending", "Questions already pending"
    if data.get("status") == "not_pending":
        return "Not pending", "No longer waiting for this request"
    if data.get("status") == "skipped":
        return "Skipped", "Skipped"
    return "Answered", "\n".join(f"{a['question']} → {a['answer']}" for a in data["answers"])


def pending_id(result: str) -> str:
    """The id of a request that went on without waiting, which the later "Reply to <id>:" message names. Else ""."""
    try:
        data = json.loads(result)
    except ValueError:
        return ""
    return str(data.get("request_id") or "") if isinstance(data, dict) and data.get("status") == "pending" else ""


def answered(result: str) -> list[dict[str, str]]:
    """The questions with what the person answered, for a host that lays them out itself. Empty unless answered."""
    try:
        data = json.loads(result)
    except ValueError:
        return []
    answers = data.get("answers") if isinstance(data, dict) else None
    return [{"question": str(a.get("question", "")), "answer": str(a.get("answer", ""))}
            for a in answers or [] if isinstance(a, dict)]


class Questions:
    spec = SPEC

    def __init__(self, lock: threading.RLock, changed: Callable[[], None], send: Callable[[str], Any]):
        self.lock = lock
        self.changed = changed
        self.send = send
        self.pending: dict[str, dict[str, Any]] = {}
        # Only asynchronous requests from the current turn are candidates for expiry. Draft text stays local.
        self._drafts: dict[str, bool] = {}
        self._windows: set[Callable] = set()
        self._checks: dict[str, Callable] = {}
        self._checked = threading.Condition(lock)
        self.waiting: dict[str, Any] | None = None
        self.ready = threading.Event()
        self.replied: dict[str, dict[str, Any]] = {}     # answered without the model waiting: see reopen

    def snapshot(self) -> list[dict[str, Any]]:
        with self.lock:
            return sorted(self.pending.values(), key=lambda q: not q["wait"])

    def draft(self, key: str, active: bool) -> None:
        with self.lock:
            if key in self._drafts:
                self._drafts[key] = active

    def watch(self, notify: Callable) -> None:
        with self.lock:
            self._windows.add(notify)

    def unwatch(self, notify: Callable) -> None:
        with self.lock:
            self._windows.discard(notify)
            self._checks = {k: window for k, window in self._checks.items() if window != notify}
            self._checked.notify_all()

    def report_drafts(self, check: str, ids: list[str]) -> None:
        with self.lock:
            if self._checks.pop(check, None) is None:
                return  # Late, repeated or from a previous turn.
            for key in ids:
                self.draft(key, True)
            self._checked.notify_all()

    def finish_turn(self, success: bool) -> None:
        with self.lock:
            if not success or not self._drafts:
                self._drafts.clear()
                return
            # Sample each live form once, rather than racing a last keystroke sent on a different connection.
            # A sleeping tab must not hold up a queued turn. These checks never go into the replay buffer.
            self._checks = {uuid.uuid4().hex: window for window in self._windows}
            for check, window in list(self._checks.items()):
                window({"type": "question_drafts", "check": check})
            self._checked.wait_for(lambda: not self._checks, timeout=1)
            self._checks.clear()
            expired = [key for key, drafted in self._drafts.items() if not drafted and not self.pending[key]["wait"]]
            self._drafts.clear()
            for key in expired:
                del self.pending[key]
            if expired:
                self.changed()

    def _already_pending(self, args: dict[str, Any]) -> str | None:
        if not self.pending:
            return None
        # Never infer equivalent permissions or silently discard part of a group.
        titles = {q["title"] for r in self.pending.values() for q in r["questions"]}
        if args.get("append") and all(q["title"] not in titles for q in args["questions"]):
            return None
        pending = [{"request_id": k, "questions": [q["title"] for q in r["questions"]]}
                   for k, r in self.pending.items()]
        return json.dumps({"status": "already_pending", "pending": pending,
                           "message": "Nothing added. Wait with request_id and wait=true, or use append=true "
                                      "with only new questions and distinct titles."}, ensure_ascii=False)

    def __call__(self, args: dict[str, Any], check_cancel: Callable[[], None]) -> str:
        validate(args)
        wait = args.get("wait", False)
        with self.lock:
            check_cancel()
            if "request_id" in args:
                key = args["request_id"]
                # An answer that won the lock has already taken the user-message route. Never replay it.
                if key not in self.pending:
                    return json.dumps({"status": "not_pending", "request_id": key,
                                       "message": "Check for a reply with this ID. Do not infer an answer."})
                self.pending[key] = {**self.pending[key], "wait": True}
            else:
                if existing := self._already_pending(args):
                    return existing
                key = uuid.uuid4().hex[:12]
                self.pending[key] = {"id": key, "wait": wait, "questions": args["questions"]}
                if not wait:
                    self._drafts[key] = False
            if wait:
                self.ready.clear()
                self.waiting = None
            self.changed()
        if not wait:
            return json.dumps({"status": "pending", "request_id": key})
        # Tools execute in order, so only one call can be blocked. Never hold the host lock while waiting.
        while not self.ready.wait(0.1):
            check_cancel()
        check_cancel()
        return json.dumps(self.waiting, ensure_ascii=False)

    def answer(self, key: str, answers: list[str] | None) -> None:
        with self.lock:
            request = self.pending.get(key)
            if not request:
                raise ValueError("This question is no longer pending.")
            questions = request["questions"]
            result: dict[str, Any] = {"status": "skipped" if answers is None else "answered", "request_id": key}
            if answers is not None:
                if (not isinstance(answers, list) or len(answers) != len(questions)
                        or not all(isinstance(a, str) and a.strip() for a in answers)):
                    raise ValueError("Answer each question before submitting.")
                result["answers"] = [{"question": q["title"], "answer": a.strip()} for q, a in zip(questions, answers)]
            del self.pending[key]
            if request["wait"]:
                self.waiting = result
                self.ready.set()
            else:
                lines = [f"Reply to {key}:"]
                if answers is None:
                    lines.append("Skipped.")
                for item in result.get("answers", []):
                    lines.extend([item["question"], item["answer"]])
                try:
                    self.send("\n".join(lines))
                except Exception:
                    self.pending[key] = request
                    raise
                drafts = None if answers is None else [a.strip() for a in answers]
                self.replied[key] = {**request, "draft": drafts}
            self._drafts.pop(key, None)
            self.changed()

    def reopen(self, text: str) -> bool:
        """A reply taken back before the model read it is not a message to edit: its questions are open again,
        holding what was answered."""
        head = text.split("\n", 1)[0]
        with self.lock:
            request = self.replied.pop(head[9:-1], None) if head.startswith("Reply to ") else None
            if request is None:
                return False
            self.pending[request["id"]] = request
            self.changed()
            return True

    def clear(self) -> None:
        with self.lock:
            self._checks.clear()
            self._checked.notify_all()
            if self.pending:
                self.pending.clear()
                self._drafts.clear()
                self.changed()
