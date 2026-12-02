#!/bin/bash
# Measure Timeline Explorer on the analyst's Windows benchmark host.
set -u
host=${FIREBLADE_BENCH_HOST:?Set FIREBLADE_BENCH_HOST to the SSH destination for the Windows benchmark machine}
remote_dir=${FIREBLADE_BENCH_REMOTE_DIR:-}
if [[ -z $remote_dir ]]; then
  profile=$(ssh -o BatchMode=yes -- "$host" 'cmd.exe /c "echo %USERPROFILE%"') || exit 1
  profile=${profile%$'\r'}
  remote_dir="${profile//\\//}/fb-bench"
fi
# The remote PowerShell command quotes each path. Accept ordinary Windows drive paths.
if [[ ! $remote_dir =~ ^[[:alpha:]]:[/][[:alnum:][:blank:]/_.-]+$ ]]; then
  echo 'Set FIREBLADE_BENCH_REMOTE_DIR to an absolute Windows path using forward slashes.' >&2
  exit 1
fi
out_file=${FIREBLADE_BENCH_RESULTS:-"$(dirname -- "$0")/tle-results.jsonl"}
shots=${FIREBLADE_BENCH_SCREENSHOTS:-"$(dirname -- "$out_file")/shots"}
mkdir -p -- "$shots" || exit 1
: > "$out_file"
run_one() {
  local rows="$1" limit="$2" csv out
  csv="$remote_dir/size-${rows}-1/auth.log.csv"
  out="$remote_dir/tle-${rows}.json"
  echo "=== $rows rows (limit ${limit}s) ==="
  timeout $((limit + 200)) ssh -o BatchMode=yes -- "$host" \
    "powershell -NoProfile -ExecutionPolicy Bypass -File \"$remote_dir/te_drive.ps1\" -Csv \"$csv\" -Limit $limit -Out \"$out\""
  timeout 120 scp -q -o BatchMode=yes -- "$host:$remote_dir/tle-${rows}.png" "$shots/tle-${rows}.png"
  echo
}
run_one 1000000 900   | tee -a "$out_file"
run_one 4000000 900   | tee -a "$out_file"
run_one 16000000 1800 | tee -a "$out_file"
run_one 32000000 1800 | tee -a "$out_file"
echo "DONE"
