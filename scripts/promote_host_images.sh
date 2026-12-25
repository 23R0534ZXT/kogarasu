#!/usr/bin/env bash
# Copy qualified manifests to consumer tags. Restore previous tags after an interrupted promotion.
set -euo pipefail

registry=$1
host=$2
driver=$3
shift 3
[[ "$registry" =~ ^ghcr\.io/[a-z0-9][a-z0-9-]*$ && $# -gt 0 ]]
[[ "$host" =~ ^sha256:[0-9a-f]{64}$ && "$driver" =~ ^sha256:[0-9a-f]{64}$ ]]

digest_from_inspection() {
    local digest
    digest=$(awk '/^Digest:[[:space:]]/ { print $2 }' <<< "$1")
    [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || return 1
    printf '%s\n' "$digest"
}

inspect_digest() {
    local report
    report=$(docker buildx imagetools inspect "$1") || return 1
    digest_from_inspection "$report"
}

targets=() repositories=() wanted=() previous=() changed=()
for tag in "$@"; do
    [[ "$tag" =~ ^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$ ]]
    for image in kogarasu-driver kagarasu-driver kogarasu kogarasu-host kagarasu kagarasu-host; do
        repository="$registry/$image"
        target="$repository:$tag"
        digest=$host
        if [[ "$image" == *-driver ]]; then digest=$driver; fi
        [[ $(inspect_digest "$repository@$digest") == "$digest" ]]
        if existing=$(docker buildx imagetools inspect "$target" 2>&1); then
            old=$(digest_from_inspection "$existing")
        else
            case "${existing,,}" in
                *manifest\ unknown*|*"$target: not found"*) old= ;;
                *) printf '%s\n' "$existing" >&2; exit 1 ;;
            esac
        fi
        targets+=("$target")
        repositories+=("$repository")
        wanted+=("$digest")
        previous+=("$old")
    done
done

copy_manifest() {
    docker buildx imagetools create --prefer-index=false -t "$1" "$2@$3" || return 1
    [[ $(inspect_digest "$1") == "$3" ]]
}

rollback() {
    local status=$? position index
    if ((status == 0)); then return; fi
    for ((position=${#changed[@]} - 1; position >= 0; position--)); do
        index=${changed[position]}
        # A first release tag had no previous digest. Its new image is already qualified.
        [[ -n "${previous[index]}" ]] || continue
        if ! copy_manifest "${targets[index]}" "${repositories[index]}" "${previous[index]}"; then
            printf 'Could not restore %s to %s\n' "${targets[index]}" "${previous[index]}" >&2
        fi
    done
}
trap rollback EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
for index in "${!targets[@]}"; do
    if [[ "${previous[index]}" == "${wanted[index]}" ]]; then continue; fi
    changed+=("$index")
    copy_manifest "${targets[index]}" "${repositories[index]}" "${wanted[index]}"
    printf '%s -> %s\n' "${targets[index]}" "${wanted[index]}"
done

if [[ -n ${PUBLISH_TAG:-} ]]; then
    [[ "$PUBLISH_TAG" == "v$1" && "$PUBLISH_LATEST" =~ ^(true|false)$ ]]
    if ! gh release edit "$PUBLISH_TAG" --draft=false --latest="$PUBLISH_LATEST"; then
        # A lost response after a successful publication must not revert live tags.
        published=$(gh release view "$PUBLISH_TAG" --json isDraft --jq .isDraft)
        [[ "$published" == false ]]
    fi
fi
