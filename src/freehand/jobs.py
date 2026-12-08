"""The person's background `!` commands in a session: file-backed logs, live tails, and process-group teardown."""
from __future__ import annotations

from dataclasses import dataclass, field
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

from freehand import inputs, tui

_JOB_LOG_RE = re.compile(r"^job-(\d+)-")


def read_output(log_path: Path, max_chars: int = 40000, *, persistent: bool = True) -> str:
    """Read a job's bounded log snapshot and middle-truncate to *max_chars*."""
    return inputs.read_truncated(log_path, max_chars, str(log_path) if persistent else None)


def live_tail(log_path: Path, limit: int = 200_000) -> str:
    """The latest output written to *log_path*, bounded to *limit* bytes on actively growing files."""
    try:
        size = os.path.getsize(log_path)
        if size <= 0:
            return ""
        start = max(0, size - limit)
        with open(log_path, "rb") as f:
            f.seek(start)
            chunk = f.read(size - start)
    except OSError:
        return ""
    return inputs.shown_so_far([chunk], limit=limit) if chunk else ""


@dataclass(eq=False)
class Job:
    command: str
    share: bool
    proc: subprocess.Popen[bytes]
    log_path: Path
    started_at: float
    persistent_log: bool = False
    id: int = 0
    backgrounded: bool = False
    stopped: bool = False
    group_alive: bool = True
    ended_at: float | None = None
    exit_code: int | None = None
    done: threading.Event = field(default_factory=threading.Event)

    @property
    def running(self) -> bool:
        return self.exit_code is None

    def elapsed(self, now: float | None = None) -> float:
        end = self.ended_at if self.ended_at is not None else (time.time() if now is None else now)
        return max(0.0, end - self.started_at)

    def status_text(self) -> str:
        took = tui.duration(self.elapsed())
        if self.exit_code is None:
            return f"running · {took}"
        if self.stopped:
            return f"stopped · {took}"
        return f"exit {self.exit_code} · {took}"


class JobManager:
    """Tracks `!` commands for one open session so foreground runs can detach cleanly via Ctrl+B."""

    def __init__(self, session_dir: Path, cwd: Path,
                 on_done: Callable[[Job], None] | None = None) -> None:
        self.log_dir = session_dir / "log" / "jobs"
        self.cwd = cwd
        self._on_done = on_done
        self._lock = threading.Lock()
        self._jobs: dict[int, Job] = {}
        self._active: set[Job] = set()
        self._temp_logs: set[Path] = set()
        self._next_id = self._seed_next_id()
        self._closed = False

    def _seed_next_id(self) -> int:
        highest = 0
        if self.log_dir.is_dir():
            for p in self.log_dir.iterdir():
                m = _JOB_LOG_RE.match(p.name)
                if m:
                    highest = max(highest, int(m.group(1)))
        return highest + 1

    def _alloc_log(self, *, share: bool, jid: int) -> tuple[int, Path, bool]:
        # Local (`!!` / `!!&`) output stays in private 0600 system temp files and is removed when the session closes.
        if not share:
            fd, raw = tempfile.mkstemp(prefix="freehand-local-", suffix=".log")
            path = Path(raw)
            with self._lock:
                self._temp_logs.add(path)
            return fd, path, False
        self.log_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        prefix = f"job-{jid:03d}-" if jid else "fg-"
        fd, raw = tempfile.mkstemp(prefix=prefix, suffix=".log", dir=str(self.log_dir))
        path = Path(raw)
        if not jid:
            with self._lock:
                self._temp_logs.add(path)
        return fd, path, bool(jid)

    def start(self, command: str, *, share: bool, background: bool = False,
              cwd: Path | None = None) -> Job:
        workdir = cwd if cwd is not None else self.cwd
        workdir.mkdir(parents=True, exist_ok=True)
        with self._lock:
            jid = self._next_id if background else 0
            if background:
                self._next_id += 1
        fd, log_path, persistent = self._alloc_log(share=share, jid=jid)
        shell = shutil.which("bash") or shutil.which("sh") or "bash"
        try:
            # Redirect to a file rather than a pipe so detached grandchildren cannot hold stdout EOF open.
            with os.fdopen(fd, "wb") as wf:
                proc = subprocess.Popen([shell, "-lc", command], cwd=workdir, stdout=wf,
                                        stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                        start_new_session=True)
        except BaseException:
            self._remove_temp(log_path)
            raise
        job = Job(command=command, share=share, proc=proc, log_path=log_path,
                  started_at=time.time(), persistent_log=persistent, id=jid, backgrounded=background)
        with self._lock:
            if self._closed:
                job.stopped = True
            else:
                self._active.add(job)
                if jid:
                    self._jobs[jid] = job
        if job.stopped:
            inputs.stop_shell(proc)
            job.exit_code = proc.returncode
            job.ended_at = time.time()
            job.done.set()
            self._remove_temp(log_path)
            return job
        threading.Thread(target=self._watch, args=(job,), name="freehand-shell", daemon=True).start()
        return job

    def _remove_temp(self, path: Path) -> None:
        with self._lock:
            self._temp_logs.discard(path)
        path.unlink(missing_ok=True)

    def _watch(self, job: Job) -> None:
        rc = job.proc.wait()
        now = time.time()
        with self._lock:
            job.exit_code = rc
            job.ended_at = now
            self._active.discard(job)
            try:
                os.killpg(job.proc.pid, 0)
            except ProcessLookupError:
                job.group_alive = False
            except PermissionError:
                pass
            job.done.set()
            notify = job.backgrounded and not job.stopped and not self._closed
            cb = self._on_done
        if notify and cb is not None:
            cb(job)

    def detach(self, job: Job) -> bool:
        """Promote a running foreground command to a numbered background job. False if it already exited."""
        with self._lock:
            if self._closed or job.exit_code is not None or job.stopped:
                return False
            if not job.id:
                job.id = self._next_id
                self._next_id += 1
                if job.share:
                    self._temp_logs.discard(job.log_path)
                    fd, raw = tempfile.mkstemp(prefix=f"job-{job.id:03d}-", suffix=".log", dir=str(self.log_dir))
                    os.close(fd)
                    target = Path(raw)
                    try:
                        os.replace(job.log_path, target)
                        job.log_path = target
                        job.persistent_log = True
                    except OSError:
                        target.unlink(missing_ok=True)
                        job.persistent_log = True
                self._jobs[job.id] = job
            job.backgrounded = True
            return True

    def finish_foreground(self, job: Job) -> None:
        """Discard the temporary log of a foreground command that was never detached."""
        if not job.backgrounded and not job.persistent_log:
            self._remove_temp(job.log_path)

    def abort(self, job: Job) -> None:
        """Stop a foreground command on Esc without listing it under /jobs."""
        with self._lock:
            already = job.stopped
            job.stopped = True
            self._active.discard(job)
        if not already:
            inputs.stop_shell(job.proc)
        with self._lock:
            job.group_alive = False
        job.done.wait(3.0)
        if not job.backgrounded and not job.persistent_log:
            self._remove_temp(job.log_path)

    def get(self, job_id: int) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def list(self) -> list[Job]:
        with self._lock:
            return [self._jobs[k] for k in sorted(self._jobs)]

    def _group_alive(self, job: Job) -> bool:
        if not job.group_alive:
            return False
        if job.exit_code is None:
            return True
        try:
            os.killpg(job.proc.pid, 0)
            return True
        except ProcessLookupError:
            job.group_alive = False
            return False
        except PermissionError:
            return True

    def stop(self, job_id: int) -> str:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return "not_found"
            if job.stopped or not self._group_alive(job):
                return "already_done"
            job.stopped = True
            self._active.discard(job)
        inputs.stop_shell(job.proc)
        with self._lock:
            job.group_alive = False
        job.done.wait(3.0)
        return "stopped"

    def stop_all(self) -> int:
        with self._lock:
            candidates = list({*self._active, *(j for j in self._jobs.values() if not j.stopped)})
            running = [j for j in candidates if not j.stopped and self._group_alive(j)]
            for j in running:
                j.stopped = True
                self._active.discard(j)
        for j in running:
            inputs.stop_shell(j.proc)
            with self._lock:
                j.group_alive = False
            j.done.wait(3.0)
        return len(running)

    def close(self) -> None:
        with self._lock:
            self._closed = True
        self.stop_all()
        with self._lock:
            temps = list(self._temp_logs)
            self._temp_logs.clear()
        for path in temps:
            path.unlink(missing_ok=True)
