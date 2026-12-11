"""The SSH transport the agent loop uses, without installing anything on the host: Command (one bash
command per call), and the files of the transcript mirror (read_file, write_file, upload_file).

The connection is the system's `ssh` (OpenSSH); Freehand reads nothing under ~/.ssh. Freehand's own commands are
fixed scripts (`sh -c '…'`, see fixed()); everything else goes through a remote `sh -s` with the script on its
stdin, so the remote login shell only ever parses `sh -s`. Values enter a script only through shq(), never
interpolated raw.

The bash tool runs one command per call through Command: the wrapper script on the remote watches a copy of stdin
(fd 3) while the command runs, and kills the whole remote process group when stdin closes (cancel, timeout,
Freehand exiting). The call ends at a random end marker, so a background job still holding the output pipe does not
hang it. The fixed scripts start with a random `echo` line too: the login shell's startup output before it is
dropped, so Freehand's own answers are never polluted by it. Standard library only, Python 3.9+.
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import stat
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

try:                                   # imported as freehand.runtime.remote
    from . import auth as _auth
except ImportError:                    # run as a script (container mode): its own directory holds the siblings
    import auth as _auth  # noqa: E402

SHORT_BASE = Path("/tmp")              # control sockets land here when FREEHAND_HOME is too long for one

_HOST_RE = re.compile(r"[A-Za-z0-9._-]+")

_HOME_REL_RE = re.compile(r"[0-9A-Za-z._/-]+")   # a path under the remote $HOME for fixed()

_MAX_CONTROL_DIR = 45

HINT = ("Freehand connects with `ssh -o BatchMode=yes`: the host must accept a key from ssh-agent or a key without "
        "a passphrase, and its host key must already be known (run `ssh HOST` once in a terminal).")

class RemoteError(Exception):
    """A connection or probe problem; the message is for the person."""

@dataclass(frozen=True)
class Location:
    """HOST:PATH as typed or canonical: host is `user@host` or an alias, path an absolute remote path."""
    host: str
    path: str

    def __str__(self) -> str:
        return f"{self.host}:{self.path}"

def parse(text: Any) -> Location:
    """*text* as a remote location. Raises ValueError with a person-readable reason when it is not one."""
    s = str(text)
    if ":" not in s:
        raise ValueError(f"{s!r} is not a remote location: use HOST:PATH, e.g. devbox:~/proj")
    host, _, path = s.partition(":")
    if "@" in host:
        user, _, bare = host.rpartition("@")
        if not _HOST_RE.fullmatch(user) or user.startswith("-"):
            raise ValueError(f"{user!r} is not a valid user name in {s!r} (letters, digits, . _ - only, "
                             "not starting with -)")
        if not _HOST_RE.fullmatch(bare) or bare.startswith("-"):
            raise ValueError(f"{bare!r} is not a valid host name in {s!r} (letters, digits, . _ - only, "
                             "not starting with -)")
    elif not _HOST_RE.fullmatch(host) or host.startswith("-"):
        raise ValueError(f"{host!r} is not a valid host name in {s!r}: letters, digits, . _ - only, and a host "
                         "must not start with '-' (it would be read as an ssh option)")
    if path == "/":
        raise ValueError("choose a folder below / (a session cannot work in the remote root)")
    return Location(host, path)

def shq(value: Any) -> str:
    """*value* as one single-quoted shell word (' -> '\\'')."""
    return "'" + str(value).replace("'", "'\\''") + "'"

def fixed(script: str) -> str:
    """The remote command line for Freehand's own fixed scripts: sh -c '<script>'. The script must contain no
    ', \\, ! or newline, so that sh, bash, zsh, fish and csh all pass it to sh unchanged. Only use it with safe
    interpolations: values checked against a strict pattern, or paths written as $HOME/…. """
    assert "'" not in script and "\\" not in script and "!" not in script and "\n" not in script, script
    return f"sh -c '{script}'"

def control_dir() -> Optional[Path]:
    """Where ControlMaster sockets live, or None (= no connection multiplexing) when it cannot be made safe."""
    try:
        home = Path(str(_auth.home()))
        uid = os.getuid()
    except (OSError, AttributeError):
        return None
    base = home / "ssh" if len(str(home)) <= _MAX_CONTROL_DIR else SHORT_BASE / f"freehand-ssh-{uid}"
    try:
        base.mkdir(parents=True, exist_ok=True, mode=0o700)
        st = os.lstat(str(base))
    except OSError:
        return None
    # A real directory owned by us, not a symlink; group/other bits are taken away if somehow set.
    if not stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode) or st.st_uid != uid:
        return None
    if st.st_mode & 0o077:
        try:
            os.chmod(str(base), 0o700)
        except OSError:
            return None
    return base

def ssh_argv(host: str, *, tty: bool = False) -> list[str]:
    """argv for one ssh connection. *host* goes after `--` so it is never read as an option."""
    ssh = shutil.which("ssh") or "ssh"
    argv = [ssh, "-tt" if tty else "-T", "-x", "-o", "BatchMode=yes", "-o", "ClearAllForwardings=yes",
            "-o", "ConnectTimeout=15", "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3"]
    d = control_dir()
    if d is not None:
        argv += ["-o", "ControlMaster=auto", "-o", f"ControlPath={d}/%C", "-o", "ControlPersist=10m"]
    argv += ["--", host]
    return argv

def trimmed(err: bytes) -> str:
    return " ".join(err.decode("utf-8", "replace").split())[:1000]

def ssh_failed(err: bytes, host: str) -> RemoteError:
    msg = trimmed(err)
    return RemoteError((msg + "\n" if msg else "") + HINT)

def _rel_ok(rel: str) -> bool:
    """A path for Freehand's own files under the remote $HOME: safe characters, no .. component."""
    return bool(_HOME_REL_RE.fullmatch(rel)) and ".." not in rel.split("/")

def run_fixed(host: str, command: str, *, stdin_data: bytes = b"", stdin_file: Any = None,
              timeout: float = 30, started: Callable[[subprocess.Popen], Any] | None = None) -> subprocess.CompletedProcess:
    """One ssh with fixed(*command*) on the command line; *stdin_data* (or the contents of *stdin_file*, streamed)
    becomes the remote script's stdin. The script starts with a random `echo <token>` line: the login shell's
    startup output before it is dropped, so the answer Freehand parses is the script's own. *started* is given
    the ssh process right after it starts, so a cancel can reach it while the upload runs. Raises RemoteError
    when ssh fails or the command does not finish in time."""
    token = secrets.token_hex(16)
    try:
        proc = subprocess.Popen(ssh_argv(host) + [fixed(f"echo {token}; {command}")],
                                stdin=stdin_file if stdin_file is not None else subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    except FileNotFoundError:
        raise RemoteError("ssh is not installed or not on PATH") from None
    if started is not None:
        started(proc)
    try:
        if stdin_file is not None:
            out, err = proc.communicate(timeout=timeout)
        else:
            out, err = proc.communicate(stdin_data, timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        proc.wait()
        raise RemoteError(f"no answer from {host} within {timeout:g}s") from None
    if proc.returncode == 255:
        raise ssh_failed(err, host)
    mark = (token + "\n").encode()
    at = out.find(mark)
    if at >= 0:                                # no token (the script never ran): leave the output for the callers
        out = out[at + len(mark):]
    return subprocess.CompletedProcess([command], proc.returncode, stdout=out, stderr=err)

def read_file(host: str, rel: str, limit: int) -> Optional[bytes]:
    """A Freehand file under the remote $HOME (*rel* like .cache/freehand/sessions/<id>/transcript.json), at most
    *limit* bytes; None when it is not there. The script starts with a random `echo <token>` line: the login
    shell's startup output before it is dropped (at most 1 MiB of it), so the bytes returned are the file's own."""
    if not _rel_ok(rel):
        raise ValueError(f"not a safe remote path: {rel}")
    token = secrets.token_hex(16)
    try:
        proc = subprocess.Popen(ssh_argv(host) + [fixed(f"echo {token}; cat \"$HOME\"/{rel} 2>/dev/null")],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                start_new_session=True)
    except FileNotFoundError:
        raise RemoteError("ssh is not installed or not on PATH") from None
    threading.Thread(target=_kill_after, args=(proc, 30.0), daemon=True).start()
    assert proc.stdout is not None
    mark = (token + "\n").encode()
    noise = bytearray()
    while True:
        chunk = proc.stdout.read(65536)
        if not chunk:                            # no token before EOF: the script never ran, like a missing file
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            return None
        noise += chunk
        at = noise.find(mark)
        if at >= 0:
            break
        if len(noise) > 1_048_576:               # no token after 1 MiB of noise: give up
            try:
                proc.kill()
            except OSError:
                pass
            proc.wait()
            return None
    data = bytes(noise[at + len(mark):])
    if len(data) > limit:
        try:
            proc.terminate()                     # only the first *limit* bytes are needed
        except OSError:
            pass
        data = data[:limit]
    else:
        while len(data) <= limit:
            chunk = proc.stdout.read(min(65536, limit + 1 - len(data)))
            if not chunk:
                break
            data += chunk
        if len(data) > limit:
            try:
                proc.terminate()
            except OSError:
                pass
            data = data[:limit]
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    if not data and proc.returncode != 0:
        return None
    return data

def _write_script(rel: str, size: int) -> str:
    """The fixed script that replaces a Freehand file under the remote $HOME atomically (0600, directories 0700).
    The size check before the mv: a cut-off upload (a dropped connection closes cat's stdin early) must fail the
    script and leave the old file, never put a truncated one in place. `wc -c` unquoted: BSD wc pads with spaces."""
    d = rel.rsplit("/", 1)[0] if "/" in rel else ""
    return (f"umask 077 && mkdir -p \"$HOME\"/{d} && cat > \"$HOME\"/{rel}.tmp && "
            f"[ $(wc -c < \"$HOME\"/{rel}.tmp) -eq {size} ] && "
            f"mv -f \"$HOME\"/{rel}.tmp \"$HOME\"/{rel} && cksum < \"$HOME\"/{rel} | tr \" \" :")

def write_file(host: str, rel: str, data: bytes,
               started: Callable[[subprocess.Popen], Any] | None = None) -> str:
    """Write a Freehand file under the remote $HOME atomically (tmp + mv, mode 0600, directories 0700) and return
    its cksum string (the form Command's end marker reports). Raises RemoteError when the write fails. The timeout
    grows with the size (120 s plus 1 s per MB): a first upload of a large transcript over a slow link."""
    if not _rel_ok(rel):
        raise ValueError(f"not a safe remote path: {rel}")
    done = run_fixed(host, _write_script(rel, len(data)), stdin_data=data,
                     timeout=120 + len(data) // 1_000_000, started=started)
    if done.returncode != 0:
        raise RemoteError(trimmed(done.stderr) or f"writing {rel} on {host} failed")
    answer = done.stdout.decode("utf-8", "replace").strip()
    if not re.fullmatch(r"[0-9]+:[0-9]+", answer):
        raise RemoteError(f"unexpected answer from {host} while writing {rel}")
    return answer


def write_tail(host: str, rel: str, keep: int, data: bytes, expect: str,
               started: Callable[[subprocess.Popen], Any] | None = None) -> Optional[str]:
    """Replace a Freehand file under the remote $HOME with its own first *keep* bytes followed by *data*,
    atomically like write_file, but only while its cksum is still *expect* (what the last write reported): the
    transcript mirror after a step appended to it, without sending what the remote already has. Returns the new
    cksum, or None when the remote file is not the expected one (missing, or changed since): the caller then
    writes the whole file. Raises RemoteError when ssh or the write fails."""
    if not _rel_ok(rel):
        raise ValueError(f"not a safe remote path: {rel}")
    if not re.fullmatch(r"[0-9]+:[0-9]+", expect):
        raise ValueError(f"not a cksum: {expect}")
    if not isinstance(keep, int) or keep < 0:
        raise ValueError(f"not a byte count: {keep}")
    # the check runs first: when the file is not the expected one, exit without reading stdin (the data), so the
    # caller gets None and uploads the whole file; the script must not start with umask (tests count full writes)
    script = (f"[ -f \"$HOME\"/{rel} ] && [ \"$(cksum < \"$HOME\"/{rel} | tr \" \" :)\" = {expect} ] || exit 0; "
              f"umask 077 && head -c {keep} \"$HOME\"/{rel} > \"$HOME\"/{rel}.tmp && "
              f"cat >> \"$HOME\"/{rel}.tmp && [ $(wc -c < \"$HOME\"/{rel}.tmp) -eq {keep + len(data)} ] && "
              f"mv -f \"$HOME\"/{rel}.tmp \"$HOME\"/{rel} && cksum < \"$HOME\"/{rel} | tr \" \" :")
    done = run_fixed(host, script, stdin_data=data, timeout=120 + len(data) // 1_000_000, started=started)
    if done.returncode != 0:
        raise RemoteError(trimmed(done.stderr) or f"writing {rel} on {host} failed")
    answer = done.stdout.decode("utf-8", "replace").strip()
    if not answer:                             # the remote file was not the expected one
        return None
    if not re.fullmatch(r"[0-9]+:[0-9]+", answer):
        raise RemoteError(f"unexpected answer from {host} while writing {rel}")
    return answer

def upload_file(host: str, rel: str, path: Path, size: int) -> None:
    """Stream *path* (Freehand's own file, *size* bytes) to the remote $HOME the way write_file replaces files.
    The file is ssh's stdin, never held in memory; the timeout grows with its size (120 s plus 1 s per MB)."""
    if not _rel_ok(rel):
        raise ValueError(f"not a safe remote path: {rel}")
    with open(path, "rb") as f:
        done = run_fixed(host, _write_script(rel, size), stdin_file=f, timeout=120 + max(0, size // 1_000_000))
    if done.returncode != 0:
        raise RemoteError(trimmed(done.stderr) or f"writing {rel} on {host} failed")
    if not re.fullmatch(r"[0-9]+:[0-9]+", done.stdout.decode("utf-8", "replace").strip()):
        raise RemoteError(f"unexpected answer from {host} while writing {rel}")

def _kill_after(proc: subprocess.Popen, seconds: float) -> None:
    time.sleep(seconds)
    try:
        proc.kill()
    except OSError:
        pass

_SCRIPT = (
    "f() {\n"
    "  exec 2>&1 3<&0\n"
    # the start token, the first line of output: whatever the login shell printed before sh started is noise
    "  printf '%s\\n' \"$6\"\n"
    "  if ! cd \"$1\" 2>/dev/null; then mkdir -p \"$1\" && cd \"$1\" || { printf '\\n%s 1 -\\n' \"$3\"; return; }; fi\n"
    # sshd runs a session without a PTY under setsid(): the group of this shell is the group of the command
    "  g=$(ps -o pgid= -p $$ 2>/dev/null | tr -d ' ')\n"
    "  [ -n \"$g\" ] || g=$(cut -d' ' -f5 /proc/$$/stat 2>/dev/null)\n"
    # never 0 or 1: `kill -- -1` would kill every process of the user
    "  case \"$g\" in ''|*[!0-9]*|0|1) g= ;; esac\n"
    # the whole group only when its leader is this shell or its parent (the login shell)
    "  if [ -n \"$g\" ] && [ \"$g\" != \"$$\" ] && [ \"$g\" != \"$PPID\" ]; then g=; fi\n"
    "  \"$4\" -lc \"$2\" </dev/null 3<&- &\n"
    "  p=$!\n"
    # the watchdog reads a copy of stdin (fd 3): a shell without job control gives background commands /dev/null.
    # EOF (cancel, timeout, disconnect) kills the group; on normal completion the watchdog is killed first, so
    # `nohup … &` jobs survive, as they do locally. The deadline watchdog does the same after $7 seconds, so the
    # command ends at its timeout on the remote even when a silent connection leaves its stdin open (an sshd
    # that has not noticed); its fds go to /dev/null, so neither it nor an orphaned sleep holds stdout open.
    "  ( cat <&3 >/dev/null\n"
    # kill -s KILL, the POSIX form: dash's kill rejects `kill -KILL -- -<g>`, and /bin/sh is dash on
    # Debian and Ubuntu, where the watchdog would then fail to kill anything
    "    if [ -n \"$g\" ]; then kill -s KILL -- \"-$g\"; else pkill -KILL -P \"$p\"; kill -KILL \"$p\"; fi\n"
    "  ) 2>/dev/null &\n"
    "  w=$!\n"
    # d= first: the login shell's startup files may export anything, so every variable f() reads is assigned
    # before use (g, p, w, rc, s are); an unset d would read whatever the environment holds
    "  d=\n"
    "  if [ -n \"$7\" ]; then\n"
    "    ( sleep \"$7\" && if [ -n \"$g\" ]; then kill -s KILL -- \"-$g\"; else pkill -KILL -P \"$p\"; kill -KILL \"$p\"; fi ) </dev/null >/dev/null 2>&1 3<&- &\n"
    "    d=$!\n"
    "  fi\n"
    "  wait \"$p\"; rc=$?\n"
    # once its sleep is killed, && skips the kill and the subshell ends: no sleep stays behind
    "  if [ -n \"$d\" ]; then pkill -P \"$d\" 2>/dev/null; kill \"$d\" 2>/dev/null; fi\n"
    "  kill \"$w\" 2>/dev/null\n"
    "  s=; [ -n \"$5\" ] && s=$(cksum 2>/dev/null < \"$5\" | tr ' ' :)\n"
    "  printf '\\n%s %s %s\\n' \"$3\" \"$rc\" \"${s:--}\"\n"
    "}\n"
)

class Command:
    """One bash command on the remote. The wrapper's first line of output is a random start token: the login
    shell's startup noise before it is dropped, and the call ends at its random end marker (never at stdout EOF,
    which a background job can keep open); the marker's leading \\n is stripped exactly, so output that did not
    end with a newline keeps none. wait() returns the marker's exit code, or ssh's own return code when stdout
    ended without a marker (started says whether the command ever began); kill() closes stdin (the remote
    watchdog kills the process group) and stops the local ssh. *deadline*: after that many seconds the remote
    side kills the command's process group by itself, the same way the stdin watchdog does (None: no deadline)."""

    def __init__(self, host: str, workdir: str, command: str, sink: Callable[[bytes], Any], shell: str = "sh",
                 env: Optional[dict[str, str]] = None, mirror: Optional[str] = None,
                 deadline: Optional[int] = None) -> None:
        if deadline is not None and (not isinstance(deadline, int) or isinstance(deadline, bool)
                                     or deadline < 1):
            raise ValueError(f"not a remote deadline in seconds: {deadline}")
        self.host = host
        self.workdir = str(workdir)
        self.command = command
        self.sink = sink
        self.shell = shell or "sh"
        self.env = dict(env or {})
        self.mirror = mirror
        self.deadline = deadline
        self.token = secrets.token_hex(16)
        self._marker_bytes = ("\n" + self.token + " ").encode()
        # its own token, not the marker's: noise followed by the start line can never read as an end marker
        self._start_line = (secrets.token_hex(16) + "\n").encode()
        self._marker = threading.Event()
        self._flush = threading.Event()          # wait() asked the reader to flush what it holds
        self._pipes_closed = False
        self._pipe_lock = threading.Lock()       # guards the closed flag, the closing, and every wake write
        self._rc: Optional[int] = None
        self._sum: Optional[str] = None
        self._started = False                 # the start token arrived
        self._start_looking = True          # still looking for it: stops at 1 MiB, started stays False
        self._ended = False
        self._killed = False
        try:
            self._proc = subprocess.Popen(ssh_argv(host) + ["sh -s"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.STDOUT, start_new_session=True)
        except FileNotFoundError:
            raise RemoteError("ssh is not installed or not on PATH") from None
        self._wake_r, self._wake_w = os.pipe()
        assert self._proc.stdin is not None
        threading.Thread(target=self._write_script, name="freehand-ssh-writer", daemon=True).start()
        self._reader = threading.Thread(target=self._read, name="freehand-ssh-reader", daemon=True)
        self._reader.start()

    def _write_script(self) -> None:
        """The whole script into ssh's stdin, from a thread: a command over the pipe buffer must not block the
        constructor (and with it timeout and cancel) while ssh connects or stalls. After a kill the write fails
        and this thread closes stdin itself (kill() never touches it)."""
        try:
            self._proc.stdin.write(self._script().encode("utf-8"))
            self._proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError):   # killed meanwhile, or the host refused: wait() reports it
            pass
        finally:
            if self._killed:
                try:
                    self._proc.stdin.close()
                except (OSError, ValueError):
                    pass

    def _script(self) -> str:
        env_lines = ""
        for k, v in self.env.items():
            assert re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k), k
            env_lines += f"{k}={shq(v)}; export {k}\n"
        # the function call is one line, so sh reads the whole (possibly very long) command before the watchdog
        # could consume the rest of the script from stdin
        return (_SCRIPT + env_lines +
                f"f {shq(self.workdir)} {shq(self.command)} {shq(self.token)} {shq(self.shell)} "
                f"{shq(self.mirror or '')} {shq(self._start_line[:-1].decode())} "
                f"{shq(self.deadline or '')}\n")

    @property
    def returncode(self) -> Optional[int]:
        """The local ssh process's exit code (None while it runs): control.py reads it the way it reads Popen's."""
        return self._proc.returncode

    @property
    def remote_sum(self) -> Optional[str]:
        """The mirror transcript's remote cksum from the end marker, or None (no mirror, no marker)."""
        return self._sum

    @property
    def started(self) -> bool:
        """Whether the start token arrived (the remote command really began; ssh's own refusal never starts it)."""
        return self._started

    @property
    def ended(self) -> bool:
        """Whether the end marker was seen (the remote command really finished)."""
        return self._ended

    def _emit(self, data: bytes) -> None:
        if not data:
            return
        try:
            self.sink(data)
        except Exception:  # noqa: BLE001  (a broken output file must not kill the reader thread)
            pass

    def _close_pipes(self) -> None:
        """Every fd this call opened (the wake pipe and ssh's stdin/stdout pipes), closed exactly once, only by
        the reader thread when it has left its loop: wait() never closes anything the reader may still use, and
        kill() after the command ended leaves the pipes alone. A long remote session must not run into EMFILE."""
        with self._pipe_lock:
            if self._pipes_closed:
                return
            self._pipes_closed = True
            for fd in (self._wake_r, self._wake_w):
                try:
                    os.close(fd)
                except OSError:
                    pass
            for stream in (self._proc.stdin, self._proc.stdout):
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass

    def _wake(self) -> None:
        """One byte into the wake pipe, only while it is open: the numbers are freed the moment the reader closes
        them, and a write to a reused number would corrupt whatever now owns it."""
        with self._pipe_lock:
            if self._pipes_closed:
                return
            try:
                os.write(self._wake_w, b"x")
            except OSError:
                pass

    def _holdback(self, tail: bytes) -> int:
        """How many trailing bytes of *tail* could still become the start of the end marker: only the longest
        suffix that is a prefix of it (in practice a trailing \n). Everything else goes to the sink at once."""
        m = self._marker_bytes
        for k in range(min(len(m) - 1, len(tail)), 0, -1):
            if m.startswith(tail[-k:]):
                return k
        return 0

    def _read(self) -> None:
        import select
        marker = self._marker_bytes
        tail = bytearray()
        fd = self._proc.stdout.fileno()
        while True:
            if self._flush.is_set():
                break
            try:
                ready, _, _ = select.select([fd, self._wake_r], [], [], 1.0)
            except (OSError, ValueError):
                ready = [fd]
            if self._flush.is_set():                 # wait() asked to flush: emit what is held and stop
                break
            if self._wake_r in ready:
                break
            if fd not in ready:
                continue
            try:
                # os.read: BufferedReader.read(n) on a pipe waits for n bytes or EOF on macOS
                chunk = os.read(fd, 65536)
            except (OSError, ValueError):
                chunk = b""
            if not chunk:
                break
            tail += chunk
            if self._start_looking:
                # nothing is output until the start token: the login shell's startup noise before it is dropped.
                # No start line after 1 MiB (a shell that cannot start sh): emit what is held and stop looking;
                # started stays False, so a later drop is not read as the command having begun.
                i = tail.find(self._start_line)
                if i >= 0:
                    del tail[:i + len(self._start_line)]
                    self._started = True
                    self._start_looking = False
                elif len(tail) > 1_048_576:
                    self._emit(bytes(tail))
                    tail.clear()
                    self._start_looking = False
                else:
                    continue
            if not tail:
                continue
            i = tail.find(marker)
            if i >= 0:
                end = tail.find(b"\n", i + len(marker))
                if end >= 0:
                    self._finish(bytes(tail[:i]), bytes(tail[i + len(marker):end]))
                    self._close_pipes()
                    return
                # the marker line is not complete: emit everything before its leading \n, hold the rest
                self._emit(bytes(tail[:i]))
                del tail[:i]
                continue
            hold = self._holdback(bytes(tail))
            emit_len = len(tail) - hold
            if emit_len > 0:
                self._emit(bytes(tail[:emit_len]))
                del tail[:emit_len]
        self._emit(bytes(tail))                  # stdout ended (or wait() flushed): the rest is the output
        self._marker.set()
        self._close_pipes()

    def _finish(self, before: bytes, line: bytes) -> None:
        self._emit(before)                       # the marker's own leading \n is stripped, never emitted
        try:
            parts = line.decode("ascii").split()
            self._rc = int(parts[0])
            self._sum = parts[1] if len(parts) > 1 and parts[1] != "-" else None
        except (ValueError, IndexError):
            pass
        self._ended = True
        self._marker.set()

    def _settle(self) -> None:
        """After the marker: close stdin and give ssh a moment to exit on its own (a background job holding the
        output pipe will get SIGPIPE on its next write once ssh is terminated)."""
        if self._killed:
            return
        self._killed = True
        try:
            self._proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self._proc.wait(timeout=1)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            self._proc.terminate()
            self._proc.wait(timeout=2)
        except (OSError, subprocess.TimeoutExpired):
            try:
                self._proc.kill()
                self._proc.wait()
            except OSError:
                pass

    def wait(self, timeout: Optional[float] = None) -> int:
        """The command's exit code, once the end marker arrives or ssh exits without one. Raises
        subprocess.TimeoutExpired, like Popen.wait. When there is no marker (timeout then kill, cancel, ssh
        exiting by itself), everything received so far is in the sink before this returns."""
        deadline = None if timeout is None else time.time() + timeout
        while not self._marker.is_set() and self._proc.poll() is None:
            left = None if deadline is None else deadline - time.time()
            if left is not None and left <= 0:
                raise subprocess.TimeoutExpired(self._proc.args, timeout)
            self._marker.wait(min(left, 0.1) if left is not None else 0.1)
        self._settle()
        if self._ended:
            self._reader.join(timeout=2.0)       # the reader closes the pipes as it exits
            return self._rc if self._rc is not None else 1
        self._flush_reader()                     # ssh ended without a marker: nothing may stay buffered
        return self._proc.returncode if self._proc.returncode is not None else 1

    def _flush_reader(self) -> None:
        """Everything received so far reaches the sink: give the reader up to ~1 s to hit EOF on its own (it emits
        what it holds), then tell it to flush and stop. The reader is joined, so no byte can be emitted twice and
        nothing is emitted after wait() returned."""
        self._reader.join(timeout=1.0)
        if self._reader.is_alive():
            self._flush.set()
            self._wake()
            self._reader.join(timeout=2.0)

    def kill(self) -> None:
        """Stop the command: signal the local ssh first (its exit fails the pending script write, which may hold
        the stdin lock), SIGKILL after 2 s if it is still there, then wake the reader to flush and close the pipes.
        stdin is never closed or flushed here: the writer thread closes it after a kill. Idempotent."""
        if self._killed:
            return
        self._killed = True
        try:
            self._proc.terminate()
        except OSError:
            pass
        try:
            self._proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            try:
                self._proc.kill()
            except OSError:
                pass
            try:
                self._proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        self._flush.set()
        if not self._ended:
            self._wake()
