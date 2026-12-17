#!/usr/bin/env bash
# Build on the connected release machine, using an already-built, local Host image.
# Usage: scripts/build_offline_package.sh IMAGE VERSION OUT_DIR [rN]
set -euo pipefail

[[ $# == 3 || $# == 4 ]] || { echo "Usage: $0 IMAGE VERSION OUT_DIR [rN]" >&2; exit 2; }
image=$1
version=$2
out=$3
revision=${4:-}
[[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[a-zA-Z0-9.-]+)?$ ]] || { echo "Invalid version" >&2; exit 2; }
[[ -z $revision || ( $version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ && $revision =~ ^r[1-9][0-9]*$ ) ]] \
    || { echo "Invalid stable package revision" >&2; exit 2; }
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
mkdir -p "$out"
out=$(cd "$out" && pwd)
image_id=$(docker image inspect -f '{{.Id}}' "$image")
[[ $image_id =~ ^sha256:[0-9a-f]{64}$ ]]
[[ $(docker image inspect -f '{{.Os}}/{{.Architecture}}' "$image") == linux/amd64 ]] \
    || { echo "Only the release's linux/amd64 image can be packaged." >&2; exit 1; }

docker run --rm --network none --pull=never --entrypoint python "$image_id" -c '
import sys
from fireblade import __version__
assert __version__ == sys.argv[1], (__version__, sys.argv[1])
' "$version"

name="kogarasu-offline-v$version${revision:+-$revision}-linux-amd64"
tag="kogarasu-offline:$version"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
bundle="$work/$name"
mkdir "$bundle"
docker tag "$image_id" "$tag"
docker save --output "$bundle/image.tar" "$tag"
printf '%s\n' "$version" > "$bundle/version"
printf '%s\n' "$image_id" > "$bundle/image-id"
install -m 0755 "$root/deploy/offline/install.sh" "$bundle/install.sh"
install -m 0644 "$root/deploy/offline/relay.py" "$bundle/relay.py"
install -m 0644 "$root/deploy/offline/README.md" "$bundle/README.md"
install -m 0644 "$root/LICENSE" "$bundle/LICENSE"
install -D -m 0644 "$root/licenses/THIRD_PARTY.md" "$bundle/licenses/THIRD_PARTY.md"
install -m 0644 "$root/licenses/Kogarasu-MIT.txt" "$bundle/licenses/Kogarasu-MIT.txt"
install -m 0644 "$root/examples/demo.csv" "$bundle/demo.csv"
(
    cd "$bundle"
    sha256sum image.tar image-id version install.sh relay.py README.md \
        LICENSE licenses/THIRD_PARTY.md licenses/Kogarasu-MIT.txt demo.csv > SHA256SUMS
)
# Save a single portable, compressed release asset plus a detached transport checksum.
archive="$name.tar.gz"
tar -C "$work" -czf "$work/$archive" "$name"
# GitHub Releases has a strictly-less-than-2-GiB limit for individual assets.
(( $(stat -c %s "$work/$archive") < 2147483648 )) \
    || { echo "Offline bundle exceeds the GitHub Releases asset size limit." >&2; exit 1; }
mv "$work/$archive" "$out/$archive"
(cd "$out" && sha256sum "$archive" > "$archive.sha256")
echo "$out/$archive"
