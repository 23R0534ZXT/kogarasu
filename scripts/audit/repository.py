"""Inventory every indexed Git blob at HEAD without executing repository code.

Use the project's Python environment plus file(1) and ffprobe. Pass --gitleaks and
--bandit to run those independent scanners on a clean copy of exactly the blobs
inventoried. The CSV records categories and counts, never matching source text.
"""

import argparse
import ast
import csv
import gzip
import hashlib
import io
import json
import os
import re
import stat
import subprocess
import tempfile
import tomllib
import zipfile
from collections import Counter, defaultdict
from pathlib import Path, PurePosixPath

import yaml
from defusedxml.ElementTree import fromstring
from dissect.evidence.ewf import EWF

FIELDS = [
    "revision",
    "path",
    "git_mode",
    "bytes",
    "sha256",
    "mime",
    "format_checks",
    "signals",
    "gitleaks",
    "bandit",
]
EXPANDED_LIMIT = 64 * 1024 * 1024
MEMBER_LIMIT = 4096
MEDIA = {".png", ".svg", ".webp", ".gif", ".mp3", ".mp4", ".ico", ".jpg", ".jpeg"}
PATTERNS = {
    "email-like": rb"(?<![\w.+-])[\w.+-]{1,64}@[\w.-]{1,253}\.[a-zA-Z]{2,20}\b",
    "absolute-home-reference": rb'(?i)(?:[A-Z]:[\\/]+users[\\/]+|/(?:users|home)/)[^\s"\'/*<>$\\]+',
    "private-ipv4-shape": rb"(?<![\w.])(?:10\.\d{1,3}|172\.(?:1[6-9]|2[0-9]|3[01])|192\.168)\.\d{1,3}\.\d{1,3}(?![\w.])",
    "ssh-key-path-reference": rb"(?i)\.ssh[/\\]+(?:id_[\w-]+|[^\s]+\.pem)\b",
    "private-key-header": rb"-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----",
    "recovery-password-shape": rb"(?<!\d)(?:[0-9]{6}-){7}[0-9]{6}(?!\d)",
    "credential-reference": rb"(?i)\b(?:password|passwd|secret|token|api[_-]?key|credential)s?\b",
}
CODE_PATTERNS = {
    "process-launch": rb"\b(?:subprocess\.|execFile\(|spawn\(|Start-Process|Process\.Start|os\.system\()",
    "dynamic-code-or-load": rb"\b(?:eval\(|exec\(|Assembly\.Load|Activator\.CreateInstance|Invoke-Expression|importlib\.)",
    "sql-execution": rb"\.(?:execute|executemany|executescript)\(",
    "dom-html-write": rb"\b(?:innerHTML|outerHTML|insertAdjacentHTML|document\.write)\b",
    "network-or-download": rb"\b(?:urlopen|requests\.(?:get|post)|fetch\(|Invoke-WebRequest|DownloadFile|HttpClient)",
    "filesystem-write-or-delete": rb"\b(?:write_bytes|write_text|unlink|rmtree|extractall|File\.Create|File\.Delete|FileMode\.Create)\b",
}
PATTERNS = {name: re.compile(value) for name, value in PATTERNS.items()}
CODE_PATTERNS = {name: re.compile(value) for name, value in CODE_PATTERNS.items()}
CODE = {
    ".py",
    ".js",
    ".ts",
    ".tsx",
    ".cjs",
    ".mjs",
    ".cs",
    ".cmd",
    ".ps1",
    ".sh",
    ".css",
    ".csproj",
    ".html",
    ".yml",
    ".yaml",
}


def run(args, **kwargs):
    return subprocess.run(args, capture_output=True, check=True, **kwargs).stdout


def counts(counter):
    return " ".join(f"{name}={n}" for name, n in sorted(counter.items()) if n) or "none"


def scan(data, patterns):
    return Counter(
        {name: sum(1 for _ in pattern.finditer(data)) for name, pattern in patterns.items()}
    )


def mime_type(data):
    return run(["file", "--brief", "--mime-type", "-"], input=data[:262144]).decode().strip()


def archive_details(data, suffix, signals):
    if suffix == ".gz":
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as archive:
            body = archive.read(EXPANDED_LIMIT + 1)
        if len(body) > EXPANDED_LIMIT:
            return "gzip expanded-limit; partial inventory"
        signals.update(scan(body, PATTERNS))
        return f"gzip expanded={len(body)} inner-mime={mime_type(body)} inner-sha256={hashlib.sha256(body).hexdigest()}"
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = archive.infolist()
        size = sum(member.file_size for member in members)
        flags = Counter()
        extensions = Counter()
        total_read = 0
        for member in members[:MEMBER_LIMIT]:
            name = member.filename.replace("\\", "/")
            if (
                PurePosixPath(name).is_absolute()
                or ".." in PurePosixPath(name).parts
                or re.match(r"^\w:", name)
            ):
                flags["unsafe-path"] += 1
            if stat.S_ISLNK(member.external_attr >> 16):
                flags["symlink"] += 1
            if member.flag_bits & 1:
                flags["encrypted"] += 1
            elif not member.is_dir() and size <= EXPANDED_LIMIT and len(members) <= MEMBER_LIMIT:
                with archive.open(member) as stream:
                    body = stream.read(EXPANDED_LIMIT - total_read + 1)
                total_read += len(body)
                if total_read > EXPANDED_LIMIT:
                    raise ValueError("zip expansion limit")
                signals.update(scan(body, PATTERNS))
                flags["content-checked"] += 1
            ext = PurePosixPath(name).suffix.lower()
            extensions[
                ext
                if ext in CODE | {".txt", ".csv", ".json", ".layout", ".xml", ".md"}
                else "other"
            ] += 1
    return f"zip members={len(members)} expanded={size} checked-names={min(len(members), MEMBER_LIMIT)} ({counts(flags)}) types({counts(extensions)})"


def media_details(data, suffix, signals):
    result = json.loads(
        run(
            [
                "ffprobe",
                "-v",
                "error",
                "-protocol_whitelist",
                "pipe",
                "-show_entries",
                "stream=codec_type,codec_name,width,height:stream_tags:format=duration:format_tags",
                "-of",
                "json",
                "-i",
                "pipe:0",
            ],
            input=data,
            timeout=30,
        )
    )
    streams = []
    tags = {}
    for stream in result.get("streams", []):
        codec = stream.get("codec_name", "unknown")
        streams.append(
            f"{codec}:{stream['width']}x{stream['height']}" if "width" in stream else codec
        )
        tags.update(stream.get("tags", {}))
    fmt = result.get("format", {})
    tags.update(fmt.get("tags", {}))
    signals.update(scan(json.dumps(tags).encode(), PATTERNS))
    personal_tags = sum(
        bool(re.search("author|artist|comment|location|gps|owner|creator|copyright", k, re.I))
        for k in tags
    )
    detail = f"ffprobe streams={','.join(streams)} duration={fmt.get('duration', 'unknown')} tag-keys={len(tags)} attribution-or-location-keys={personal_tags}"
    if suffix == ".png":
        pos, metadata = 8, 0
        while pos + 12 <= len(data):
            size = int.from_bytes(data[pos : pos + 4], "big")
            metadata += data[pos + 4 : pos + 8] in (b"tEXt", b"zTXt", b"iTXt", b"eXIf")
            pos += size + 12
        detail += f" png-text-or-exif-chunks={metadata}"
    return detail


def workflow_details(doc):
    """Describe declared refs and explicit write grants, not comment tokens."""
    if not isinstance(doc, dict):
        return "workflow unrecognized schema"
    jobs = [job for job in (doc.get("jobs") or {}).values() if isinstance(job, dict)]
    scopes = [doc, *jobs]
    references = [
        obj["uses"]
        for job in jobs
        for obj in [job, *(job.get("steps") or [])]
        if isinstance(obj, dict) and isinstance(obj.get("uses"), str)
    ]
    external = [ref for ref in references if not ref.startswith("./") and "@" in ref]
    pinned = sum(bool(re.fullmatch(r"[0-9a-fA-F]{40}", ref.rsplit("@", 1)[1])) for ref in external)
    grants = 0
    for scope in scopes:
        permissions = scope.get("permissions")
        if permissions == "write-all":
            grants += 1  # one explicit write-all declaration, not an invented scope count
        elif isinstance(permissions, dict):
            grants += sum(value == "write" for value in permissions.values())
    triggers = doc.get("on", doc.get(True, {})) or {}
    trigger_target = (
        triggers == "pull_request_target"
        if isinstance(triggers, str)
        else ("pull_request_target" in triggers)
    )
    return (
        f"workflow external-actions={len(external)} sha-pinned={pinned} "
        f"write-grants={grants} pull_request_target={trigger_target}"
    )


def inspect_file(path, data, mode):
    suffix = path.suffix.lower()
    if mode == "120000":
        return "symlink target hashed; never followed", scan(data, PATTERNS)
    if suffix in (".gz", ".zip"):
        signals = Counter()
        return archive_details(data, suffix, signals), signals
    if suffix == ".e01":
        evidence = EWF(io.BytesIO(data))
        return (
            f"EWF segment headers sections={len(evidence.segment(0).sections)} logical-bytes={evidence.size} chunks={evidence.segment(0).chunk_count}",
            Counter(),
        )
    if suffix in MEDIA - {".svg"}:
        signals = Counter()
        return media_details(data, suffix, signals), signals
    if suffix == ".woff2":
        return (
            f"WOFF2 header verified={data[:4] == b'wOF2'} tables={int.from_bytes(data[12:14], 'big')} metadata-bytes={int.from_bytes(data[32:36], 'big')}",
            Counter(),
        )
    try:
        text = (
            data.decode("utf-16")
            if data.startswith((b"\xff\xfe", b"\xfe\xff"))
            else data.decode("utf-8-sig")
        )
    except UnicodeError:
        return "binary signature and byte hash", Counter()
    decoded = text.encode()
    signals = scan(decoded, PATTERNS)
    checks = ["encoding and privacy-marker scan"]
    if suffix in CODE or text.startswith("#!") or "Dockerfile" in path.name:
        signals.update(scan(decoded, CODE_PATTERNS))
        checks.append("source operation markers")
    if suffix == ".py":
        tree = ast.parse(data)
        checks.append(f"python-ast nodes={sum(1 for _ in ast.walk(tree))}")
    elif suffix in {".json", ".jsonl"}:
        if suffix == ".json":
            checks.append(f"JSON root={type(json.loads(text)).__name__}")
        else:
            records, other = 0, 0
            for line in filter(str.strip, text.splitlines()):
                try:
                    json.loads(line)
                    records += 1
                except ValueError:
                    other += 1
            checks.append(f"JSONL valid-records={records} non-record-lines={other}")
    elif suffix in {".xml", ".csproj", ".config", ".svg"} or (
        suffix == ".layout" and text.lstrip().startswith("<")
    ):
        checks.append(f"XML tree elements={sum(1 for _ in fromstring(data).iter())}")
    elif suffix in {".yaml", ".yml"}:
        doc = yaml.safe_load(text)
        checks.append("safe YAML parse")
        if path.as_posix().startswith(".github/workflows/"):
            checks.append(workflow_details(doc))
    elif suffix == ".toml":
        checks.append(f"TOML sections={len(tomllib.loads(text))}")
    elif suffix in (".csv", ".tsv"):
        reader = csv.reader(
            io.StringIO(text, newline=""), delimiter="\t" if suffix == ".tsv" else ","
        )
        checks.append(f"delimited records={sum(1 for _ in reader)}")
    elif suffix in {".js", ".cjs", ".mjs"}:
        run(
            [
                "node",
                "--input-type=" + ("commonjs" if suffix == ".cjs" else "module"),
                "--check",
                "-",
            ],
            input=decoded,
            timeout=20,
        )
        checks.append("JavaScript syntax")
    elif suffix == ".sh" or (
        text.startswith("#!") and re.search(r"\b(?:bash|sh)\b", text.splitlines()[0])
    ):
        run(["bash", "-n"], input=decoded, timeout=20)
        checks.append("shell syntax")
    return "; ".join(checks), signals


def scanner_counts(snapshot, scratch, paths, gitleaks, bandit):
    leaks, issues = defaultdict(Counter), defaultdict(Counter)
    linted = set()

    def relative(name):
        item = Path(name)
        return (item.relative_to(snapshot) if item.is_absolute() else item).as_posix()

    if gitleaks:
        report = scratch / "gitleaks.json"
        run(
            [
                gitleaks,
                "dir",
                "--no-banner",
                "--redact=100",
                "--exit-code",
                "0",
                "--max-archive-depth",
                "3",
                "--max-decode-depth",
                "2",
                "--report-format",
                "json",
                "--report-path",
                report,
                ".",
            ],
            cwd=snapshot,
        )
        for hit in json.loads(report.read_bytes()):
            # Gitleaks uses '!' for an entry in an archive. Only its tracked container is public.
            name = relative(hit["File"]).split("!", 1)[0]
            if name not in paths:
                raise ValueError("Unmapped Gitleaks file")
            leaks[name][hit["RuleID"]] += 1
    if bandit:
        report = scratch / "bandit.json"
        python_files = [f"./{p}" for p in paths if p.endswith(".py") and (snapshot / p).is_file()]
        if python_files:
            run(
                [
                    bandit,
                    "-q",
                    "--exit-zero",
                    "-s",
                    "B101",
                    "-f",
                    "json",
                    "-o",
                    report,
                    *python_files,
                ],
                cwd=snapshot,
            )
            result = json.loads(report.read_bytes())
            linted = {relative(p) for p in result["metrics"] if p != "_totals"}
            for error in result["errors"]:
                issues[relative(error["filename"])]["scan-error"] += 1
            for issue in result["results"]:
                issues[relative(issue["filename"])][
                    f"{issue['test_id']}-{issue['issue_severity']}"
                ] += 1
    return leaks, issues, linted


def inventory(root, output, gitleaks=None, bandit=None):
    root, output = Path(root).resolve(), Path(output).resolve()
    git = ["git", "-C", root]
    run([*git, "diff", "--cached", "--quiet", "HEAD", "--"])
    revision = run([*git, "rev-parse", "HEAD"]).decode().strip()
    records = run([*git, "ls-files", "--stage", "-z"]).split(b"\0")
    rows = {}
    with tempfile.TemporaryDirectory() as work:
        scratch = Path(work)
        snapshot = scratch / "tracked"
        snapshot.mkdir()
        for record in filter(None, records):
            header, rawname = record.split(b"\t", 1)
            mode, oid, stage = header.decode().split()
            name = os.fsdecode(rawname)
            if stage != "0" or mode not in {"100644", "100755", "120000"}:
                raise ValueError(f"Unsupported index entry: {name}")
            data = run([*git, "cat-file", "blob", oid])
            path = Path(name)
            mime = mime_type(data)
            if mode != "120000":
                target = snapshot / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            try:
                detail, signals = inspect_file(path, data, mode)
            except Exception as error:
                # Preserve coverage and make unparsed formats visible without logging payloads.
                detail, signals = (
                    f"format review incomplete ({type(error).__name__})",
                    scan(data, PATTERNS),
                )
            rows[name] = dict(
                revision=revision,
                path=name,
                git_mode=mode,
                bytes=len(data),
                sha256=hashlib.sha256(data).hexdigest(),
                mime=mime,
                format_checks=detail,
                signals=counts(signals),
            )
        leaks, issues, linted = scanner_counts(snapshot, scratch, rows, gitleaks, bandit)
    if any((root / name).resolve() == output for name in rows):
        raise ValueError("Refusing to overwrite an inventoried file")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="", dir=output.parent, delete=False
    ) as handle:
        writer = csv.DictWriter(handle, FIELDS)
        writer.writeheader()
        for name, row in rows.items():
            row["gitleaks"] = (
                counts(leaks[name]) if gitleaks and row["git_mode"] != "120000" else "not run"
            )
            if not name.endswith(".py"):
                row["bandit"] = "not applicable"
            elif name in linted or issues.get(name):
                row["bandit"] = counts(issues[name])
            else:
                row["bandit"] = "not run"
            writer.writerow(row)
    Path(handle.name).replace(output)
    return len(rows)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--root", type=Path, default=Path("."))
    cli.add_argument("--output", required=True, type=Path)
    cli.add_argument("--gitleaks", help="Gitleaks executable path or name on PATH")
    cli.add_argument("--bandit", help="Bandit executable path or name on PATH (B101 omitted)")
    args = cli.parse_args()
    print(
        f"Inventoried {inventory(args.root, args.output, args.gitleaks, args.bandit)} tracked files."
    )
