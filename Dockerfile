# Fireblade Host — the Windows edition's core, served over HTTP, without Qt.
# The cases live in a mounted folder and keep the desktop's on-disk format.

# The qualified 0.16.6-r5 image preserves the manifest-pinned reader bundle
# when a mutable upstream download no longer provides those exact bytes.
FROM --platform=linux/amd64 ghcr.io/23r0534zxt/kogarasu@sha256:b58fb1a1febc47cc4be49f9b15a6e7e9f892a2eac33355c18a711d470747fb5e AS qualified_readers

# Memory analysis shares the Host container and has a separate Python environment.
FROM python:3.12-slim AS memory_worker
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
COPY config/memory-toolchain.json scripts/fetch_memory_worker.py /tmp/memory-build/
COPY integrations/volweb-worker/requirements.txt /tmp/memory-build/requirements.txt
RUN python /tmp/memory-build/fetch_memory_worker.py \
        --manifest /tmp/memory-build/memory-toolchain.json \
        --requirements /tmp/memory-build/requirements.txt --dest /tmp/memory-upstream \
    && python -m venv /opt/kogarasu/volweb-worker \
    && /opt/kogarasu/volweb-worker/bin/pip install --no-cache-dir 'setuptools==80.9.0' \
    && /opt/kogarasu/volweb-worker/bin/pip install --no-cache-dir --only-binary=:all: \
        -r /tmp/memory-build/requirements.txt \
    && /opt/kogarasu/volweb-worker/bin/pip install --no-cache-dir --no-build-isolation --no-deps \
        /tmp/memory-upstream/volatility \
    && cp -a /tmp/memory-upstream/sources /opt/kogarasu/volweb-worker/upstream
COPY integrations/volweb-worker /tmp/memory-worker/
RUN /opt/kogarasu/volweb-worker/bin/pip install --no-cache-dir --no-build-isolation --no-deps \
        /tmp/memory-worker \
    && /opt/kogarasu/volweb-worker/bin/pip check \
    && mkdir /opt/kogarasu/volweb-worker/catalog \
    && /opt/kogarasu/volweb-worker/bin/python -m kogarasu_volweb_worker catalog --os linux \
        > /opt/kogarasu/volweb-worker/catalog/linux.json \
    && /opt/kogarasu/volweb-worker/bin/python -m kogarasu_volweb_worker catalog --os windows \
        > /opt/kogarasu/volweb-worker/catalog/windows.json \
    && tar -C /tmp/memory-worker --exclude=__pycache__ --exclude='*.egg-info' --exclude=build \
        -czf /opt/kogarasu/volweb-worker/upstream/kogarasu-volweb-worker.tar.gz . \
    && chmod -R a+rX,go-w /opt/kogarasu/volweb-worker

# Fireblade's own Shellbags reader is managed .NET like the other readers. It is published here,
# once, and only its dll files travel to the image below: the SDK stays in this stage. The target
# is win-x64 because that is what the pinned lock file records; the assemblies are portable and
# the runtime of the final image runs them as they are.
FROM mcr.microsoft.com/dotnet/sdk:10.0 AS shellbags
WORKDIR /src
COPY src/fireblade/shellbags_host ./
RUN dotnet publish Shellbags.csproj -c Release -r win-x64 --self-contained false \
        -p:UseAppHost=false -p:RestoreLockedMode=true -o /out/Shellbags

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    DOTNET_ROOT=/usr/share/dotnet \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    FIREBLADE_CASES=/data/cases \
    FIREBLADE_IMPORT_STORAGE=/data/import-destinations \
    LOCALAPPDATA=/data/plugins/.state

WORKDIR /app

# The .NET runtime needs ICU. Writer's Unicode report fallback also needs
# fonts with real coverage beyond the Latin glyphs in Liberation.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libicu76 libarchive-tools libseccomp2 libreoffice-writer fonts-liberation fonts-noto-core fonts-noto-cjk gnupg openssl sleuthkit \
    && rm -rf /var/lib/apt/lists/*

# The core requirements only: no PySide6, no Windows-only parser.
COPY requirements-core.txt ./
RUN pip install --no-cache-dir -r requirements-core.txt

# Pinned, checksummed upstream decoders, including matching 7-Zip source.
COPY scripts/install_archive_tools.py ./scripts/install_archive_tools.py
RUN python scripts/install_archive_tools.py --dest /opt/fireblade/archive-tools

# The readers are the desktop's own tools, run by the .NET 10 runtime: they are
# managed .NET, so the same dll files that run on Windows run here. Only the host
# binary differs (ToolPack.dotnet()).
COPY --from=mcr.microsoft.com/dotnet/runtime:10.0 /usr/share/dotnet /usr/share/dotnet
RUN ln -sf /usr/share/dotnet/dotnet /usr/local/bin/dotnet

# One folder per tool, plus the RECmd batch and the toolchain manifest.
COPY config/forensic-toolchain.json ./config/forensic-toolchain.json
COPY scripts/fetch_readers.py ./scripts/fetch_readers.py
ARG TARGETARCH
RUN --mount=type=cache,target=/var/cache/kogarasu/readers,sharing=locked \
    --mount=from=qualified_readers,source=/app/config,target=/mnt/qualified-config \
    --mount=from=qualified_readers,source=/opt/fireblade/tools,target=/mnt/qualified-readers \
    if [ "$TARGETARCH" = amd64 ] && cmp -s config/forensic-toolchain.json /mnt/qualified-config/forensic-toolchain.json; then \
        mkdir -p /opt/fireblade/tools && cp -a /mnt/qualified-readers/. /opt/fireblade/tools/; \
    else \
        KOGARASU_READER_CACHE=/var/cache/kogarasu/readers python scripts/fetch_readers.py --dest /opt/fireblade/tools \
            --manifest config/forensic-toolchain.json --hayabusa --chainsaw; \
    fi
COPY --from=shellbags /out/Shellbags /opt/fireblade/tools/Shellbags
COPY --from=memory_worker /opt/kogarasu/volweb-worker /opt/kogarasu/volweb-worker

COPY pyproject.toml README.md ./
LABEL org.opencontainers.image.licenses="AGPL-3.0-only"
COPY --chmod=0644 LICENSE ./LICENSE
COPY --chmod=0644 licenses/THIRD_PARTY.md licenses/Kogarasu-MIT.txt ./licenses/
# Only what the service imports. plugin_host (129 MB) and ui (Qt) stay out.
COPY src/fireblade/__init__.py ./src/fireblade/
COPY src/fireblade/core ./src/fireblade/core
COPY src/fireblade/runtime ./src/fireblade/runtime
COPY src/fireblade/web ./src/fireblade/web

RUN useradd --create-home --uid 10001 fireblade \
    && mkdir -p /data/cases /data/import-destinations \
    && chown -R fireblade:fireblade /data
# A local checkout can have a restrictive umask. The application stays root-owned,
# and the runtime user needs to read the Python package, browser assets and licences.
RUN chmod -R a+rX /app/src /app/licenses
# The pack is downloaded as root: the service reads it as the fireblade user, and a
# dll it cannot stat is a reader it reports missing.
RUN chmod -R a+rX,go-w /opt/fireblade/tools

# A cases folder mounted from the host arrives owned by whoever created it — usually
# root — and a case could not be created there. The entrypoint hands it to the service's
# user once, then drops to that user before the first import; running as root is only
# that first step, never how the service runs.
COPY deploy/host/docker-entrypoint.sh /usr/local/bin/fireblade-entrypoint
RUN chmod 0755 /usr/local/bin/fireblade-entrypoint
ENTRYPOINT ["/usr/local/bin/fireblade-entrypoint"]

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4).status==200 else 1)"

# Opening a case and counting its rows is the smoke test of this image:
#   docker run --rm -v /srv/fireblade/cases:/data/cases fireblade:host \
#       python -m fireblade.web count
# Presentation plugins are instance-level: the volume keeps them across a restart.
CMD ["python", "-m", "fireblade.web", "serve", "--root", "/data/cases", "--host", "0.0.0.0", "--port", "8080", "--tools", "/opt/fireblade/tools", "--plugins", "/data/plugins"]
