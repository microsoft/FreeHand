# not Bend: Freehand's asyncio subprocess and JSON-RPC I/O. Adapted from Arthur Drozdov's #1277.
"""Client side of an ACP stdio connection. Providers own launch options, permissions and turn handling."""
from __future__ import annotations

import asyncio
import json
import os


class Problem(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def prompt_stop(reasons: list[str | None]) -> str:
    """A steering prompt can finish before or after the original prompt, in the same turn."""
    if "cancelled" in reasons:
        return "cancelled"
    known = ("refusal", "max_turn_requests", "max_tokens", "end_turn")
    if not reasons or any(reason not in known for reason in reasons):
        raise Problem("Missing or unsupported ACP stop reason; not retried.", status=422)
    return next(reason for reason in known if reason in reasons)


class Client:
    def __init__(self, cli: str, cwd: str, loop: asyncio.AbstractEventLoop):
        self.cli = cli
        self.cwd = cwd
        self.loop = loop
        self.proc: asyncio.subprocess.Process | None = None
        self.session_id: str | None = None
        self.updates: asyncio.Queue = asyncio.Queue()
        self._next_id = 1
        self._waiters: dict[int, asyncio.Future] = {}
        self._reader_task: asyncio.Task | None = None
        self._closed = False
        self._cancel_sent = False

    def command(self) -> list[str]:
        return [self.cli]

    def environment(self) -> dict[str, str]:
        return dict(os.environ)

    def decode_frame(self, line: bytes) -> dict | None:
        try:
            msg = json.loads(line)
        except ValueError:
            return None
        return msg if isinstance(msg, dict) else None

    def error(self, err: dict) -> tuple[int, str]:
        return 400, "ACP request failed."

    def decide_permission(self, params: dict) -> dict:
        return {"outcome": {"outcome": "cancelled"}}

    def observe(self, update: dict) -> None:
        """Observe a session update before the next frame can refer to it by ID."""

    async def start(self) -> None:
        self.proc = await asyncio.create_subprocess_exec(
            *self.command(),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            cwd=self.cwd,
            env=self.environment(),
            limit=16 * 1024 * 1024,
        )
        self._reader_task = asyncio.create_task(self._read_loop(self.proc.stdout))

    def _write(self, obj: dict) -> None:
        if self.proc is None or self.proc.stdin is None or self._closed:
            raise Problem("ACP server disconnected.", status=502)
        self.proc.stdin.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))

    def start_request(self, method: str, params: dict) -> tuple[int, asyncio.Future]:
        mid = self._next_id
        self._next_id += 1
        if method == "session/prompt":
            self._cancel_sent = False
        self._write({"jsonrpc": "2.0", "id": mid, "method": method, "params": params})
        fut = self.loop.create_future()
        self._waiters[mid] = fut
        return mid, fut

    async def request(self, method: str, params: dict, timeout: float = 60.0) -> dict:
        mid, fut = self.start_request(method, params)
        try:
            await self.proc.stdin.drain()
            msg = await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError:
            raise Problem(f"ACP timed out during {method}.", status=504) from None
        finally:
            self._waiters.pop(mid, None)
        if "error" in msg:
            status, detail = self.error(msg["error"])
            raise Problem(detail, status=status)
        return msg.get("result") or {}

    async def _drain(self) -> None:
        if self.proc and self.proc.stdin and not self._closed:
            try:
                await self.proc.stdin.drain()
            except OSError:
                pass

    def cancel(self) -> None:
        if self.session_id and not self._closed and not self._cancel_sent:
            self._cancel_sent = True
            self._write({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": self.session_id}})
            self.loop.create_task(self._drain())

    async def _handle_server_request(self, msg: dict) -> None:
        reply = {"jsonrpc": "2.0", "id": msg["id"]}
        method = msg["method"]
        if method == "session/request_permission":
            params = msg.get("params")
            if isinstance(params, dict) and self.session_id and params.get("sessionId") == self.session_id:
                reply["result"] = self.decide_permission(params)
            else:
                reply["result"] = {"outcome": {"outcome": "cancelled"}}
        else:
            reply["error"] = {"code": -32601, "message": f"Unsupported: {method}"}
        self._write(reply)
        await self._drain()

    async def _read_loop(self, stdout: asyncio.StreamReader) -> None:
        try:
            while line := await stdout.readline():
                msg = self.decode_frame(line)
                if msg is None:
                    continue
                # Each direction has its own ID space. An agent request may reuse a pending client ID.
                if "method" in msg and "id" in msg:
                    await self._handle_server_request(msg)
                elif "id" in msg:
                    if type(msg["id"]) is not int:
                        continue
                    fut = self._waiters.pop(msg["id"], None)
                    if fut is not None and not fut.done():
                        fut.set_result(msg)
                elif msg.get("method") == "session/update":
                    params = msg.get("params")
                    if not isinstance(params, dict) or not self.session_id:
                        continue
                    if params.get("sessionId") != self.session_id:
                        continue
                    update = params.get("update")
                    if isinstance(update, dict):
                        self.observe(update)
                        self.updates.put_nowait(update)
        finally:
            self._disconnect()

    def _disconnect(self) -> None:
        self._closed = True
        for fut in self._waiters.values():
            if not fut.done():
                fut.set_exception(Problem("ACP server exited unexpectedly.", status=502))
        self._waiters.clear()

    async def close(self) -> None:
        # The reader may not have run at all if the caller closed immediately after start().
        self._disconnect()
        proc, self.proc = self.proc, None
        if proc is not None:
            try:
                if proc.stdin and not proc.stdin.is_closing():
                    proc.stdin.close()
            except OSError:
                pass
            if proc.returncode is None:
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                except (ProcessLookupError, asyncio.TimeoutError):
                    try:
                        proc.kill()
                        await proc.wait()
                    except ProcessLookupError:
                        pass
        if self._reader_task is not None:
            self._reader_task.cancel()
            try:
                await self._reader_task
            except (asyncio.CancelledError, Exception):
                pass
            self._reader_task = None
