"""Single-host durable worker; run jobs in isolated, cancellable subprocesses."""
import argparse
import fcntl
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from .database import JobStore
from .result_service import verify_outputs
from .settings import Settings

LOG = logging.getLogger(__name__)


class WorkerBusy(Exception):
    pass


@contextmanager
def worker_lock(settings):
    # The child inherits this descriptor: even if the worker crashes, a live
    # child keeps the lock. A second worker cannot recover/claim concurrently.
    with settings.lock.open("a+") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise WorkerBusy("Another worker or orphan solver holds the lock")
        yield lock.fileno()


def heartbeat(settings):
    tmp = settings.data_dir / "worker.heartbeat.tmp"
    tmp.write_text(str(time.time()))
    tmp.replace(settings.data_dir / "worker.heartbeat")


def healthy(settings):
    try:
        return time.time() - float(
            (settings.data_dir / "worker.heartbeat").read_text()) < max(
                15, settings.poll_seconds * 4)
    except (OSError, ValueError):
        return False


def stop_process(proc):
    if proc.poll() is not None: return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait()


def execute(store, job, lock_fd, stop):
    settings = store.settings
    id = job["id"]
    work = settings.runs / id
    staging = work / "staging"
    proc = None
    status, error = "failed", "Execution failed"
    try:
        work.mkdir(exist_ok=False)
        cfg = work / "config.json"
        cfg.write_text(json.dumps(job["config"], indent=2))
        staging.mkdir()
        env = os.environ.copy()
        env.update({
            k: "1"
            for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS",
                      "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS")
        })
        start = time.monotonic()
        with (work / "execution.log").open("wb") as log:
            proc = subprocess.Popen([
                sys.executable, "-m", "warehouse_optimizer", "--config",
                str(cfg), "--output",
                str(staging)
            ],
                                    stdout=log,
                                    stderr=subprocess.STDOUT,
                                    env=env,
                                    start_new_session=True,
                                    pass_fds=(lock_fd, ))
            while True:
                heartbeat(settings)
                if store.get(id)["cancel_requested"]:
                    stop_process(proc)
                    status, error = "cancelled", None
                    break
                if stop.is_set():
                    stop_process(proc)
                    status, error = "failed", "Worker stopped during execution"
                    break
                if time.monotonic() - start >= settings.job_timeout:
                    stop_process(proc)
                    status, error = "failed", "Job wall-clock timeout exceeded"
                    break
                code = proc.poll()
                if code is not None:
                    if code == 0:
                        verify_outputs(staging, job["config"])
                        # Same filesystem: publish the entire validated result set.
                        staging.rename(work / "results")
                        status, error = "completed", None
                    else:
                        error = f"Optimization subprocess exited with code {code}; see worker execution log"
                    break
                stop.wait(settings.poll_seconds)
    except Exception:
        LOG.exception("Job %s failed", id)
        status, error = "failed", "Execution or output validation failed; see worker log"
    finally:
        if proc is not None: stop_process(proc)
        final = store.finish(id, status, error)
        LOG.info("Job %s %s", id, final)


def run_worker(settings=None, once=False, stop=None):
    settings = settings or Settings()
    stop = stop or threading.Event()
    store = JobStore(settings)
    store.initialize()
    with worker_lock(settings) as fd:
        count = store.recover_interrupted()
        if count: LOG.warning("Recovered %s interrupted jobs", count)
        while not stop.is_set():
            heartbeat(settings)
            job = store.claim()
            if job: execute(store, job, fd, stop)
            elif not once: stop.wait(settings.poll_seconds)
            if once: break
        heartbeat(settings)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--once",
                        action="store_true",
                        help="Process at most one queued job")
    parser.add_argument("--health",
                        action="store_true",
                        help="Check worker heartbeat")
    args = parser.parse_args()
    settings = Settings()
    if args.health: raise SystemExit(0 if healthy(settings) else 1)
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    try:
        run_worker(settings, args.once, stop)
    except WorkerBusy as e:
        LOG.error("%s", e)
        raise SystemExit(1)


if __name__ == "__main__": main()
