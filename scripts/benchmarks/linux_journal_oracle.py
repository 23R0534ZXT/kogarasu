"""Compare supplied local systemd journal fixtures with native journalctl; never publish."""

import argparse
import hashlib
import json
import subprocess
from pathlib import Path

from fireblade.core.collection import atomic_json
from fireblade.core.linux_logs import journal_rows
from fireblade.core.paths import protected_destination


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def qualify(directory, timeout=120):
    directory = Path(directory)
    sources = sorted(directory.glob("*.journal"))
    missing = []
    if len([path for path in sources if path.name != "unused.journal"]) < 2:
        missing.append("At least two normal comparison fixtures are required")
    if not any(path.name == "unused.journal" for path in sources):
        missing.append("Missing unused.journal expected-corruption scenario")
    results = []
    for source in sources:
        errors = []
        entry = dict(name=source.name, status="failed", source_unchanged=False)
        before = None
        try:
            before = digest(source)
            entry.update(sha256=before, sha256_before=before, bytes=source.stat().st_size)
            rows = []
            error = None
            try:
                with source.open("rb") as stream:
                    rows.extend(journal_rows(stream))
            except ValueError as exc:
                error = str(exc)
            entry.update(fireblade_records=len(rows), fireblade_error=error)
            run = subprocess.run(
                ["journalctl", "--file", str(source), "-o", "json", "--no-pager"],
                capture_output=True,
                text=True,
                check=False,
                timeout=timeout,
            )
            entry["journalctl_read_exit"] = run.returncode
            if run.returncode:
                errors.append("journalctl read failed: " + (run.stderr or "")[-1000:])
            native = [json.loads(line) for line in run.stdout.splitlines()]
            verify = subprocess.run(
                ["journalctl", "--file", str(source), "--verify"],
                capture_output=True,
                text=True,
                timeout=timeout,
            )
            same = len(rows) == len(native)
            if same:
                for row, reference in zip(rows, native):
                    fields = json.loads(row["Champs"])["fields"]
                    expected = {
                        k: v if isinstance(v, list) else [v]
                        for k, v in reference.items()
                        if not k.startswith("__")
                    }
                    same &= fields == expected
            entry.update(
                journalctl_records=len(native),
                all_data_fields_identical=bool(same),
                journalctl_verify_exit=verify.returncode,
            )
            if source.name != "unused.journal":
                if not rows or not same or error or verify.returncode != 0:
                    errors.append("Normal fixture comparison or integrity verification failed")
            else:
                if not error or verify.returncode == 0:
                    errors.append("Expected-corruption scenario did not report both failures")
                entry["interpretation"] = (
                    "Local expected-corruption scenario selected by filename; partial recovery is not a completeness claim"
                )
        except Exception as error:
            errors.append(str(error) or type(error).__name__)
        finally:
            if before is not None:
                try:
                    entry["sha256_after"] = digest(source)
                    entry["source_unchanged"] = entry["sha256_after"] == before
                except OSError:
                    entry["source_unchanged"] = False
            if not entry["source_unchanged"]:
                errors.append("Source integrity not established: changed or unreadable")
        entry["errors"] = errors
        entry["status"] = "failed" if errors else "passed"
        results.append(entry)
    if set(directory.glob("*.journal")) != set(sources):
        missing.append("Fixture set changed during qualification")
    status = (
        "failed" if missing or any(item["status"] != "passed" for item in results) else "passed"
    )
    return dict(
        format="fireblade-systemd-journal-oracle",
        version=1,
        status=status,
        provenance=dict(
            status="local_unverified",
            note="Local file hashes only; upstream repository and revision not authenticated.",
        ),
        source_repository=None,
        source_revision=None,
        source_path=None,
        scope="Data fields only (journalctl __metadata excluded); no claim of universal completeness",
        missing_scenarios=missing,
        fixtures=results,
    )


def main():
    if not __debug__:
        raise SystemExit("Qualification requires assertions enabled (do not use Python -O).")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    if protected_destination(args.report, args.directory.glob("*.journal")):
        parser.error("The report must not replace a journal fixture")
    report = qualify(args.directory)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(args.report, report)
    print(json.dumps(report, ensure_ascii=False))
    if report["status"] != "passed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
