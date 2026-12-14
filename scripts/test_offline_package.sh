#!/usr/bin/env bash
# Integration test of the exact release asset, not a source checkout or an online pull.
# Run on a disposable Linux Docker Engine. Only its uniquely-named resources are removed.
set -euo pipefail

[[ $# == 1 ]] || { echo "Usage: $0 PACKAGE.tar.gz" >&2; exit 2; }
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
archive=$(realpath "$1")
asset=$(basename "$archive")
name="kogarasu-offline-test-$$-$RANDOM"
port=${OFFLINE_TEST_PORT:-18765}
base="http://127.0.0.1:$port"
work=$(mktemp -d)
evidence=$(mktemp -d)
destination="$work/import-destination"
mkdir -m 0777 "$destination"
chmod 0755 "$evidence"
gzip -dc "$root/tests/fixtures/browser-artifacts/UsrClass.dat.gz" > "$evidence/UsrClass.dat"
chmod 0644 "$evidence/UsrClass.dat"
cleanup() {
    local result=$?
    if ((result)); then
        docker logs --tail 100 "$name" >&2 || true
        docker logs --tail 100 "$name-relay" >&2 || true
    fi
    docker rm -f "$name-relay" "$name" "$name-previous" >/dev/null 2>&1 || true
    docker volume rm "$name-cases" "$name-plugins" >/dev/null 2>&1 || true
    docker network rm "$name-network" "$name-ingress" >/dev/null 2>&1 || true
    if [[ -n ${offline_image:-} ]] && docker image inspect "$offline_image" >/dev/null 2>&1; then
        docker run --rm --network none --pull=never --user 10001 --entrypoint python \
            --mount "type=bind,source=$destination,target=/test-destination" "$offline_image" -c '
from pathlib import Path
import shutil

for path in Path("/test-destination").iterdir():
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()
' >/dev/null
    fi
    rm -rf -- "$work" "$evidence"
}
trap cleanup EXIT
http() { curl --noproxy '*' --fail-with-body --silent --show-error --max-time 180 "$@"; }
json_value() { python3 -c "import json,sys; print(json.load(sys.stdin)$1)"; }

(cd "$(dirname "$archive")" && sha256sum --strict --check "$asset.sha256")
tar -xzf "$archive" -C "$work"
cd "$work/${asset%.tar.gz}"
version=$(cat version)
offline_image="kogarasu-offline:$version"
# A corrupted internal file must fail before starting anything.
cp version "$work/version"
printf 'tampered\n' > version
if bash install.sh --name "$name" --port "$port"; then
    echo "Corrupted payload was accepted" >&2; exit 1
fi
mv "$work/version" version
if docker container inspect "$name" >/dev/null 2>&1; then
    echo "Corrupt package started a container" >&2; exit 1
fi
if DOCKER_HOST=tcp://example.invalid:2375 DOCKER_CONTEXT= bash install.sh --name "$name" --port "$port"; then
    echo "Remote Docker context was accepted" >&2; exit 1
fi
bash install.sh --name "$name" --port "$port" --evidence "$evidence" --destination Qualification "$destination"

# The actual production configuration has exactly one internal bridge and no default route.
[[ $(docker network inspect -f '{{.Internal}}' "$name-network") == true ]]
[[ $(docker inspect -f '{{len .NetworkSettings.Networks}}' "$name") == 1 ]]
[[ $(docker inspect -f '{{len .NetworkSettings.Networks}}' "$name-relay") == 2 ]]
[[ $(docker inspect -f '{{len .Mounts}}' "$name-relay") == 0 ]]
[[ $(docker port "$name-relay" 8080/tcp) == "127.0.0.1:$port" ]]
[[ $(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/evidence"}}{{.RW}}{{end}}{{end}}' "$name") == false ]]
[[ $(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/data/import-destinations/Qualification"}}{{.Source}} {{.RW}}{{end}}{{end}}' "$name") == "$destination true" ]]
docker exec -i "$name" python - <<'PY'
import socket

with open("/proc/net/route") as routes:
    assert all(line.split()[1] != "00000000" for line in list(routes)[1:]), "default route"
# A documentation-only address, not a live Internet service.
try:
    with socket.create_connection(("192.0.2.1", 443), timeout=2):
        raise AssertionError("unexpected external connectivity")
except OSError:
    pass
PY

# The service and every advertised reader must actually be shipped in the image.
http "$base/health" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["status"]=="ok" and d["version"]==sys.argv[1] and d["offline"] and d["update"]["disabled"] and d["cases"]==0 and d["errors"]==0, d' "$version"
http "$base/api/version" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["disabled"] and not d["available"] and not d["command"]'
http "$base/" > "$work/home.html"
grep -q Kogarasu "$work/home.html"
http "$base/static/app.js" > "$work/app.js"
http "$base/api/settings" | python3 -c 'import json,sys; d=json.load(sys.stdin); assert d["readers"] and all(d["readers"].values()) and d["hayabusa"], d'
docker exec -i --user 10001 "$name" python - <<'PY'
from pathlib import Path
import subprocess
import tempfile
from fireblade.core.external_archives import KINDS, available, tool
from fireblade.web.chainsaw import available as chainsaw_available
root = Path("/opt/fireblade/tools")
assert all(available(kind) for kind in KINDS)
assert chainsaw_available(root)
assert any((root / "Hayabusa" / "rules").rglob("*.yml"))
assert (root / "RECmd" / "BatchExamples" / "Kroll_Batch.reb").is_file()
for cmd in (["dotnet", "--list-runtimes"], [str(root / "Hayabusa" / "hayabusa"), "dfir-timeline", "--help"],
            [str(root / "Chainsaw" / "chainsaw"), "--help"], ["libreoffice", "--version"]):
    subprocess.run(cmd, check=True, timeout=45, stdout=subprocess.DEVNULL)
# Exercise an installed decoder and the local PDF rendering stack, not just file presence.
with tempfile.TemporaryDirectory() as directory:
    folder = Path(directory)
    sample = folder / "sample.txt"
    sample.write_bytes(b"offline qualification\n")
    archive = folder / "sample.7z"
    subprocess.run([tool("7zz"), "a", str(archive), sample.name], cwd=folder, check=True, stdout=subprocess.DEVNULL, timeout=30)
    assert subprocess.check_output([tool("7zz"), "x", "-so", str(archive), sample.name], timeout=30) == sample.read_bytes()
    subprocess.run(["libreoffice", "-env:UserInstallation=" + (folder / "lo").as_uri(), "--headless", "--convert-to", "pdf", "--outdir", str(folder), str(sample)], check=True, stdout=subprocess.DEVNULL, timeout=45)
    assert (folder / "sample.pdf").read_bytes().startswith(b"%PDF-")
PY

# Create a case, import the packaged CSV, search and export it using only loopback.
case_id=$(http -H 'Content-Type: application/json' -d '{"name":"Offline qualification"}' "$base/api/cases" | json_value '["id"]')
http -F 'file=@demo.csv' "$base/api/cases/$case_id/upload" > "$work/import.json"
detail=$(http "$base/api/cases/$case_id")
index=$(printf '%s' "$detail" | json_value '["analyses"][0]["index"]')
rows="$base/api/cases/$case_id/analyses/$index/rows"
[[ $(http "$rows" | json_value '["total"]') == 80 ]]
[[ $(http --get --data-urlencode 'search=Interactive logon' "$rows" | json_value '["total"]') == 20 ]]
http "$base/api/cases/$case_id/analyses/$index/export" > "$work/export.csv"
python3 -c 'import csv,sys; assert len(list(csv.reader(open(sys.argv[1], encoding="utf-8-sig"))))==81' "$work/export.csv"
http "$base/api/cases/$case_id/tracking/rewrite" | python3 -c 'import json,sys; assert json.load(sys.stdin)=={"enabled": False}'

# The released installer mounts a writable destination and the selected case keeps its grid.
extra_case=$(http -H 'Content-Type: application/json' -d '{"name":"Offline import destination"}' "$base/api/cases" | json_value '["id"]')
http "$base/api/cases/$extra_case/import-destinations" | python3 -c 'import json,sys; assert any(row["id"]=="Qualification" and row["available"] for row in json.load(sys.stdin))'
http -F 'file=@demo.csv' "$base/api/cases/$extra_case/upload?destination=Qualification" > "$work/extra-import.json"
extra_rows="$base/api/cases/$extra_case/analyses/0/rows"
[[ $(http "$extra_rows" | json_value '["total"]') == 80 ]]
docker exec -i --user 10001 "$name" python - "$extra_case" <<'PY'
from pathlib import Path
import sys

destination = Path("/data/import-destinations/Qualification") / sys.argv[1]
assert any((destination / "collections").glob("*/collection.json"))
assert any((destination / "evidence").glob("*/demo.csv"))
PY

# Real forensic parsing, with the repository's licensed reference hive already on disk.
hive_case=$(http -H 'Content-Type: application/json' -d '{"name":"Offline reference hive"}' "$base/api/cases" | json_value '["id"]')
http -H 'Content-Type: application/json' -d '{"source":"/evidence/UsrClass.dat","organization":"artifacts"}' "$base/api/cases/$hive_case/import" > "$work/hive-import.json"
hive_index=$(http "$base/api/cases/$hive_case" | python3 -c 'import json,sys; print(next(a["index"] for a in json.load(sys.stdin)["analyses"] if a["label"]=="Shellbags"))')
(( $(http "$base/api/cases/$hive_case/analyses/$hive_index/rows" | json_value '["total"]') > 0 ))

# Simulate the documented offline replacement; volumes and evidence survive the container.
docker exec --user 10001 "$name" python -c 'from pathlib import Path; Path("/data/plugins/offline-qualification.marker").write_text("persistent")'
docker rm -f "$name-relay" >/dev/null
docker stop "$name" >/dev/null
old_image=$(docker inspect -f '{{.Image}}' "$name")
for kind in cases plugins; do
    docker run --rm --network none --pull=never --user 0 --entrypoint tar \
        -v "$name-$kind:/backup:ro" "$old_image" -C /backup -cf - . > "$work/$kind.tar"
    tar -tf "$work/$kind.tar" >/dev/null
done
(cd "$work" && sha256sum cases.tar plugins.tar > backup.sha256 && sha256sum -c backup.sha256)
docker rename "$name" "$name-previous"
[[ $(docker network inspect -f '{{len .Containers}}' "$name-network") == 0 ]]
# VFS-based test machines can require multiple GiB of extra storage per stopped
# container. Keeping the image and tar backups is sufficient for their rollback.
if [[ ${OFFLINE_TEST_LOW_DISK:-0} == 1 ]]; then docker rm "$name-previous" >/dev/null; fi
bash install.sh --name "$name" --port "$port" --evidence "$evidence" --destination Qualification "$destination"
docker exec --user 10001 "$name" python -c 'from pathlib import Path; assert Path("/data/plugins/offline-qualification.marker").read_text()=="persistent"'
[[ $(http "$rows" | json_value '["total"]') == 80 ]]
[[ $(http "$extra_rows" | json_value '["total"]') == 80 ]]
http "$base/api/cases/$hive_case" | python3 -c 'import json,sys; assert json.load(sys.stdin)["analyses"]'
echo "Offline package qualification passed: SHA-256, install, isolated network, readers, investigation, export and persistence."
