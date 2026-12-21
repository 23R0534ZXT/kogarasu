# Building and running the Host

The image is built from the **repository root**: it needs the shared core, the pinned
readers, the toolchain manifest and the web layer. The build inputs therefore stay at
the root — this folder only keeps the entry point and the instructions.

| file | what it is |
| --- | --- |
| [`../../Dockerfile`](../../Dockerfile) | `python:3.12-slim` + the .NET 10 runtime + the thirteen readers fetched by `scripts/fetch_readers.py` |
| [`../../docker-compose.yml`](../../docker-compose.yml) | one service, port `${FIREBLADE_PORT:-8080}`, one volume for the cases and one for the plugins |
| [`../../requirements-core.txt`](../../requirements-core.txt) | the core's Python dependencies, without Qt |
| [`../../.dockerignore`](../../.dockerignore) | what the build must not carry |
| [`Dockerfile.driver`](Dockerfile.driver) | the driver: docker CLI, FastAPI, httpx and the core modules that destroy a case — no readers, no .NET, no DuckDB |
| [`docker-compose.driver.yml`](docker-compose.driver.yml) | one container per case: the driver mounts the socket, the volumes and the certificates folder |

## Published images

| Image | Purpose |
| --- | --- |
| `ghcr.io/23r0534zxt/kogarasu` | Host with the readers, .NET runtime and browser client. The `kogarasu-host` image name is an alias. |
| `ghcr.io/23r0534zxt/kogarasu-driver` | Local case manager for deployments that isolate each case in a separate container. |

The `:latest` tag follows stable releases and their qualified corrections. The `:edge` tag
follows `main`. For a reproducible deployment, use the pinned tag from the release notes
on both images, including its `-rN` suffix when present.
[Release tags](https://github.com/23R0534ZXT/kogarasu/releases)

## Build

```bash
docker build -t fireblade:host .
```

The readers are downloaded during the build (the pinned versions in
`config/forensic-toolchain.json`), so the first build needs network access and a few
minutes. For an isolated deployment, set `FIREBLADE_UPDATE_CHECK=off` to disable the optional release check.

## Run

```bash
FIREBLADE_CASES=/srv/fireblade/cases FIREBLADE_PORT=8080 docker compose up -d
```

or, without compose:

```bash
docker run -d --name fireblade-host -p 127.0.0.1:8080:8080 \
    -v /srv/fireblade/cases:/data/cases \
    -v /srv/fireblade/plugins:/data/plugins \
    fireblade:host
```

Open <http://localhost:8080>. The health check is `/health`; the API documents itself at
`/api/docs`.

## Storage for imports

**Import a file** and **Parse a folder** show a **Destination** selector next to the
source picker. Choose a destination before uploading a file or folder from the
browser. Uploaded evidence, extraction results, and analysis databases for that
import are written to the selected destination. The import belongs to the case
you have open.

### Add a mounted partition on Linux

For an online Host installed with Quick start, mount the disk or partition in Linux
first. Run the [update command](../../README.md#operate-the-container) in a terminal
on the machine that runs Docker.

**The update command serves both purposes: updating Host and adding import disks.**
To update only, press Enter to skip the partition selection. To add disks, enter
their numbers; an already up-to-date Host can still add the selected destinations.

The update command detects new writable partitions even when Kogarasu is already
up to date. Enter one or more numbers separated by spaces, or press Enter to skip.
The name in brackets is the one shown in **Destination**. The script creates a
dedicated `kogarasu-imports` folder on each selected partition and reuses the existing
mounts. Click **Refresh destinations** in the import dialog after the command finishes.

To supply a custom name and mount point, run the downloaded script with
`bash kogarasu-update.sh --add-destination Invest /mnt/invest`.

### Configure Docker mounts manually

To offer another partition or an external disk, mount it on the machine that runs
Docker, create a dedicated writable directory for Kogarasu, and add this option
to the Host container's configuration.

~~~bash
--mount "type=bind,source=/mnt/invest/kogarasu-imports,target=/data/import-destinations/Invest"
~~~

In PowerShell with Docker Desktop, the equivalent option for a second partition is
`--mount "type=bind,source=D:\Kogarasu\Imports,target=/data/import-destinations/Invest"`.
Keep the existing case and plug-in volumes when recreating the Host container.
The directory must be writable by the Host service (UID 10001 in the container).
Give each partition or external volume its own destination name, including when
two partitions are on the same physical disk. Add one `--mount` per destination.
For a native Host process, set `FIREBLADE_IMPORT_STORAGE` to a directory
containing the named destinations.
Reconnect a drive under the same name to reopen or resume its imports. Include
the mounted destinations when backing up the case library.

Each import can use a different destination in the same case. If a destination
is disconnected, its imports become available again when the original drive is
mounted under the same destination name. Expose a replacement or a new drive
under its own name.

If a drive was unexpectedly disconnected while Host was running, mount the original
drive at the same Linux path, run `docker restart kogarasu`, then click **Refresh
destinations**. Docker may still be holding the previous filesystem until the
container restarts.

The online update script can also reconnect the existing destination:
`bash kogarasu-update.sh --add-destination Invest /mnt/invest`.
Use the destination's original name and mount point. The script recreates Host
with the current mounts even when its image is already up to date. Case and plug-in
volumes, import files and destination identities are retained. Reconnection refuses
a mounted disk that lacks the original `kogarasu-imports` directory.

Before a planned drive change, close its analyses and stop the Host container.
Mount the drive on the Docker host and recreate the container with the corresponding
mount option and the same case volume.

**Server path** points to the source files as seen by Kogarasu. A source disk
mounted read-only can be used with a separate writable destination.

The file and folder import dialogs compare free space on the selected filesystem with a planning estimate.
The recommended working space is three times the source size plus 256 MiB and an
additional 1 MiB per known input or extraction candidate. The browser folder estimate
also includes the copy staged for upload. When the copy is in the case filesystem,
Host refreshes the comparison against the remaining free space.

For a mounted volume, Host estimates the bytes in recognized artifact candidates and
their likely transaction sidecars. For a disk image, it prefers the logical disk size
and can use the stored image segments as a fallback. A physical device whose size
cannot be measured shows an unknown estimate. Reader output, combined grids and other
writes can change peak usage. At job start, Host refuses a folder import below its
existing minimum of 1.5 times the source size plus 256 MiB. Disk estimates are advisory.

If Docker runs in a VMware guest, check the guest filesystem containing the case
directory and the physical host volume or datastore holding the VMDK and snapshots.
Guest free space can be high while the physical datastore lacks room for a thin or
dynamically growing disk. Deleting a case can free guest filesystem space while the
VMDK stays the same size on the datastore. Use VMware's storage tools to monitor
host-side capacity and reclaim it when appropriate.

## One container per case

From a clone, start the published driver with Docker Compose. The Compose file creates
the named `fireblade-cases` network and binds the user interface to loopback. Set the
case and certificate paths to absolute directories on the Docker host. The driver uses
them when requesting mounts from the Docker daemon.

```bash
export FIREBLADE_VOLUMES=/srv/kogarasu/volumes
export FIREBLADE_CERTIFICATES=/srv/kogarasu/certificates
export FIREBLADE_TAG=0.15.1
docker pull "ghcr.io/23r0534zxt/kogarasu:${FIREBLADE_TAG}"
docker compose -f deploy/host/docker-compose.driver.yml up -d --pull always --no-build
```

Open <http://localhost:8080>. The driver serves each case under `/case/<id>/`. It holds
the Docker socket, which grants control of the host Docker daemon. Only the driver uses
the socket. Each case container sees its own case volume. The driver writes destruction
certificates outside those volumes.

The **New case** action in an open case workspace creates and opens a separate driver
case. **Archive** changes its status in the library. Use standalone Host to import a
portable case, or to archive and free space and later restore that archive.

The driver refuses to open or erase a volume that contains another case directory,
even when that directory’s manifest is unreadable. Preserve the volume at the path
in the message and recover those cases before retrying.

```mermaid
flowchart LR
    B[Browser] --> D[Driver]
    D -->|/case/id1/| C1[Case 1 container and volume]
    D -->|/case/id2/| C2[Case 2 container and volume]
    D -.->|Docker API| E[Docker engine]
    D --> P[Certificates outside case volumes]
```

To build the driver from the checkout, use
`docker compose -f deploy/host/docker-compose.driver.yml up -d --build`.
Case containers use the published case image selected by `FIREBLADE_TAG`.

## Upgrade to a new release

For a single Host container installed with Quick start, use the
[update command](../../README.md#operate-the-container). If you start Host with custom
`docker run` options, pull the new image first, stop and rename the old container,
then run your original command with the new image and the same options and mounts.
You can remove the renamed container after verifying the new Host at `/health`.
For the driver, select the new release in `FIREBLADE_TAG`, keep the existing volume and
certificate paths, and repeat the pull and Compose commands above.

From 0.15, the driver manages containers belonging to its own case library and recognizes
older case containers by their labels and matching `/data/library` bind mount.
The driver compares each case container's image ID with the configured image. It removes
stale containers at startup and rebuilds them on demand when the analyst opens a case.
The case files stay in their existing host directories.

### Upgrading from Kagarasu

From 0.15.1 the published images and the GitHub repository use the spelling
`kogarasu`. Older version tags are still available under the original image names.
Keep the paths and volumes from your existing deployment when you upgrade.

If you used the old README's single-container command, keep
`$HOME/kagarasu-cases` and `kagarasu-plugins` as the mount sources. Pull the
new image before stopping the old container, then recreate it with the same mounts.

```bash
docker pull ghcr.io/23r0534zxt/kogarasu:0.15.1
docker stop kagarasu
docker rm kagarasu
docker run -d --name kogarasu --restart unless-stopped -p 127.0.0.1:8080:8080 -v "$HOME/kagarasu-cases:/data/cases" -v kagarasu-plugins:/data/plugins ghcr.io/23r0534zxt/kogarasu:0.15.1
```

For the driver, keep the existing Compose project name, network and
`FIREBLADE_VOLUMES` and `FIREBLADE_CERTIFICATES` paths. Use the updated Compose
file and follow the same upgrade procedure above.

## Smoke test of an image

```bash
docker run --rm -v /srv/fireblade/cases:/data/cases fireblade:host \
    python -m fireblade.web count
```

It opens every case in the library and counts its rows: a real number from a real
DuckDB file, with no browser involved.

> What the Host's tests verify, and what they do not: [`../../docs/host/STATUS.md`](../../docs/host/STATUS.md).

## Direct feedback

The gold Feedback button opens an English form inside Kogarasu. A user can send
a bug report or suggestion without a GitHub or ChatGPT account. The optional
reply email, entered message/type, application version and random submission ID
are sent only after Send. No case names, source paths, evidence, logs or screenshots
are attached. A receipt confirms stored delivery; failures keep the draft.

The project's receiver stores reports in the maintainer's protected inbox at
https://kogarasu-feedback-23r.tuftedmill16.chatgpt.site/inbox. Reading or managing
that inbox requires the maintainer's configured ChatGPT identity. Sending does
not sign the user into that service. It does not create public GitHub Issues.

`FIREBLADE_FEEDBACK_URL` optionally sets a different receiver HTTPS origin (without
credentials, paths, query parameters or fragments). Setting it to an empty value
disables delivery. `FIREBLADE_OFFLINE=1` refuses delivery before any external
connection. The Driver forwards both explicit settings when creating case containers.
Both supplied Compose deployments pass through these variables: an unset receiver
uses the project default, while an explicitly empty receiver disables delivery.
Recreate existing case containers after changing their environment settings.
Online delivery honors configured HTTPS proxy/CA settings and does not follow
redirects. See [the receiver source and deployment contract](../feedback/README.md).
