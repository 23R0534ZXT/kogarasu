"""Observe native stat/handle differences using only private synthetic files."""

import json
import linecache
import os
import platform
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

from fireblade.core import destruction

IDENTITY_FIELDS = ("st_dev", "st_ino", "st_size", "st_mtime_ns", "st_ctime_ns", "st_nlink")
STAT_FIELDS = (*IDENTITY_FIELDS, "st_mode", "st_birthtime_ns")
PAYLOAD = bytes(range(256)) * 16


def stat_fields(info):
    return {name: getattr(info, name, None) for name in STAT_FIELDS}


@contextmanager
def observe_identity(calls):
    original = destruction._identity

    def observed(info):
        identity = original(info)
        caller = sys._getframe(1)
        try:
            local = caller.f_locals
            calls.append(
                {
                    "sequence": len(calls) + 1,
                    "caller": {
                        "file": caller.f_code.co_filename,
                        "function": caller.f_code.co_name,
                        "line": caller.f_lineno,
                    },
                    "argument_roles": [name for name, value in local.items() if value is info]
                    or ["temporary expression"],
                    "open_flags": local.get("flags"),
                    "handles": {
                        name: {"descriptor": local[name].fileno(), "mode": local[name].mode}
                        for name in ("proof", "stream")
                        if name in local and not local[name].closed
                    },
                    "fields": stat_fields(info),
                    "identity": list(identity),
                }
            )
        finally:
            del caller
        return identity

    destruction._identity = observed
    try:
        yield
    finally:
        destruction._identity = original


def snapshot(stage, path, **handles):
    path_stat = stat_fields(os.stat(path))
    path_lstat = stat_fields(os.lstat(path))
    observed = {name: stat_fields(os.fstat(stream.fileno())) for name, stream in handles.items()}
    return {
        "stage": stage,
        "path_stat": path_stat,
        "path_lstat": path_lstat,
        "handles": observed,
        "identity_differences": {
            name: [field for field in IDENTITY_FIELDS if values[field] != path_lstat[field]]
            for name, values in observed.items()
        },
    }


def main():
    report = {
        "scope": "private synthetic temporary fixtures",
        "platform": sys.platform,
        "python": platform.python_version(),
        "identity_fields": IDENTITY_FIELDS,
        "stages": [],
    }
    with tempfile.TemporaryDirectory(
        prefix="fireblade-stat-", dir=os.environ.get("RUNNER_TEMP")
    ) as temporary:
        root = Path(temporary).resolve()
        path = root / "handle-observation.bin"
        path.write_bytes(PAYLOAD)
        try:
            report["stages"].append(snapshot("before_open", path))
            with path.open("rb", buffering=0) as proof:
                report["stages"].append(snapshot("proof_open", path, proof=proof))
                with path.open("r+b", buffering=0) as writer:
                    report["stages"].append(
                        snapshot("writer_open", path, proof=proof, writer=writer)
                    )
                    writer.write(b"z" * len(PAYLOAD))
                    report["stages"].append(
                        snapshot("after_write", path, proof=proof, writer=writer)
                    )
                    writer.flush()
                    report["stages"].append(
                        snapshot("after_flush", path, proof=proof, writer=writer)
                    )
                    os.fsync(writer.fileno())
                    report["stages"].append(
                        snapshot("after_fsync", path, proof=proof, writer=writer)
                    )
                report["stages"].append(snapshot("writer_closed", path, proof=proof))
            report["stages"].append(snapshot("all_closed", path))
        except Exception as error:
            report["observation_error"] = {"type": type(error).__name__, "message": str(error)}

        victim = root / "destruction-observation.bin"
        victim.write_bytes(PAYLOAD)
        identity_calls = []
        report["destruction"] = {
            "before": stat_fields(victim.stat()),
            "identity_calls": identity_calls,
            "observation": "Original _identity delegated unchanged; observation can affect timing.",
        }
        try:
            with observe_identity(identity_calls):
                entries = destruction.plan([victim], root)
                report["destruction"]["planned_identity"] = entries[0]["identity"]
                report["destruction"]["record"] = destruction.destroy(
                    entries, "dod3", operator="Synthetic Windows CI diagnostic"
                )
        except Exception as error:
            report["destruction"]["error"] = {"type": type(error).__name__, "message": str(error)}
        # Source lookup waits until the guarded operation has finished.
        for call in identity_calls:
            caller = call["caller"]
            caller["source"] = linecache.getline(caller["file"], caller["line"]).strip()
        report["destruction"]["after_exists"] = victim.exists()
        if victim.exists():
            report["destruction"]["after"] = stat_fields(victim.stat())
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
