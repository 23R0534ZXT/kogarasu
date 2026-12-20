"""Pure schema validation shared by recovery storage and portable handoff."""

import re
from pathlib import Path

KEY = re.compile(r"[0-9a-f]{32}")
MAX_RECORD_BYTES = 32 * 1024**2


def validate_entry(entry):
    if not isinstance(entry, dict):
        raise ValueError("Invalid recovered file record.")
    relative = entry.get("path")
    if (
        not isinstance(relative, str)
        or not relative
        or Path(relative).name != relative
        or relative in (".", "..", "manifest.json")
        or "/" in relative
        or "\\" in relative
        or not isinstance(entry.get("id"), str)
        or not KEY.fullmatch(entry["id"])
        or type(entry.get("size")) is not int
        or not 0 <= entry["size"] <= 1024**3
        or not re.fullmatch(r"[0-9a-f]{64}", str(entry.get("sha256", "")))
    ):
        raise ValueError("Invalid recovered file reference.")
    for key in ("name", "method", "status", "sha256"):
        if not isinstance(entry.get(key), str) or len(entry[key]) > 4096:
            raise ValueError("Invalid recovered file metadata.")


def validate_record(record, run_id):
    if (
        not isinstance(record, dict)
        or not isinstance(run_id, str)
        or not KEY.fullmatch(run_id)
        or record.get("version") != 1
        or not isinstance(record.get("id"), str)
        or record.get("id") != run_id
        or not isinstance(record.get("files"), list)
        or len(record["files"]) > 10000
    ):
        raise ValueError("Invalid recovery receipt.")
    for key in ("status", "created", "finished"):
        if key not in record or (key != "status" and record[key] is None):
            continue
        if not isinstance(record[key], str) or len(record[key]) > 100:
            raise ValueError("Invalid recovery receipt metadata.")
    if "source" in record:
        source = record["source"]
        if not isinstance(source, dict) or (
            "path" in source and (not isinstance(source["path"], str) or len(source["path"]) > 4096)
        ):
            raise ValueError("Invalid recovery source provenance.")
    if "warnings" in record and (
        not isinstance(record["warnings"], list)
        or any(not isinstance(warning, str) for warning in record["warnings"])
    ):
        raise ValueError("Invalid recovery warnings.")
    if "error" in record and not isinstance(record["error"], str):
        raise ValueError("Invalid recovery error metadata.")
    seen_ids, seen_paths = set(), set()
    for entry in record["files"]:
        validate_entry(entry)
        if entry["id"] in seen_ids or entry["path"] in seen_paths:
            raise ValueError("Duplicate recovered file reference.")
        seen_ids.add(entry["id"])
        seen_paths.add(entry["path"])
    return record
