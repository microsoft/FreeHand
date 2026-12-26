"""Optional per-invocation JSONL recording and a read-only A2UI progress surface."""
from __future__ import annotations

import json
from pathlib import Path
import sys
from typing import Any, TextIO
from uuid import uuid4


CATALOG = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"


class RunOutput:
    def __init__(self, directory: Path | None, a2ui: bool, as_json: bool) -> None:
        self.directory = directory
        self.surface = uuid4().hex if a2ui else None
        self.as_json = as_json
        self.events: TextIO | None = None
        self.finished = False
        self.started = False
        self.error: OSError | None = None
        self.preview = ""
        if directory is not None:
            directory.mkdir(mode=0o700)
            self.events = (directory / "events.jsonl").open("x", encoding="utf-8")

    def close(self) -> None:
        if self.events:
            self.events.close()

    def emit(self, event: dict[str, Any]) -> None:
        # Observer exceptions are otherwise ignored by the agent. Report a failed recording at exit.
        if self.error:
            return
        try:
            self._write(event)
        except OSError as exc:
            self.error = exc

    def _write(self, event: dict[str, Any]) -> None:
        line = json.dumps(event, ensure_ascii=False) if self.events or self.as_json else ""
        if self.events:
            print(line, file=self.events, flush=True)
        if event["type"] == "result":
            self.finished = True
            if self.directory:
                with (self.directory / "answer.txt").open("x", encoding="utf-8") as answer:
                    answer.write(event.get("summary") or "")
                with (self.directory / "result.json").open("x", encoding="utf-8") as result:
                    print(line, file=result)
            # A result without a model is a startup error, which the command line already printed.
            if not self.as_json and not self.surface and "model" in event and event.get("summary"):
                print(event["summary"], file=sys.stdout if event["status"] in ("done", "replied") else sys.stderr)
        if self.as_json:
            print(line, flush=True)
        if self.surface:
            self._render(event)

    def _render(self, event: dict[str, Any]) -> None:
        kind = event["type"]
        if not self.started:
            self.started = True
            self._send("createSurface", catalogId=CATALOG, components=[
                {"id": "root", "component": "Column", "children": ["status", "answer"]},
                {"id": "status", "component": "Text", "text": {"@path": "/status"}},
                {"id": "answer", "component": "Text", "text": {"@path": "/answer"}},
            ], dataModel={"status": "Starting", "answer": ""})
        if kind == "text":
            # Keep streaming traffic linear even when the model produces a long reply.
            self.preview = (self.preview + event["delta"])[-512:]
            self._send("updateDataModel", path="/answer", value=self.preview)
        elif kind in ("model_call", "retry", "tool_start", "tool_end"):
            self.preview = ""
            status = {"model_call": "Thinking", "retry": "Retrying", "tool_start": "Running tool",
                      "tool_end": "Tool finished"}[kind]
            self._send("updateDataModel", path="/", value={"status": status, "answer": ""})
        elif kind == "result":
            status = event["status"]
            answer = event.get("summary") if status in ("done", "replied") else ""
            self._send("updateDataModel", path="/", value={"status": status, "answer": answer or ""})

    def _send(self, action: str, **body: Any) -> None:
        print(json.dumps({"version": "1.0", action: {"surfaceId": self.surface, **body}}, ensure_ascii=False),
              flush=True)
