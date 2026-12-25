#!/bin/bash
# Runs every runner end-to-end case, each in a fresh container of the given image, and
# writes the results in the compatibility report format (compat.py report).
#   compat/e2e/run_all.sh <image> <out.json>
set -u
IMAGE="$1"
OUT="$2"
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
CASES="no-turbot-software-in-image discovery-aws discovery-azure discovery-gcp discovery-legacy-config benchmark-auto benchmark-custom preflight-aws preflight-azure preflight-gcp credential-classifier"
findings="[]"
passed=0
for c in $CASES; do
    echo "::group::$c"
    output=$(docker run --rm --entrypoint bash -v "$REPO:/repo:ro" "$IMAGE" /repo/compat/e2e/case.sh "$c" 2>&1)
    rc=$?
    echo "$output"
    echo "::endgroup::"
    if [[ $rc -eq 0 ]]; then
        passed=$((passed + 1))
    else
        msg=$(echo "$output" | grep -m1 "^FAIL" || echo "case exited $rc")
        findings=$(jq -c --arg c "$c" --arg m "$msg" '. + [{level: "error", area: "e2e", platform: "-", item: $c, message: $m}]' <<< "$findings")
    fi
done
jq -n --argjson f "$findings" --arg started "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --argjson p "$passed" \
      --argjson t "$(echo $CASES | wc -w)" \
      '{mode: "runner-e2e", started: $started, versions: {}, stats: {e2e: {passed: $p, total: $t}}, findings: $f}' > "$OUT"
echo "runner end-to-end: $passed/$(echo $CASES | wc -w) passed"
[[ "$findings" == "[]" ]]
