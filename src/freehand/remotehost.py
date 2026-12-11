from __future__ import annotations

import secrets
import subprocess
from typing import Any, Optional

from freehand.runtime.remote import RemoteError, parse, shq, ssh_argv, trimmed, ssh_failed

_login_paths: dict[str, str] = {}     # login PATH per host, for run() (fetched once, by probe when it ran first)

_probes: dict[str, dict[str, str]] = {}   # the last probe result per host, for git_root and the context block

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

def known_host(host: str) -> dict[str, str]:
    """The last probe result for *host* ({} when it was never probed in this process)."""
    return dict(_probes.get(host) or {})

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
        raise ssh_failed(err, host)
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
            raise RemoteError(trimmed(done.stderr) or f"probe of {host} failed")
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
        raise ssh_failed(err, host)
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
    raise RemoteError(f"could not read the login PATH on {host}" + (trimmed(done.stderr) and
                                                                    f": {trimmed(done.stderr)}"))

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

def list_skills(host: str, dirs: list[str], limit: int = 8000, timeout: float = 20) -> list[tuple[str, bytes]]:
    """Every SKILL.md one level under each of *dirs*, its first *limit* bytes: the project's skills, one ssh call."""
    script = ("p() { printf '%s F %s\\n' \"$t\" \"$1\"; }\n"
              "s1() { for f in \"$1\"/*/SKILL.md; do [ -f \"$f\" ] || continue; p \"$f\"; "
              f"head -c {limit} \"$f\"; printf '\\n%s E\\n' \"$t\"; done; }}\n")
    for d in dirs:
        script += f"s1 {shq(d)}\n"
    return _framed(host, script, timeout)
