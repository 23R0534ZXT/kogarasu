#!/usr/bin/env bash
# Update the online Host installed with the README's docker run command.
set -euo pipefail

name=kogarasu
image=ghcr.io/23r0534zxt/kogarasu:latest

die() { printf 'Kogarasu update: %s\n' "$*" >&2; exit 1; }
inspect() { docker container inspect --format "$1" "$2"; }

partitions=()
destinations=()
partition_records=()
list_partitions() {
    local mount_table device path options
    mount_table=$(findmnt --raw --noheadings --output SOURCE,TARGET,OPTIONS) || return 1
    while read -r device path options; do
        [[ "$device" == /dev/* && ",$options," == *,rw,* ]] || continue
        path=$(printf '%b' "$path")
        case "$path" in
            /|/boot|/boot/*|/usr|/var|/home|/tmp|/opt|/srv) continue ;;
        esac
        [[ "$path" != *[[:cntrl:]]* ]] || continue
        printf '%s\n' "$path"
    done <<< "$mount_table"
}

record_partition() {
    local destination=$1 partition=$2 record device options
    [[ "$destination" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$ ]] || die "Use a destination name of up to 64 letters, digits, dots, hyphens or underscores."
    partition=$(realpath -e -- "$partition") || die "The partition mount point does not exist."
    [[ -d "$partition" && "$partition" != / && "$partition" != /boot && "$partition" != /boot/* ]] || die "Choose a data partition's mount point."
    record=$(findmnt --mountpoint "$partition" --raw --noheadings --output SOURCE,OPTIONS,ID) ||
        die "This path is not a mounted partition: $partition"
    read -r device options _ <<< "$record"
    [[ "$device" == /dev/* && ",$options," == *,rw,* ]] || die "Choose a writable mounted disk partition."
    destinations+=("$destination")
    partitions+=("$partition")
    partition_records+=("$record")
}

offer_partitions() {
    local endpoint candidates sources targets partition label destination suffix choice index input
    local LC_ALL=C
    local available=() suggested=() choices=()
    endpoint=${DOCKER_HOST:-}
    if [[ -z "$endpoint" || -n ${DOCKER_CONTEXT:-} ]]; then
        endpoint=$(docker context inspect --format '{{.Endpoints.docker.Host}}' 2>/dev/null) || return 0
    fi
    [[ "$endpoint" == unix://* ]] || return 0
    if ! candidates=$(list_partitions); then
        printf 'Kogarasu update: Could not list mounted partitions.\n' >&2
        return 0
    fi
    [[ -n "$candidates" ]] || return 0
    sources=$(inspect '{{range .Mounts}}{{println .Source}}{{end}}' "$old")
    targets=$(inspect '{{range .Mounts}}{{println .Destination}}{{end}}' "$old")
    while IFS= read -r partition; do
        if grep -Fxq -- "$partition/kogarasu-imports" <<< "$sources"; then continue; fi
        label=${partition##*/}
        label=${label//[^A-Za-z0-9._-]/-}
        [[ "$label" =~ ^[A-Za-z0-9] ]] || label="Disk-$label"
        label=${label:0:60}
        destination=$label
        suffix=2
        while grep -Fxq -- "/data/import-destinations/$destination" <<< "$targets"; do
            destination="${label:0:54}-$suffix"
            suffix=$((suffix + 1))
        done
        available+=("$partition")
        suggested+=("$destination")
        sources+=$'\n'"$partition/kogarasu-imports"
        targets+=$'\n'"/data/import-destinations/$destination"
    done <<< "$candidates"
    [[ -n ${available[0]:-} ]] || return 0

    printf '\nMounted partitions available for imports:\n' >&2
    for index in "${!available[@]}"; do
        printf '  %d) %s  [%s]\n' "$((index + 1))" "${available[index]}" "${suggested[index]}" >&2
    done
    while true; do
        IFS= read -r -p 'Choose partition numbers (separated by spaces), or press Enter to skip: ' input || return 0
        read -r -a choices <<< "$input"
        for choice in "${choices[@]}"; do
            if [[ ! "$choice" =~ ^[1-9][0-9]{0,8}$ ]] || ((choice > ${#available[@]})); then
                printf 'Enter numbers from the list.\n' >&2
                continue 2
            fi
        done
        break
    done
    for choice in "${choices[@]}"; do
        index=$((choice - 1))
        [[ -n ${available[index]:-} ]] || continue
        record_partition "${suggested[index]}" "${available[index]}"
        unset 'available[index]'
    done
}

if [[ ${1:-} == --add-destination ]]; then
    shift
    command -v findmnt >/dev/null || die "Adding a destination requires findmnt on the Linux Docker host."
    if (($# == 0)); then
        candidates=$(list_partitions) ||
            die "Could not list mounted partitions. See the findmnt error above."
        [[ -n "$candidates" ]] || die "No writable data partition is mounted. Mount it in Linux and try again."
        mapfile -t choices <<< "$candidates"
        partition=
        PS3='Choose a mounted partition by number: '
        select choice in "${choices[@]}"; do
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
    record_partition "$destination" "$partition"
elif (($#)); then
    die "Usage: bash update.sh [--add-destination [NAME MOUNTPOINT]]"
fi

old=$(inspect '{{.Id}}' "$name")
[[ $(inspect '{{.Config.Image}}' "$old") == "$image" ]] || die "Use the update procedure for your deployment in deploy/host/README.md."
current=$(inspect '{{.Image}}' "$old")
docker pull --platform linux/amd64 "$image"
latest=$(docker image inspect --format '{{.Id}}' "$image")
if [[ -z ${destinations[0]:-} && -t 0 ]] && command -v findmnt >/dev/null; then
    offer_partitions
fi
if [[ "$current" == "$latest" && -z ${destinations[0]:-} ]]; then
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
resources=$(inspect '{{.HostConfig.NanoCpus}}|{{.HostConfig.CpuPeriod}}|{{.HostConfig.CpuQuota}}|{{.HostConfig.CpuShares}}|{{.HostConfig.CpusetCpus}}|{{.HostConfig.CpusetMems}}|{{.HostConfig.Memory}}|{{.HostConfig.MemoryReservation}}|{{.HostConfig.MemorySwap}}|{{json .HostConfig.MemorySwappiness}}' "$old")
IFS='|' read -r nano_cpus cpu_period cpu_quota cpu_shares cpu_set memory_nodes \
    memory memory_reservation memory_swap memory_swappiness <<< "$resources"
for value in "$nano_cpus" "$cpu_period" "$cpu_quota" "$cpu_shares" "$memory" "$memory_reservation" "$memory_swap"; do
    [[ "$value" =~ ^-?[0-9]+$ ]] || die "Could not read the previous container's resource limits."
done
if ((nano_cpus > 0)); then
    printf -v cpus '%d.%09d' "$((nano_cpus / 1000000000))" "$((nano_cpus % 1000000000))"
    create_options+=(--cpus "$cpus")
else
    if ((cpu_period != 0)); then create_options+=(--cpu-period "$cpu_period"); fi
    if ((cpu_quota != 0)); then create_options+=(--cpu-quota "$cpu_quota"); fi
fi
if ((cpu_shares != 0)); then create_options+=(--cpu-shares "$cpu_shares"); fi
if [[ -n "$cpu_set" ]]; then create_options+=(--cpuset-cpus "$cpu_set"); fi
if [[ -n "$memory_nodes" ]]; then create_options+=(--cpuset-mems "$memory_nodes"); fi
if ((memory != 0)); then create_options+=(--memory "$memory"); fi
if ((memory_reservation != 0)); then create_options+=(--memory-reservation "$memory_reservation"); fi
if ((memory_swap != 0)); then create_options+=(--memory-swap "$memory_swap"); fi
if [[ "$memory_swappiness" =~ ^[0-9]+$ ]]; then
    create_options+=(--memory-swappiness "$memory_swappiness")
fi
reconnect_flags=()
if [[ -n ${destinations[0]:-} ]]; then
    sources=$(inspect '{{range .Mounts}}{{println .Source}}{{end}}' "$old")
fi
for index in "${!destinations[@]}"; do
    partition=${partitions[index]}
    destination=${destinations[index]}
    target="/data/import-destinations/$destination"
    source="$partition/kogarasu-imports"
    reconnecting=false
    if grep -Fxq -- "$target" <<< "$mounts"; then
        configured_source=$(inspect "{{range .Mounts}}{{if eq .Destination \"$target\"}}{{.Source}}{{end}}{{end}}" "$old")
        [[ "$configured_source" == "$source" ]] || die "Destination $destination is configured on a different path. Reconnect its original partition at $configured_source."
        reconnecting=true
    elif grep -Fxq -- "$source" <<< "$sources"; then
        die "This import folder is already mounted in Kogarasu. Reconnect it using its existing destination name."
    fi
    reconnect_flags+=("$reconnecting")
    [[ $(findmnt --mountpoint "$partition" --raw --noheadings --output SOURCE,OPTIONS,ID) == "${partition_records[index]}" ]] ||
        die "The selected partition changed. Mount it again before retrying."
    # Create or verify only the dedicated folder, using the Docker UID mapping of Host.
    docker run --rm --pull never --network none --user 0 --entrypoint python \
        --mount "type=bind,\"source=${partition//\"/\"\"}\",target=/partition" "$latest" -c '
import os
import pwd
import sys
from pathlib import Path

folder = Path("/partition/kogarasu-imports")
user = pwd.getpwnam("fireblade")
if sys.argv[1] == "true" and not folder.exists():
    raise SystemExit("The original kogarasu-imports folder is missing. Reconnect the original drive.")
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
# Check the dedicated folder as it will be bound in Host, without traversing
# the partition root as the service user.
os.chdir(folder)
os.setgroups([])
os.setgid(user.pw_gid)
os.setuid(user.pw_uid)
if not os.access(".", os.W_OK | os.X_OK):
    raise SystemExit("The Host service needs write access to kogarasu-imports on this partition.")
' "$reconnecting"
    if [[ "$reconnecting" == false ]]; then
        create_options+=(--mount "type=bind,\"source=${source//\"/\"\"}\",target=$target")
    fi
done
for index in "${!partitions[@]}"; do
    partition=${partitions[index]}
    [[ $(findmnt --mountpoint "$partition" --raw --noheadings --output SOURCE,OPTIONS,ID) == "${partition_records[index]}" ]] ||
        die "The selected partition changed. Mount it again before retrying."
done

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
if [[ -n ${destinations[0]:-} ]]; then
    for index in "${!destinations[@]}"; do
        if [[ "${reconnect_flags[index]}" == true ]]; then
            printf 'Reconnected destination %s on %s.\n' "${destinations[index]}" "${partitions[index]}"
        else
            printf 'Added destination %s on %s.\n' "${destinations[index]}" "${partitions[index]}"
        fi
    done
    if [[ "$running" == false ]]; then echo "Run docker start kogarasu to use it."; fi
fi
