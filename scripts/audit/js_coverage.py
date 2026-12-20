"""Which functions of the Host client did the browser tests never run?

Run the browser tests with ``FIREBLADE_JS_COVERAGE=<folder>``, then::

    python -m scripts.audit.js_coverage <folder>

Every page the tests opened left the V8 coverage of the client's scripts. They are merged here (a
character is covered when any page ran it), and the report names each function that no page ever
entered, then the share of executable lines that ran. A function nobody ran is a feature nobody
pressed, or dead code: either way it is a line in the audit's to-do list.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from bisect import bisect_left
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

import numpy as np

from fireblade.web.browser_assets import version_browser_assets
from scripts.audit.control_tracking import TRACK

STATIC = Path(__file__).resolve().parents[2] / "src/fireblade/web/static"


def build_hash():
    """Fingerprint all static control-bearing inputs for a coverage campaign."""
    digest = hashlib.sha256(TRACK.encode("utf-8"))
    for path in sorted(STATIC.iterdir()):
        if path.is_file() and path.suffix in (".js", ".html", ".css", ".json"):
            digest.update(path.name.encode("utf-8") + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def _codepoint_ranges(source, functions):
    # CDP offsets are UTF-16 code units; Python strings use Unicode code points.
    # Preserve CRLF and map exact boundaries, including supplementary characters.
    boundaries = [0]
    for char in source:
        boundaries.append(boundaries[-1] + (2 if ord(char) > 0xFFFF else 1))

    def offset(value):
        pos = bisect_left(boundaries, value)
        if pos == len(boundaries) or boundaries[pos] != value:
            raise ValueError("Invalid CDP source offset")
        return pos

    return [
        {
            **function,
            "ranges": [
                {
                    **item,
                    "startOffset": offset(item["startOffset"]),
                    "endOffset": offset(item["endOffset"]),
                }
                for item in function["ranges"]
            ],
        }
        for function in functions
    ]


def _covered(length: int, functions: list[dict]) -> tuple[np.ndarray, np.ndarray]:
    """(executable, ran) per character: the innermost range that holds a character decides."""
    count = np.full(length, -1, dtype=np.int64)
    ranges = [item for fn in functions for item in fn["ranges"]]
    ranges.sort(key=lambda r: (r["startOffset"], -r["endOffset"]))
    for item in ranges:
        count[item["startOffset"] : min(item["endOffset"], length)] = item["count"]
    return count >= 0, count > 0


def touched(folder: Path) -> set[str]:
    """Controls touched against the current HTML and script revision only."""
    keys: set[str] = set()
    touched.valid = touched.stale = 0
    revision = build_hash()
    html_hash = _current_document_hash()
    for path in sorted(folder.glob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        hashes = document.get("hashes", {}) if isinstance(document, dict) else {}
        if (
            not isinstance(document, dict)
            or document.get("revision") != revision
            or not html_hash
            or set(document.get("document_hashes") or []) != {html_hash}
            or not hashes
            or document.get("capture_errors")
            or any(_current_hash(name) != digest for name, digest in hashes.items())
            or not _current_script_captures(document)
        ):
            touched.stale += 1
            continue
        touched.valid += 1
        keys.update(document.get("touched", []))
    return keys


def _current_document_hash() -> str | None:
    path = STATIC / "index.html"
    if not path.is_file():
        return None
    # The browser captures the served shell, whose local asset URLs include
    # content revisions. Hash the same rendering as the Host index route.
    page = version_browser_assets(path.read_text(encoding="utf-8"), STATIC)
    return hashlib.sha1(page.encode("utf-8")).hexdigest()


def _current_hash(name: str) -> str | None:
    if Path(name).name != name:
        return None
    path = STATIC / name
    return hashlib.sha1(path.read_bytes()).hexdigest() if path.is_file() else None


def _script_name(entry):
    return urlsplit(entry["url"]).path.rsplit("/static/", 1)[-1]


def _entry_hash(entry, hashes, counts):
    name = _script_name(entry)
    # Older captures only associated a SHA with a file name. That's sufficient
    # only when there is exactly one script instance in this recording.
    return entry.get("sha1") or (hashes.get(name) if counts[name] == 1 else None)


def _current_script_captures(document):
    scripts = document.get("scripts", [])
    hashes = document.get("hashes", {})
    counts = Counter(_script_name(entry) for entry in scripts)
    for entry in scripts:
        digest = _entry_hash(entry, hashes, counts)
        if not digest or digest != _current_hash(_script_name(entry)):
            return False
    return True


def merge(folder: Path) -> dict[str, dict]:
    """One merged record per script file name: its source, its ran-mask and its functions.

    A dump made against another version of a script is skipped (and counted): its offsets point
    into text that is no longer there, so merging it would name the wrong functions.
    """
    merged: dict[str, dict] = {}
    merge.stale = merge.invalid = 0
    for path in sorted(folder.glob("*.json")):
        document = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(document, dict) and document.get("capture_errors"):
            merge.invalid += 1
        scripts = document["scripts"] if isinstance(document, dict) else document
        hashes = document.get("hashes", {}) if isinstance(document, dict) else {}
        counts = Counter(_script_name(entry) for entry in scripts)
        for entry in scripts:
            name = _script_name(entry)
            if Path(name).name != name or not name.endswith(".js"):
                continue
            source_path = STATIC / name
            if not source_path.is_file():
                continue
            digest = _entry_hash(entry, hashes, counts)
            if not digest or digest != _current_hash(name):
                merge.stale += 1
                continue
            source = source_path.read_bytes().decode("utf-8")
            try:
                functions = _codepoint_ranges(source, entry["functions"])
            except (ValueError, KeyError, TypeError):
                merge.invalid += 1
                continue
            length = len(source)
            executable, ran = _covered(length, functions)
            slot = merged.setdefault(
                name,
                {
                    "source": source,
                    "executable": np.zeros(length, dtype=bool),
                    "ran": np.zeros(length, dtype=bool),
                    "functions": {},
                },
            )
            if len(slot["ran"]) != length:  # a page served another version of the file
                continue
            slot["executable"] |= executable
            slot["ran"] |= ran
            for fn in functions:
                if not fn["ranges"]:
                    continue
                first = fn["ranges"][0]
                key = (fn["functionName"], first["startOffset"], first["endOffset"])
                slot["functions"][key] = slot["functions"].get(key, False) or first["count"] > 0
    return merged


MISSED = False


def _print_missed(source: str, starts: list[int], executable, ran) -> None:
    """The lines no page ran, as ranges: a block of code a test never reached."""
    run_start = None
    last = None
    for number, start in enumerate(starts, start=1):
        end = starts[number] if number < len(starts) else len(source)
        text = source[start:end].strip()
        skip = not text or text in ("{", "}", "});", "},", ");") or text.startswith("//")
        missed = (not skip) and executable[start:end].any() and not ran[start:end].any()
        if missed:
            if run_start is None:
                run_start = number
            last = number
        elif not skip and run_start is not None:
            print(
                f"  missed {run_start}-{last}: {source[starts[run_start - 1] : starts[run_start]].strip()[:100]}"
            )
            run_start = None
    if run_start is not None:
        print(f"  missed {run_start}-{last}")


def report(merged: dict[str, dict], show: int) -> int:
    lines_missed = 0
    for name, slot in merged.items():
        source = slot["source"]
        starts = [0]
        for index, char in enumerate(source):
            if char == "\n":
                starts.append(index + 1)

        def line_of(offset: int, starts=starts) -> int:
            return int(np.searchsorted(starts, offset, side="right"))

        executable = slot["executable"]
        ran = slot["ran"]
        total = missed = 0
        for number, start in enumerate(starts, start=1):
            end = starts[number] if number < len(starts) else len(source)
            text = source[start:end].strip()
            if not text or text in ("{", "}", "});", "}", "},", ");") or text.startswith("//"):
                continue
            span = slice(start, end)
            if not executable[span].any():
                continue
            total += 1
            if not ran[span].any():
                missed += 1
        lines_missed += missed
        if MISSED:
            _print_missed(source, starts, executable, ran)
        never = sorted(
            (
                (line_of(start), end - start, fn_name or "(anonymous)")
                for (fn_name, start, end), ok in slot["functions"].items()
                if not ok and fn_name
            ),
        )
        print(
            f"{name}: {total - missed}/{total} executable lines ran "
            f"({100 * (total - missed) / max(total, 1):.1f} %); "
            f"{len(never)} named function(s) never entered"
        )
        for line, size, fn_name in never[:show]:
            print(f"  line {line:5d}  {size:5d} chars  {fn_name}")
        if len(never) > show:
            print(f"  … {len(never) - show} more")
    return lines_missed


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("folder", help="the FIREBLADE_JS_COVERAGE folder")
    parser.add_argument("--show", type=int, default=400, help="functions to list per script")
    parser.add_argument("--missed", action="store_true", help="also list the lines no page ran")
    args = parser.parse_args(argv)
    global MISSED
    MISSED = args.missed
    merged = merge(Path(args.folder))
    if merge.stale:
        print(f"{merge.stale} script capture(s) skipped: missing or mismatched source hash")
    if merge.invalid:
        print(f"{merge.invalid} capture error(s) or invalid source offsets detected")
    unmeasured = sorted(path.name for path in STATIC.glob("*.js") if path.name not in merged)
    if unmeasured:
        print("Unmeasured scripts (no valid capture): " + ", ".join(unmeasured))
    if not merged:
        print("no coverage found: run the browser tests with FIREBLADE_JS_COVERAGE set")
        return 2
    report(merged, args.show)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
