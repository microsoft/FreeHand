"""One interactive tool call. Only the interface can supply answers, never the model."""
from __future__ import annotations

import threading
import uuid
from typing import Any

NAME = "request_user_input"
OPTION = {
    "type": "object", "additionalProperties": False, "required": ["label", "description"],
    "properties": {
        "label": {"type": "string", "description": "Short, distinct name for this choice."},
        "description": {"type": "string", "description": "Explain the consequence of choosing it."},
        "preview": {"type": "string", "description": "Optional code or mockup to compare (single choice only)."},
    },
}
QUESTION = {
    "type": "object", "additionalProperties": False, "required": ["header", "question", "options"],
    "properties": {
        "header": {"type": "string", "description": "Short tab title (aim for 12 characters or fewer)."},
        "question": {"type": "string", "description": "A clear, specific question in the person's language."},
        "options": {"type": "array", "minItems": 2, "maxItems": 4, "items": OPTION},
        "multiSelect": {"type": "boolean", "description": "Allow several choices. Defaults to false."},
    },
}
SPEC = {
    "type": "function", "name": NAME, "strict": False,
    "description": ("Ask the person 1–4 questions and wait for their answers. Use for decisions, preferences or "
                    "clarifications. Give 2–4 choices each. Put a recommendation first and end its label with "
                    "'(Recommended)'. The interface adds free text and a way to discuss the questions."),
    "parameters": {"type": "object", "additionalProperties": False, "required": ["questions"],
                   "properties": {"questions": {"type": "array", "minItems": 1, "maxItems": 4, "items": QUESTION}}},
}


def valid_fields(obj: Any, schema: dict[str, Any]) -> bool:
    return (isinstance(obj, dict) and obj.keys() <= schema["properties"].keys()
            and all(isinstance(obj.get(k), str) and obj[k].strip() for k in schema["required"] if k != "options"))


def validate(args: dict[str, Any]) -> None:
    questions = args.get("questions")
    if args.keys() != {"questions"} or not isinstance(questions, list) or not 1 <= len(questions) <= 4:
        raise ValueError("Provide only questions: an array of 1–4 questions.")
    for i, q in enumerate(questions, 1):
        if not valid_fields(q, QUESTION) or not isinstance(q.get("multiSelect", False), bool):
            raise ValueError(f"Question {i}: expected header, question, options and optional boolean multiSelect.")
        options = q.get("options")
        if not isinstance(options, list) or not 2 <= len(options) <= 4:
            raise ValueError(f"Question {i}: provide 2–4 options.")
        for j, option in enumerate(options, 1):
            if not valid_fields(option, OPTION):
                raise ValueError(f"Question {i}, option {j}: provide a non-empty label and description.")
            if "preview" in option and (q.get("multiSelect") or not isinstance(option["preview"], str)):
                raise ValueError(f"Question {i}, option {j}: preview must be text on a single-choice question.")
        if len({o["label"] for o in options}) != len(options):
            raise ValueError(f"Question {i}: option labels must be distinct.")
    if len({q["question"] for q in questions}) != len(questions):
        raise ValueError("Question texts must be distinct.")


class Request:
    def __init__(self, args: dict[str, Any]) -> None:
        validate(args)
        self.id = uuid.uuid4().hex
        self.questions = args["questions"]
        self.done = threading.Event()
        self.result = ""
        self.lock = threading.Lock()

    def answer(self, action: str, answers: Any) -> None:
        with self.lock:
            if self.done.is_set():
                raise ValueError("This question is already closed.")
            self.result = self._result(action, answers)
            self.done.set()

    def _result(self, action: str, answers: Any) -> str:
        if action == "cancel" and answers is None:
            return "The user declined to answer the questions."
        if action not in ("submit", "discuss") or not isinstance(answers, list) or len(answers) != len(self.questions):
            raise ValueError("Choose submit or discuss and supply one response per question, or cancel.")
        lines = ["User answers:" if action == "submit" else
                 "The user wants to discuss these questions. Ask what they would like to clarify."]
        for i, (q, answer) in enumerate(zip(self.questions, answers), 1):
            options = q["options"]
            if not isinstance(answer, dict) or answer.keys() - {"selected", "other", "notes"}:
                raise ValueError(f"Question {i}: expected selected, other and optional notes.")
            selected = answer.get("selected")
            other, notes = answer.get("other", ""), answer.get("notes", "")
            if (not isinstance(selected, list) or not isinstance(other, str) or not isinstance(notes, str)
                    or any(type(n) is not int or not 0 <= n < len(options) for n in selected)
                    or len(set(selected)) != len(selected)):
                raise ValueError(f"Question {i}: choose distinct options or type an answer.")
            choices = [options[n]["label"] for n in selected]
            if other.strip():
                choices.append(other)
            if (not choices and action == "submit") or (len(choices) > 1 and not q.get("multiSelect")):
                raise ValueError(f"Question {i}: choose an answer and respect the selection limit.")
            lines.append(f"· {q['question']} → {', '.join(choices) if choices else '(unanswered)'}")
            if selected and options[selected[0]].get("preview"):
                lines.append("Selected preview:\n" + options[selected[0]]["preview"])
            if notes.strip():
                lines.append("Notes: " + notes)
        return "\n".join(lines)
