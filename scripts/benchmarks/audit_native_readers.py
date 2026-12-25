"""Exercise real managed parsers and Hayabusa from an extracted verified tool pack.

On Linux pass a compatible dotnet executable and the Linux Hayabusa binary of
the same version. This does not execute the Windows EXE or qualify Windows APIs.
"""

import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import time
from pathlib import Path

from fireblade.core.collection import PARSERS, Collection, ToolPack, atomic_json, execute
from fireblade.core.engine import Case
from fireblade.core.models import View

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"
HELP_TOOLS = (*PARSERS, "Shellbags", "Hayabusa")
READERS = (*PARSERS, "Shellbags", "WebCache")


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class LocalPack(ToolPack):
    def __init__(self, root, dotnet, hayabusa):
        super().__init__(root)
        self.dotnet, self.hayabusa = dotnet, hayabusa

    def command(self, name):
        if name == "Hayabusa":
            return [str(self.hayabusa)]
        return [str(self.dotnet), str(self.root / name / (name + ".dll"))]


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def verify_pack(pack):
    """Check local declared pins, required files and fixture hashes, not binary authenticity."""
    manifest = json.loads((pack.root / "manifest.json").read_text(encoding="utf-8"))
    expected = json.loads((CONFIG_DIR / "forensic-toolchain.json").read_text(encoding="utf-8"))
    require(
        {item["name"]: item["commit"] for item in manifest["parsers"]}
        == {item["name"]: item["commit"] for item in expected["parsers"]},
        "Managed parser revision declarations differ from the pinned toolchain",
    )
    require(
        manifest["hayabusa"]["version"] == expected["hayabusa"]["version"],
        "Hayabusa version declaration differs from the pinned toolchain",
    )
    if "shellbags" in expected:
        declaration = manifest.get("shellbags", {})
        metadata = {"source_commit", "binary_sha256"}
        require(
            {key: value for key, value in declaration.items() if key not in metadata}
            == expected["shellbags"],
            "shellbags declaration differs from the toolchain",
        )
        if metadata & declaration.keys():
            commit = declaration.get("source_commit")
            require(
                isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit),
                "Invalid Shellbags source commit declaration",
            )
            require(
                declaration.get("binary_sha256")
                == digest(pack.root / "Shellbags" / "Shellbags.dll"),
                "Shellbags declaration does not match the binary SHA-256",
            )
    if "webcache" in expected:
        require(
            manifest.get("webcache") == expected["webcache"],
            "webcache declaration differs from the toolchain",
        )
    binaries = {str(path) for tool in HELP_TOOLS for path in pack.command(tool)}
    require(all(Path(path).is_file() for path in binaries), "A required reader binary is absent")
    qa = pack.root / "qa"
    require(
        digest(qa / "System.evtx") == expected["evtx_fixture"]["sha256"],
        "System.evtx fixture SHA mismatch",
    )
    pins = {}
    for group, config in (
        ("matrix", "forensic-qa-fixtures.json"),
        ("browser", "forensic-browser-qa-fixtures.json"),
    ):
        entries = json.loads((CONFIG_DIR / config).read_text(encoding="utf-8"))
        actual = json.loads((qa / (group + "-sources.json")).read_text(encoding="utf-8"))
        require(actual == entries, f"{group} fixture declarations differ from the repository pins")
        paths = {str(Path(item["tool"]) / item["name"]): item["sha256"] for item in entries}
        require(len(paths) == len(entries), f"Duplicate {group} fixture declaration")
        found = {str(p.relative_to(qa / group)) for p in (qa / group).rglob("*") if p.is_file()}
        require(found == set(paths), f"Missing or extra {group} fixture files")
        for relative, expected_sha in paths.items():
            require(
                digest(qa / group / relative) == expected_sha,
                f"Fixture SHA mismatch: {group}/{relative}",
            )
            pins[f"{group}/{relative}"] = expected_sha
    registry = qa / "registry"
    for name in ("SYSTEM", "SYSTEM.LOG1", "SYSTEM.LOG2"):
        compressed = registry / (name + ".gz")
        with gzip.open(compressed, "rb") as incoming:
            value = hashlib.file_digest(incoming, "sha256").hexdigest()
        declared = pins.get("matrix/" + str(Path("RECmd") / name))
        if declared:
            require(value == declared, f"Registry fixture SHA mismatch: {name}")
    return dict(
        manifest=manifest,
        executable_sha256={path: digest(path) for path in sorted(binaries)},
        fixture_pins=pins,
        note="Toolchain declarations checked; native binary identity recorded, actual executable versions/authenticity not independently certified.",
    )


def snapshot(evidence):
    return {
        str(path.relative_to(evidence)): digest(path)
        for path in evidence.rglob("*")
        if path.is_file()
    }


def qualify(pack, directory):
    names = ["pack", "collection", "hayabusa", "context", "source_integrity"]
    names += ["help:" + tool for tool in HELP_TOOLS]
    names += ["reader:" + tool for tool in READERS]
    report = dict(
        platform=os.name,
        scope="real managed parsers; native Hayabusa for host OS",
        status="running",
        help=[],
        parsers={},
        checks={
            name: dict(status="skipped", reason="Prerequisite not completed") for name in names
        },
    )

    def check(name, status, reason=None):
        report["checks"][name] = dict(status=status, **({"reason": reason} if reason else {}))

    def save():
        atomic_json(directory / "results.json", report)

    evidence = directory / "evidence"
    before = None
    collection = None
    pack_before = None
    try:
        report["pack"] = verify_pack(pack)
        pack_before = snapshot(pack.root / "qa")
        check("pack", "passed")
    except Exception as error:
        check("pack", "failed", str(error))
    if report["checks"]["pack"]["status"] == "passed":
        for tool in HELP_TOOLS:
            started = time.monotonic()
            log = directory / (tool + "-help.log")
            try:
                execute(
                    pack.command(tool)
                    + (["dfir-timeline", "--help"] if tool == "Hayabusa" else ["--help"]),
                    pack.root / tool,
                    log,
                    timeout=60,
                )
                text = log.read_text(encoding="utf-8", errors="replace")
                require(bool(text.strip()), "No help output")
                if tool == "Hayabusa":
                    require("--no-wizard" in text, "Hayabusa CLI contract missing --no-wizard")
                result = dict(tool=tool, status="passed")
                check("help:" + tool, "passed")
            except Exception as error:
                result = dict(tool=tool, status="error", error=str(error))
                check("help:" + tool, "failed", str(error))
            result["seconds"] = round(time.monotonic() - started, 3)
            report["help"].append(result)
            save()
        try:
            evidence.mkdir()
            shutil.copy2(pack.root / "qa/System.evtx", evidence / "System.evtx")
            for compressed in (pack.root / "qa/registry").glob("*.gz"):
                with (
                    gzip.open(compressed, "rb") as incoming,
                    (evidence / compressed.stem).open("xb") as outgoing,
                ):
                    shutil.copyfileobj(incoming, outgoing)
            shutil.copytree(pack.root / "qa/matrix", evidence / "matrix")
            shutil.copytree(pack.root / "qa/browser", evidence / "browser")
            before = snapshot(evidence)
            collection = Collection(evidence, directory / "collection", pack)
            report["collection"] = collection.parse()
            require(report["collection"]["status"] == "complete", "Collection did not finish")
            check("collection", "passed")
            for entry in report["collection"]["files"]:
                for run in entry.get("runs", []):
                    result = report["parsers"].setdefault(
                        run["tool"], dict(runs=[], rows=0, outputs=0)
                    )
                    details = dict(
                        status=run["status"],
                        source=entry["path"],
                        error=run.get("error"),
                        warnings=run.get("warnings", []),
                    )
                    result["runs"].append(details)
                    if not run.get("outputs"):
                        details.update(
                            status="error", error="Required reader produced no persisted analysis"
                        )
                    for output in run.get("outputs", []):
                        try:
                            case = Case(output["analysis"])
                            try:
                                count = case.count(View())
                                require(
                                    bool(count) and bool(case.page(View())),
                                    "Reader analysis has no readable records",
                                )
                                result["rows"] += count
                                result["outputs"] += 1
                            finally:
                                case.close()
                        except Exception as error:
                            details.update(status="error", error=str(error))
        except Exception as error:
            check("collection", "failed", str(error))
        # Independent counts established for these specific pinned QA samples.
        # Other artifacts prove reader execution/nonempty outputs, not every value.
        expected_rows = {}
        if (before or {}).get(
            "System.evtx"
        ) == "7645e96c6d778f96d60ce2a6f209cc4202385c9d87cc077139921270a8e9bb23":
            expected_rows["EvtxECmd"] = 13
        if (before or {}).get(
            str(Path("browser/WebCache/WebCacheV01.dat"))
        ) == "2713e7ff413c69659442c5dcb0f23f41230fa76bf760b8aeac0ffd430d10c83e":
            expected_rows["WebCache"] = 1612
        report["pinned_expected_rows"] = expected_rows
        for tool in READERS:
            result = report["parsers"].get(tool)
            if not result or not result["rows"] or not result["runs"]:
                check("reader:" + tool, "failed", "Required reader produced no verified records")
            elif tool in expected_rows and result["rows"] != expected_rows[tool]:
                check(
                    "reader:" + tool,
                    "failed",
                    f"Expected {expected_rows[tool]} rows for pinned fixture, got {result['rows']}",
                )
            elif any(
                run["status"] != "complete" or run.get("warnings") or run.get("error")
                for run in result["runs"]
            ):
                check("reader:" + tool, "failed", "Required reader has incomplete or warned runs")
            else:
                check("reader:" + tool, "passed")
        save()
        if collection is not None and report["checks"]["collection"]["status"] == "passed":
            try:
                report["detection"] = collection.analyze()["detection"]
                detection = report["detection"]
                require(
                    detection["status"] == "complete" and not detection.get("warnings"),
                    "Hayabusa did not complete without warnings",
                )
                case = Case(detection["analysis"])
                try:
                    require(
                        case.count(View()) == detection.get("alerts", 0) > 0,
                        "Hayabusa alert count or persisted analysis is missing",
                    )
                    row = case.page(View())[0]
                    alert = dict(zip(case.headers, row[1:]))
                finally:
                    case.close()
                check("hayabusa", "passed")
                from fireblade.core.alert_context import build_context

                try:
                    context = report["context"] = build_context(
                        collection, alert, detection["analysis"], row[0]
                    )
                    require(
                        context["association"] == "exact"
                        and context["references"] > 0
                        and not context.get("truncated")
                        and context["events"] >= context["references"]
                        and context["alert_analysis"] == detection["analysis"]
                        and context["alert_row"] == row[0],
                        "Alert context is missing, partial, ambiguous, or attached to a different alert",
                    )
                    case = Case(context["analysis"])
                    try:
                        require(
                            case.count(View()) == context["events"] and bool(case.page(View())),
                            "Context analysis does not contain the reported events",
                        )
                    finally:
                        case.close()
                    check("context", "passed")
                except Exception as error:
                    report["detection_error"] = str(error)
                    check("context", "failed", str(error))
            except Exception as error:
                report["detection_error"] = str(error)
                check("hayabusa", "failed", str(error))
    try:
        report["source_hashes"] = before or {}
        report["pack_qa_unchanged"] = (
            pack_before is not None and snapshot(pack.root / "qa") == pack_before
        )
        report["source_unchanged"] = (
            before is not None
            and bool(before)
            and snapshot(evidence) == before
            and report["pack_qa_unchanged"]
        )
        check(
            "source_integrity",
            "passed" if report["source_unchanged"] else "failed",
            None
            if report["source_unchanged"]
            else "Source files absent, changed, added or removed",
        )
    except Exception as error:
        report["source_unchanged"] = False
        check("source_integrity", "failed", str(error))
    report["unqualified_parsers"] = [
        tool for tool in READERS if report["checks"]["reader:" + tool]["status"] != "passed"
    ]
    report["status"] = (
        "passed"
        if all(item["status"] == "passed" for item in report["checks"].values())
        else "failed"
    )
    save()
    return report


def main():
    if not __debug__:
        raise SystemExit("Qualification requires assertions enabled (do not use Python -O).")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--toolpack", type=Path, required=True)
    parser.add_argument("--dotnet", type=Path, required=True)
    parser.add_argument("--hayabusa", type=Path, required=True)
    parser.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    args.directory.mkdir(parents=True, exist_ok=False)
    pack = LocalPack(args.toolpack.resolve(), args.dotnet.resolve(), args.hayabusa.resolve())
    report = qualify(pack, args.directory)
    print(
        json.dumps(
            {
                key: report.get(key)
                for key in (
                    "status",
                    "checks",
                    "parsers",
                    "unqualified_parsers",
                    "detection",
                    "detection_error",
                    "context",
                    "source_unchanged",
                )
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    if report["status"] != "passed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
