"""Run commands in a folder on another machine over SSH, without installing anything there.

The connection is the system's `ssh` (OpenSSH); Freehand reads nothing under ~/.ssh. Freehand's own commands are
fixed scripts (`sh -c '…'`, see fixed()); everything else goes through a remote `sh -s` with the script on its
stdin, so the remote login shell only ever parses `sh -s`. Values enter a script only through shq(), never
interpolated raw.

The bash tool runs one command per call through Command: the wrapper script on the remote watches a copy of stdin
(fd 3) while the command runs, and kills the whole remote process group when stdin closes (cancel, timeout,
Freehand exiting). The call ends at a random end marker, so a background job still holding the output pipe does not
hang it. Standard library only, Python 3.9+.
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
_SID_RE = re.compile(r"[0-9A-Za-z._-]+")   # session ids, safe to put into a fixed() script unquoted
_HOME_REL_RE = re.compile(r"[0-9A-Za-z._/-]+")   # a path under the remote $HOME for fixed()

# Unix socket paths stay under ~104 bytes: the longest ControlPath is dir + "/" + 40 chars of %C + the 17-character
# temporary suffix ssh adds while creating the socket.
_MAX_CONTROL_DIR = 45

HINT = ("Freehand connects with `ssh -o BatchMode=yes`: the host must accept a key from ssh-agent or a key without "
        "a passphrase, and its host key must already be known (run `ssh HOST` once in a terminal).")

_login_paths: dict[str, str] = {}     # login PATH per host, for run() (fetched once, by probe when it ran first)
_probes: dict[str, dict[str, str]] = {}   # the last probe result per host, for git_root and the context block


class RemoteError(Exception):
    """A connection or probe problem; the message is for the person."""


@dataclass(frozen=True)
class Location:
    """HOST:PATH as typed or canonical: host is `user@host` or an alias, path an absolute remote path."""
    host: str
    path: str

    def __str__(self) -> str:
        return f"{self.host}:{self.path}"


@dataclass(frozen=True)
class RemoteFile:
    """A file on the remote, as server.linked_file() returns for a remote session: host + absolute path."""
    host: str
    path: str

    @property
    def name(self) -> str:
        return Path(self.path).name

    @property
    def suffix(self) -> str:
        return Path(self.path).suffix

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


def canonical(host: str, path: str) -> str:
    """HOST:/abs/path, the session's cwd string: no trailing slash, and / itself is refused (Path('host:/') would
    collapse to 'host:')."""
    path = path.rstrip("/")
    if not path:
        raise ValueError("choose a folder below / (a session cannot work in the remote root)")
    return f"{host}:{path}"


def is_remote(cwd: Any) -> bool:
    """Whether *cwd* is a remote location. Local cwds are always absolute, so a cwd that parses as
    HOST:/… is remote."""
    s = str(cwd)
    if s.startswith("/"):
        return False
    try:
        parse(s)
    except ValueError:
        return False
    return True


def location(cwd: Any) -> Optional[Location]:
    try:
        loc = parse(str(cwd))
    except ValueError:
        return None
    return loc if is_remote(cwd) else None


def known_host(host: str) -> dict[str, str]:
    """The last probe result for *host* ({} when it was never probed in this process)."""
    return dict(_probes.get(host) or {})


def shq(value: Any) -> str:
    """*value* as one single-quoted shell word (' -> '\\'')."""
    return "'" + str(value).replace("'", "'\\''") + "'"


def fixed(script: str) -> str:
    """The remote command line for Freehand's own fixed scripts: sh -c '<script>'. The script must contain no
    ', \\, ! or newline, so that sh, bash, zsh, fish and csh all pass it to sh unchanged. Only use it with safe
    interpolations: session ids validated against _SID_RE, paths as $HOME/…. """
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


def _trimmed(err: bytes) -> str:
    return " ".join(err.decode("utf-8", "replace").split())[:1000]


def _ssh_failed(err: bytes, host: str) -> RemoteError:
    msg = _trimmed(err)
    return RemoteError((msg + "\n" if msg else "") + HINT)


def call(host: str, script: str, *, timeout: float = 30) -> subprocess.CompletedProcess:
    """One `ssh HOST sh -s` with *script* on stdin; stdout and stderr kept separate. Data always travels through
    the script itself (never after it: `sh -s` reads its whole stdin as commands, so trailing data is the dash
    read-ahead trap). Raises RemoteError when ssh cannot reach the host (exit 255) or does not answer in time."""
    try:
        proc = subprocess.Popen(ssh_argv(host) + ["sh -s"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True)
    except FileNotFoundError:
        raise RemoteError("ssh is not installed or not on PATH") from None
    try:
        out, err = proc.communicate(script.encode("utf-8"), timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        proc.wait()
        raise RemoteError(f"no answer from {host} within {timeout:g}s") from None
    if proc.returncode == 255:
        raise _ssh_failed(err, host)
    return subprocess.CompletedProcess([host], proc.returncode, stdout=out, stderr=err)


def _probe_script(token: str, raw_path: str) -> str:
    return (
        f"t={token}\n"
        "p() { printf '%s %s %s\\n' \"$t\" \"$1\" \"$2\"; }\n"
        f"r={shq(raw_path)}\n"
        "case \"$r\" in\n"
        "  ''|\"~\") d=$HOME ;;\n"
        "  \"~\"/*) d=$HOME/${r#\\~/} ;;\n"
        "  /*) d=$r ;;\n"
        "  *) d=$HOME/$r ;;\n"
        "esac\n"
        "if ! cd -P \"$d\" 2>/dev/null; then printf '%s missing\\n' \"$t\"; exit 0; fi\n"
        "p path \"$(pwd -P)\"\n"
        "p user \"$(id -un 2>/dev/null || whoami)\"\n"
        "p home \"$HOME\"\n"
        "p os \"$(uname -s)\"\n"
        "p release \"$(uname -r)\"\n"
        "p machine \"$(uname -m)\"\n"
        "p macos \"$(sw_vers -productVersion 2>/dev/null)\"\n"
        "p shell \"$SHELL\"\n"
        # PATH inside the remote's own login shell, so it matches what bash -lc commands will see
        "if command -v bash >/dev/null 2>&1; then L=bash; else L=sh; fi\n"
        f"\"$L\" -lc 't={token}; p() {{ printf \"%s %s %s\\n\" \"$t\" \"$1\" \"$2\"; }}; "
        "p bash \"$(command -v bash)\"; p git \"$(command -v git)\"; p gh \"$(command -v gh)\"; "
        "p login_path \"$PATH\"'\n"
        "p root \"$(git -c core.fsmonitor=false rev-parse --show-toplevel 2>/dev/null)\"\n"
    )


def probe(host: str, raw_path: str, timeout: float = 30) -> dict[str, str]:
    """What the remote can do, in one ssh call: the physical path of *raw_path* (must already exist), the user,
    system, shell, the paths of bash/git/gh as a login shell finds them, the login PATH and the git root.
    The last result per host is cached; the login PATH cache feeds run(). Raises RemoteError (with ssh's own
    stderr) when it fails."""
    token = secrets.token_hex(16)
    done = call(host, _probe_script(token, raw_path), timeout=timeout)
    data: dict[str, str] = {}
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        if not line.startswith(token + " "):
            continue                            # noise printed by login files is not data
        key, _, value = line[len(token) + 1:].partition(" ")
        if key == "missing":
            raise RemoteError(f"no folder {raw_path} on {host}")
        data[key] = value
    if "path" not in data:
        if done.returncode != 0:
            raise RemoteError(_trimmed(done.stderr) or f"probe of {host} failed")
        raise RemoteError(f"probe of {host} got no answer")
    result = {"host": host, **{k: data.get(k, "") for k in
                               ("path", "user", "home", "os", "release", "machine", "macos", "shell", "bash", "git",
                                "gh", "login_path", "root")}}
    _login_paths[host] = result["login_path"]
    _probes[host] = result
    return result


def run(host: str, cwd: str, argv: list[str], *, timeout: float = 20,
        env: Optional[dict[str, str]] = None) -> subprocess.CompletedProcess:
    """One remote command as a completed process, stdout and stderr kept separate: `cd "$1" || exit 125; shift;
    exec "$@"` with the host's login PATH (fetched once when probe did not run first) and *env* exported."""
    path = _login_paths.get(host)
    if path is None:
        path = _fetch_login_path(host, timeout)
        _login_paths[host] = path
    env_lines = "".join(f"{k}={shq(v)}; export {k}\n" for k, v in (env or {}).items())
    args = " ".join(shq(a) for a in argv)
    token = secrets.token_hex(16)
    script = (f"f() {{\n  cd \"$1\" || exit 125\n  shift\n  PATH={shq(path)}; export PATH\n"
              f"  {env_lines}  exec \"$@\"\n}}\n"
              # a start token: anything the login files print lands in stdout before it and is dropped
              f"printf '%s\\n' {token}\n"
              f"f {shq(cwd)} {args}\n")
    try:
        proc = subprocess.Popen(ssh_argv(host) + ["sh -s"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True)
    except FileNotFoundError:
        raise RemoteError("ssh is not installed or not on PATH") from None
    try:
        out, err = proc.communicate(script.encode("utf-8"), timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            proc.terminate()
        except OSError:
            pass
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        raise
    if proc.returncode == 255:
        raise _ssh_failed(err, host)
    mark = (token + "\n").encode()
    at = out.find(mark)
    if at >= 0:                                    # drop the login files' noise up to and including the token
        out = out[at + len(mark):]
    return subprocess.CompletedProcess(argv, proc.returncode, stdout=out, stderr=err)


def _fetch_login_path(host: str, timeout: float = 20) -> str:
    token = secrets.token_hex(16)
    script = (f"if command -v bash >/dev/null 2>&1; then L=bash; else L=sh; fi\n"
              f"\"$L\" -lc 'printf \"%s %s\\n\" \"{token}\" \"$PATH\"'\n")
    done = call(host, script, timeout=timeout)
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        if line.startswith(token + " "):
            return line[len(token) + 1:]
    raise RemoteError(f"could not read the login PATH on {host}" + (_trimmed(done.stderr) and
                                                                    f": {_trimmed(done.stderr)}"))


def unhost(text: str, host: str) -> tuple[str, str]:
    """A path as the page sends it back: ("local", "/abs") when it is the canonical HOST:/abs of this host,
    ("foreign", …) when it names another location in that same form, ("plain", …) otherwise. Only the canonical
    form is recognised (no / before the first :, exactly one / after it, and file is never a host), so file://
    URLs and relative names with a colon pass through untouched. One helper so every endpoint accepts the same
    forms: the server hands the page only canonical HOST:/abs paths for a remote session, and takes them back."""
    if ":" in text and not text.startswith("/"):
        head, _, rest = text.partition(":")
        if "/" not in head and head != "file" and rest.startswith("/") and not rest.startswith("//"):
            if head == host:
                return "local", rest
            return "foreign", text
    return "plain", text


def list_dir(host: str, base: str, folder: str, os_name: str, cap: int = 2000, timeout: float = 20) -> dict[str, Any]:
    """One ssh call: the entries of *folder* (a directory under the physical *base*), as the workbench's file
    panel shows them. Same semantics as the local listing: the type follows symlinks, symlink entries whose
    physical target leaves *base* are left out, .git is skipped, names with |, tab or newline are skipped rather
    than mis-parsed. One batched stat covers every entry (find -exec stat {} +); only symlinks pay a second stat
    of their target, for the size and mtime path.stat() would give."""
    flag, fmt, fmt2 = ("-f", "%N|%HT|%z|%m", "%z:%m") if os_name != "Linux" else ("-c", "%n|%F|%s|%Y", "%s:%Y")
    t = secrets.token_hex(16)
    script = (
        f"t={t}\n"
        "p() { printf '%s %s\\n' \"$t\" \"$1\"; }\n"
        f"b={shq(base)}\n"
        f"f={shq(folder)}\n"
        "cd -P \"$b\" 2>/dev/null || exit 0\n"
        f"[ -d \"$f\" ] || exit 0\n"
        f"cd -P \"$f\" 2>/dev/null || exit 0\n"
        f"find . -mindepth 1 -maxdepth 1 ! -name .git -exec env LC_ALL=C stat {flag} {shq(fmt)} {{}} + | "
        "while IFS= read -r line; do\n"
        "  case \"$line\" in *'|'*'|'*'|'*'|'*) continue ;; esac\n"
        "  name=${line%%|*}; rest=${line#*|}\n"
        "  case \"$name\" in ./*) ;; *) continue ;; esac\n"   # a name with a newline: the split is not an entry
        "  typ=${rest%%|*}; rest=${rest#*|}\n"
        "  sz=${rest%%|*}; mt=${rest#*|}\n"
        "  n=${name#./}\n"
        "  case \"$n\" in *'|'*|*'\t'*) continue ;; esac\n"
        "  case \"$typ\" in *[Ll]ink*) li=1 ;; *) li=0 ;; esac\n"
        "  if [ \"$li\" = 1 ]; then\n"
        "    rf=$(readlink -f \"$n\" 2>/dev/null) || continue\n"
        "    case \"$rf\" in \"$b\"|\"$b\"/*) ;; *) continue ;; esac\n"
        f"    szmt=$(stat {flag} {shq(fmt2)} \"$rf\" 2>/dev/null) || continue\n"
        "    sz=${szmt%%:*}; mt=${szmt#*:}\n"
        "  fi\n"
        "  case \"$sz\" in ''|*[!0-9]*) continue ;; esac\n"
        "  [ -d \"$n\" ] && ty=d || ty=f\n"
        "  p \"$n|$ty|$sz|$mt|$li\"\n"
        "done\n")
    done = call(host, script, timeout=timeout)
    rows = []
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        if not line.startswith(t + " "):
            continue
        fields = line[len(t) + 1:].split("|")
        if len(fields) != 5:
            continue                            # a name with a newline: skipped, not mis-parsed
        name, ty, sz, mt, li = fields
        if not sz.isdigit():
            continue
        rows.append({"name": name, "path": f"{host}:{folder}/{name}", "directory": ty == "d",
                     "bytes": int(sz), "modified": float(mt), "symlink": li == "1"})
    rows.sort(key=lambda r: (not r["directory"], r["name"].lower()))
    return {"items": rows[:cap], "cut": len(rows) >= cap}


FILE_CAP = 20000                          # the @ completion listing's cap, as the local walks have


def list_files(host: str, path: str, timeout: float = 10, cap: Optional[int] = None) -> list[str]:
    """The files of a remote folder for @ completion: git's own list where there is one, else one find call
    (token-prefixed lines, so login-file noise never comes back as a file name; capped at *cap* + 1 names)."""
    if cap is None:
        cap = FILE_CAP
    try:
        # NUL delimiters preserve names that Git otherwise quotes (tabs, quotes, backslashes), as the local
        # FileIndex does since f483cc0.
        result = run(host, path, ["git", "-c", "core.fsmonitor=false",
                                  "ls-files", "-z", "--cached", "--others", "--exclude-standard"], timeout=timeout)
        if result.returncode == 0:
            return [f for f in result.stdout.decode("utf-8", errors="replace").split("\0") if f][:cap]
    except (RemoteError, subprocess.TimeoutExpired):
        pass
    t = secrets.token_hex(16)
    script = (f"t={t}\n"
              "p() { printf '%s %s\\n' \"$t\" \"$1\"; }\n"
              f"cd -P {shq(path)} 2>/dev/null || exit 0\n"
              f"find . -type f -not -path '*/.*' -not -path '*/node_modules/*' -not -path '*/__pycache__/*' | "
              f"head -n {cap + 1} | "
              "while IFS= read -r n; do p \"${n#./}\"; done\n")
    done = call(host, script, timeout=timeout + 5)
    return [line[len(t) + 1:] for line in done.stdout.decode("utf-8", errors="replace").splitlines()
            if line.startswith(t + " ")][:cap]


def list_folders(host: str, raw: str, timeout: float = 20) -> tuple[list[str], str]:
    """The folder names inside *raw* on the remote (the probe's ~ rules: empty or ~ is $HOME, ~/x is $HOME/x,
    a relative path is under $HOME), and the physical folder listed. One ssh call; the names are NUL-separated,
    so every name comes back exactly. Raises RemoteError with the add path's messages when it cannot."""
    token = secrets.token_hex(16)
    script = (f"t={token}\n"
              f"r={shq(raw)}\n"
              "case \"$r\" in\n"
              "  ''|\"~\") d=$HOME ;;\n"
              "  \"~\"/*) d=$HOME/${r#\\~/} ;;\n"
              "  /*) d=$r ;;\n"
              "  *) d=$HOME/$r ;;\n"
              "esac\n"
              "if [ ! -d \"$d\" ]; then printf '%s missing %s\\n' \"$t\" \"$d\"; exit 0; fi\n"
              "if ! ls \"$d\" >/dev/null 2>&1; then printf '%s unreadable\\n' \"$t\"; exit 0; fi\n"
              "printf '%s ok %s\\n' \"$t\" \"$(cd -P \"$d\" && pwd -P)\"\n"
              "for e in \"$d\"/* \"$d\"/.[!.]* \"$d\"/..?*; do\n"
              "  [ -d \"$e\" ] || continue\n"
              "  printf '%s\\0' \"${e##*/}\"\n"
              "done\n"
              "printf '%s end\\n' \"$t\"\n")
    done = call(host, script, timeout=timeout)
    out = done.stdout
    ok_line = (token + " ok ").encode()
    missing_line = (token + " missing ").encode()
    end_mark = (token + " end\n").encode()   # the names before it are NUL-terminated: no leading newline
    ok_at = out.find(ok_line)
    if ok_at >= 0:
        line_end = out.index(b"\n", ok_at)
        shown = out[ok_at + len(ok_line):line_end].decode("utf-8", "replace")
        end_at = out.rfind(end_mark)
        body = out[line_end + 1:end_at] if end_at > line_end else b""
        names = [n for n in body.decode("utf-8", "replace").split("\0") if n]
        names.sort(key=str.casefold)
        return names, shown
    if missing_line in out:
        raise RemoteError(f"no folder {raw} on {host}")   # the add path's message: what the person wrote
    if (token + " unreadable").encode() in out:
        raise RemoteError(f"folder {raw} on {host} cannot be read")
    raise RemoteError(_trimmed(done.stderr) or f"listing folders on {host} failed")


def read_path(host: str, path: str, limit: int, timeout: Optional[float] = None) -> bytes:
    """The contents of *path* (absolute, on the remote), checked for size before anything is transferred: at most
    *limit* bytes, and only a regular file. Raises RemoteError with a person-readable reason otherwise."""
    t = secrets.token_hex(16)
    script = (f"t={t}\n"
              "p() { printf '%s %s %s\\n' \"$t\" \"$1\" \"$2\"; }\n"
              f"f={shq(path)}\n"
              "[ -f \"$f\" ] || { p missing; exit 0; }\n"
              "s=$(wc -c < \"$f\" | tr -d ' ')\n"
              f"[ \"$s\" -le {limit} ] 2>/dev/null || {{ p big \"$s\"; exit 0; }}\n"
              "p data\n"
              "cat \"$f\"\n"
              "printf '\\n%s end\\n' \"$t\"\n")
    if timeout is None:
        timeout = 30 + limit // 1_000_000
    done = call(host, script, timeout=timeout)
    out = done.stdout
    start_mark = (t + " data \n").encode()        # the status line carries a trailing space from the printf
    end_mark = ("\n" + t + " end\n").encode()
    start = out.find(start_mark)
    end = out.rfind(end_mark)
    if start < 0 or end < 0:
        if (t + " missing").encode() in out:
            raise RemoteError(f"no such file on {host}: {path}")
        if (t + " big ").encode() in out:
            raise RemoteError(f"file too large on {host}: {path}")
        raise RemoteError(_trimmed(done.stderr) or f"reading {path} on {host} failed")
    return out[start + len(start_mark):end]


def resolve_path(host: str, root: str, raw: str, timeout: float = 20) -> tuple[str, str]:
    """The physical absolute path of *raw* (absolute, or relative to the physical *root*) on the remote:
    ("ok", path), ("missing", "") or ("outside", resolved). Symlinks are followed (readlink -f, falling back to
    cd -P for directories)."""
    t = secrets.token_hex(16)
    script = (f"t={t}\n"
              "p() { printf '%s %s %s\\n' \"$t\" \"$1\" \"$2\"; }\n"
              f"b={shq(root)}\n"
              f"r={shq(raw)}\n"
              "case \"$r\" in /*) x=$r ;; *) x=$b/$r ;; esac\n"
              "[ -e \"$x\" ] || [ -L \"$x\" ] || { p missing; exit 0; }\n"
              "rf=$(readlink -f \"$x\" 2>/dev/null)\n"
              "if [ -z \"$rf\" ]; then\n"
              "  if [ -L \"$x\" ]; then p missing; exit 0; fi\n"   # no readlink -f: a final symlink is refused
              "  if [ -d \"$x\" ]; then rf=$(cd -P \"$x\" 2>/dev/null && pwd -P); "   # directories resolve physically
              "    [ -n \"$rf\" ] || { p missing; exit 0; };\n"
              "  else d=$(dirname \"$x\"); pd=$(cd -P \"$d\" 2>/dev/null && pwd -P) || { p missing; exit 0; };\n"
              "    rf=\"$pd/$(basename \"$x\")\";\n"
              "  fi\n"
              "fi\n"
              "[ -n \"$rf\" ] || { p missing; exit 0; }\n"
              "case \"$rf\" in \"$b\"|\"$b\"/*) p ok \"$rf\" ;; *) p outside \"$rf\" ;; esac\n")
    done = call(host, script, timeout=timeout)
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        if line.startswith(t + " "):
            key, _, value = line[len(t) + 1:].partition(" ")
            return key, value
    raise RemoteError(f"resolving {raw} on {host} failed")


_remote_which: dict[str, str] = {}   # host:program -> absolute path as the login shell finds it


def which(host: str, name: str) -> str:
    """The absolute path of *name* as the remote's login shell finds it ("" when missing); cached per host. Only
    answers from a command that ran are cached: a RemoteError is a transient failure, asked again next time. The
    answer is token-prefixed, so login-file noise is never mistaken for a path."""
    assert re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]*", name), name
    key = f"{host}:{name}"
    if key in _remote_which:
        return _remote_which[key]
    info = known_host(host)
    result = info.get(name) if info else None
    if result is None:
        token = secrets.token_hex(16)
        script = ("if command -v bash >/dev/null 2>&1; then L=bash; else L=sh; fi\n"
                  f"\"$L\" -lc 'printf \"%s %s\\n\" \"{token}\" \"$(command -v {name})\"'\n")
        try:
            done = call(host, script, timeout=10)
        except RemoteError:
            return ""                             # not cached: the next caller asks again
        result = ""
        if done.returncode == 0:
            for line in done.stdout.decode("utf-8", "replace").splitlines():
                if line.startswith(token + " "):
                    result = line[len(token) + 1:]
                    break
        else:
            return ""                             # the login shell failed: ask again next time
    _remote_which[key] = result
    return result


def resolve_roots(host: str, workdir: str, raw: str, roots: list[str], timeout: float = 20) -> tuple[str, str]:
    """resolve_path against several allowed roots: *raw* relative to *workdir* (or absolute), resolved physically
    and checked against every root (the remote workdir, the remote session directory, /tmp — what reply links may
    point at). Each root is resolved with cd -P first, so /tmp matches /private/tmp and a $HOME behind a symlink
    matches its physical self; roots that do not exist are left as written. ("ok", path) / ("missing", "") /
    ("outside", "")."""
    t = secrets.token_hex(16)
    resolved = ""
    for i, r in enumerate(roots):
        resolved += (f"b{i}=$(cd -P {shq(r)} 2>/dev/null && pwd -P); [ -n \"$b{i}\" ] || b{i}={shq(r)}\n")
    allowed = "|".join(f"\"$b{i}\"|\"$b{i}\"/*" for i in range(len(roots)))
    script = (f"t={t}\n"
              "p() { printf '%s %s %s\\n' \"$t\" \"$1\" \"$2\"; }\n"
              f"w={shq(workdir)}\n"
              f"r={shq(raw)}\n"
              "case \"$r\" in /*) x=$r ;; *) x=$w/$r ;; esac\n"
              + resolved +
              "[ -e \"$x\" ] || [ -L \"$x\" ] || { p missing; exit 0; }\n"
              "rf=$(readlink -f \"$x\" 2>/dev/null) || rf=$(cd -P \"$x\" 2>/dev/null && pwd -P)\n"
              "[ -n \"$rf\" ] || { p missing; exit 0; }\n"
              "[ -f \"$rf\" ] || { p missing; exit 0; }\n"
              f"case \"$rf\" in {allowed}) p ok \"$rf\" ;; *) p outside ;; esac\n")
    done = call(host, script, timeout=timeout)
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        if line.startswith(t + " "):
            key, _, value = line[len(t) + 1:].partition(" ")
            return key, value
    raise RemoteError(f"resolving {raw} on {host} failed")


def file_size(host: str, path: str, timeout: float = 20) -> int:
    """The size in bytes of a regular file on the remote (checked there, before anything is transferred);
    raises RemoteError when it is not one."""
    t = secrets.token_hex(16)
    script = (f"t={t}\n"
              "p() { printf '%s %s %s\\n' \"$t\" \"$1\" \"$2\"; }\n"
              f"f={shq(path)}\n"
              "[ -f \"$f\" ] || { p missing; exit 0; }\n"
              "p size \"$(wc -c < \"$f\" | tr -d ' ')\"\n")
    done = call(host, script, timeout=timeout)
    for line in done.stdout.decode("utf-8", "replace").splitlines():
        if line.startswith(t + " size "):
            return int(line.split()[2])
        if line.startswith(t + " missing"):
            break
    raise RemoteError(f"no such file on {host}: {path}")


def _rel_ok(rel: str) -> bool:
    """A path for Freehand's own files under the remote $HOME: safe characters, no .. component."""
    return bool(_HOME_REL_RE.fullmatch(rel)) and ".." not in rel.split("/")


def run_fixed(host: str, command: str, *, stdin_data: bytes = b"", stdin_file: Any = None,
              timeout: float = 30) -> subprocess.CompletedProcess:
    """One ssh with fixed(*command*) on the command line; *stdin_data* (or the contents of *stdin_file*, streamed)
    becomes the remote script's stdin. Raises RemoteError when ssh fails or the command does not finish in time."""
    try:
        proc = subprocess.Popen(ssh_argv(host) + [fixed(command)],
                                stdin=stdin_file if stdin_file is not None else subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    except FileNotFoundError:
        raise RemoteError("ssh is not installed or not on PATH") from None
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
        raise _ssh_failed(err, host)
    return subprocess.CompletedProcess([command], proc.returncode, stdout=out, stderr=err)


def read_file(host: str, rel: str, limit: int) -> Optional[bytes]:
    """A Freehand file under the remote $HOME (*rel* like .cache/freehand/sessions/<id>/transcript.json), at most
    *limit* bytes; None when it is not there."""
    if not _rel_ok(rel):
        raise ValueError(f"not a safe remote path: {rel}")
    try:
        proc = subprocess.Popen(ssh_argv(host) + [fixed(f"cat \"$HOME\"/{rel} 2>/dev/null")],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                start_new_session=True)
    except FileNotFoundError:
        raise RemoteError("ssh is not installed or not on PATH") from None
    threading.Thread(target=_kill_after, args=(proc, 30.0), daemon=True).start()
    assert proc.stdout is not None
    data = proc.stdout.read(limit + 1)
    if len(data) > limit:
        try:
            proc.terminate()                     # only the first *limit* bytes are needed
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


def _write_script(rel: str) -> str:
    """The fixed script that replaces a Freehand file under the remote $HOME atomically (0600, directories 0700)."""
    d = rel.rsplit("/", 1)[0] if "/" in rel else ""
    return (f"umask 077 && mkdir -p \"$HOME\"/{d} && cat > \"$HOME\"/{rel}.tmp && "
            f"mv -f \"$HOME\"/{rel}.tmp \"$HOME\"/{rel} && cksum < \"$HOME\"/{rel} | tr \" \" :")


def write_file(host: str, rel: str, data: bytes) -> str:
    """Write a Freehand file under the remote $HOME atomically (tmp + mv, mode 0600, directories 0700) and return
    its cksum string (the form Command's end marker reports). Raises RemoteError when the write fails."""
    if not _rel_ok(rel):
        raise ValueError(f"not a safe remote path: {rel}")
    done = run_fixed(host, _write_script(rel), stdin_data=data, timeout=120)
    if done.returncode != 0:
        raise RemoteError(_trimmed(done.stderr) or f"writing {rel} on {host} failed")
    return done.stdout.decode("utf-8", "replace").strip()


def upload_file(host: str, rel: str, path: Path, size: int) -> None:
    """Stream *path* (Freehand's own file, *size* bytes) to the remote $HOME the way write_file replaces files.
    The file is ssh's stdin, never held in memory; the timeout grows with its size (120 s plus 1 s per MB)."""
    if not _rel_ok(rel):
        raise ValueError(f"not a safe remote path: {rel}")
    with open(path, "rb") as f:
        done = run_fixed(host, _write_script(rel), stdin_file=f, timeout=120 + max(0, size // 1_000_000))
    if done.returncode != 0:
        raise RemoteError(_trimmed(done.stderr) or f"writing {rel} on {host} failed")


def _kill_after(proc: subprocess.Popen, seconds: float) -> None:
    time.sleep(seconds)
    try:
        proc.kill()
    except OSError:
        pass


def _framed(host: str, script: str, timeout: float = 20) -> list[tuple[str, bytes]]:
    """Run *script* (which prints `TOKEN F <path>` / content / `TOKEN E` frames) and parse its frames."""
    token = secrets.token_hex(16)
    done = call(host, f"t={token}\n" + script, timeout=timeout)
    entries: list[tuple[str, bytes]] = []
    current: Optional[str] = None
    buf: list[bytes] = []
    for line in done.stdout.split(b"\n"):
        if line.startswith((token + " F ").encode()):
            if current is not None:
                entries.append((current, b"\n".join(buf)))
            current = line[len(token) + 3:].decode("utf-8", "replace")
            buf = []
        elif line == (token + " E").encode():
            if current is not None:
                entries.append((current, b"\n".join(buf)))
                current, buf = None, []
        elif current is not None:
            buf.append(line)
    if current is not None:
        entries.append((current, b"\n".join(buf)))
    return entries


def read_first_of(host: str, dirs: list[str], names: tuple[str, ...], timeout: float = 20,
                  limit: int = 160_001) -> list[tuple[str, bytes]]:
    """In each of *dirs*, the first of *names* that exists, with its contents, in one ssh call. Missing files are
    left out. Each file is read capped at *limit* bytes (4 × the context block's default max_chars + 1): the
    block truncates long files anyway, so no call transfers more than it can show."""
    script = ("p() { printf '%s F %s\\n' \"$t\" \"$1\"; }\n"
              "one() { d=$1; shift; for n in \"$@\"; do if [ -f \"$d/$n\" ]; then p \"$d/$n\"; "
              f"head -c {limit} \"$d/$n\"; "
              "printf '\\n%s E\\n' \"$t\"; return; fi; done; }\n")
    for d in dirs:
        script += f"one {shq(d)} {' '.join(shq(n) for n in names)}\n"
    return _framed(host, script, timeout)


FOLDER_SKIP = ("node_modules", "venv", "env", "virtualenv", "dist", "build", "target", "out",
                "coverage", "vendor", "__pycache__")


def folder_index(host: str, budget: int = 20000, timeout: float = 30) -> list[str]:
    """The host's folder index: every folder under $HOME, breadth-first by depth. One find per depth, each capped
    by what is left of the budget, so one huge branch cannot starve the shallow ones. The prune rules (hidden
    names, Paseo's skip names, any name with a newline) apply at every level: with -mindepth alone, find never
    tests the levels above the requested one, so their prunes would not apply. Symlinks are never followed
    (find's -type d does not traverse them). Depth <= 8. Paths come back relative to $HOME (the caller joins
    them)."""
    prune = " -o ".join(f"-name {shq(n)}" for n in FOLDER_SKIP)
    script = (
        f"t={secrets.token_hex(16)}\n"
        f"left={budget}\n"
        "cd \"$HOME\" || exit 0\n"
        "d=1\n"
        "nl='\n'\n"
        "while [ $d -le 8 ] && [ $left -gt 0 ]; do\n"
        f"  out=$(find . -maxdepth $d \\( -name '.?*' -o {prune} -o -name \"*$nl*\" \\) -prune "
        "-o -type d -print 2>/dev/null | awk -F/ -v d=$d 'NF-1 == d' | head -n $left)\n"
        "  if [ -n \"$out\" ]; then printf '%s\\n' \"$out\"; fi\n"
        "  [ -n \"$out\" ] && left=$((left - $(printf '%s\\n' \"$out\" | wc -l | tr -d ' ')))\n"
        "  d=$((d + 1))\n"
        "done\n")
    done = call(host, script, timeout=timeout)
    return [line[2:] for line in done.stdout.decode("utf-8", "replace").splitlines()
            if line.startswith("./")]


def create_folder(host: str, parent: str, name: str, timeout: float = 20) -> str:
    """Create *name* inside *parent* on the remote (the probe's ~ rules) and return its absolute path.
    Raises RemoteError with the create path's messages."""
    token = secrets.token_hex(16)
    script = (f"t={token}\n"
              f"p={shq(parent)}\n"
              f"n={shq(name)}\n"
              "case \"$p\" in\n"
              "  ''|\"~\") d=$HOME ;;\n"
              "  \"~\"/*) d=$HOME/${p#\\~/} ;;\n"
              "  /*) d=$p ;;\n"
              "  *) d=$HOME/$p ;;\n"
              "esac\n"
              "if [ ! -d \"$d\" ]; then printf '%s missing-parent %s\\n' \"$t\" \"$d\"; exit 0; fi\n"
              "if [ -e \"$d/$n\" ]; then printf '%s exists %s\\n' \"$t\" \"$d/$n\"; exit 0; fi\n"
              "if ! mkdir \"$d/$n\" 2>/dev/null; then err=$(mkdir \"$d/$n\" 2>&1 | head -c 200); "
              "printf '%s failed %s\\n' \"$t\" \"$err\"; exit 0; fi\n"
              "printf '%s ok %s\\n' \"$t\" \"$(cd -P \"$d/$n\" && pwd -P)\"\n")
    done = call(host, script, timeout=timeout)
    out = done.stdout.decode("utf-8", "replace")
    for line in out.splitlines():
        if line.startswith(token + " ok "):
            return line[len(token) + 4:]
        if line.startswith(token + " missing-parent "):
            raise RemoteError(f"{parent} does not exist.")
        if line.startswith(token + " exists "):
            raise RemoteError(f"{line[len(token) + 8:]} already exists.")
        if line.startswith(token + " failed "):
            raise RemoteError(f"{parent}/{name} cannot be created: {line[len(token) + 8:].strip() or 'mkdir failed'}.")
    raise RemoteError(_trimmed(done.stderr) or f"creating {parent}/{name} on {host} failed")


def list_skills(host: str, dirs: list[str], limit: int = 8000, timeout: float = 20) -> list[tuple[str, bytes]]:
    """Every SKILL.md one level under each of *dirs*, its first *limit* bytes: the project's skills, one ssh call."""
    script = ("p() { printf '%s F %s\\n' \"$t\" \"$1\"; }\n"
              "s1() { for f in \"$1\"/*/SKILL.md; do [ -f \"$f\" ] || continue; p \"$f\"; "
              f"head -c {limit} \"$f\"; printf '\\n%s E\\n' \"$t\"; done; }}\n")
    for d in dirs:
        script += f"s1 {shq(d)}\n"
    return _framed(host, script, timeout)


# ----------------------------------------------------------------------------------------------------------------- #
_SCRIPT = (
    "f() {\n"
    "  exec 2>&1 3<&0\n"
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
    # `nohup … &` jobs survive, as they do locally.
    "  ( cat <&3 >/dev/null\n"
    # kill -s KILL, the POSIX form: dash's kill rejects `kill -KILL -- -<g>`, and /bin/sh is dash on
    # Debian and Ubuntu, where the watchdog would then fail to kill anything
    "    if [ -n \"$g\" ]; then kill -s KILL -- \"-$g\"; else pkill -KILL -P \"$p\"; kill -KILL \"$p\"; fi\n"
    "  ) 2>/dev/null &\n"
    "  w=$!\n"
    "  wait \"$p\"; rc=$?\n"
    "  kill \"$w\" 2>/dev/null\n"
    "  s=; [ -n \"$5\" ] && s=$(cksum 2>/dev/null < \"$5\" | tr ' ' :)\n"
    "  printf '\\n%s %s %s\\n' \"$3\" \"$rc\" \"${s:--}\"\n"
    "}\n"
)


class Command:
    """One bash command on the remote. The call ends at its random end marker (never at stdout EOF, which a
    background job can keep open); the marker's leading \\n is stripped exactly, so output that did not end with a
    newline keeps none. wait() returns the marker's exit code, or ssh's own return code when stdout ended without
    a marker; kill() closes stdin (the remote watchdog kills the process group) and stops the local ssh."""

    def __init__(self, host: str, workdir: str, command: str, sink: Callable[[bytes], Any], shell: str = "sh",
                 env: Optional[dict[str, str]] = None, mirror: Optional[str] = None) -> None:
        self.host = host
        self.workdir = str(workdir)
        self.command = command
        self.sink = sink
        self.shell = shell or "sh"
        self.env = dict(env or {})
        self.mirror = mirror
        self.token = secrets.token_hex(16)
        self._marker_bytes = ("\n" + self.token + " ").encode()
        self._marker = threading.Event()
        self._flush = threading.Event()          # wait() asked the reader to flush what it holds
        self._pipes_closed = False
        self._pipe_lock = threading.Lock()       # guards the closed flag, the closing, and every wake write
        self._rc: Optional[int] = None
        self._sum: Optional[str] = None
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
                f"{shq(self.mirror or '')}\n")

    @property
    def returncode(self) -> Optional[int]:
        """The local ssh process's exit code (None while it runs): control.py reads it the way it reads Popen's."""
        return self._proc.returncode

    @property
    def remote_sum(self) -> Optional[str]:
        """The mirror transcript's remote cksum from the end marker, or None (no mirror, no marker)."""
        return self._sum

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
