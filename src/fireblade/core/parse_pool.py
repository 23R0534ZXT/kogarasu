"""A small pool of parsing processes.

Every Linux log is read by a child interpreter: the reader is Python, and threads
that share a GIL cannot use a second core. The pool is long-lived, so a collection
pays the interpreter start once, and it can be terminated when the analyst stops.

A single file larger than the rest is split by `linux_slices` into ranges that are
read together: `run_many` exists for that case, because a batch that waits for
several workers while holding some of them deadlocks against a second batch doing
the same. A batch therefore takes every worker at once, and one batch runs at a
time.
"""

import json
import os
import subprocess
import sys
import threading
from contextvars import copy_context
from pathlib import Path

from fireblade.core.errors import OperationCancelled, job_cancelled


def check_cancel():
    if job_cancelled():
        raise OperationCancelled()


class ParsePool:
    def __init__(self, workers=1):
        self.size = max(1, min(int(workers or 1), 8))
        self._mutex = threading.Lock()
        self._batch = threading.Lock()
        self._free = []
        self._idle = threading.Semaphore(0)
        self._closed = False
        self._started = False

    def _command(self):
        # A frozen executable re-launches itself and answers the flag in bootstrap;
        # a source checkout starts the worker module directly.
        if getattr(sys, "frozen", False):
            return [sys.executable, "--parse-worker"]
        return [sys.executable, "-m", "fireblade.core.linux_worker"]

    def _environment(self):
        """The environment of a worker, with the package reachable from a source tree.

        A child interpreter inherits the environment, not the parent's sys.path: a
        source checkout that is not installed (a CI runner, a contributor clone)
        imports fireblade in the parent only because pytest put src on the path, and
        every worker died at import with return code 1 - the suite was green here and
        red on the runner for exactly that reason.
        """
        environment = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
        package = sys.modules.get("fireblade")
        origin = getattr(package, "__file__", None)
        if origin:
            root = os.path.dirname(os.path.dirname(os.path.abspath(origin)))
            existing = environment.get("PYTHONPATH")
            environment["PYTHONPATH"] = root + (os.pathsep + existing if existing else "")
        return environment

    def _spawn(self):
        return subprocess.Popen(
            self._command(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=self._environment(),
        )

    def start(self):
        with self._mutex:
            if self._started or self._closed:
                return self
            try:
                for _ in range(self.size):
                    self._free.append(self._spawn())
            except OSError:
                for worker in self._free:
                    self._retire(worker)
                self._free.clear()
                raise
            self._started = True
            self._idle.release(len(self._free))
        return self

    @staticmethod
    def _new_output(job):
        # The Linux reader opens this fixed target exclusively. Never clean a
        # caller-owned pre-existing CSV when a job fails.
        path = Path(job["output"]) / "Linux — journaux.csv"
        return None if path.exists() or path.is_symlink() else path

    def _acquire(self, lock):
        while True:
            check_cancel()
            if self._closed:
                raise RuntimeError("Bassin de lecture fermé")
            if lock.acquire(timeout=0.1):
                return

    def run(self, source, output, span=None, *, label=None):
        """Parse one file in a child process and return its report."""
        check_cancel()
        self.start()
        self._acquire(self._idle)
        with self._mutex:
            worker = self._free.pop() if self._free else None
        if worker is None:
            self._idle.release()
            raise RuntimeError("Bassin de lecture fermé")
        job = dict(source=str(source), output=str(output), span=span)
        if label is not None:
            job["label"] = str(label)
        target = self._new_output(job)
        try:
            result = self._send(worker, job)
        except BaseException:
            self._replace(worker)
            if target is not None:
                target.unlink(missing_ok=True)
            raise
        self._release(worker)
        return result

    def run_many(self, jobs):
        """Read several ranges of one file at once, answering in the order given."""
        jobs = list(jobs)
        if not jobs:
            return []
        self._acquire(self._batch)
        try:
            workers = self._take_all()
            if not workers:
                raise RuntimeError("Aucun processus de lecture disponible")
            broken = set()
            targets = [self._new_output(job) for job in jobs]
            try:
                results = self._dispatch(workers, jobs, broken)
                check_cancel()
                return results
            except BaseException:
                for target in targets:
                    if target is not None:
                        target.unlink(missing_ok=True)
                raise
            finally:
                for worker in workers:
                    if worker in broken:
                        self._replace(worker)
                    else:
                        self._release(worker)
        finally:
            self._batch.release()

    def _send(self, worker, job):
        """A blocking pipe read lives on a helper thread; the owner can cancel it."""
        done = threading.Event()
        answers = []
        failures = []

        def read():
            try:
                worker.stdin.write(json.dumps(job) + "\n")
                worker.stdin.flush()
                answers.append(worker.stdout.readline())
            except (OSError, ValueError) as exc:
                failures.append(exc)
            finally:
                done.set()

        check_cancel()
        pending = threading.Thread(target=read, daemon=True)
        pending.start()
        try:
            while not done.wait(0.05):
                check_cancel()
            check_cancel()
        except OperationCancelled:
            # Killing only this owned process unblocks the reader on either OS.
            # Join before replacement so no old job can write a late result.
            self._kill(worker)
            raise
        finally:
            pending.join()
        if failures:
            raise RuntimeError("Lecture interrompue : %s" % failures[0]) from failures[0]
        answer = answers[0] if answers else ""
        if not answer:
            raise RuntimeError("Le processus de lecture s'est arrêté")
        payload = json.loads(answer)
        if payload.get("status") != "ok":
            raise RuntimeError(payload.get("error") or "Lecture échouée")
        return payload["result"]

    def _take_all(self):
        """Every free worker at once, waiting interruptibly for busy workers."""
        self.start()
        taken = []
        try:
            for _ in range(self.size):
                self._acquire(self._idle)
                with self._mutex:
                    worker = self._free.pop() if self._free else None
                if worker is None:
                    self._idle.release()
                    break
                taken.append(worker)
            return taken
        except BaseException:
            for worker in taken:
                self._release(worker)
            raise

    def _dispatch(self, workers, jobs, broken):
        results = [None] * len(jobs)
        pending = list(range(len(jobs)))
        lock = threading.Lock()
        failures = []

        def work(worker):
            while True:
                with lock:
                    if not pending or failures:
                        return
                    index = pending.pop(0)
                try:
                    results[index] = self._send(worker, jobs[index])
                except BaseException as exc:  # noqa: BLE001 - reported to the caller
                    with lock:
                        failures.append(exc)
                        broken.add(worker)
                        pending.clear()
                    return

        threads = [
            threading.Thread(target=copy_context().run, args=(work, worker), daemon=True)
            for worker in workers[: len(jobs)]
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        check_cancel()
        if failures:
            raise failures[0]
        if any(result is None for result in results):
            raise RuntimeError("Tranches inachevées")
        return results

    def _release(self, worker):
        with self._mutex:
            if not self._closed:
                self._free.append(worker)
                self._idle.release()
                return
        self._retire(worker)

    def _kill(self, worker):
        try:
            worker.kill()
        except OSError:
            pass

    def _retire(self, worker):
        self._kill(worker)
        worker.wait()
        self._close_pipes(worker)

    @staticmethod
    def _close_pipes(worker):
        for stream in (worker.stdin, worker.stdout):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass

    def _replace(self, worker):
        self._retire(worker)
        replacement = None
        if not self._closed:
            try:
                replacement = self._spawn()
            except OSError:
                replacement = None
        if replacement is not None:
            self._release(replacement)
        else:
            self._idle.release()  # let waiters see that a worker is unavailable

    def close(self):
        with self._mutex:
            if self._closed:
                return
            self._closed = True
            workers, self._free = self._free, []
        for worker in workers:
            try:
                worker.stdin.write(json.dumps(dict(stop=True)) + "\n")
                worker.stdin.flush()
            except (OSError, ValueError):
                pass
        for worker in workers:
            try:
                worker.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._kill(worker)
                worker.wait()
            except OSError:
                pass
            finally:
                self._close_pipes(worker)
