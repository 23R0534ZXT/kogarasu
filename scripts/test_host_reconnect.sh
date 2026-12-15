#!/usr/bin/env bash
# Disposable Linux filesystems exercise stale Docker binds and both recovery paths.
set -euo pipefail
repo=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
if docker container inspect kogarasu >/dev/null 2>&1; then
    echo "Run this qualification on an isolated Docker daemon without a kogarasu container." >&2
    exit 1
fi
work=$(mktemp -d)
volume="kogarasu-reconnect-$$"
mkdir "$work/Data" "$work/cases"
cleanup() {
    status=$?
    if ((status)); then docker logs kogarasu 2>/dev/null || true; fi
    docker rm -f kogarasu >/dev/null 2>&1 || true
    docker volume rm "$volume" >/dev/null 2>&1 || true
    if mountpoint -q "$work/Data"; then sudo umount "$work/Data"; fi
    sudo rm -rf -- "$work"
    exit "$status"
}
trap cleanup EXIT
mount_disk() {
    local name=$1
    truncate -s 128M "$work/$name.img"
    mkfs.ext4 -q -F "$work/$name.img"
    sudo mount -o loop "$work/$name.img" "$work/Data"
}
health() {
    curl -fsS --retry 30 --retry-all-errors --retry-delay 1 \
        http://127.0.0.1:18881/health | jq -e '.status == "ok" and .errors == 0'
}
replace_mount() {
    local number=$1
    sudo cp -a "$work/Data/kogarasu-imports" "$work/snapshot-$number"
    sync
    sudo umount -l "$work/Data"
    mount_disk "disk-$number"
    sudo cp -a "$work/snapshot-$number" "$work/Data/kogarasu-imports"
    sudo touch "$work/Data/kogarasu-imports/remounted-$number"
    # The existing container must still see the previous filesystem.
    docker exec kogarasu python -c \
        'from pathlib import Path; import sys; assert not Path("/data/import-destinations/Data", sys.argv[1]).exists()' "remounted-$number"
}

mount_disk original
image=ghcr.io/23r0534zxt/kogarasu:latest
docker pull "$image"
docker run -d --name kogarasu --restart unless-stopped \
    -p 127.0.0.1:18881:8080 -v "$work/cases:/data/cases" \
    -v "$volume:/data/plugins" "$image"
health
bash "$repo/deploy/host/update.sh" --add-destination Data "$work/Data"
base=http://127.0.0.1:18881
case_id=$(curl -fsS -H 'Content-Type: application/json' -d '{"name":"Disk reconnect"}' "$base/api/cases" | jq -er .id)
printf 'Name,Value\nReconnect,007\n' > "$work/evidence.csv"
curl -fsS -F "file=@$work/evidence.csv" "$base/api/cases/$case_id/upload?destination=Data" > "$work/import.json"
owner="$work/Data/kogarasu-imports/.case-$case_id.json"
owner_sha=$(sudo sha256sum "$owner" | cut -d ' ' -f1)
curl -fsS "$base/api/cases/$case_id/analyses/0/rows" > "$work/rows-before.json"
jq -e '.total == 1 and (.rows | length) == 1' "$work/rows-before.json"
check_case() {
    local number=$1
    docker exec kogarasu python -c \
        'from pathlib import Path; import sys; assert Path("/data/import-destinations/Data", sys.argv[1]).is_file()' "remounted-$number"
    curl -fsS "$base/api/cases/$case_id/import-destinations" | jq -e 'any(.[]; .id == "Data" and .available)'
    curl -fsS "$base/api/cases/$case_id/analyses/0/rows" > "$work/rows-after.json"
    jq -S '{columns,rows,total}' "$work/rows-before.json" > "$work/before-values.json"
    jq -S '{columns,rows,total}' "$work/rows-after.json" > "$work/after-values.json"
    cmp "$work/before-values.json" "$work/after-values.json"
    [[ $(sudo sha256sum "$owner" | cut -d ' ' -f1) == "$owner_sha" ]]
}

# Restarting Docker rebinds the mounted path without reimporting evidence.
replace_mount 1
docker restart kogarasu
health
check_case 1

# Reusing --add-destination must also reconnect, even with no image update.
replace_mount 2
previous=$(docker inspect --format '{{.Id}}' kogarasu)
previous_image=$(docker inspect --format '{{.Image}}' kogarasu)
bash "$repo/deploy/host/update.sh" --add-destination Data "$work/Data"
[[ $(docker inspect --format '{{.Id}}' kogarasu) != "$previous" ]]
[[ $(docker inspect --format '{{.Image}}' kogarasu) == "$previous_image" ]]
health
check_case 2

# An empty replacement disk must not be initialized as the original destination.
previous=$(docker inspect --format '{{.Id}}' kogarasu)
sudo umount -l "$work/Data"
mount_disk empty
if bash "$repo/deploy/host/update.sh" --add-destination Data "$work/Data" > "$work/refused.log" 2>&1; then
    cat "$work/refused.log"
    echo "An empty replacement disk was accepted." >&2
    exit 1
fi
grep -q 'original kogarasu-imports folder is missing' "$work/refused.log"
[[ ! -e "$work/Data/kogarasu-imports" ]]
[[ $(docker inspect --format '{{.Id}}' kogarasu) == "$previous" ]]
echo "Host reconnect qualification passed: restart, same-image reconnect, source identity, readable rows and empty-disk refusal."
