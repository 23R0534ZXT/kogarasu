"""Bound Windows QA subprocess lifetime and enforce explicit check identities."""

import subprocess


def run_executable(command, *, cwd, env, timeout):
    process = subprocess.Popen(command, cwd=cwd, env=env)
    try:
        return process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        tree_stopped = False
        try:
            killed = subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                capture_output=True,
                check=False,
                timeout=10,
            )
            tree_stopped = getattr(killed, "returncode", 0) == 0
        except (OSError, subprocess.TimeoutExpired):
            pass
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            if process.poll() is None:
                process.kill()
            # Do not release a staging directory until the process really stopped.
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired as exc:
                raise RuntimeError("Timed-out QA process did not terminate") from exc
        if not tree_stopped:
            raise RuntimeError("Timed-out QA process tree termination was not confirmed") from None
        return -1


def passed_checks(report, expected):
    checks = report.get("checks")
    if not isinstance(checks, list) or any(
        not isinstance(check, dict)
        or not isinstance(check.get("name"), str)
        or check.get("status") != "passed"
        for check in checks
    ):
        return False
    names = {check["name"] for check in checks}
    return len(names) == len(checks) and set(expected) <= names
