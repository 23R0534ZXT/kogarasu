"""Verify the freshly built 0.18.1 images on a disposable GitHub Linux runner.

This command never builds, pulls, publishes or authenticates. The calling workflow
must build the real Dockerfile with pull/no-cache/load and revision/version labels.
Only the uniquely labelled container created here is removed during cleanup.
"""

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
VERSION = "0.18.1"
OWNER_LABEL = "org.kogarasu.qualification.owner"
DRIVER_WEB = (
    "__init__.py",
    "agency.py",
    "browser_assets.py",
    "browser_origin.py",
    "erasure_jobs.py",
    "feature_catalog.py",
    "updates.py",
    "offline.py",
    "english.py",
    "incident_documents.py",
    "export_templates.py",
    "word_templates.py",
)
READERS = (
    "EvtxECmd",
    "AmcacheParser",
    "AppCompatCacheParser",
    "PECmd",
    "MFTECmd",
    "RECmd",
    "LECmd",
    "JLECmd",
    "SrumECmd",
    "WxTCmd",
    "RBCmd",
    "RecentFileCacheParser",
    "SQLECmd",
    "Shellbags",
    "WebCache",
    "SRUM",
)

# The probe uses only the stdlib until it imports the image's actual application.
# Commands capture their output so stdout contains exactly one JSON document.
PROBE = r"""
import hashlib
import importlib.metadata
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

def require(condition, message):
    if not condition:
        raise ValueError(message)

def digest(path):
    require(path.is_file() and not path.is_symlink(), "Missing regular image file: " + str(path))
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()

def command(args, timeout=120):
    process = subprocess.run(args, text=True, capture_output=True, timeout=timeout)
    record = {"command": args, "returncode": process.returncode,
              "stdout": process.stdout, "stderr": process.stderr}
    result["commands"].append(record)
    require(process.returncode == 0, "Image command failed: " + repr(record))
    return process.stdout

result = {"kind": KIND, "uid": os.getuid(), "python": sys.version,
          "files": {}, "commands": [], "libraries": {}}
try:
    require(sys.version_info[:2] == (3, 12), "The image requires Python 3.12")
    require(os.getuid() == (10001 if KIND == "host" else 0), "Wrong runtime user")
    result["pid1_status"] = Path("/proc/1/status").read_text()
    uid = re.search(r"^Uid:\s+(\d+)", result["pid1_status"], re.M)
    require(uid and int(uid[1]) == result["uid"], "The service has the wrong uid")
    for name, expected in EXPECTED.items():
        actual = digest(Path(name))
        result["files"][name] = actual
        require(actual == expected, "Checkout/image mismatch: " + name)
    actual_python = {str(path) for path in Path("/app/src/fireblade").rglob("*.py")}
    expected_python = {name for name in EXPECTED if name.startswith("/app/src/") and name.endswith(".py")}
    require(actual_python == expected_python, "Unexpected or missing application Python files")
    import fireblade
    result["version"] = fireblade.__version__
    require(result["version"] == "0.18.1", "Wrong application version")
    project = tomllib.loads(Path("/app/pyproject.toml").read_text())["project"]
    require(project["version"] == result["version"], "Project/package versions disagree")
    requirements = Path("/app/requirements-" + ("core" if KIND == "host" else "driver") + ".txt")
    for line in requirements.read_text().splitlines():
        match = re.match(r"^([A-Za-z0-9._-]+)(?:\[[^]]+\])?\s*(==[^;,\s]+)?", line)
        if match:
            name, pin = match.groups()
            installed = importlib.metadata.version(name)
            result["libraries"][name] = installed
            require(not pin or installed == pin[2:], "Installed dependency differs: " + name)
    command([sys.executable, "-m", "pip", "check"])
    if KIND == "driver":
        versions = json.loads(command(["docker", "version", "--format", "{{json .}}"] ))
        require(versions.get("Client") and versions.get("Server"), "Docker daemon is unavailable")
        require(versions["Client"]["Version"] == "29.0.0", "Wrong bundled Docker CLI version")
        result["docker_version"] = versions
        result["docker_info"] = json.loads(command(["docker", "info", "--format", "{{json .}}"] ))
    else:
        from fireblade.core.collection import ToolPack
        from fireblade.core.external_archives import KINDS, available
        pack = ToolPack(Path("/opt/fireblade/tools"))
        result["readers"] = {name: pack.available(name) for name in READERS if name not in {"WebCache", "SRUM"}}
        require(all(result["readers"].values()), "A .NET reader is missing")
        result["archive_kinds"] = {kind: available(kind) for kind in sorted(KINDS)}
        require(all(result["archive_kinds"].values()), "An archive command is missing")
        runtimes = command(["dotnet", "--list-runtimes"])
        require(re.search(r"Microsoft.NETCore.App 10\.", runtimes), "Missing .NET 10 runtime")
        command(["dotnet", "/opt/fireblade/tools/Shellbags/Shellbags.dll", "--help"])
        for args in (
            ["mmls", "-V"], ["libreoffice", "--version"], ["bsdtar", "--version"],
            ["gpg", "--version"], ["openssl", "version"],
            ["/opt/fireblade/archive-tools/7zz", "i"],
            ["/opt/fireblade/archive-tools/age", "--version"],
            ["/opt/fireblade/tools/Hayabusa/hayabusa", "dfir-timeline", "--help"],
            ["/opt/fireblade/tools/Chainsaw/chainsaw", "--help"],
        ):
            command(args)
        manifest = json.loads(Path("/app/config/forensic-toolchain.json").read_text())
        installed = json.loads(Path("/opt/fireblade/tools/manifest.json").read_text())
        require(manifest == installed, "Installed forensic manifest differs from checkout")
        worker = "/opt/kogarasu/volweb-worker/bin/python"
        command([worker, "-m", "pip", "check"])
        worker_info = json.loads(command([worker, "-c",
            "import importlib.metadata,json,kogarasu_volweb_worker,pathlib; "
            "print(json.dumps({'root':str(pathlib.Path(kogarasu_volweb_worker.__file__).parent),"
            "'versions':{n:importlib.metadata.version(n) for n in "
            "['kogarasu-volweb-worker','volatility3','capstone','pefile','pillow','pycryptodome','yara-python']}}))"]))
        result["worker"] = worker_info
        require(worker_info["versions"]["kogarasu-volweb-worker"] == "1.0.0", "Wrong worker version")
        require(worker_info["versions"]["volatility3"] == "2.28.0", "Wrong Volatility version")
        worker_root = Path(worker_info["root"])
        require(worker_root.is_relative_to("/opt/kogarasu/volweb-worker"), "Worker outside its environment")
        result["worker_files"] = {}
        for name, expected in WORKER_EXPECTED.items():
            actual = digest(worker_root / name)
            result["worker_files"][name] = actual
            require(actual == expected, "Checkout/worker mismatch: " + name)
        upstream = Path("/opt/kogarasu/volweb-worker/upstream")
        memory = json.loads((upstream / "memory-toolchain.json").read_text())
        require(memory == MEMORY_MANIFEST, "Installed memory manifest differs from checkout")
        result["worker_upstream"] = {}
        for name in ("volweb_stable", "volweb_main", "volatility"):
            source = memory[name]
            archive = upstream / (name + "-" + source["commit"] + ".tar.gz")
            actual = digest(archive)
            result["worker_upstream"][archive.name] = actual
            require(actual == source["sha256"], "Wrong pinned worker source: " + name)
            require((upstream / (name + "-LICENSE.txt")).stat().st_size > 0, "Missing upstream license")
        require((upstream / "kogarasu-volweb-worker.tar.gz").stat().st_size > 0, "Missing worker source archive")
        result["worker_catalogs"] = {}
        for family in ("linux", "windows"):
            entries = json.loads(command([worker, "-m", "kogarasu_volweb_worker", "catalog", "--os", family]))
            bundled = json.loads((Path("/opt/kogarasu/volweb-worker/catalog") / (family + ".json")).read_text())
            require(isinstance(entries, list) and entries, "Empty worker catalog: " + family)
            require(entries == bundled, "Runtime/bundled worker catalogs differ: " + family)
            require(any(entry.get("available") for entry in entries), "No working memory plugin: " + family)
            result["worker_catalogs"][family] = {"count": len(entries),
                "available": sum(bool(entry.get("available")) for entry in entries),
                "sha256": hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()}
    result["passed"] = True
except Exception as error:
    result.update(passed=False, error=str(error))
print(json.dumps(result, indent=2))
sys.exit(0 if result["passed"] else 1)
"""


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def source_files(kind):
    """The actual COPY contract, including all browser assets and worker sources."""
    paths = [
        ROOT / name
        for name in (
            "pyproject.toml",
            "README.md",
            "LICENSE",
            "licenses/THIRD_PARTY.md",
            "licenses/Kogarasu-MIT.txt",
            "src/fireblade/__init__.py",
            f"requirements-{'core' if kind == 'host' else 'driver'}.txt",
        )
    ]
    trees = ["src/fireblade/core", "src/fireblade/web/static"]
    if kind == "host":
        trees.extend(("src/fireblade/runtime", "src/fireblade/web"))
        paths.extend(
            ROOT / name
            for name in (
                "config/forensic-toolchain.json",
                "scripts/fetch_readers.py",
                "scripts/install_archive_tools.py",
            )
        )
    else:
        paths.extend(ROOT / "src/fireblade/web" / name for name in DRIVER_WEB)
    for tree in trees:
        paths.extend(
            path
            for path in (ROOT / tree).rglob("*")
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
        )
    expected = {
        "/app/" + path.relative_to(ROOT).as_posix(): sha256(path) for path in sorted(set(paths))
    }
    worker = {}
    if kind == "host":
        expected["/usr/local/bin/fireblade-entrypoint"] = sha256(
            ROOT / "deploy/host/docker-entrypoint.sh"
        )
        worker_root = ROOT / "integrations/volweb-worker/src/kogarasu_volweb_worker"
        worker = {
            path.relative_to(worker_root).as_posix(): sha256(path)
            for path in sorted(worker_root.rglob("*"))
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc"
        }
    return expected, worker


class Evidence:
    def __init__(self, out):
        self.out = out
        self.index = 0

    def command(self, args, *, input_text=None, check=True, timeout=180):
        self.index += 1
        started = time.monotonic()
        completed = subprocess.run(
            args, cwd=ROOT, input=input_text, text=True, capture_output=True, timeout=timeout
        )
        record = {
            "command": args,
            "returncode": completed.returncode,
            "seconds": time.monotonic() - started,
            "stdout": completed.stdout,
            "stderr": completed.stderr,
        }
        (self.out / f"command-{self.index:02d}.json").write_text(
            json.dumps(record, indent=2) + "\n"
        )
        if check and completed.returncode:
            raise RuntimeError(
                f"Command failed ({completed.returncode}): {args!r}: {completed.stderr[-2000:]}"
            )
        return completed

    def docker(self, *args, **kwargs):
        return self.command(["docker", *args], **kwargs)

    def write(self, name, data):
        (self.out / name).write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def get_url(url):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=5) as response:
        data = response.read(16 * 1024**2 + 1)
        require(len(data) <= 16 * 1024**2, "Oversized service response")
        require(response.status == 200, "Service did not return HTTP 200")
        return data


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kind", choices=("host", "driver"), required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    if (out / "result.json").exists():
        parser.error("Use a fresh qualification output directory")
    evidence = Evidence(out)
    owner = uuid4().hex
    name = f"kogarasu-0181-{args.kind}-{owner[:12]}"
    container = ""
    report = {
        "schema": 1,
        "kind": args.kind,
        "image": args.image,
        "passed": False,
        "started_utc": datetime.now(UTC).isoformat(),
        "owner": owner,
        "github_run_id": os.environ.get("GITHUB_RUN_ID"),
        "github_run_attempt": os.environ.get("GITHUB_RUN_ATTEMPT"),
    }
    started = time.monotonic()
    try:
        require(sys.platform == "linux" and platform.machine() == "x86_64", "Requires Linux/amd64")
        require(
            os.environ.get("GITHUB_ACTIONS") == "true",
            "Requires a disposable GitHub Actions runner",
        )
        require(
            os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted",
            "Requires a GitHub-hosted runner",
        )
        head = evidence.command(["git", "rev-parse", "HEAD"]).stdout.strip()
        require(head == os.environ.get("GITHUB_SHA"), "Checkout HEAD differs from GITHUB_SHA")
        require(
            not evidence.command(["git", "diff", "--name-only", "HEAD", "--"]).stdout.strip(),
            "Tracked files differ from HEAD",
        )
        require(
            tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"] == VERSION,
            "Checkout is not version 0.18.1",
        )
        expected, worker = source_files(args.kind)
        report.update(commit=head, expected_files=len(expected), expected_worker_files=len(worker))
        evidence.write(
            "checkout.json",
            {
                "head": head,
                "files": expected,
                "worker": worker,
                "inputs": {
                    name: sha256(ROOT / name)
                    for name in (
                        "Dockerfile",
                        "deploy/host/Dockerfile.driver",
                        ".dockerignore",
                        "config/forensic-toolchain.json",
                        "config/memory-toolchain.json",
                    )
                },
            },
        )
        evidence.docker("version")
        evidence.docker("info")
        evidence.command(["df", "-h"])
        image = json.loads(evidence.docker("image", "inspect", args.image).stdout)[0]
        evidence.write("image-inspect.json", image)
        image_id = image["Id"]
        require(image["Os"] == "linux" and image["Architecture"] == "amd64", "Wrong image platform")
        labels = image["Config"].get("Labels") or {}
        require(
            labels.get("org.opencontainers.image.version") == VERSION,
            "Missing/wrong image version label",
        )
        require(
            labels.get("org.opencontainers.image.revision") == head,
            "Image label differs from checkout HEAD",
        )
        report["image_id"] = image_id
        command = [
            "run",
            "--detach",
            "--pull=never",
            "--name",
            name,
            "--label",
            f"{OWNER_LABEL}={owner}",
            "--publish",
            "127.0.0.1::8080",
        ]
        if args.kind == "host":
            require(
                image["Config"].get("Entrypoint") == ["/usr/local/bin/fireblade-entrypoint"],
                "Host does not have the real entrypoint",
            )
            require(
                image["Config"].get("Cmd", [])[:4] == ["python", "-m", "fireblade.web", "serve"],
                "Host does not have the real service command",
            )
            command.append(image_id)
        else:
            require(not image["Config"].get("Entrypoint"), "Unexpected driver entrypoint")
            require(
                image["Config"].get("Cmd", [])[:4]
                == ["python", "-m", "fireblade.web.agency", "serve"],
                "Driver does not have the real service command",
            )
            require(Path("/var/run/docker.sock").is_socket(), "CI Docker socket is unavailable")
            require(
                not evidence.docker(
                    "ps", "--all", "--filter", "label=fireblade.role=case", "--format", "{{.ID}}"
                ).stdout.strip(),
                "Refusing to attach the driver to a daemon that owns existing case containers",
            )
            root = "/data/qualification-" + owner
            command.extend(
                (
                    "--mount",
                    "type=bind,source=/var/run/docker.sock,target=/var/run/docker.sock",
                    image_id,
                    "python",
                    "-m",
                    "fireblade.web.agency",
                    "serve",
                    "--volumes",
                    root + "/volumes",
                    "--certificates",
                    root + "/certificates",
                    "--host-volumes",
                    root + "/volumes",
                    "--host-certificates",
                    root + "/certificates",
                    "--image",
                    image_id,
                    "--host",
                    "0.0.0.0",
                    "--port",
                    "8080",
                )
            )
        # If run partially fails, cleanup can still identify only this unique name/label.
        container = name
        container_id = evidence.docker(*command).stdout.strip()
        require(re.fullmatch(r"[0-9a-f]{64}", container_id), "Docker did not return a container ID")
        container = container_id
        details = json.loads(evidence.docker("inspect", container).stdout)[0]
        evidence.write("container-start.json", details)
        require(details["Image"] == image_id, "Container did not use the inspected image")
        bindings = details["NetworkSettings"]["Ports"]["8080/tcp"]
        require(
            len(bindings) == 1 and bindings[0]["HostIp"] == "127.0.0.1",
            "Service is not bound to loopback",
        )
        url = "http://127.0.0.1:" + bindings[0]["HostPort"]
        report["url"] = url
        deadline = time.monotonic() + 90
        while True:
            try:
                health = json.loads(get_url(url + "/health"))
                break
            except (OSError, ValueError, urllib.error.URLError):
                if time.monotonic() >= deadline:
                    raise TimeoutError("Image did not become healthy in 90 seconds") from None
                time.sleep(1)
        evidence.write("health.json", health)
        require(
            health.get("status") == "ok" and health.get("version") == VERSION,
            "Wrong service health/version",
        )
        require(
            health.get("cases") == 0 and health.get("errors") == 0,
            "Image did not start with a clean library",
        )
        if args.kind == "driver":
            require(
                health.get("open") == 0
                and health.get("containers") == 0
                and not health.get("lifecycle_error"),
                "Driver found unexpected case containers",
            )
        else:
            settings = json.loads(get_url(url + "/api/settings"))
            evidence.write("settings.json", settings)
            require(set(settings.get("readers", {})) == set(READERS), "Wrong set of 16 readers")
            require(
                all(value is True for value in settings["readers"].values())
                and settings.get("hayabusa") is True,
                "Image reports missing readers",
            )
        home = get_url(url + "/")
        (out / "home.html").write_bytes(home)
        require(b"Kogarasu" in home, "Image did not serve its application home page")
        assets = {}
        for asset in ("app.css", "app.js", "review.js", "investigation.js"):
            actual = hashlib.sha256(get_url(url + "/static/" + asset)).hexdigest()
            require(
                actual == sha256(ROOT / "src/fireblade/web/static" / asset),
                "HTTP asset differs: " + asset,
            )
            assets[asset] = actual
        evidence.write("http-assets.json", assets)
        prelude = "\n".join(
            f"{key} = {value!r}"
            for key, value in {
                "KIND": args.kind,
                "EXPECTED": expected,
                "WORKER_EXPECTED": worker,
                "READERS": READERS,
                "MEMORY_MANIFEST": json.loads((ROOT / "config/memory-toolchain.json").read_text()),
            }.items()
        )
        probe = prelude + "\n" + PROBE
        (out / "image-probe.py").write_text(probe, encoding="utf-8")
        completed = evidence.docker(
            "exec",
            "--user",
            "10001" if args.kind == "host" else "0",
            "--interactive",
            container,
            "python",
            "-",
            input_text=probe,
            check=False,
            timeout=420,
        )
        runtime = json.loads(completed.stdout)
        evidence.write("image-runtime.json", runtime)
        require(
            completed.returncode == 0 and runtime.get("passed") is True,
            "Image runtime probe failed: " + str(runtime.get("error")),
        )
        require(
            evidence.command(["git", "rev-parse", "HEAD"]).stdout.strip() == head,
            "Checkout revision changed during qualification",
        )
        require(
            not evidence.command(["git", "diff", "--name-only", "HEAD", "--"]).stdout.strip(),
            "Tracked files changed during qualification",
        )
        report["passed"] = True
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        RuntimeError,
        subprocess.SubprocessError,
    ) as error:
        report["error"] = str(error)
        print(f"Image qualification failed: {error}", file=sys.stderr)
    finally:
        if container:
            try:
                inspected = evidence.docker("inspect", container, check=False)
                if inspected.returncode == 0:
                    details = json.loads(inspected.stdout)[0]
                    evidence.write("container-final.json", details)
                    require(
                        (details["Config"].get("Labels") or {}).get(OWNER_LABEL) == owner,
                        "Refusing cleanup of a container owned by another run",
                    )
                    logs = evidence.docker("logs", details["Id"], check=False)
                    (out / "container.log").write_text(logs.stdout + logs.stderr, encoding="utf-8")
                    evidence.docker("rm", "--force", details["Id"])
                    report["cleanup"] = "removed-own-container"
                else:
                    report["cleanup"] = "container-absent"
            except (
                OSError,
                ValueError,
                KeyError,
                TypeError,
                RuntimeError,
                subprocess.SubprocessError,
            ) as error:
                report.update(passed=False, cleanup_error=str(error))
        report["seconds"] = time.monotonic() - started
        evidence.write("result.json", report)
    print(json.dumps(report, indent=2))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
