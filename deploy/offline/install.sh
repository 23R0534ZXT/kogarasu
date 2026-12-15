#!/usr/bin/env bash
# Run only after checking the release archive's SHA-256 against its companion file.
set -euo pipefail

die() { echo "Kogarasu offline: $*" >&2; exit 1; }
name=kogarasu-offline
port=8080
evidence=
destinations=()
declare -A destination_names=()
while (($#)); do
    case "$1" in
        --name) (($# >= 2)) || die "--name needs a value"; name=$2; shift 2 ;;
        --port) (($# >= 2)) || die "--port needs a value"; port=$2; shift 2 ;;
        --evidence) (($# >= 2)) || die "--evidence needs a directory"; evidence=$2; shift 2 ;;
        --destination)
            (($# >= 3)) || die "--destination needs a name and a directory"
            [[ $2 =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$ ]] || die "Invalid destination name"
            [[ ! ${destination_names[$2]+configured} ]] || die "Duplicate destination name: $2"
            destination_names[$2]=1
            destination=$(realpath -e -- "$3") || die "The destination directory does not exist."
            [[ -d $destination && $destination != *,* ]] || die "Invalid destination directory"
            destinations+=(--mount "type=bind,source=$destination,target=/data/import-destinations/$2")
            shift 3 ;;
        --help|-h)
            echo "Usage: bash install.sh [--name kogarasu-offline] [--port 8080] [--evidence DIRECTORY] [--destination NAME DIRECTORY]..."
            echo "For updates, see README.md; existing containers are never removed."
            exit 0 ;;
        *) die "Unknown option: $1" ;;
    esac
done
[[ $name =~ ^[a-zA-Z0-9][a-zA-Z0-9_-]*$ ]] || die "Invalid container name"
[[ $port =~ ^[1-9][0-9]{0,4}$ ]] && ((port <= 65535)) || die "Invalid port"
command -v docker >/dev/null || die "Install a local Docker Engine offline before running this installer."
command -v sha256sum >/dev/null || die "GNU sha256sum is required."
# Resolve a relative evidence path against the invocation directory, not the archive.
mounts=()
if [[ -n $evidence ]]; then
    evidence=$(realpath -e -- "$evidence") || die "Evidence directory does not exist."
    [[ -d $evidence && $evidence != *,* ]] || die "Invalid evidence directory"
    mounts+=(--mount "type=bind,source=$evidence,target=/evidence,readonly")
    mounts+=(--env FIREBLADE_MEMORY_EVIDENCE_ROOT=/evidence)
fi
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
sha256sum --strict --check SHA256SUMS || die "Package integrity check failed."
version=$(cat version)
image_id=$(cat image-id)
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[a-zA-Z0-9.-]+)?$ ]] || die "Invalid package version"
[[ $image_id =~ ^sha256:[0-9a-f]{64}$ ]] || die "Invalid image ID"
image="kogarasu-offline:$version"
network="$name-network"
ingress="$name-ingress"
relay="$name-relay"
# Never contact a remote Docker context from the air-gapped installer.
endpoint=${DOCKER_HOST:-}
if [[ -n ${DOCKER_CONTEXT:-} || -z $endpoint ]]; then
    endpoint=$(docker context inspect --format '{{.Endpoints.docker.Host}}') || die "Unable to inspect Docker context."
fi
case "$endpoint" in
    unix://*|npipe://*) ;;
    *) die "Select a local Docker daemon (Unix socket or named pipe), not a remote context." ;;
esac

# Check the local daemon, not the architecture of the Docker client.
platform=$(docker info --format '{{.OSType}}/{{.Architecture}}') || die "Docker daemon not available."
case "$platform" in
    linux/x86_64|linux/amd64) ;;
    *) die "This package requires a Linux x86-64 Docker daemon; found $platform." ;;
esac
server_version=$(docker info --format '{{.ServerVersion}}')
server_major=${server_version%%.*}
[[ $server_major =~ ^[0-9]+$ ]] && ((10#$server_major >= 28)) \
    || die "Docker Engine 28 or later is required; found $server_version."
for existing in "$name" "$relay"; do
    if docker container inspect "$existing" >/dev/null 2>&1; then
        die "Container $existing already exists. Stop/backup/rename it as described in README.md."
    fi
done

# The Host is attached only to a private internal bridge with no external route.
# Docker does not publish ports on internal-only networks, so a separate unprivileged
# relay on two dedicated bridges provides local ingress without exposing Host itself.
ensure_network() {
    local net=$1 internal=$2
    if docker network inspect "$net" >/dev/null 2>&1; then
        [[ $(docker network inspect -f '{{.Driver}}/{{.Internal}}/{{index .Labels "org.kogarasu.deployment"}}' "$net") == "bridge/$internal/offline" ]] \
            || die "Existing network $net is not a dedicated offline bridge."
        [[ $(docker network inspect -f '{{len .Containers}}' "$net") == 0 ]] \
            || die "Existing network $net has attached containers."
    else
        docker network create --driver bridge --internal="$internal" --ipv6=false \
            --label org.kogarasu.deployment=offline "$net" >/dev/null
    fi
}
ensure_network "$network" true
ensure_network "$ingress" false

docker load --input image.tar
[[ $(docker image inspect -f '{{.Id}}' "$image") == "$image_id" ]] \
    || die "Loaded image does not match the package."
[[ $(docker image inspect -f '{{.Os}}/{{.Architecture}}' "$image") == linux/amd64 ]] \
    || die "Loaded image platform does not match the package."

docker run --detach --pull=never --name "$name" --restart unless-stopped \
    --label org.kogarasu.deployment=offline \
    --network "$network" --dns 127.0.0.1 \
    --mount "type=volume,source=$name-cases,target=/data/cases" \
    --mount "type=volume,source=$name-plugins,target=/data/plugins" \
    "${mounts[@]}" "${destinations[@]}" \
    --env FIREBLADE_OFFLINE=1 --env FIREBLADE_UPDATE_CHECK=off \
    --env DOTNET_CLI_TELEMETRY_OPTOUT=1 \
    --env HTTP_PROXY= --env HTTPS_PROXY= --env ALL_PROXY= \
    --env http_proxy= --env https_proxy= --env all_proxy= \
    "$image"

# The relay has no case/plugin volumes or Docker socket, no elevated privileges,
# no configurable destinations, and is built from the same local image.
docker run --detach --pull=never --name "$relay" --restart unless-stopped \
    --label org.kogarasu.deployment=offline-relay \
    --network "$ingress" --network "$network" --dns 127.0.0.1 \
    --publish "127.0.0.1:$port:8080" \
    --user 10001:10001 --cap-drop ALL --security-opt no-new-privileges --read-only \
    --env HTTP_PROXY= --env HTTPS_PROXY= --env ALL_PROXY= \
    --env http_proxy= --env https_proxy= --env all_proxy= \
    --entrypoint python "$image" -c "$(cat relay.py)" "$name"

# Test the actual service inside the container without calling any external URL.
for ((attempt=0; attempt<60; attempt++)); do
    if docker exec "$name" python -c '
import json, sys, urllib.request
with urllib.request.urlopen("http://127.0.0.1:8080/health", timeout=2) as response:
    data = json.load(response)
assert data["status"] == "ok" and data["version"] == sys.argv[1]
assert data["offline"] and data["update"]["disabled"] and data["errors"] == 0
' "$version" >/dev/null 2>&1 &&
        timeout 5 bash -c '
            exec 3<>"/dev/tcp/127.0.0.1/$1"
            printf "GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n" >&3
            IFS= read -r status <&3
            [[ $status == "HTTP/1.1 200 "* ]]
        ' bash "$port" 2>/dev/null; then
        echo "Kogarasu $version (offline) is ready: http://127.0.0.1:$port"
        exit 0
    fi
    sleep 2
done
docker logs --tail 100 "$name" >&2 || true
docker logs --tail 100 "$relay" >&2 || true
die "The service did not become ready. Container and data preserved for diagnosis."
