"""Fail the 0.18.1 kernel qualification unless the real sandbox is available.

Run directly on the Linux runner before tests/test_memory_worker_sandbox.py.
This only queries kernel/library capabilities; the pytest case must still prove
that the worker enforces its file and network restrictions without any skips.
"""

import argparse
import ctypes
import importlib.util
import json
import os
import platform
import sys
from datetime import UTC, datetime
from pathlib import Path

MIN_LANDLOCK_ABI = 3
SANDBOX_SOURCE = (
    Path(__file__).resolve().parents[2]
    / "integrations/volweb-worker/src/kogarasu_volweb_worker/sandbox.py"
)


def _process_security_state() -> dict[str, str]:
    """Record inherited restrictions without changing them."""
    try:
        lines = Path("/proc/self/status").read_text().splitlines()
    except OSError:
        return {}
    selected = {"NoNewPrivs", "Seccomp", "Seccomp_filters"}
    return {
        key: value.strip()
        for line in lines
        if ":" in line
        for key, value in [line.split(":", 1)]
        if key in selected
    }


def probe() -> dict:
    failures: list[str] = []
    report = {
        "checked_at_utc": datetime.now(UTC).isoformat(),
        "platform": sys.platform,
        "machine": platform.machine(),
        "kernel_release": platform.release(),
        "kernel_version": platform.version(),
        "python": platform.python_version(),
        "python_executable": sys.executable,
        "uid": os.getuid() if hasattr(os, "getuid") else None,
        "process_security": _process_security_state(),
        "minimum_landlock_abi": MIN_LANDLOCK_ABI,
        "landlock_abi": None,
        "libseccomp": None,
        "failures": failures,
    }
    if sys.version_info[:2] != (3, 12):
        failures.append("This qualification requires Python 3.12.")
    if sys.platform != "linux" or platform.machine() not in {"x86_64", "aarch64"}:
        failures.append("The worker requires Linux on x86_64 or aarch64.")
    else:
        spec = importlib.util.spec_from_file_location("release_0181_sandbox", SANDBOX_SOURCE)
        if spec is None or spec.loader is None:
            failures.append(f"Cannot load the worker sandbox from {SANDBOX_SOURCE}.")
        else:
            sandbox = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(sandbox)
            libc = ctypes.CDLL(None, use_errno=True)
            libc.syscall.restype = ctypes.c_long
            ctypes.set_errno(0)
            raw_abi = libc.syscall(
                sandbox._CREATE_RULESET, None, ctypes.c_size_t(0), sandbox._RULESET_VERSION
            )
            query_errno = ctypes.get_errno()
            abi = sandbox.landlock_abi()
            report.update(
                landlock_abi=abi,
                landlock_version_query_raw=raw_abi,
                landlock_version_query_errno=query_errno,
                landlock_version_query_error=os.strerror(query_errno) if query_errno else None,
            )
            if abi < MIN_LANDLOCK_ABI or raw_abi < MIN_LANDLOCK_ABI:
                failures.append(
                    f"The real worker cannot access Landlock ABI {MIN_LANDLOCK_ABI} or newer "
                    f"(worker ABI={abi}, kernel query={raw_abi}, errno={query_errno})."
                )
            try:
                lib = sandbox._seccomp_library()
                unresolved = [
                    name
                    for name in sandbox._BLOCKED_SYSCALLS
                    if lib.seccomp_syscall_resolve_name(name.encode("ascii")) == -1
                ]
                report["libseccomp"] = {
                    "library": lib._name,
                    "unresolved_blocked_syscalls": unresolved,
                }
                if unresolved:
                    failures.append(f"libseccomp cannot resolve required syscalls: {unresolved}.")
            except (OSError, RuntimeError) as exc:
                failures.append(str(exc))
    report["status"] = "ready_for_test" if not failures else "unavailable"
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--report", type=Path, required=True, help="Write the JSON kernel evidence."
    )
    args = parser.parse_args()
    report = probe()
    serialized = json.dumps(report, indent=2, sort_keys=True) + "\n"
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(serialized, encoding="utf-8")
    print(serialized, end="")
    return 1 if report["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
