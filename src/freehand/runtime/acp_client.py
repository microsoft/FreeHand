"""Small ACP v1 client transport for stdio agents. Standard library only.

The client owns framing, request correlation, cancellation notifications and process lifetime. It deliberately
knows nothing about a particular provider or its tools.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import subprocess
import threading
import time
from typing import Any, Callable


class AcpError(Exception):
    def __init__(self, message: str, code: Any = None):
        super().__init__(message)
        self.code = code


class RpcError(AcpError):
    pass


class Client:
    def __init__(self, command: list[str], *, cwd: str | None = None, env: dict[str, str] | None = None,
                 on_request: Callable[[str, dict[str, Any]], Any] | None = None,
                 on_notify: Callable[[str, dict[str, Any]], Any] | None = None):
        self.command, self.cwd, self.env = command, cwd, env
        self.on_request, self.on_notify = on_request, on_notify
        self.process: subprocess.Popen[str] | None = None
        self._next = 0
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._pending: dict[Any, concurrent.futures.Future[Any]] = {}
        self._closed = False
        self._failure: Exception | None = None

    def start(self) -> None:
        try:
            self.process = subprocess.Popen(self.command, cwd=self.cwd, env=self.env, stdin=subprocess.PIPE,
                                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                                            encoding="utf-8", bufsize=1,
                                            start_new_session=True if os.name != "nt" else False)
        except OSError as exc:
            raise AcpError(f"Could not start the ACP process: {exc}") from None
        threading.Thread(target=self._read, name="freehand-acp-client-read", daemon=True).start()

    def _fail(self, exc: Exception) -> None:
        with self._lock:
            if self._failure is None:
                self._failure = exc
            pending, self._pending = self._pending, {}
        for future in pending.values():
            if not future.done():
                future.set_exception(exc)

    def _read(self) -> None:
        proc = self.process
        assert proc is not None and proc.stdout is not None
        try:
            for raw in proc.stdout:
                try:
                    message = json.loads(raw)
                    if not isinstance(message, dict):
                        raise ValueError("message is not an object")
                except ValueError:
                    raise AcpError("The ACP process sent malformed JSON.") from None
                if "method" in message:
                    self._incoming(message)
                    continue
                future = None
                with self._lock:
                    future = self._pending.pop(message.get("id"), None)
                if future is None or future.done():
                    continue
                if "error" in message:
                    error = message.get("error") if isinstance(message.get("error"), dict) else {}
                    future.set_exception(RpcError(str(error.get("message") or "ACP request failed"),
                                                  error.get("code")))
                elif "result" in message:
                    future.set_result(message["result"])
                else:
                    future.set_exception(AcpError("The ACP process sent an invalid response."))
            self._fail(AcpError("The ACP process stopped."))
        except Exception as exc:  # noqa: BLE001 - the reader turns every failure into one request error
            self._fail(exc if isinstance(exc, AcpError) else AcpError(str(exc)))
        finally:
            if proc.poll() is None:
                proc.terminate()

    def _incoming(self, message: dict[str, Any]) -> None:
        method = message.get("method")
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        if "id" not in message:
            if self.on_notify:
                try:
                    self.on_notify(str(method), params)
                except Exception as exc:  # noqa: BLE001
                    self._fail(exc if isinstance(exc, AcpError) else AcpError(str(exc)))
            return
        try:
            if self.on_request is None:
                raise RpcError("Client method not supported.")
            result = self.on_request(str(method), params)
            reply: dict[str, Any] = {"jsonrpc": "2.0", "id": message["id"], "result": result}
        except RpcError as exc:
            reply = {"jsonrpc": "2.0", "id": message["id"],
                     "error": {"code": exc.code if isinstance(exc.code, int) else -32601, "message": str(exc)}}
        except Exception as exc:  # noqa: BLE001
            reply = {"jsonrpc": "2.0", "id": message["id"],
                     "error": {"code": -32603, "message": str(exc)}}
        self._send(reply)

    def _send(self, message: dict[str, Any]) -> None:
        proc = self.process
        if proc is None or proc.stdin is None or proc.poll() is not None:
            raise AcpError("The ACP process is not running.")
        line = json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n"
        if len(line.encode("utf-8")) > 16 * 1024 * 1024:
            raise AcpError("The ACP message exceeds 16 MiB.")
        try:
            with self._write_lock:
                proc.stdin.write(line)
                proc.stdin.flush()
        except (OSError, ValueError):
            raise AcpError("Could not write to the ACP process.") from None

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def request(self, method: str, params: dict[str, Any], *, timeout: float = 60,
                check: Callable[[], None] | None = None, on_cancel: Callable[[], None] | None = None) -> Any:
        with self._lock:
            if self._failure is not None:
                raise self._failure
            self._next += 1
            ident = self._next
            future: concurrent.futures.Future[Any] = concurrent.futures.Future()
            self._pending[ident] = future
        self._send({"jsonrpc": "2.0", "id": ident, "method": method, "params": params})
        deadline = time.monotonic() + timeout
        cancelled = False
        while True:
            try:
                return future.result(timeout=.1)
            except concurrent.futures.TimeoutError:
                pass
            except concurrent.futures.CancelledError:
                raise AcpError("The ACP request was cancelled.") from None
            try:
                if check:
                    check()
            except BaseException:
                if not cancelled and on_cancel:
                    cancelled = True
                    try:
                        on_cancel()
                    except Exception:  # noqa: BLE001
                        pass
                with self._lock:
                    self._pending.pop(ident, None)
                raise
            if time.monotonic() >= deadline:
                with self._lock:
                    self._pending.pop(ident, None)
                raise AcpError(f"The ACP request {method} timed out.")

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
        proc, self.process = self.process, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            proc.wait(timeout=.5)
        except subprocess.TimeoutExpired:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except (OSError, subprocess.TimeoutExpired):
                try:
                    proc.kill()
                except OSError:
                    pass
        if proc.stdout:
            try:
                proc.stdout.close()
            except (OSError, ValueError):
                pass
