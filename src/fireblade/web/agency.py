"""The Host driver: one container per case.

The Host used to serve the whole library from a single container. A case is now an
object of its own: opening it creates a container that mounts that case's volume alone,
and destroying the case stops the container, wipes the volume and deletes the folder —
certificate apart, which is written outside the volume.

The driver analyses nothing: it lists, creates, opens, proxies and destroys. Its image
therefore carries neither Qt, nor .NET, nor the readers.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import NamedTuple
from urllib.parse import parse_qs, quote

import httpx
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from fireblade.core.case_destruction import case_output_path, destroy_case, outside_entries
from fireblade.core.destruction_certificate import verified_attachments
from fireblade.core.investigations import InvestigationLibrary
from fireblade.core.timestamps import case_time
from fireblade.web import english, erasure_jobs, feature_catalog
from fireblade.web.browser_assets import version_browser_assets
from fireblade.web.browser_origin import BrowserOrigin
from fireblade.web.updates import HOST_IMAGE, Checker

STATIC = Path(__file__).with_name("static")
CASE_ID = re.compile(r"^[0-9a-f]{32}$")
ARCHIVE_INVENTORY = re.compile(r"api/cases/([0-9a-f]{32})/memory/sources/[0-9a-f]{64}/members")
CASE_LABEL = "fireblade.case"
ROLE_LABEL = "fireblade.role"
DRIVER_LABEL = "fireblade.driver"
# Headers that belong to one hop: forwarding them makes httpx recompute the wrong ones.
HOP_BY_HOP = {
    "host",
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
}
ACTIVE_STATES = {"running", "paused", "restarting"}


class DockerError(RuntimeError):
    """The docker command refused: its message is the answer, not a traceback."""


class VolumeIsolationError(ValueError):
    """A case volume cannot be safely opened or erased by the driver."""


class Docker:
    """The docker CLI, run as a subprocess.

    The command line rather than a client library: every decision this driver takes is
    tested with a fake binary, and the socket stays the only privileged thing in the
    picture.
    """

    def __init__(self, executable="docker", timeout: float = 180):
        self.command = [executable] if isinstance(executable, str) else list(executable)
        self.timeout = timeout

    def run(self, *args: str, check: bool = True) -> str:
        try:
            completed = subprocess.run(
                [*self.command, *args], capture_output=True, text=True, timeout=self.timeout
            )
        except FileNotFoundError as exc:
            raise DockerError(f"docker is not available: {exc}") from exc
        except subprocess.TimeoutExpired as exc:
            raise DockerError(f"docker {args[0]} timed out after {self.timeout:.0f}s") from exc
        if check and completed.returncode != 0:
            lines = (completed.stderr or completed.stdout or "").strip().splitlines()
            raise DockerError(f"docker {args[0]}: {lines[-1] if lines else completed.returncode}")
        return completed.stdout.strip()


class DockerInstance(NamedTuple):
    identifier: str
    state: str
    image: str


class CaseContainer:
    """One case, one container: born when the case is opened, gone when it is destroyed."""

    def __init__(
        self,
        docker,
        identifier: str,
        *,
        volume,
        image: str = f"{HOST_IMAGE}:latest",
        network: str = "fireblade-cases",
        port: int = 8080,
        name: str = "",
        env=None,
    ):
        if not CASE_ID.match(identifier or ""):
            raise ValueError("A case identifier is 32 hexadecimal characters")
        self.docker = docker
        self.identifier = identifier
        self.volume = Path(volume).absolute()
        # Leave room for the full case ID in Docker's single DNS label (63 bytes).
        self.driver_id = hashlib.sha256(os.fsencode(self.volume.parent)).hexdigest()[:12]
        self.image = image
        self.network = network
        self.port = port
        self.name = name or f"fireblade-case-{self.driver_id}-{identifier}"
        self.env = dict(env or {})

    @property
    def url(self) -> str:
        # On the private network the container's name is its address; nothing is published.
        return f"http://{self.name}:{self.port}"

    def inspect_owned(self, reference: str, *, checked: bool = False) -> DockerInstance | None:
        """Return Docker's immutable ID, state and image only for this case's mount."""
        details = self.docker.run(
            "container",
            "inspect",
            "-f",
            "{{.Id}}\n{{.State.Status}}\n{{.Image}}\n{{json .Config.Labels}}\n{{json .Mounts}}",
            reference,
            check=checked,
        ).splitlines()
        if len(details) != 5:
            if checked:
                raise DockerError("Could not verify the case container's state and ownership.")
            return None
        container_id, state, image, labels_json, mounts_json = details
        labels = json.loads(labels_json) or {}
        mounts = json.loads(mounts_json)
        bound_here = any(
            mount.get("Type") == "bind" and mount.get("Source") == str(self.volume)
            for mount in mounts
        )
        if (
            labels.get(ROLE_LABEL) != "case"
            or labels.get(CASE_LABEL) != self.identifier
            or labels.get(DRIVER_LABEL, self.driver_id) != self.driver_id
        ):
            if checked and bound_here:
                raise DockerError(
                    "A container mounts this case but its ownership cannot be verified."
                )
            return None
        library = [m for m in mounts if m.get("Destination") == "/data/library"]
        if (
            len(library) == 1
            and library[0].get("Type") == "bind"
            and library[0].get("Source") == str(self.volume)
        ):
            return DockerInstance(container_id, state, image)
        if checked and bound_here:
            raise DockerError("A container mounts this case outside its expected library.")
        return None

    def state(self) -> str:
        instance = self.inspect_owned(self.name)
        return instance.state if instance else ""

    def exists(self) -> bool:
        return bool(self.state())

    def running(self) -> bool:
        return self.state() == "running"

    def create(self) -> None:
        """The case's own service, over that case's volume and nothing else."""
        self.docker.run(
            "run",
            "-d",
            "--name",
            self.name,
            "--label",
            f"{CASE_LABEL}={self.identifier}",
            "--label",
            f"{ROLE_LABEL}=case",
            "--label",
            f"{DRIVER_LABEL}={self.driver_id}",
            "--network",
            self.network,
            "--restart",
            "no",
            "-e",
            "FIREBLADE_EDITION=case",
            *[part for key, value in self.env.items() for part in ("-e", f"{key}={value}")],
            "-v",
            f"{self.volume}:/data/library",
            self.image,
            "python",
            "-m",
            "fireblade.web",
            "serve",
            "--root",
            "/data/library",
            "--host",
            "0.0.0.0",
            "--port",
            str(self.port),
            "--tools",
            "/opt/fireblade/tools",
        )

    def start(self) -> None:
        instance = self.inspect_owned(self.name)
        if not instance:
            raise DockerError(f"case {self.identifier[:8]}: container is unavailable")
        self.docker.run("start", instance.identifier)

    def stop(self) -> None:
        instance = self.inspect_owned(self.name)
        if instance:
            self.docker.run("stop", instance.identifier)

    def remove(self) -> None:
        instance = self.inspect_owned(self.name)
        if instance:
            self.docker.run("rm", "-f", instance.identifier)

    def current_image_id(self) -> str:
        instance = self.inspect_owned(self.name)
        return instance.image if instance else ""

    def wanted_image_id(self) -> str:
        """The image this driver would build it from now; empty when it is not local."""
        return self.docker.run(
            "image", "inspect", "-f", "{{.Id}}", str(self.image), check=False
        ).strip()

    def follows(self, image_id: str | None = None) -> bool:
        """True when the container already runs the image this driver is configured with.

        Compared by image id, not by name: `docker pull` moves the tag, and a case that
        kept running yesterday's image would be an upgrade that never happened.
        """
        wanted = self.wanted_image_id()
        if not wanted:
            return True  # not pulled locally: docker will fetch it when it creates
        return (self.current_image_id() if image_id is None else image_id) == wanted

    def wait_healthy(self, timeout: float = 25.0) -> None:
        """A case answers /health in a few seconds; past that, the container is not starting."""
        deadline = time.monotonic() + timeout
        with httpx.Client(timeout=1.5, trust_env=False) as client:
            while time.monotonic() < deadline:
                try:
                    if client.get(f"{self.url}/health").status_code == 200:
                        return
                except httpx.HTTPError:
                    pass
                time.sleep(0.3)
        raise DockerError(f"case {self.identifier[:8]}: no answer on /health after {timeout:.0f}s")

    def busy(self) -> bool:
        """An idle report must be explicit. Unavailable/older services are not evictable."""
        try:
            with httpx.Client(timeout=2.0, trust_env=False) as client:
                answer = client.get(f"{self.url}/health")
                return answer.status_code != 200 or answer.json().get("busy") is not False
        except (httpx.HTTPError, ValueError, AttributeError):
            return True


def tagged(docker) -> list:
    """Every container that carries a case label, as (identifier, name)."""
    out = docker.run(
        "ps",
        "-a",
        "--filter",
        f"label={ROLE_LABEL}=case",
        "--format",
        '{{.Names}}|{{.Label "fireblade.case"}}',
        check=False,
    )
    found = []
    for line in out.splitlines():
        name, _, identifier = line.partition("|")
        if name.strip() and CASE_ID.match(identifier.strip()):
            found.append((identifier.strip(), name.strip()))
    return found


def _chown_tree(root, uid, gid):
    """Hand the volume to the case container's own user.

    The image runs as uid 10001; a volume created by the driver as root would be
    unreadable for it, and the case would list as a permission error.
    """
    if not hasattr(os, "chown"):
        return
    for current, folders, names in os.walk(root):
        for name in [*folders, *names]:
            try:
                os.chown(Path(current) / name, uid, gid, follow_symlinks=False)
            except OSError:
                pass
    try:
        os.chown(root, uid, gid, follow_symlinks=False)
    except OSError:
        pass


class Volumes:
    """One folder per case: the case, its exports, its archives, and nothing else."""

    def __init__(self, root):
        self.root = Path(root)

    def folder(self, identifier: str) -> Path:
        if not CASE_ID.match(identifier or ""):
            raise ValueError("A case identifier is 32 hexadecimal characters")
        return self.root / identifier

    def library(self, identifier: str) -> Path:
        """The library root of that volume: what the case's container serves.

        The volume root *is* the library root, which is how the service reads a case
        directory: the case, its exports, its archives and the certificate annexes sit
        side by side, and all of them disappear with the volume.
        """
        return self.folder(identifier)

    def case_folder(self, identifier: str) -> Path:
        return self.library(identifier) / identifier

    def has(self, identifier: str) -> bool:
        try:
            return (self.case_folder(identifier) / "case.json").is_file()
        except ValueError:
            return False

    def create(
        self,
        name: str,
        description: str = "",
        environment: str = "unspecified",
        uid=None,
        gid=None,
        display_timezone="UTC",
    ) -> dict:
        """Create the volume and the case in it; the container comes when it is opened.

        The library names its own cases, so the volume is built beside its final name and
        takes that name once it is known: a case folder and its volume always agree.
        """
        self.root.mkdir(parents=True, exist_ok=True)
        staging = self.root / (".staging-" + uuid.uuid4().hex[:12])
        try:
            data = InvestigationLibrary(staging).create(
                name, description, environment, display_timezone=display_timezone
            )
            for extra in ("exports", "archives"):
                (staging / extra).mkdir(exist_ok=True)
            target = self.root / data["id"]
            if target.exists():
                raise ValueError("A case with that identifier already exists")
            staging.rename(target)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        if uid is not None:
            _chown_tree(target, uid, gid if gid is not None else uid)
        return data

    def cases(self) -> dict:
        """Every case in the volumes, read from its register.

        An anomaly is reported, never repaired and never deleted: a folder that is not a
        case may be somebody's evidence.
        """
        found, errors = [], []
        if not self.root.is_dir():
            return {"root": str(self.root), "cases": found, "errors": errors}
        for folder in sorted(self.root.iterdir()):
            if folder.name.startswith(".") or folder.is_symlink() or not folder.is_dir():
                continue
            if not CASE_ID.match(folder.name):
                errors.append(f"{folder.name}: not a case folder")
                continue
            try:
                data = InvestigationLibrary(folder).read(folder.name)
            except (OSError, ValueError) as exc:
                errors.append(f"{folder.name}: {exc}")
                continue
            found.append(
                {
                    "id": folder.name,
                    "name": data.get("name", ""),
                    "status": data.get("status", ""),
                    "environment": data.get("environment", ""),
                    "display_timezone": data.get("display_timezone", "UTC"),
                    "created": data.get("created", ""),
                    "updated": data.get("updated", ""),
                }
            )
        return {"root": str(self.root), "cases": found, "errors": errors}

    def remove(self, identifier: str) -> None:
        """Finalize an already emptied volume; never erase unrecorded residual files."""
        volume = self.folder(identifier).absolute()
        if not volume.exists() and not volume.is_symlink():
            return
        if volume.resolve() != volume or not volume.is_dir():
            raise VolumeIsolationError("The case volume is not a physical directory.")
        directories = []

        def failed(error):
            raise error

        # Validate the whole tree before removing any directory. rmdir, unlike
        # recursive deletion, also refuses a new file appearing after validation.
        for current, children, files in os.walk(volume, followlinks=False, onerror=failed):
            root = Path(current)
            if (
                root.resolve() != root
                or files
                or any((root / child).resolve() != root / child for child in children)
            ):
                raise VolumeIsolationError(
                    "The case volume still contains residual files or links."
                )
            directories.append(root)
        for directory in sorted(directories, key=lambda path: len(path.parts), reverse=True):
            directory.rmdir()
        if volume.exists():
            raise OSError("The case volume still exists after final cleanup.")


class _CaseLease:
    """A proxy reservation that remains active until its response stream closes."""

    def __init__(self, agency, identifier, case):
        self.agency, self.identifier, self.case = agency, identifier, case
        self.released = False

    def release(self):
        with self.agency.lock:
            if not self.released:
                self.released = True
                self.agency.active[self.identifier] -= 1
                if not self.agency.active[self.identifier]:
                    del self.agency.active[self.identifier]


class Agency:
    """The driver's decisions, without HTTP: one container per case, and nothing after it."""

    def __init__(
        self,
        volumes,
        certificates="",
        docker=None,
        *,
        image: str = f"{HOST_IMAGE}:latest",
        network: str = "fireblade-cases",
        max_open: int = 3,
        host_volumes="",
        host_certificates="",
        case_uid: int = 10001,
        case_gid: int = 10001,
    ):
        self.volumes = volumes if isinstance(volumes, Volumes) else Volumes(volumes)
        self.volumes.root.mkdir(parents=True, exist_ok=True)
        self.certificates = Path(certificates or (self.volumes.root.parent / "certificates"))
        self.certificates.mkdir(parents=True, exist_ok=True)
        # A driver that runs in a container reads /data/volumes and asks the daemon for
        # a mount; the daemon only understands paths on the host. Two names, one folder.
        self.host_volumes = Path(host_volumes) if host_volumes else self.volumes.root
        self.host_certificates = Path(host_certificates) if host_certificates else self.certificates
        # The case image's user: the volume it mounts has to belong to it.
        self.case_uid = case_uid
        self.case_gid = case_gid
        self.docker = docker if isinstance(docker, Docker) else Docker(docker or "docker")
        self.image = image
        self.network = network
        self.max_open = max(1, int(max_open))
        self.opened = collections.OrderedDict()
        self.lock = threading.RLock()
        self.active = collections.Counter()
        self.erasing = set()
        self.lifecycle_error = ""

    # -- one case, one container ------------------------------------------

    def container(
        self, identifier: str, *, existing_name: str = "", adopt_legacy: bool = True
    ) -> CaseContainer:
        self.volumes.folder(identifier)  # validated here, not in a docker argument
        environment = {"FIREBLADE_CERTIFICATES": str(self.host_certificates)}
        for key in ("FIREBLADE_FEEDBACK_URL", "FIREBLADE_OFFLINE"):
            if key in os.environ:
                environment[key] = os.environ[key]
        case = CaseContainer(
            self.docker,
            identifier,
            volume=self.host_volumes / identifier,
            image=self.image,
            network=self.network,
            env=environment,
        )
        # Pre-0.15 containers used a short, daemon-wide name. Adopt one only if
        # its role, full case ID and actual library bind mount all belong here.
        legacy_name = f"fireblade-case-{identifier[:8]}"
        if existing_name:
            if existing_name == legacy_name:
                case.name = legacy_name
        elif adopt_legacy and case.inspect_owned(legacy_name):
            case.name = legacy_name
        return case

    def managed_containers(self):
        for identifier, name in tagged(self.docker):
            case = self.container(identifier, existing_name=name)
            if case.name == name:
                instance = case.inspect_owned(name)
                if instance:
                    yield case, instance

    def cases(self) -> dict:
        return self.volumes.cases()

    def create(
        self,
        name: str,
        description: str = "",
        environment: str = "unspecified",
        display_timezone: str = "UTC",
    ) -> dict:
        return self.volumes.create(
            name,
            description,
            environment,
            uid=self.case_uid,
            gid=self.case_gid,
            display_timezone=display_timezone,
        )

    def _require_single_case(self, identifier: str, action: str) -> None:
        # A damaged or missing manifest does not make another case's files disposable.
        host_path = self.host_volumes / identifier
        try:
            others = sorted(
                entry.name
                for entry in self.volumes.library(identifier).iterdir()
                if entry.name != identifier and CASE_ID.fullmatch(entry.name)
            )
        except OSError as exc:
            raise VolumeIsolationError(
                f"{action} refused: could not verify case ownership at {host_path}."
            ) from exc
        if others:
            raise VolumeIsolationError(
                f"{action} refused: this volume also contains case(s) {', '.join(others)}. "
                f"Preserve the volume at {host_path} and recover those cases before retrying."
            )

    def open(self, identifier: str) -> CaseContainer:
        """The case's container, running and answering; created the first time it is needed."""
        with self.lock:
            if identifier in self.erasing:
                raise DockerError("This case has a running erasure.")
            if not self.volumes.has(identifier):
                raise KeyError(identifier)
            self._require_single_case(identifier, "Opening")
            self._running_locked()
            case = self.container(identifier)
            instance = case.inspect_owned(case.name)
            if instance and not case.follows(instance.image):
                # An upgrade stops the service cleanly and retains the library.
                if instance.state in ACTIVE_STATES:
                    if not self._idle(case, instance):
                        raise DockerError("The case is busy; its image cannot be updated yet.")
                    case.stop()
                case.remove()
                self.opened.pop(identifier, None)
                case = self.container(identifier)
                instance = None
            if instance is None or instance.state != "running":
                if instance and instance.state in ACTIVE_STATES:
                    raise DockerError("The existing case container is not ready.")
                # Evict before starting, so a failed stop cannot temporarily
                # (or permanently) exceed the real limit.
                self._evict_locked(keep=identifier, limit=self.max_open - 1)
                if len(self.opened) >= self.max_open:
                    raise DockerError(
                        self.lifecycle_error or "No idle case container can be stopped."
                    )
                if instance is None:
                    case.create()
                else:
                    self.docker.run("start", instance.identifier)
            self.opened.pop(identifier, None)
            self.opened[identifier] = time.monotonic()
            case.wait_healthy()
            return case

    def acquire(self, identifier):
        with self.lock:
            case = self.open(identifier)
            self.active[identifier] += 1
            return _CaseLease(self, identifier, case)

    def _running_locked(self):
        running = {}
        for case, instance in self.managed_containers():
            if instance.state not in ACTIVE_STATES:
                continue
            if case.identifier in running:
                raise DockerError(
                    "Several running containers claim one case. Reconcile before opening another case."
                )
            running[case.identifier] = (case, instance)
        for identifier in list(self.opened):
            if identifier not in running:
                self.opened.pop(identifier)
        for identifier in running:
            self.opened.setdefault(identifier, time.monotonic())
        return running

    def _idle(self, case, instance):
        return (
            case.identifier not in self.erasing
            and not self.active.get(case.identifier)
            and instance.state == "running"
            and not case.busy()
        )

    def _evict_locked(self, *, keep="", limit=None):
        running = self._running_locked()
        limit = self.max_open if limit is None else limit
        victims, failures = [], []
        for identifier in list(self.opened):
            if len(self.opened) <= limit:
                break
            if identifier == keep:
                continue
            case, instance = running[identifier]
            if not self._idle(case, instance):
                continue
            try:
                case.stop()
                after = case.inspect_owned(case.name)
                if after and after.state in ACTIVE_STATES:
                    raise DockerError("The case container did not stop.")
            except (DockerError, ValueError) as exc:
                failures.append(str(exc))
                continue
            self.opened.pop(identifier, None)
            victims.append(identifier)
        self.lifecycle_error = ""
        if len(self.opened) > limit:
            self.lifecycle_error = (
                "No idle case container can be stopped safely; finish running work first."
            )
            if failures:
                self.lifecycle_error += " " + "; ".join(failures)
        return victims

    def evict(self, keep: str = "") -> list:
        """Keep at most ``max_open`` containers running; the oldest unused goes first."""
        with self.lock:
            return self._evict_locked(keep=keep)

    def reconcile(self) -> list:
        """A container whose case is gone is removed; a folder without a case is reported."""
        with self.lock:
            removed, warnings = [], []
            for case, instance in self.managed_containers():
                identifier = case.identifier
                if self.volumes.has(identifier) and case.follows(instance.image):
                    continue
                if (
                    identifier in self.erasing
                    or self.active.get(identifier)
                    or (instance.state in ACTIVE_STATES and not self._idle(case, instance))
                ):
                    warnings.append(
                        f"Case {identifier[:8]} is busy or not confirmed idle; its container was retained."
                    )
                    continue
                try:
                    if instance.state in ACTIVE_STATES:
                        case.stop()
                    case.remove()
                    removed.append(identifier)
                except DockerError as exc:
                    warnings.append(str(exc))
            self._evict_locked()
            if warnings:
                self.lifecycle_error = " ".join(filter(None, (self.lifecycle_error, *warnings)))
            return removed

    def destroy(self, identifier: str, payload: dict | None = None, *, on_progress=None) -> dict:
        """Stop the container, wipe the volume, keep the certificate.

        The client's own destroy button lands here through the prefix: one destruction
        path, so a volume cannot outlive its case by accident.
        """
        with self.lock:
            if not CASE_ID.fullmatch(identifier or "") or not self.volumes.has(identifier):
                raise KeyError(identifier)
            if identifier in self.erasing or self.active.get(identifier):
                raise DockerError("This case is busy. Finish its active requests first.")
            self.erasing.add(identifier)
        try:
            return self._destroy_reserved(identifier, payload, on_progress=on_progress)
        finally:
            with self.lock:
                self.erasing.discard(identifier)

    def _erasure_containers(self, identifier):
        canonical = self.container(identifier, adopt_legacy=False).name
        legacy = f"fireblade-case-{identifier[:8]}"
        # A successful daemon listing distinguishes absence from Docker being unavailable.
        listing = self.docker.run("ps", "-a", "--format", '{{.Names}}|{{.Label "fireblade.case"}}')
        owned = []
        for line in listing.splitlines():
            name, marker, label = line.partition("|")
            if not name or not marker:
                raise DockerError("Could not verify the daemon's list of containers.")
            if name in (canonical, legacy) or label == identifier:
                case = self.container(identifier, adopt_legacy=False)
                case.name = name
                instance = case.inspect_owned(name, checked=True)
                if instance:
                    owned.append((case, instance))
        return owned

    def _destroy_reserved(self, identifier, payload, *, on_progress):
        payload = payload or {}
        # The certificate folder is the driver's own: it is mounted from the host, and a
        # path typed in a case would point inside the driver container, not at the host.
        payload.pop("certificate_folder", None)
        if not CASE_ID.match(identifier or "") or not self.volumes.has(identifier):
            raise KeyError(identifier)
        library_root = self.volumes.library(identifier)
        library = InvestigationLibrary(library_root)
        data = library.read(identifier)
        if (payload.get("confirmation") or "").strip() != (data.get("name") or ""):
            raise ValueError("The case name does not match; nothing was destroyed.")
        self._require_single_case(identifier, "Erasure")
        from fireblade.web.export_templates import selected
        from fireblade.web.incident_documents import destruction_writer

        certificate = self.certificates / (
            datetime.now(UTC).strftime("pv-%Y%m%d-%H%M%S-") + identifier + ".html"
        )
        reported = self.host_certificates / certificate.name
        folder = self.volumes.case_folder(identifier)
        template = selected(folder, "destruction", payload.get("template_token"))
        write_word = destruction_writer(certificate, reported, folder, template=template)
        attachments = verified_attachments(
            case_output_path(library_root, identifier, "annex"), payload.get("attachments")
        )
        owned_outputs = outside_entries(library_root, identifier)
        # Removing the volume also removes any unclaimed old output in its managed folders.
        for kind in ("package", "archive", "annex"):
            current = case_output_path(library_root, identifier, kind)
            legacy = current.with_name(current.name.replace(identifier, identifier[:8], 1))
            if (legacy.exists() or legacy.is_symlink()) and legacy not in owned_outputs:
                raise VolumeIsolationError(
                    "Erasure paused because ownership of a legacy output is uncertain. "
                    f"Preserve or move {self.host_volumes / identifier / legacy.relative_to(library_root)} before erasure."
                )
        with self.lock:
            owned = self._erasure_containers(identifier)
            if len(owned) > 1:
                raise DockerError(
                    "Several containers claim this case. Reconcile them before erasure."
                )
            for case, instance in owned:
                if instance.state == "running" and not case.busy():
                    if on_progress:
                        on_progress("Stopping the case container", percent=1.0)
                    self.docker.run("stop", instance.identifier)
                elif instance.state not in {"created", "exited", "dead"}:
                    raise DockerError("The case container is busy or its stop state is uncertain.")
                # Non-forced removal succeeds only once Docker confirms it is stopped.
                self.docker.run("rm", instance.identifier)
            if owned and self._erasure_containers(identifier):
                raise DockerError("The case container is still present. Erasure was refused.")
            self.opened.pop(identifier, None)
        extras = [str(path) for path in owned_outputs]

        def finalize(record):
            record["volume_removed"] = False
            if not record.get("folder_removed") or record.get("status") != "complete":
                record["status"] = "partial"
                record["volume_error"] = (
                    "The case volume was retained because erasure was incomplete."
                )
                return
            try:
                if on_progress:
                    on_progress("Checking final empty case volume", percent=94.0)
                self.volumes.remove(identifier)
            except (OSError, ValueError) as exc:
                record["status"] = "partial"
                record["volume_error"] = str(exc)
            else:
                record["volume_removed"] = True

        record = destroy_case(
            self.volumes.case_folder(identifier),
            payload.get("method", "dod3"),
            operator=payload.get("operator", ""),
            witness=payload.get("witness", ""),
            reason=payload.get("reason", ""),
            certificate_path=certificate,
            case_name=data.get("name", ""),
            case_id=identifier,
            extras=extras,
            attachments=attachments,
            on_certificate=write_word,
            on_progress=on_progress,
            finalize_record=finalize,
        )
        if certificate.is_file():
            english.rewrite(certificate)
        residue = [
            str(self.host_volumes / identifier / Path(path).relative_to(library_root))
            for path in extras
            if Path(path).exists()
        ]
        if not record.get("volume_removed"):
            residue.append(str(self.host_volumes / identifier))
        return {
            "id": record.get("id"),
            "method": record.get("method"),
            "files": len(record.get("files") or []),
            "outside": int(record.get("outside") or 0),
            "residue": residue,
            "certificate": str(reported) if certificate.is_file() else None,
            "status": record.get("status"),
            "folder_removed": bool(record.get("folder_removed")),
            "volume_removed": bool(record.get("volume_removed")),
            "volume_error": record.get("volume_error"),
            "operation_error": record.get("operation_error"),
            "certificate_error": record.get("certificate_error"),
            "journal": str(self.host_certificates / Path(record["journal"]).name)
            if record.get("journal")
            else None,
            "deleted_files": sum(bool(item.get("deleted")) for item in record["files"]),
            "verified_files": sum(
                bool(item.get("verified") and item.get("deleted")) for item in record["files"]
            ),
            "certificate_word": record.get("certificate_word"),
            "certificate_word_error": record.get("certificate_word_error"),
            "bytes": sum(int(item.get("size") or 0) for item in (record.get("files") or [])),
        }


async def form_fields(request: Request) -> dict:
    """The driver's own page posts a form, one field per verb.

    Parsed by hand: the page sends two fields, and a form parser is a dependency the
    driver image would otherwise need to carry.
    """
    body = (await request.body()).decode("utf-8", "replace")
    return {key: values[0] for key, values in parse_qs(body).items()}


def _version() -> str:
    try:
        import fireblade

        value = getattr(fireblade, "__version__", "")
        if value:
            return value
    except Exception:  # noqa: BLE001 - a version is a comfort, not a dependency
        pass
    try:
        from importlib.metadata import version

        return version("fireblade-forensics")
    except Exception:  # noqa: BLE001
        return "0"


def page(catalogue: dict, *, version: str = "", error: str = "", update: dict | None = None) -> str:
    """The driver's own page, in the Host's own clothes.

    It reuses ``static/app.css`` — the client's palette and density, carried from the
    desktop's theme — so the page that opens a case looks like the case it opens.
    """
    from pytz import common_timezones

    zones = "".join(f'<option value="{escape(zone)}"></option>' for zone in common_timezones)
    rows = []
    for case in catalogue["cases"]:
        identifier = case["id"]
        rows.append(
            "<tr>"
            '<td><a href="/case/'
            + escape(identifier)
            + '/">'
            + escape(case["name"] or identifier)
            + '</a><div class="ref">'
            + escape(identifier)
            + "</div></td>"
            "<td>" + escape(case["status"] or "—") + "</td>"
            '<td class="when">'
            + escape(case_time(case["updated"], case.get("display_timezone", "UTC")))
            + "</td>"
            '<td class="case-actions"><details><summary>Erase…</summary>'
            '<form class="rowform erase-form" method="post" action="/destroy/'
            + escape(identifier)
            + '"'
            + " onsubmit=\"return confirm('Erase this case, its container and its volume?')\">"
            + '<label>Confirm case name<input class="search" name="confirmation" required></label>'
            + '<select name="method" aria-label="Erasure method">'
            + '<option value="dod3">DoD — 3 passes</option>'
            + '<option value="dod7">DoD — 7 passes</option>'
            + '<option value="quick">Quick erase (delete only)</option></select>'
            + '<button class="btn" type="submit">Erase case</button></form></details></td>'
            "</tr>"
        )
    body = (
        (
            '<table aria-label="Case library"><colgroup><col class="case-name"><col class="case-status">'
            '<col class="case-updated"><col class="case-controls"></colgroup>'
            "<thead><tr><th>Case</th><th>Status</th><th>Updated</th><th>Actions</th></tr></thead>"
            "<tbody>" + "".join(rows) + "</tbody></table>"
        )
        if rows
        else '<div class="emptygrid">No case yet — create one above.</div>'
    )
    problems = " ".join(escape(item) for item in catalogue["errors"])
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>Case library · Kogarasu Host</title>"
        '<link rel="icon" href="/static/favicon-32.png" type="image/png" sizes="32x32">'
        '<link rel="icon" href="/static/favicon-64.png" type="image/png" sizes="64x64">'
        '<link rel="stylesheet" href="/static/app.css"><link rel="stylesheet" href="/static/driver.css">'
        '<link rel="stylesheet" href="/static/feature-directory.css">'
        '</head><body><main class="driver-library">'
        '<header class="topline"><span class="brand">'
        '<img src="/static/kogarasu-mark.png" width="22" height="22" alt="">'
        "Kogarasu <small>Host</small></span>"
        '<form class="rowform" method="post" action="/new">'
        '<input class="search" name="name" aria-label="New case name" placeholder="New case name" required>'
        '<label>Display time zone <input class="search" name="display_timezone" value="UTC" list="case-zones" required></label>'
        f'<datalist id="case-zones">{zones}</datalist>'
        '<button class="btn" type="submit">Create case</button></form>'
        '<a class="btn" href="/">Refresh</a>'
        '<form id="feature-menu-form" class="rowform" role="search">'
        '<input type="search" class="search" aria-label="Search all features" placeholder="Search all features…">'
        '<button class="btn" type="submit">Help</button></form></header>'
        '<div class="library-heading"><h1>Case library</h1><span>'
        + str(len(rows))
        + (" case" if len(rows) == 1 else " cases")
        + "</span></div>"
        '<div class="caseswrap">' + body + "</div>"
        '<footer class="statusbar"><span>One container per case</span>'
        + ('<span class="err">' + problems + "</span>" if problems else "")
        + ('<span class="err">' + escape(error) + "</span>" if error else "")
        + (
            '<span class="note">'
            + escape((update or {}).get("latest", ""))
            + " available — "
            + escape(((update or {}).get("command") or [""])[0])
            + "</span>"
            if (update or {}).get("available")
            else ""
        )
        + '<span class="right"><span>version '
        + escape(version or "0")
        + "</span></span></footer>"
        '</main><dialog id="driver-erasure" aria-labelledby="erase-title" oncancel="if(this.querySelector(\'button\').disabled)event.preventDefault()">'
        '<h2 id="erase-title">Erasing case</h2><progress max="100" value="0"></progress>'
        '<output aria-live="polite"></output><button type="button" class="btn">Close</button>'
        '</dialog><script src="/static/erasure.js"></script><script src="/static/feature-directory.js"></script></body></html>'
    )


async def _send_archive_inventory(client, upstream, request):
    # This GET takes no body. Finish receiving it before watching the connection
    # so only one task consumes ASGI messages on the downstream request.
    try:
        async for _ in request.stream():
            pass
    except ClientDisconnect:
        return None

    async def wait_for_disconnect():
        while (await request.receive())["type"] != "http.disconnect":
            pass

    reading = asyncio.create_task(client.send(upstream, stream=True))
    watching = asyncio.create_task(wait_for_disconnect())
    answer = None
    try:
        done, _ = await asyncio.wait((reading, watching), return_when=asyncio.FIRST_COMPLETED)
        if watching in done:
            watching.result()
            return None
        answer = reading.result()
        return answer
    finally:
        reading.cancel()
        watching.cancel()
        result, _ = await asyncio.gather(reading, watching, return_exceptions=True)
        if answer is None and isinstance(result, httpx.Response):
            await result.aclose()


def create_app(
    volumes_root,
    certificates_root="",
    *,
    image: str = f"{HOST_IMAGE}:latest",
    network: str = "fireblade-cases",
    max_open: int = 3,
    version: str = "",
    docker=None,
    agency=None,
    host_volumes="",
    host_certificates="",
    case_uid: int = 10001,
    case_gid: int = 10001,
) -> FastAPI:
    """The HTTP face of the driver: its own page, and ``/case/<id>/`` for each case."""
    agency = agency or Agency(
        volumes_root,
        certificates_root,
        docker=docker,
        image=image,
        network=network,
        max_open=max_open,
        host_volumes=host_volumes,
        host_certificates=host_certificates,
        case_uid=case_uid,
        case_gid=case_gid,
    )
    updates = Checker(version or "0", "driver")
    client = httpx.AsyncClient(
        timeout=httpx.Timeout(60.0, connect=5.0, read=None),
        follow_redirects=False,
        trust_env=False,  # Case traffic stays on the private Docker network.
    )

    @contextlib.asynccontextmanager
    async def lifespan(_app):
        # A container whose case is gone is removed before the first page is served.
        agency.reconcile()
        try:
            yield
        finally:
            await client.aclose()

    app = FastAPI(title="Kogarasu Host driver", version=version or "0", lifespan=lifespan)
    app.add_middleware(BrowserOrigin)
    app.state.agency = agency
    erasure_jobs.register(app, agency.destroy, driver=True)
    feature_catalog.register(app)
    if STATIC.is_dir():
        # The driver ships the client's stylesheet: one palette, carried from the desktop.
        app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/health")
    def health():
        catalogue = agency.cases()
        return {
            "status": "ok",
            "version": version or "0",
            "root": str(catalogue["root"]),
            "cases": len(catalogue["cases"]),
            "errors": len(catalogue["errors"]),
            "open": len(agency.opened),
            "lifecycle_error": agency.lifecycle_error,
            "containers": sum(1 for _ in agency.managed_containers()),
            "update": updates.info(refresh=False),
        }

    @app.get("/")
    def home(error: str = ""):
        html = page(
            agency.cases(),
            version=version or _version(),
            error=error or agency.lifecycle_error,
            update=updates.info(refresh=False),
        )
        return HTMLResponse(
            version_browser_assets(html, STATIC),
            # Native form navigations need their same-origin Origin header for BrowserOrigin.
            headers={"Cache-Control": "no-cache", "Referrer-Policy": "same-origin"},
        )

    @app.get("/api/version")
    def version_check():
        """Is there a newer release? The page says so; nothing depends on the answer."""
        return updates.info()

    @app.get("/api/cases")
    def cases():
        return agency.cases()

    @app.post("/api/cases")
    def create(payload: dict):
        payload = payload or {}
        try:
            return agency.create(
                payload.get("name") or "Untitled case",
                payload.get("description", ""),
                payload.get("environment", "unspecified"),
                payload.get("display_timezone", "UTC"),
            )
        except (ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/cases/{identifier}/destroy")
    async def destroy(identifier: str, payload: dict | None = None):
        # The case client posts JSON; the driver's own page posts a form (see /destroy/).
        try:
            return await asyncio.to_thread(agency.destroy, identifier, payload or {})
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Unknown case.") from exc
        except (ValueError, OSError, DockerError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/new")
    async def create_form(request: Request):
        form = await form_fields(request)
        try:
            agency.create(
                (form.get("name") or "Untitled case").strip(),
                display_timezone=form.get("display_timezone", "UTC"),
            )
        except (ValueError, OSError) as exc:
            return RedirectResponse("/?error=" + quote(str(exc)), status_code=303)
        return RedirectResponse("/", status_code=303)

    @app.post("/destroy/{identifier}")
    async def destroy_form(identifier: str, request: Request):
        form = await form_fields(request)
        try:
            await asyncio.to_thread(agency.destroy, identifier, dict(form))
        except KeyError:
            return RedirectResponse("/", status_code=303)
        except (ValueError, OSError, DockerError) as exc:
            return RedirectResponse("/?error=" + quote(str(exc)), status_code=303)
        return RedirectResponse("/", status_code=303)

    @app.post("/api/reconcile")
    def reconcile_now():
        removed = agency.reconcile()
        return {"removed": removed, "warning": agency.lifecycle_error}

    @app.api_route("/case/{identifier}", methods=["GET"])
    def case_root(identifier: str):
        # Relative links in the page resolve against a trailing slash.
        return RedirectResponse(f"/case/{identifier}/", status_code=307)

    @app.api_route(
        "/case/{identifier}/{path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    )
    async def proxy(identifier: str, path: str, request: Request):
        """The case container serves its own application; the driver only prefixes it."""
        if not agency.volumes.has(identifier):
            raise HTTPException(status_code=404, detail="Unknown case.")
        case_path = path.strip("/")
        if request.method == "POST" and (
            case_path in {"api/cases", "api/cases/import-package"}
            or re.fullmatch(r"api/cases/[^/]+/(archive|restore)", case_path)
        ):
            raise HTTPException(
                status_code=409,
                detail="Create cases in the driver library. Portable import and case storage archives are available in standalone Host.",
            )
        if request.method == "POST" and case_path == f"api/cases/{identifier}/destroy":
            # The client's Erase button reaches the case through the prefix: the case
            # cannot destroy its own container, so the driver does it, and the
            # certificate is written outside the volume.
            payload = {}
            if request.headers.get("content-type", "").startswith("application/json"):
                try:
                    payload = await request.json() or {}
                except ValueError:
                    payload = {}
            return JSONResponse(await destroy(identifier, payload))
        try:
            # Atomically open and reserve the case. A streaming response must
            # keep its service until the upstream body has closed.
            lease = await run_in_threadpool(agency.acquire, identifier)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="Unknown case.") from exc
        except VolumeIsolationError as exc:
            if not case_path and request.method == "GET":
                return RedirectResponse("/?error=" + quote(str(exc)), status_code=303)
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except DockerError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        case = lease.case
        headers = [
            (key, value)
            for key, value in request.headers.items()
            if key.lower() not in HOP_BY_HOP | {"origin", "cookie", "authorization", "referer"}
        ]
        target = f"{case.url}/{path}"
        inventory = request.method == "GET" and ARCHIVE_INVENTORY.fullmatch(path)
        cancellable = inventory and inventory[1] == identifier
        try:
            upstream = client.build_request(
                request.method,
                target,
                params=request.query_params.multi_items(),
                headers=headers,
                content=None if cancellable else request.stream(),
            )
            if cancellable:
                answer = await _send_archive_inventory(client, upstream, request)
                if answer is None:
                    lease.release()
                    return Response(status_code=499)
            else:
                answer = await client.send(upstream, stream=True)
        except httpx.HTTPError as exc:
            lease.release()
            raise HTTPException(status_code=502, detail=f"case {identifier[:8]}: {exc}") from exc
        except BaseException:
            lease.release()
            raise
        reply = {
            key: value for key, value in answer.headers.items() if key.lower() not in HOP_BY_HOP
        }
        location = reply.get("location")
        if location and location.startswith("/") and not location.startswith("/case/"):
            reply["location"] = f"/case/{identifier}{location}"

        async def finish():
            try:
                await answer.aclose()
            finally:
                lease.release()

        async def body():
            try:
                async for chunk in answer.aiter_raw():
                    yield chunk
            finally:
                await finish()

        return StreamingResponse(
            body(),
            status_code=answer.status_code,
            headers=reply,
            background=BackgroundTask(finish),
        )

    return app


def serve(args) -> int:
    import uvicorn

    app = create_app(
        args.volumes,
        args.certificates,
        image=args.image,
        network=args.network,
        max_open=args.max_open,
        version=_version(),
        docker=args.docker,
        host_volumes=args.host_volumes,
        host_certificates=args.host_certificates,
        case_uid=args.case_uid,
        case_gid=args.case_gid,
    )
    print(
        f"Kogarasu Host driver {_version()} on {args.host}:{args.port} — volumes in {args.volumes}",
        flush=True,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
    return 0


def main(argv=None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="fireblade.web.agency",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)
    p_serve = sub.add_parser("serve", help="drive one container per case")
    p_serve.add_argument(
        "--volumes", default="/data/volumes", help="folder holding one volume per case"
    )
    p_serve.add_argument(
        "--certificates",
        default="",
        help="folder for the certificates, outside the volumes (default: ../certificates)",
    )
    p_serve.add_argument(
        "--host-volumes",
        default="",
        help="the same folder as --volumes, as the docker daemon sees it"
        " (needed when the driver runs in a container)",
    )
    p_serve.add_argument(
        "--host-certificates",
        default="",
        help="the same folder as --certificates, as the daemon sees it",
    )
    p_serve.add_argument(
        "--case-uid",
        type=int,
        default=10001,
        help="the uid the case image runs as; a new volume is handed to it",
    )
    p_serve.add_argument("--case-gid", type=int, default=10001)
    p_serve.add_argument(
        "--image",
        default=f"{HOST_IMAGE}:latest",
        help="the case image; every case container is built from it",
    )
    p_serve.add_argument("--network", default="fireblade-cases")
    p_serve.add_argument(
        "--max-open", type=int, default=3, help="how many case containers may run at once"
    )
    p_serve.add_argument("--docker", default="docker", help="docker executable to use")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=8080)
    p_serve.add_argument("--log-level", default="info")
    p_serve.set_defaults(func=serve)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
