#!/usr/bin/env bash
# Update the online Host installed with the README's docker run command.
set -euo pipefail

name=kogarasu
image=ghcr.io/23r0534zxt/kogarasu:latest

die() { printf 'Kogarasu update: %s\n' "$*" >&2; exit 1; }
inspect() { docker container inspect --format "$1" "$2"; }

partition=
partition_record=
destination=
if [[ ${1:-} == --add-destination ]]; then
    shift
    command -v findmnt >/dev/null || die "Adding a destination requires findmnt on the Linux Docker host."
    if (($# == 0)); then
        mount_table=$(findmnt --raw --noheadings --output SOURCE,TARGET,OPTIONS) ||
            die "Could not list mounted partitions. See the findmnt error above."
        partitions=()
        while read -r device path options; do
            if [[ "$device" == /dev/* && "$path" != / && "$path" != /boot && "$path" != /boot/* && ",$options," == *,rw,* ]]; then
                partitions+=("$(printf '%b' "$path")")
            fi
        done <<< "$mount_table"
        ((${#partitions[@]})) || die "No writable data partition is mounted. Mount it in Linux and try again."
        PS3='Choose a mounted partition by number: '
        select choice in "${partitions[@]}"; do
            if [[ -n "$choice" ]]; then partition=$choice; break; fi
        done
        [[ -n "$partition" ]] || die "No mounted partition was selected."
        read -r -p 'Destination name (for example Invest): ' destination || die "No destination name was entered."
    elif (($# == 2)); then
        destination=$1
        partition=$2
    else
        die "Usage: bash update.sh [--add-destination [NAME MOUNTPOINT]]"
    fi
    [[ "$destination" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || die "Use a destination name of up to 64 letters, digits, dots, hyphens or underscores."
    partition=$(realpath -e -- "$partition") || die "The partition mount point does not exist."
    [[ -d "$partition" && "$partition" != / && "$partition" != /boot && "$partition" != /boot/* ]] || die "Choose a data partition's mount point."
    partition_record=$(findmnt --mountpoint "$partition" --raw --noheadings --output SOURCE,OPTIONS,ID) ||
        die "This path is not a mounted partition: $partition"
    read -r device options _ <<< "$partition_record"
    [[ "$device" == /dev/* && ",$options," == *,rw,* ]] || die "Choose a writable mounted disk partition."
elif (($#)); then
    die "Usage: bash update.sh [--add-destination [NAME MOUNTPOINT]]"
fi

old=$(inspect '{{.Id}}' "$name")
[[ $(inspect '{{.Config.Image}}' "$old") == "$image" ]] || die "Use the update procedure for your deployment in deploy/host/README.md."
current=$(inspect '{{.Image}}' "$old")
docker pull --platform linux/amd64 "$image"
latest=$(docker image inspect --format '{{.Id}}' "$image")
if [[ "$current" == "$latest" && -z "$destination" ]]; then
    echo "Kogarasu is already up to date."
    exit 0
fi

port=$(inspect '{{range $port, $binds := .HostConfig.PortBindings}}{{range $binds}}{{println .HostIp .HostPort $port}}{{end}}{{end}}' "$old")
[[ "$port" =~ ^127\.0\.0\.1\ ([0-9]+)\ 8080/tcp$ ]] || die "Expected a standalone Host with a single loopback port."
publish="127.0.0.1:${BASH_REMATCH[1]}:8080"
[[ $(inspect '{{.HostConfig.NetworkMode}}' "$old") =~ ^(default|bridge)$ ]] || die "Use the deployment guide for a custom Docker network."
[[ $(inspect '{{.HostConfig.AutoRemove}}' "$old") == false ]] || die "Use the deployment guide for a container started with --rm."
config='{{json .Config.Cmd}} {{json .Config.Entrypoint}} {{json .Config.User}}
{{range .Config.Env}}{{$key := index (split . "=") 0 -}}
{{if not (eq $key "HTTP_PROXY" "http_proxy" "HTTPS_PROXY" "https_proxy" "NO_PROXY" "no_proxy" "FTP_PROXY" "ftp_proxy" "ALL_PROXY" "all_proxy")}}{{println .}}{{end}}{{end}}'
[[ $(inspect "$config" "$old") == "$(docker image inspect --format "$config" "$current")" ]] ||
    die "Use the deployment guide to preserve custom environment, command or user settings."
mounts=$(inspect '{{range .Mounts}}{{println .Destination}}{{end}}' "$old")
grep -qx /data/cases <<< "$mounts" && grep -qx /data/plugins <<< "$mounts" || die "The Host needs persistent case and plug-in mounts."
running=$(inspect '{{.State.Running}}' "$old")

backup="$name-before-update-${old:0:12}"
if docker container inspect "$backup" >/dev/null 2>&1; then
    die "A backup named $backup already exists."
fi

create_options=(--pull never --platform linux/amd64 --restart unless-stopped
    --publish "$publish" --volumes-from "$old")
if [[ -n "$destination" ]]; then
    target="/data/import-destinations/$destination"
    if grep -Fxq -- "$target" <<< "$mounts"; then die "Destination $destination is already configured. Choose a different name."; fi
    source="$partition/kogarasu-imports"
    sources=$(inspect '{{range .Mounts}}{{println .Source}}{{end}}' "$old")
    if grep -Fxq -- "$source" <<< "$sources"; then die "This import folder is already mounted in Kogarasu."; fi
    [[ $(findmnt --mountpoint "$partition" --raw --noheadings --output SOURCE,OPTIONS,ID) == "$partition_record" ]] ||
        die "The selected partition changed. Mount it again before retrying."
    # Create or verify only the dedicated folder, using the Docker UID mapping of Host.
    docker run --rm --pull never --network none --user 0 --entrypoint python \
        --mount "type=bind,\"source=${partition//\"/\"\"}\",target=/partition" "$latest" -c '
import os
import pwd
from pathlib import Path

folder = Path("/partition/kogarasu-imports")
user = pwd.getpwnam("fireblade")
try:
    folder.mkdir(mode=0o700)
except FileExistsError:
    if folder.is_symlink() or not folder.is_dir():
        raise SystemExit("The import path must be a dedicated directory.")
else:
    try:
        os.chown(folder, user.pw_uid, user.pw_gid, follow_symlinks=False)
    except OSError:
        pass  # Some filesystems derive ownership from mount options.
os.setgroups([])
os.setgid(user.pw_gid)
os.setuid(user.pw_uid)
if not os.access(folder, os.W_OK | os.X_OK):
    raise SystemExit("The Host service needs write access to kogarasu-imports on this partition.")
'
    [[ $(findmnt --mountpoint "$partition" --raw --noheadings --output SOURCE,OPTIONS,ID) == "$partition_record" ]] ||
        die "The selected partition changed. Mount it again before retrying."
    create_options+=(--mount "type=bind,\"source=${source//\"/\"\"}\",target=$target")
fi

replacement=$(docker create "${create_options[@]}" "$image")
renamed=false
restore() {
    docker rm -f "$replacement" >/dev/null || true
    if [[ "$renamed" == true ]]; then docker rename "$old" "$name"; fi
    if [[ "$running" == true ]]; then docker start "$old" >/dev/null; fi
}
trap 'status=$?; if ((status)); then restore; fi' EXIT
[[ $(inspect '{{.Image}}' "$replacement") == "$latest" ]] || die "The latest image changed during the update. Run the command again."

if [[ "$running" == true ]]; then docker stop "$old" >/dev/null; fi
docker rename "$old" "$backup"
renamed=true
docker rename "$replacement" "$name"

if [[ "$running" == true ]]; then
    docker start "$replacement" >/dev/null
    for ((attempt=0; attempt<45; attempt++)); do
        health=$(inspect '{{.State.Health.Status}}' "$replacement")
        if [[ "$health" == healthy ]]; then break; fi
        if [[ "$health" == unhealthy ]]; then die "The new Host failed its health check. Restoring the previous container."; fi
        sleep 2
    done
    [[ "$health" == healthy ]] || die "The new Host did not become ready. Restoring the previous container."
fi

trap - EXIT
docker rm "$old" >/dev/null
if [[ "$current" != "$latest" ]]; then echo "Kogarasu has been updated."; fi
if [[ -n "$destination" ]]; then
    printf 'Added destination %s on %s.\n' "$destination" "$partition"
    if [[ "$running" == false ]]; then echo "Run docker start kogarasu to use it."; fi
fi
