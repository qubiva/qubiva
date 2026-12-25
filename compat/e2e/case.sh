#!/bin/bash
# One runner end-to-end case, run INSIDE the discovery-runner image:
#   docker run --rm --entrypoint bash -v "$PWD:/repo:ro" <image> /repo/compat/e2e/case.sh <case>
# Runs the real runner.sh against the fake API with dummy credentials and checks the
# outcome. Prints "PASS <case>" or "FAIL <case>: <reason>" and exits non-zero on failure.
set -u
CASE="$1"
E2E=/tmp/e2e
mkdir -p "$E2E"
LOG="$E2E/runner.log"
API="$E2E/api_calls.log"
STORE="$E2E/storage"
rm -f "$API"

fail() { echo "FAIL $CASE: $*"; echo "--- runner log (tail) ---"; tail -n 40 "$LOG" 2>/dev/null; exit 1; }
rand() { tr -dc "$1" </dev/urandom | head -c "$2"; }
final_state() { jq -r 'select(.path | test("update_request_state")) | .body | fromjson | .state' "$API" 2>/dev/null | tail -1; }
expect_log() { grep -q -- "$1" "$LOG" || fail "runner log is missing: $1"; }
start_api() { MOCK_CLOUD="$1" python3 /repo/compat/e2e/mock_api.py ${2:-} & sleep 2; }

export QUBIVA_API_ENDPOINT=http://127.0.0.1:8080 ARTIFACTS_STORAGE_PATH="$STORE" \
       QUERY_ENGINE_VERSION=latest COMPLIANCE_ENGINE_VERSION=latest
aws_env() {
    export CLOUD_PLATFORM=aws AWS_DEFAULT_REGION=eu-west-1 CLOUD_ACCOUNT_ID=123456789012 \
           AWS_ACCESS_KEY_ID="AKIA$(rand 'A-Z0-9' 16)" AWS_SECRET_ACCESS_KEY="$(rand 'A-Za-z0-9' 40)"
}
run_runner() { /home/runner/runner.sh > "$LOG" 2>&1; echo $?; }

case "$CASE" in
  discovery-aws)
    start_api aws; aws_env
    export RUN_TYPE=discovery REQUEST_ID=e2e-discovery-aws
    rc=$(run_runner)
    [[ "$rc" == 0 ]] || fail "runner exited $rc"
    [[ "$(final_state)" == "completed" ]] || fail "final state '$(final_state)', expected completed"
    expect_log "is part of the image, skipping install"
    expect_log "Discovered 1 resources from 1/5 resource types (4 failed)"
    grep -q 'regions = \["\*"\]' /home/runner/config/aws.spc || fail "aws connection does not cover all regions"
    f=$(find "$STORE" -name 'discovery_*.json' | head -1); [[ -n "$f" ]] || fail "no discovery result saved"
    jq -e '.resources.rows[0].resource_id == "id-1" and (.resources.failed | length) == 4' "$f" >/dev/null \
        || fail "discovery result has unexpected content"
    ;;
  discovery-azure)
    start_api azure
    export RUN_TYPE=discovery REQUEST_ID=e2e-discovery-azure CLOUD_PLATFORM=azure \
           CLOUD_ACCOUNT_ID=00000000-0000-0000-0000-000000000000 ARM_TENANT_ID=00000000-0000-0000-0000-000000000000 \
           ARM_CLIENT_ID=00000000-0000-0000-0000-000000000000 ARM_CLIENT_SECRET="$(rand 'A-Za-z0-9' 32)"
    rc=$(run_runner)
    [[ "$rc" == 0 ]] || fail "runner exited $rc"
    [[ "$(final_state)" == "completed" ]] || fail "final state '$(final_state)', expected completed"
    expect_log "is part of the image, skipping install"
    [[ -f /home/runner/config/azure.spc && -f /home/runner/config/azuread.spc ]] || fail "azure/azuread connections not written"
    ;;
  discovery-legacy-config)
    # An older app version sends only the combined query: the runner falls back to it.
    start_api aws --legacy; aws_env
    export RUN_TYPE=discovery REQUEST_ID=e2e-legacy
    rc=$(run_runner)
    expect_log "Running resource discovery query..."
    # the combined query includes a table that doesn't exist, so it must fail as before
    [[ "$(final_state)" == "failed" ]] || fail "final state '$(final_state)', expected failed (old single-query behaviour)"
    ;;
  benchmark-auto)
    start_api aws; aws_env
    export RUN_TYPE=benchmark USE_AUTO_BENCHMARK=true MOD_TYPE=cost REQUEST_ID=e2e-bench \
           MOD_GITHUB_URL="github.com/turbot/steampipe-mod-aws-thrifty@$(jq -r '.mods["github.com/turbot/steampipe-mod-aws-thrifty"]' /home/runner/bundle.json)" \
           MOD_NAME=aws_thrifty BENCHMARK_ID=apigateway
    rc=$(run_runner)
    [[ "$rc" == 0 ]] || fail "runner exited $rc"
    expect_log "from the image"
    s="$(final_state)"; [[ "$s" == "benchmark failed" || "$s" == "benchmark succeeded" ]] || fail "final state '$s'"
    ;;
  benchmark-custom)
    start_api aws; aws_env
    mkdir -p "$E2E/repo" && cd "$E2E/repo" && git init -q -b main
    cat > mod.pp <<'EOF'
mod "custom" {
  title = "custom"
}
control "passes" {
  title = "passes"
  sql   = "select 'r1' as resource, 'ok' as status, 'fine' as reason"
}
control "violates" {
  title = "violates"
  sql   = "select 'r2' as resource, 'alarm' as status, 'bad' as reason"
}
benchmark "nested" {
  title    = "nested"
  children = [control.violates]
}
benchmark "clean" {
  title    = "clean"
  children = [control.passes]
}
benchmark "dirty" {
  title    = "dirty"
  children = [control.passes, benchmark.nested]
}
EOF
    git -c user.email=e2e@example.com -c user.name=e2e add . && git -c user.email=e2e@example.com -c user.name=e2e commit -qm mod
    cd /home/runner
    export RUN_TYPE=benchmark USE_AUTO_BENCHMARK=false CUSTOM_BENCHMARK_PATH=. GITHUB_REPO_URL="$E2E/repo" \
           GITHUB_BRANCH=main REQUEST_ID=e2e-custom
    rc=$(run_runner)
    [[ "$rc" == 0 ]] || fail "runner exited $rc"
    [[ "$(final_state)" == "benchmark failed" ]] || fail "final state '$(final_state)', expected benchmark failed"
    n=$(find "$STORE" -name 'benchmark_custom.benchmark.*.json' | wc -l)
    [[ "$n" == 2 ]] || fail "expected 2 benchmark results (clean, dirty), found $n"
    ;;
  *)
    echo "unknown case: $CASE"; exit 2 ;;
esac
echo "PASS $CASE"
