"""Fake ssh for tests: parses options like ssh does, then runs the remote command locally, the way sshd runs it."""
import json
import os
import subprocess
import sys
import threading
import time

args = sys.argv[1:]
SKIP = {"-T", "-t", "-tt", "-x", "-N", "-q", "-v"}
WITH_VALUE = {"-o", "-p", "-i", "-l", "-F", "-J", "-S", "-O"}
i = 0
while i < len(args):
    a = args[i]
    if a == "--":
        i += 1
        break
    if a in SKIP:
        i += 1
        continue
    if a in WITH_VALUE:
        i += 2
        continue
    if a.startswith("-o") and len(a) > 2:
        i += 1
        continue
    sys.stderr.write(f"fake ssh: unexpected argument {a}\n")
    sys.exit(255)
if i >= len(args):
    sys.stderr.write("ssh: missing host\n")
    sys.exit(255)
host = args[i]
command = " ".join(args[i + 1:])
if host == "unreachable":
    sys.stderr.write("ssh: connect to host unreachable port 22: Connection refused\n")
    sys.exit(255)
if host == "unreachable-slow":                     # an unreachable host that does not answer for a while
    time.sleep(12)
    sys.stderr.write("ssh: connect to host unreachable port 22: Connection refused\n")
    sys.exit(255)
delay = float(os.environ.get("FAKE_SSH_DELAY") or 0)
if delay > 0:                                      # the network is slow: nothing reads stdin for a while
    time.sleep(delay)
hold = float(os.environ.get("FAKE_SSH_HOLD") or 0)
if hold > 0 and command == "sh -s":
    # like a ControlMaster master with a background job holding the channel: this client exits, a helper keeps
    # its stdout/stderr open that much longer (only for the streaming runner; fixed scripts close cleanly)
    subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({hold})"],
                     stdin=subprocess.DEVNULL, stdout=sys.stdout, stderr=sys.stderr, start_new_session=True)
noise = os.environ.get("FAKE_SSH_NOISE")
if noise:                                          # what the remote login files print before our script runs
    sys.stdout.write(noise)
    sys.stdout.flush()
home = os.environ["FAKE_SSH_HOME"]
# The remote shell: FAKE_SSH_SH names it (the tests parametrise over /bin/dash, /bin/sh and /bin/bash);
# by default dash, where it exists, the way Debian and Ubuntu have it as /bin/sh. The leading sh of the
# `sh -s` and `sh -c '…'` command lines resolves to that shell, exactly as it would on the host.
remote_sh = os.environ.get("FAKE_SSH_SH") or (os.path.exists("/bin/dash") and "/bin/dash") or "/bin/sh"
asked = command                              # the log keeps what Freehand asked for ("sh -s", "sh -c …")
if command == "sh -s":
    command = remote_sh + " -s"
elif command.startswith("sh -c "):
    command = remote_sh + " -c " + command[len("sh -c "):]
env = dict(os.environ)
env["HOME"] = home
env["SHELL"] = remote_sh
proc = subprocess.Popen([remote_sh, "-c", command], cwd=home, env=env, stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
with open(os.environ["FAKE_SSH_LOG"], "a") as f:
    f.write(json.dumps({"argv": sys.argv, "host": host, "command": asked, "pid": proc.pid}) + "\n")


def stdin_pump():
    """stdin -> the remote command; EOF closes the command's stdin (the remote watchdog kills the group).
    os.read, not the buffered reader: BufferedReader.read(n) on a pipe waits for n bytes or EOF on macOS."""
    try:
        while True:
            data = os.read(sys.stdin.fileno(), 65536)
            if not data:
                break
            proc.stdin.write(data)
            proc.stdin.flush()
    except (OSError, ValueError):
        pass
    try:
        proc.stdin.close()
    except (OSError, ValueError):
        pass


def out_pump(src, dst):
    """the command's output -> this process's, until its pipe closes (a background job may keep it open)."""
    try:
        while True:
            data = os.read(src.fileno(), 65536)
            if not data:
                break
            dst.write(data)
            dst.flush()
    except (OSError, ValueError):
        pass


threads = [threading.Thread(target=stdin_pump, daemon=True),
           threading.Thread(target=out_pump, args=(proc.stdout, sys.stdout.buffer), daemon=True),
           threading.Thread(target=out_pump, args=(proc.stderr, sys.stderr.buffer), daemon=True)]
for t in threads:
    t.start()
code = proc.wait()
for t in threads:                     # the child exited: relay what is left, then exit with its code
    t.join()
sys.exit(code)
