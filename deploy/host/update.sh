#!/usr/bin/env bash
# Update the online Host installed with the README's docker run command.
set -euo pipefail

name=kogarasu
image=ghcr.io/23r0534zxt/kogarasu:latest

die() { printf 'Kogarasu update: %s\n' "$*" >&2; exit 1; }
inspect() { docker container inspect --format "$1" "$2"; }

old=$(inspect '{{.Id}}' "$name")
[[ $(inspect '{{.Config.Image}}' "$old") == "$image" ]] || die "Use the update procedure for your deployment in deploy/host/README.md."
current=$(inspect '{{.Image}}' "$old")
docker pull --platform linux/amd64 "$image"
latest=$(docker image inspect --format '{{.Id}}' "$image")
if [[ "$current" == "$latest" ]]; then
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

replacement=$(docker create --pull never --platform linux/amd64 --restart unless-stopped \
    --publish "$publish" --volumes-from "$old" "$image")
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
echo "Kogarasu has been updated."
