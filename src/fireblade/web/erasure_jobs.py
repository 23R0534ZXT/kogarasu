"""Case erasure continues after its client disconnects or its volume disappears."""

import threading
import time
import uuid

from fastapi import HTTPException

from fireblade.web import english


def register(app, destroy, *, driver=False):
    lock = threading.Lock()
    jobs = {}
    root = "/api/cases/{identifier}/destruction/jobs"

    def start(identifier: str, payload: dict):
        now = time.monotonic()
        with lock:
            for key, entry in list(jobs.items()):
                if entry["finished"] and entry["finished"] < now - 3600:
                    del jobs[key]
                elif entry["owner"] == identifier and not entry["finished"]:
                    raise HTTPException(409, "An erasure is already running for this case.")
            key = uuid.uuid4().hex
            job = {
                "owner": identifier,
                "status": "running",
                "finished": None,
                "log": [],
                "result": None,
                "error": None,
                "message": "Preparing erasure",
                "progress": {"percent": 0.0},
            }
            jobs[key] = job

        def progress(message, **stats):
            with lock:
                job["message"] = message
                job["progress"] = {**stats, "elapsed": time.monotonic() - now}
                if not job["log"] or job["log"][-1] != message:
                    job["log"] = [*job["log"][-23:], message]

        def run():
            try:
                result = destroy(identifier, payload, on_progress=progress)
            except Exception as exc:
                with lock:
                    job.update(
                        status="failed",
                        error=english.english_text(str(exc)),
                        finished=time.monotonic(),
                    )
            else:
                with lock:
                    job.update(status="done", result=result, finished=time.monotonic())
                    job["progress"] = dict(job["progress"], percent=100.0)
                    job["message"] = (
                        "Erasure incomplete" if result.get("status") == "partial" else "Case erased"
                    )

        threading.Thread(target=run, name=f"erase-{identifier[:8]}").start()
        return {"job": key}

    def status(identifier: str, job: str):
        with lock:
            entry = jobs.get(job)
            if not entry or entry["owner"] != identifier:
                raise HTTPException(404, "Unknown erasure job.")
            return {
                key: entry[key]
                for key in ("status", "progress", "message", "log", "result", "error")
            }

    app.post(root)(start)
    app.get(root + "/{job}")(status)
    if driver:
        # These routes must keep working after the driver's proxy target no longer exists.
        prefix = "/case/{owner}" + root

        @app.post(prefix)
        def prefixed_start(owner: str, identifier: str, payload: dict):
            if owner != identifier:
                raise HTTPException(404, "Unknown case.")
            return start(identifier, payload)

        @app.get(prefix + "/{job}")
        def prefixed_status(owner: str, identifier: str, job: str):
            if owner != identifier:
                raise HTTPException(404, "Unknown case.")
            return status(identifier, job)
