"""Test helpers: a scripted Responses API and a session directory laid out the way container mode uses it."""
from __future__ import annotations

import base64
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# shutdown() waits for this poll; idle fake servers must not add half a second to each test.
SERVER_POLL_INTERVAL = 0.02

PKG = Path(__file__).resolve().parents[1] / "src" / "freehand"
RUNTIME = PKG / "runtime"
PROMPT = PKG / "prompt.md"
TEST_PRICING = {"input": 1e-5, "cached_input": 1e-6, "output": 5e-5}


def load_runtime(session: Path):
    os.environ["FREEHAND_SESSION"] = str(session)
    sys.modules.setdefault("shell", _runtime_shell())
    spec = importlib.util.spec_from_file_location("freehand_runtime_under_test", RUNTIME / "agent.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["freehand_runtime_under_test"] = mod
    spec.loader.exec_module(mod)
    return mod


def send_json(handler, status, payload, headers=None):
    data = json.dumps(payload).encode()
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(data)))
    for k, v in (headers or {}).items():
        handler.send_header(k, v)
    handler.end_headers()
    handler.wfile.write(data)


def stream_events(resp):
    """The event sequence a streamed Responses call produces for *resp*. The final response.completed carries usage
    but an empty output list, so the client has to assemble the output from response.output_item.done."""
    yield {"type": "response.created", "response": {"id": resp["id"], "status": "in_progress", "output": []}}
    for i, item in enumerate(resp["output"]):
        yield {"type": "response.output_item.added", "output_index": i, "item": {**item, "status": "in_progress"}}
        if item.get("type") == "message":
            for part in item.get("content", []):
                yield {"type": "response.output_text.delta", "output_index": i, "delta": part.get("text", "")}
        yield {"type": "response.output_item.done", "output_index": i, "item": item}
    yield {"type": "response.completed", "response": {**resp, "output": []}}


def send_sse(handler, events, content_type="text/event-stream"):
    handler.send_response(200)
    if content_type:                      # the ChatGPT sign-in route sends no Content-Type at all
        handler.send_header("Content-Type", content_type)
    handler.end_headers()
    for ev in events:
        handler.wfile.write(f"event: {ev['type']}\ndata: {json.dumps(ev)}\n\n".encode())
    handler.wfile.flush()


class FakeResponses:
    """Scripted Responses API: each entry is a list of output items (or a callable returning one) for one request.
    Streams server-sent events when the request asks for it, otherwise returns one JSON response."""

    def __init__(self, script):
        self.script = list(script)
        self.requests: list[dict] = []
        self.paths: list[str] = []
        self.headers: list[dict] = []
        srv = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n))
                srv.requests.append(body)
                srv.paths.append(self.path)
                srv.headers.append(dict(self.headers))
                k = len(srv.requests) - 1
                if k >= len(srv.script):
                    output = [say("script exhausted")]
                else:
                    output = srv.script[k](body) if callable(srv.script[k]) else srv.script[k]
                output = [{"type": "reasoning", "id": f"rs{k}", "summary": [], "encrypted_content": f"enc{k}"}] + list(output)
                resp = {"id": f"resp{k}", "status": "completed", "model": "fake", "output": output,
                        "usage": {"input_tokens": 1000 + k, "input_tokens_details": {"cached_tokens": 900},
                                  "output_tokens": 50, "output_tokens_details": {"reasoning_tokens": 20}}}
                if body.get("stream"):
                    send_sse(self, stream_events(resp))
                else:
                    send_json(self, 200, resp)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": SERVER_POLL_INTERVAL},
                         daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def call(name, k, **args):
    return {"type": "function_call", "id": f"fc_{name}_{k}", "call_id": f"call_{name}_{k}", "name": name,
            "arguments": json.dumps(args)}


def say(text):
    return {"type": "message", "id": "msg1", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}]}


def make_session(tmp_path: Path, url: str, **config) -> Path:
    """A session dir as container mode lays it out: src/ (the runtime), prompt.md, task.md, config.json."""
    h = tmp_path / "session"
    work = tmp_path / "work"
    work.mkdir(parents=True, exist_ok=True)
    shutil.copytree(RUNTIME, h / "src", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copyfile(PROMPT, h / "prompt.md")
    (h / "task.md").write_text("Create hello.txt containing hello.\n", encoding="utf-8")
    cfg = {"api_base": url, "model": "fake", "workdir": str(work), "bash_timeout_s": 20,
           "api_key_env": None, "pricing_per_token": TEST_PRICING}
    cfg.update(config)
    (h / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    return h


def run_runner(h: Path, timeout=120) -> subprocess.CompletedProcess:
    """The session runner, the way container mode starts it: run.sh under bash, or the agent script itself where
    there is no bash that can run the session's own files (Windows)."""
    env = {**os.environ, "FREEHAND_SESSION": str(h)}
    if os.name != "nt":
        return subprocess.run(["bash", str(h / "src" / "run.sh")], env=env,
                              capture_output=True, text=True, encoding="utf-8", timeout=timeout)
    return subprocess.run([sys.executable, str(h / "src" / "agent.py")], cwd=str(h), env=env,
                          capture_output=True, text=True, timeout=timeout,
                          encoding="utf-8", errors="replace")


def expected_prompt(h: Path, image_part: str = "an input_image part") -> str:
    return PROMPT.read_text(encoding="utf-8").replace("{transcript_path}", str(h / "transcript.json")).replace("{image_part}", image_part)


_SHELL_MODULE = None


def _runtime_shell():
    """The runtime's shell module, so a helper can ask which shell will run a command.

    Reuses ``freehand.runtime.shell`` so helpers and the package share one Windows shell choice per process.
    """
    global _SHELL_MODULE
    if _SHELL_MODULE is None:
        from freehand.runtime import shell
        _SHELL_MODULE = shell
    return _SHELL_MODULE


def script_command(directory: Path, source: str, name: str = "edit_transcript.py") -> str:
    """A command for the runtime's bash tool that runs a Python script, the same way on every platform.

    The script is written to a file and run by path: a here-document is bash syntax, and the runtime's shell is
    PowerShell on Windows. PowerShell runs a quoted path with the call operator; bash wants forward slashes.
    """
    path = Path(directory) / name
    path.write_text(source, encoding="utf-8")
    shell = _runtime_shell()
    if shell.IS_WINDOWS and not shell.is_bash():
        return '& "{}" "{}"'.format(sys.executable, path)
    return '"{}" "{}"'.format(sys.executable, path.as_posix())


def running_command(pid_file: str, marker: str, seconds: int, later: str) -> str:
    """A command that records the process it runs in, prints a marker, waits, and then creates a file.

    The shell decides the syntax: bash knows `$$` and `sleep`, PowerShell knows `$PID` and `Start-Sleep`.
    """
    shell = _runtime_shell()
    if shell.is_bash():
        return f"echo $$ > {pid_file}; printf {marker}; sleep {seconds}; touch {later}"
    return (f"Set-Content -Path {pid_file} -Value $PID; [Console]::Out.Write('{marker}'); "
            f"Start-Sleep -Seconds {seconds}; New-Item -ItemType File -Path {later}")


def edit_files_command(workdir: Path, modifications: dict[str, str]) -> str:
    """Generate a cross-platform command to modify files using Python.

    Args:
        workdir: The working directory where files will be modified.
        modifications: A dict mapping relative file paths to their new content. 
                       Use None to delete a file.

    Returns:
        A command string that works in both bash and PowerShell.
    """
    # Write a Python script that does the modifications
    workdir_str = str(workdir)
    script = [
        "import sys, os",
        f"os.chdir({workdir_str!r})",
    ]
    for path, content in modifications.items():
        if content is None:
            script.append(f"os.unlink({path!r})")
        else:
            script.append(f"open({path!r}, 'w', encoding='utf-8').write({content!r})")
    script_source = "; ".join(script)
    # Use script_command to run it cross-platform
    return script_command(workdir, script_source, name="edit_files.py")


def process_alive(pid: int) -> bool:
    """Whether a process with this id is still running.

    On Windows a process that has ended can still be opened by its id while a handle to it is open (the one the
    test process keeps), so the exit code decides: a running process reports STILL_ACTIVE, a finished one its
    own exit code.
    """
    if os.name != "nt":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        return True
    import ctypes
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
    kernel32.GetExitCodeProcess.restype = ctypes.c_int
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(0x1000, False, pid)     # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == 259                           # STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def transcript(h: Path):
    return json.loads((h / "transcript.json").read_text(encoding="utf-8"))["items"]


def meta(h: Path):
    return json.loads((h / ".state" / "meta.json").read_text(encoding="utf-8"))


def developer_texts(items):
    return [c.get("text", "") for i in items if i.get("role") == "developer" for c in i["content"]]


def fake_jwt(claims):
    enc = lambda d: base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    return f"{enc({'alg': 'none'})}.{enc(claims)}.sig"


class FakeAuth:
    """OpenAI's sign-in endpoints as far as Freehand uses them: token (code exchange and refresh), OIDC discovery,
    revocation, and the plan's model list. Records every form it receives."""

    def __init__(self, scope="openid profile email offline_access resource.invoke chatgpt.tokens.use.direct",
                 rotate_refresh_tokens=False, refresh_delay=0):
        self.scope = scope
        self.forms: list[dict] = []
        self.revoked: list[dict] = []
        self.nonce = None                     # set by the test from the authorize URL
        self.client_id = "oaiapp_test"
        self.refresh_error = None             # e.g. "invalid_grant" to make refreshes fail terminally
        self.issued = 0
        # Optional slow-token-endpoint knobs, off by default: rotate_refresh_tokens retires each refresh token
        # when it accepts it (reuse then answers refresh_token_reused, as the real endpoint does) and
        # refresh_delay sleeps that long before answering, as a slow network would.
        self.rotate_refresh_tokens = rotate_refresh_tokens
        self.refresh_delay = refresh_delay
        self.valid_refresh = "refresh-0"      # what signed_in_store writes; rotated per issue when enabled
        srv = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                if self.path == "/.well-known/openid-configuration":
                    send_json(self, 200, {"revocation_endpoint": srv.url + "/oauth/revoke"})
                elif self.path == "/v1/models":
                    send_json(self, 200, {"models": [
                        {"slug": "gpt-6.1-sol", "display_name": "GPT-6.1 Sol", "visibility": "list"},
                        {"slug": "internal-x", "display_name": "X", "visibility": "hide"}]})
                else:
                    send_json(self, 404, {"error": "not found"})

            def do_POST(self):
                form = {k: v[0] for k, v in urllib.parse.parse_qs(
                    self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()).items()}
                if self.path == "/oauth/revoke":
                    srv.revoked.append(form)
                    self.send_response(200)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                srv.forms.append(form)
                if form.get("grant_type") == "refresh_token" and srv.refresh_error:
                    send_json(self, 400, {"error": srv.refresh_error})
                    return
                if (form.get("grant_type") == "refresh_token" and srv.rotate_refresh_tokens
                        and form.get("refresh_token") != srv.valid_refresh):
                    send_json(self, 400, {"error": "refresh_token_reused"})
                    return
                srv.issued += 1
                if srv.rotate_refresh_tokens:
                    srv.valid_refresh = f"refresh-{srv.issued}"    # retired before the answer leaves the server
                if form.get("grant_type") == "refresh_token":
                    time.sleep(srv.refresh_delay)
                send_json(self, 200, {
                    "access_token": f"access-{srv.issued}", "refresh_token": f"refresh-{srv.issued}",
                    "id_token": fake_jwt({"iss": srv.url, "aud": srv.client_id, "sub": "user-1",
                                          "email": "dev@example.com", "nonce": srv.nonce, "exp": time.time() + 3600}),
                    "token_type": "Bearer", "expires_in": 3600, "scope": srv.scope})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": SERVER_POLL_INTERVAL},
                         daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def terminal_print(marker: str) -> str:
    """A command that prints *marker* in the shell an interactive terminal runs.

    A terminal runs bash on macOS and Linux and PowerShell on Windows, and each of them spells printing
    differently. The marker is put together from parts, so the command line the terminal echoes back does not hold
    the marker itself: a test that waits for the marker then sees the output of the command, not the typing of it.
    """
    parts = marker.split("-")
    if os.name == "nt":
        return "Write-Output (" + ' + "-" + '.join(f'"{part}"' for part in parts) + ")"
    return "printf '" + "-".join("%s" for _ in parts) + "' " + " ".join(parts)

def terminal_sleep(seconds: int) -> str:
    """A command that waits, in the shell an interactive terminal runs."""
    if os.name == "nt":
        return f"Start-Sleep -Seconds {seconds}"
    return f"sleep {seconds}"


def signed_in_store(home: Path, *, access="access-0", expires_in=3600.0, client_id="oaiapp_test", plan=True):
    """Write an auth.json for an already signed-in account."""
    home.mkdir(parents=True, exist_ok=True)
    record = {"subject": "user-1", "email": "dev@example.com", "client_id": client_id, "access_token": access,
              "refresh_token": "refresh-0", "expires_at": time.time() + expires_in, "plan_usage": plan,
              "scopes": ["chatgpt.tokens.use.direct"] if plan else []}
    (home / "auth.json").write_text(json.dumps({"active": "user-1", "accounts": {"user-1": record}}), encoding="utf-8")
    return home / "auth.json"


# The rights Windows spells out in an access control list, and the ones that say nothing about who may read what
# is in the path: the right to look at the path's own permissions, its size, and to wait for it.
_WINDOWS_RIGHTS = {
    "FA": 0x001F01FF, "FR": 0x00120089, "FW": 0x00120116, "FX": 0x001200A0,
    "KA": 0x001F01FF, "KR": 0x00120089, "KW": 0x00120116, "KX": 0x001200A0,
    "GA": 0x10000000, "GR": 0x80000000, "GW": 0x40000000, "GX": 0x20000000,
    "RC": 0x00020000, "SD": 0x00010000, "WD": 0x00040000, "WO": 0x00080000, "S": 0x00100000,
}
_HARMLESS_RIGHTS = 0x00020000 | 0x00100000 | 0x00000020


def _icacls_dacl(path: Path) -> str:
    """The access control list Windows reports for *path*, in the form `icacls` writes it out."""
    work = Path(tempfile.mkdtemp())
    try:
        save = work / "acl.txt"
        result = subprocess.run(["icacls", str(path), "/save", str(save), "/c"], capture_output=True, text=True)
        assert result.returncode == 0, f"icacls could not report {path}: {result.stdout} {result.stderr}"
        text = save.read_text(encoding="utf-16-le", errors="replace")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    for line in text.splitlines():
        if line.startswith("D:"):
            return line
    return ""


def _current_sid() -> str:
    """This account's own identifier, the way Windows writes it."""
    result = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, encoding="utf-8")
    match = re.search(r"S-1-\d+(?:-\d+)+", result.stdout or "")
    return match.group(0) if match else ""


def assert_private_to_owner(path: Path, *, directory: bool = False) -> None:
    """Assert that only the owner of *path* may reach it.

    On Linux and macOS that is the mode bits: the owner keeps everything, the group and the rest get nothing.
    Windows has no mode bits to tighten, so the check reads the access control list `icacls` reports and holds it
    to the same promise: nobody but the owner, the system and the administrators may reach the path, and the path
    keeps those rules of its own instead of taking them from the directory around it.
    """
    if os.name != "nt":
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode == (0o700 if directory else 0o600), f"{path} is {oct(mode)}, not private to its owner"
        return
    dacl = _icacls_dacl(path)
    assert dacl, f"{path} has no access control list of its own"
    assert "P" in dacl.split("(")[0], f"{path} does not keep its own permissions: {dacl}"
    allowed = {"SY", "BA", "OW", _current_sid()}
    for ace in re.finditer(r"\(([^()]*)\)", dacl):
        fields = ace.group(1).split(";")
        if len(fields) < 6 or fields[0].upper() != "A":
            continue                        # a denying entry takes access away, it does not hand it out
        mask = 0
        for token in fields[2].split(","):
            token = token.strip()
            mask |= int(token, 16) if token.lower().startswith("0x") else _WINDOWS_RIGHTS.get(token, -1)
        assert mask >= 0, f"{path} hands out a right this check cannot read: {fields[2]}"
        assert mask & ~_HARMLESS_RIGHTS, f"{path} hands out {fields[2]}"
        assert fields[5].strip() in allowed, f"{path} lets {fields[5].strip()} in: {dacl}"
