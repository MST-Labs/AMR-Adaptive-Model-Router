"""Background delegation jobs for the AMR MCP server.

Why: Claude Desktop stops waiting for a tool call after roughly two minutes (observed 2026-12-04:
the chat gave up at about 140 s while an Opus delegation finished successfully after 188 s).
A delegation therefore runs in its own process; the chat starts it and then asks for the result.

Job state lives on disk (state\\jobs\\<task_id>.json) because Desktop runs more than one MCP server
process. The task text is removed as soon as the job finishes; the result is deleted after
delegate_result_ttl_h hours.

Life cycle: queued -> running -> done | failed | cancelled | waiting_for_reset -> queued.
At most max_concurrent_jobs run at once. pump() starts due jobs; it runs when a job is created or
finishes and whenever the dashboard, amr_result or `amr jobs` look at the queue. A job that hit a usage
limit resumes by itself only if auto_resume was chosen; otherwise you resume it.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import router  # noqa: E402

# Delegated units are text only: no tools, no MCP servers, no transcript saved by Claude Code.
WORKER_ARGS = ["--tools", "", "--strict-mcp-config", "--no-session-persistence"]
ID_RE = re.compile(r"^t-[0-9a-f]{6,32}$")
HEARTBEAT_S = 5
STALE_S = 90
PENDING = ("queued", "running", "waiting_for_reset")
LOCK_STALE_S = 30


def jobs_dir() -> Path:
    d = router.STATE_DIR / "jobs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def path_for(task_id: str) -> Path:
    if not isinstance(task_id, str) or not ID_RE.match(task_id):
        raise ValueError("invalid task_id")
    return jobs_dir() / f"{task_id}.json"


def read(task_id: str | Path) -> dict | None:
    if isinstance(task_id, Path):
        task_id = task_id.name[:-5] if task_id.suffix == ".json" else ""
    path = path_for(task_id)
    for _ in range(5):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (PermissionError, ValueError):  # being replaced right now
            time.sleep(0.05)
    return None


def write(path: Path, job: dict):
    base = os.path.realpath(str(jobs_dir()))
    candidate = os.path.realpath(str(path))
    try:
        if os.path.commonpath((base, candidate)) != base:
            raise ValueError("job path outside jobs directory")
    except ValueError:
        raise ValueError("job path outside jobs directory")
    if os.path.dirname(candidate) != base:
        raise ValueError("job path outside jobs directory")
    path = Path(candidate)
    if not ID_RE.match(path.stem):
        raise ValueError("invalid job file")
    tmp = Path(os.path.join(base, f"{path.stem}.{os.getpid()}.{threading.get_ident()}.tmp"))
    tmp.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
    for _ in range(40):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            time.sleep(0.05)
    os.replace(tmp, path)


def current(task_id: str) -> dict | None:
    """The job as it stands now; a running job whose runner stopped reporting is marked failed."""
    path = path_for(task_id)
    job = read(path)
    if job and job.get("status") == "running" and time.time() - job.get("heartbeat", 0) > STALE_S:
        job.update(status="failed", reason="the background runner stopped before finishing (for example, "
                                           "Claude Desktop or the PC was closed)", finished=time.time())
        job.pop("task", None)
        write(path, job)
    return job


def purge(ttl_hours: float) -> int:
    """Delete finished jobs and leftovers older than the TTL. A job waiting for a reset is kept until
    the TTL after its reset time."""
    n = 0
    cutoff = time.time() - ttl_hours * 3600
    for f in list(jobs_dir().glob("*.json")) + list(jobs_dir().glob("*.tmp")) + list(jobs_dir().glob("*.cancel")):
        try:
            if f.stat().st_mtime >= cutoff:
                continue
            job = read(f) if f.suffix == ".json" else None
            if job and job.get("status") == "waiting_for_reset" and (job.get("resume_at") or 0) > cutoff:
                continue
            f.unlink()
            n += 1
        except OSError:
            pass
    return n


def all_jobs() -> list[dict]:
    found = (current(f.stem) for f in jobs_dir().glob("t-*.json") if ID_RE.match(f.stem))
    return sorted((j for j in found if j), key=lambda j: j.get("created", 0))


def public(job: dict) -> dict:
    """A job without its request text."""
    c, sel = job.get("classification") or {}, job.get("selection") or {}
    out = {k: v for k, v in job.items() if k not in ("task", "task_hash", "classification", "selection", "has_task")}
    out.update(model=job.get("model_alias") or sel.get("selected"), difficulty=c.get("score"),
               category=c.get("category"), has_task="task" in job)
    return out


def listing() -> list[dict]:
    return [public(j) for j in reversed(all_jobs())]


def find_duplicate(task_hash: str) -> dict | None:
    """An identical task for the same model that is pending or has succeeded: never pay for it twice."""
    for job in all_jobs():
        if job.get("task_hash") == task_hash and job.get("status") in PENDING + ("done",):
            return job
    return None


def create(task: str, c: dict, sel: dict, surface: str, task_id: str | None, essential: bool = False,
           auto_resume: bool = False) -> tuple[dict, bool]:
    """Register a queued job. Returns (job, created); created is False when an existing job is reused."""
    h = router.private_hash(task + "|" + str(sel.get("selected")))
    dup = find_duplicate(h)
    if dup:
        return dup, False
    if not (task_id and ID_RE.match(task_id)) or path_for(task_id).exists():
        task_id = router.new_task_id("job", surface, h)
    job = {"task_id": task_id, "status": "queued", "created": time.time(), "heartbeat": time.time(),
           "surface": surface, "task_hash": h, "task": task, "essential": essential, "auto_resume": auto_resume,
           "classification": {k: v for k, v in c.items() if k not in ("objective", "evidence")},  # no request words
           "selection": sel}
    write(path_for(task_id), job)
    return job, True


class _Lock:
    """One pump at a time across processes."""

    def __enter__(self):
        self.path = jobs_dir() / "pump.lock"
        self.held = False
        for _ in range(100):
            try:
                os.close(os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                self.held = True
                break
            except OSError:
                try:
                    if time.time() - self.path.stat().st_mtime > LOCK_STALE_S:
                        self.path.unlink()
                except OSError:
                    pass
                time.sleep(0.05)
        return self.held

    def __exit__(self, *exc):
        if self.held:
            try:
                self.path.unlink()
            except OSError:
                pass


def pump() -> list[str]:
    """Re-queue due auto-resume jobs and start queued ones up to the concurrency limit."""
    if router.PAUSE_FLAG.exists():
        return []
    limit = max(1, int(router.load_config().get("max_concurrent_jobs", 1)))
    to_start = []
    with _Lock() as held:
        if not held:
            return []
        jobs = all_jobs()
        for job in jobs:
            if job["status"] == "waiting_for_reset" and job.get("auto_resume") and \
                    job.get("resume_at") and job["resume_at"] <= time.time():
                job.update(status="queued", reason="usage window reset; resumed automatically")
                write(path_for(job["task_id"]), job)
        free = limit - sum(j["status"] == "running" for j in jobs)
        for job in jobs:
            if free <= 0:
                break
            if job["status"] == "queued":
                job.update(status="running", started=time.time(), heartbeat=time.time(), progress={"phase": "starting"})
                write(path_for(job["task_id"]), job)
                to_start.append(job["task_id"])
                free -= 1
    for tid in to_start:
        try:
            spawn(path_for(tid))
        except OSError as e:
            job = read(path_for(tid))
            job.update(status="failed", reason=f"could not start the background runner: {e}", finished=time.time())
            job.pop("task", None)
            write(path_for(tid), job)
    return to_start


def cancel_flag(task_id: str) -> Path:
    return path_for(task_id).with_suffix(".cancel")


def cancel(task_id: str) -> dict | None:
    """Cancel a pending job. A running one is stopped by its runner, which also ends the Claude process."""
    path = path_for(task_id)
    with _Lock():
        job = current(task_id)
        if not job or job.get("status") not in PENDING:
            return job
        if job["status"] == "running":
            cancel_flag(task_id).write_text("cancel", encoding="utf-8")
            return {**job, "status": "cancelling"}
        job.update(status="cancelled", reason="cancelled by you before it ran", finished=time.time())
        job.pop("task", None)
        write(path, job)
    return job


def resume(task_id: str) -> dict | None:
    """Queue a job that is waiting for a usage reset. The usage gate is checked again when it runs."""
    path = path_for(task_id)
    with _Lock():
        job = current(task_id)
        if not job or job.get("status") != "waiting_for_reset":
            return job
        job.update(status="queued", reason="resumed by you")
        write(path, job)
    pump()
    return current(task_id)


def spawn(path: Path):
    """Start the runner as a separate process that never touches the server's stdin/stdout."""
    cmd = [sys.executable, str(Path(__file__).resolve()), str(path)]
    kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    if os.name == "nt":
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
        try:  # try to survive the parent app closing; not every Windows job object allows this
            subprocess.Popen(cmd, creationflags=flags | 0x01000000, **kw)
            return
        except OSError:
            subprocess.Popen(cmd, creationflags=flags, **kw)
            return
    subprocess.Popen(cmd, start_new_session=True, **kw)


def run_job(path: Path):
    job = read(path)
    if not job or job.get("status") != "running" or "task" not in job:
        return
    stop = threading.Event()
    lock = threading.Lock()
    flag = path.with_suffix(".cancel")

    def beat():
        while not stop.wait(HEARTBEAT_S):
            with lock:
                if not stop.is_set():
                    job["heartbeat"] = time.time()
                    write(path, job)

    def progress(update: dict):
        with lock:
            job.update(progress=update, heartbeat=time.time())
            write(path, job)

    t = threading.Thread(target=beat, daemon=True)
    t.start()
    keep_task = False
    try:
        cfg, reg = router.load_config(), router.load_registry()
        c, sel = job["classification"], job["selection"]
        out = router.execute(router.INTERNAL_MARKER + "\n" + job["task"], c, sel, cfg, reg, str(router.workspace()),
                             mode=("console" if job["surface"] == "console" else f"mcp_delegate_{job['surface']}"),
                             task_id=job["task_id"], timeout=int(cfg.get("delegate_timeout_s", 600)),
                             extra_args=WORKER_ARGS, essential=job.get("essential", False),
                             should_cancel=flag.exists, on_progress=progress)
        verified = out["actual_model"]
        if not verified:
            state = "Execution unverified"
        elif out["model"] != sel.get("selected") or router.modelwatch.family(verified) != out["model"]:
            state = f"Fallback activated (selected {sel.get('selected_label')}), verified"
        else:
            state = "Delegated execution verified"
        label = out["label"]
        if out["status"] == "done":
            status = "done"
        elif out.get("last_result") == "cancelled" or out["status"] == "cancelled":
            status = "cancelled"
        elif out.get("resume_at") and (out["status"] == "blocked_usage" or out.get("last_result") == "rate_limited"):
            status, keep_task = "waiting_for_reset", True
        else:
            status = "failed"
        result = {"status": status, "outcome": out["status"],
                  "result": out["text"] if status == "done" else None, "verified_model": verified,
                  "model_alias": out["model"], "difficulty": c["score"], "latency_ms": out["latency_ms"],
                  "attempts": out["attempts"], "escalations": out["escalations"],
                  "reason": out["reason"] or (out["text"] if status != "done" else ""),
                  "resume_at": out.get("resume_at"),
                  "indicator": (f"AMR | {label} | Difficulty {c['score']}/100 | {state}" if status == "done" else
                                f"AMR | {label} | Difficulty {c['score']}/100 | Failed" if out["attempts"] else
                                f"AMR | no model was run | Difficulty {c['score']}/100 | Failed")}
    except Exception as e:  # record the failure instead of vanishing
        result = {"status": "failed", "reason": f"{type(e).__name__}: {e}"}
    finally:
        stop.set()
    with lock:
        job.update(result, progress=None, finished=time.time())
        if not keep_task:
            job.pop("task", None)  # the request text is not kept once the job is over
        write(path, job)
    try:
        flag.unlink()
    except OSError:
        pass
    pump()


def wait(task_id: str, seconds: float, step: float = 1.0) -> dict | None:
    end = time.time() + seconds
    while True:
        job = current(task_id)
        if not job or job.get("status") not in ("queued", "running") or time.time() >= end:
            return job
        time.sleep(min(step, max(0.05, end - time.time())))


if __name__ == "__main__":
    if len(sys.argv) == 2:
        run_job(Path(sys.argv[1]))
