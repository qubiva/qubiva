#!/bin/bash

set -o pipefail  # Make pipes propagate errors

# --- Turbot tools: downloaded at run time, never shipped in this image --------
# Steampipe, Powerpipe, their plugins and mods are Turbot products distributed under
# Turbot's terms ("free to download and use"). This image does not contain or
# redistribute them: each job downloads the official releases from Turbot at the
# versions this Qubiva release was tested with (bundle.json holds the version numbers
# only). The query engine binary is stored as `sp` and the compliance engine as `pp`.
VERSIONS_FILE="/home/runner/bundle.json"
pinned() { [[ -f "$VERSIONS_FILE" ]] && jq -r "$1 // empty" "$VERSIONS_FILE"; }
plugin_dir() { echo "${STEAMPIPE_INSTALL_DIR:-$HOME/.steampipe}/plugins/hub.steampipe.io/plugins/turbot/$1@${2#v}"; }

# Downloads the query engine (official release) unless this pod already has it.
install_query_engine() {
    [[ -x "$HOME/bin/sp" ]] && return 0
    local v; v="$(pinned .steampipe)"
    [[ -n "$v" ]] || { echo "No query engine version in $VERSIONS_FILE" >&2; return 1; }
    echo "Downloading query engine $v..."
    mkdir -p "$HOME/bin"
    curl -fsSL --retry 3 "https://github.com/turbot/steampipe/releases/download/$v/steampipe_linux_amd64.tar.gz" \
        -o /tmp/steampipe.tar.gz 2> /tmp/steampipe_error || { cat /tmp/steampipe_error >&2; return 1; }
    tar -xzf /tmp/steampipe.tar.gz -C "$HOME/bin" steampipe 2>> /tmp/steampipe_error || { cat /tmp/steampipe_error >&2; return 1; }
    mv "$HOME/bin/steampipe" "$HOME/bin/sp" && chmod +x "$HOME/bin/sp"
    rm -f /tmp/steampipe.tar.gz
}

# Downloads the compliance engine (official release) unless this pod already has it.
install_compliance_engine() {
    [[ -x "$HOME/bin/pp" ]] && return 0
    local v; v="$(pinned .powerpipe)"
    [[ -n "$v" ]] || { echo "No compliance engine version in $VERSIONS_FILE" >&2; return 1; }
    echo "Downloading compliance engine $v..."
    mkdir -p "$HOME/bin"
    curl -fsSL --retry 3 "https://github.com/turbot/powerpipe/releases/download/$v/powerpipe.linux.amd64.tar.gz" \
        -o /tmp/powerpipe.tar.gz 2> /tmp/powerpipe_error || { cat /tmp/powerpipe_error >&2; return 1; }
    tar -xzf /tmp/powerpipe.tar.gz -C "$HOME/bin" powerpipe 2>> /tmp/powerpipe_error || { cat /tmp/powerpipe_error >&2; return 1; }
    mv "$HOME/bin/powerpipe" "$HOME/bin/pp" && chmod +x "$HOME/bin/pp"
    rm -f /tmp/powerpipe.tar.gz
}

# Installs a plugin at its pinned version unless already present.
install_plugin() {
    local plugin="$1" v
    v="$(pinned ".plugins[\"$plugin\"]")"
    [[ -n "$v" ]] || { echo "No version for plugin $plugin in $VERSIONS_FILE" >&2; return 1; }
    [[ -d "$(plugin_dir "$plugin" "$v")" ]] && return 0
    echo "Installing plugin $plugin@$v..."
    sp plugin install "$plugin@${v#v}" --progress=false
}

# --- Pool mode: pre-install binaries/plugins and wait for trigger ------------
if [[ "$POOL_MODE" == "true" ]]; then
    echo "=== POOL MODE: Preparing discovery runner pod ==="

    export HOME="/home/runner"
    export STEAMPIPE_INSTALL_DIR="/home/runner"
    export STEAMPIPE_HOME="/home/runner/.steampipe"
    export PATH="/home/runner/bin:$PATH"
    export STEAMPIPE_UPDATE_CHECK=false
    export STEAMPIPE_TELEMETRY=none
    export POWERPIPE_UPDATE_CHECK=false
    export POWERPIPE_TELEMETRY=none

    mkdir -p "$HOME/bin" "$HOME/output" "$STEAMPIPE_HOME/config"

    # Download the engines and every cloud plugin now (pinned versions), so jobs that
    # claim this pod start without waiting for downloads.
    install_query_engine || echo "Warning: failed to download the query engine"
    install_compliance_engine || echo "Warning: failed to download the compliance engine"
    for plugin in aws gcp azure azuread; do
        install_plugin "$plugin" || echo "Warning: failed to install the $plugin plugin"
    done

    # Remove default .spc files (will be created per-job with actual credentials).
    # The query engine reads $STEAMPIPE_INSTALL_DIR/config.
    rm -f "$STEAMPIPE_INSTALL_DIR/config/aws.spc" "$STEAMPIPE_INSTALL_DIR/config/gcp.spc" \
          "$STEAMPIPE_INSTALL_DIR/config/azure.spc" "$STEAMPIPE_INSTALL_DIR/config/azuread.spc" 2>/dev/null

    # Signal readiness
    touch /tmp/pool_ready
    echo "=== POOL MODE: Ready. Waiting for execution trigger... ==="

    # Wait for trigger file (created by RunnerPoolManager via exec)
    while [[ ! -f /tmp/start_execution ]]; do
        sleep 1
    done

    echo "=== POOL MODE: Trigger received, loading job environment ==="

    # Source the injected environment variables
    if [[ -f /tmp/job_env.sh ]]; then
        source /tmp/job_env.sh
    fi

    echo "=== POOL MODE: Starting execution ==="
fi

# =============================================================================
# Normal execution starts here (both pool and non-pool modes)
# =============================================================================

# Read environment variables with safe defaults
QUERY_ENGINE_VERSION="${QUERY_ENGINE_VERSION:-latest}"
COMPLIANCE_ENGINE_VERSION="${COMPLIANCE_ENGINE_VERSION:-latest}"
PLUGIN_VERSION="${PLUGIN_VERSION:-latest}"
CLOUD_PLATFORM="$(echo "${CLOUD_PLATFORM}" | tr '[:upper:]' '[:lower:]')"
RUN_TYPE="${RUN_TYPE}"
PROJECT_NAME="${PROJECT_NAME}"
REQUEST_ID="${REQUEST_ID:?REQUEST_ID must be set}"
QUBIVA_API_ENDPOINT="${QUBIVA_API_ENDPOINT}"
USE_AUTO_BENCHMARK="${USE_AUTO_BENCHMARK:-false}"
CUSTOM_BENCHMARK_PATH="${CUSTOM_BENCHMARK_PATH}"
GITHUB_REPO_URL="${GITHUB_REPO_URL}"
GITHUB_BRANCH="${GITHUB_BRANCH:-main}"
GITHUB_TOKEN="${GITHUB_TOKEN}"
CLOUD_QUERIES_PATH="${CLOUD_QUERIES_PATH}"
CLOUD_ACCOUNT_ID="${CLOUD_ACCOUNT_ID}"
MOD_TYPE="${MOD_TYPE}"
BENCHMARK_ID="${BENCHMARK_ID}"
MOD_GITHUB_URL="${MOD_GITHUB_URL}"
MOD_NAME="${MOD_NAME}"
# This release's tested engine/plugin/mod versions (bundle.json) are always used. A
# different version requested by the app (e.g. a leftover config setting) is ignored
# with a warning.
BUNDLE_FILE="$VERSIONS_FILE"
bundle_get() { pinned "$1"; }
if [[ -f "$BUNDLE_FILE" ]]; then
    _cloud="$(echo "${CLOUD_PLATFORM}" | tr '[:upper:]' '[:lower:]')"
    _baked_plugin="$(bundle_get ".plugins[\"$_cloud\"]")"
    for _pair in "QUERY_ENGINE_VERSION:$(bundle_get .steampipe)" \
                 "COMPLIANCE_ENGINE_VERSION:$(bundle_get .powerpipe)" \
                 "PLUGIN_VERSION:$_baked_plugin"; do
        _var="${_pair%%:*}"; _baked="${_pair#*:}"; _asked="${!_var}"
        if [[ -n "$_baked" && "$_asked" != "latest" && "${_asked#v}" != "${_baked#v}" ]]; then
            echo "WARNING: $_var=$_asked requested, but this release ships $_baked; using $_baked"
        fi
    done
    [[ -n "$_baked_plugin" ]] && PLUGIN_VERSION="$_baked_plugin"
fi

# Note: DISCOVERY_QUERY and COST_QUERY are fetched via HTTP API in run_discovery_mode()
# to avoid environment variable size limits

# Storage configuration (PersistentVolume mounted path)
ARTIFACTS_STORAGE_PATH="${ARTIFACTS_STORAGE_PATH:?ARTIFACTS_STORAGE_PATH must be set}"
ARTIFACTS_PREFIX="${ARTIFACTS_PREFIX:-runs}"
INTERNAL_API_KEY="${INTERNAL_API_KEY:-}"
OUTPUT_DIR="/home/runner/output"

# Set necessary environment variables
export HOME="/home/runner"
export STEAMPIPE_INSTALL_DIR="/home/runner"
export STEAMPIPE_HOME="/home/runner/.steampipe"
export PATH="/home/runner/bin:$PATH"
export STEAMPIPE_UPDATE_CHECK=false
export STEAMPIPE_TELEMETRY=none
export POWERPIPE_UPDATE_CHECK=false
export POWERPIPE_TELEMETRY=none

update_error_details() {
    local error_message="$1"
    local payload=$(jq -n --arg msg "$error_message" '{error_message: $msg}')

    if [[ -n "$QUBIVA_API_ENDPOINT" ]] && [[ -n "$REQUEST_ID" ]]; then
        local retry_count=0
        local max_retries=12
        
        while [[ $retry_count -lt $max_retries ]]; do
            local response
            response=$(curl -s -o /dev/null -w "%{http_code}" -X POST "$QUBIVA_API_ENDPOINT/api/internal/v1/update_request_error_details/$REQUEST_ID" \
                -H "Content-Type: application/json" \
                -H "X-Internal-Api-Key: $INTERNAL_API_KEY" \
                -d "$payload")
            
            if [[ "$response" == "200" ]]; then
                return 0
            fi
            
            echo "Failed to update error details. HTTP status: $response"
            retry_count=$((retry_count + 1))
            
            if [[ $retry_count -lt $max_retries ]]; then
                echo "Retrying error details update in 5 seconds..."
                sleep 5
            fi
        done
        return 1
    fi
}

update_task_state() {
    local state="$1"
    local error_message="$2"
    local payload

    if [[ -n "$error_message" ]]; then
        payload=$(jq -n --arg state "$state" --arg error "$error_message" '{state: $state, error: $error}')
    else
        payload=$(jq -n --arg state "$state" '{state: $state}')
    fi

    if [[ -n "$QUBIVA_API_ENDPOINT" ]] && [[ -n "$REQUEST_ID" ]]; then
        local retry_count=0
        local max_retries=12
        
        while [[ $retry_count -lt $max_retries ]]; do
            local response
            response=$(curl -s -o /dev/null -w "%{http_code}" -X POST "$QUBIVA_API_ENDPOINT/api/internal/v1/update_request_state/$REQUEST_ID" \
                -H "Content-Type: application/json" \
                -H "X-Internal-Api-Key: $INTERNAL_API_KEY" \
                -d "$payload")
            
            if [[ "$response" == "200" ]]; then
                return 0
            fi
            
            echo "Failed to update state to $state. HTTP status: $response"
            retry_count=$((retry_count + 1))
            
            if [[ $retry_count -lt $max_retries ]]; then
                echo "Retrying state update in 5 seconds..."
                sleep 5
            fi
        done
        return 1
    fi
}

fetch_discovery_config() {
    # Fetch discovery configuration from the API
    # to avoid passing large queries via environment variables

    if [[ -z "$QUBIVA_API_ENDPOINT" ]] || [[ -z "$REQUEST_ID" ]]; then
        handle_error "QUBIVA_API_ENDPOINT and REQUEST_ID are required to fetch discovery config"
    fi

    local retry_count=0
    local max_retries=5

    while [[ $retry_count -lt $max_retries ]]; do
        echo "Fetching discovery config from API (attempt $((retry_count + 1))/$max_retries)..."

        local response
        response=$(curl -s -w "\n%{http_code}" -X GET \
            "$QUBIVA_API_ENDPOINT/api/internal/v1/requests/$REQUEST_ID/discovery_config" \
            -H "Content-Type: application/json" \
            -H "X-Internal-Api-Key: $INTERNAL_API_KEY")

        local http_code
        http_code=$(echo "$response" | tail -n1)
        local body
        body=$(echo "$response" | sed '$d')

        if [[ "$http_code" == "200" ]]; then
            # Parse the response to extract discovery_query and cost_query
            DISCOVERY_QUERY=$(echo "$body" | jq -r '.discovery_config.discovery_query // empty')
            COST_QUERY=$(echo "$body" | jq -r '.discovery_config.cost_query // empty')
            # Newer app versions also send one query per resource type (run separately).
            DISCOVERY_QUERIES_FILE="/tmp/discovery_queries_$$.json"
            echo "$body" | jq -c '.discovery_config.discovery_queries // []' > "$DISCOVERY_QUERIES_FILE"

            # The cost query may be empty: some clouds have no cost data source (GCP).
            if [[ -n "$DISCOVERY_QUERY" ]]; then
                echo "Successfully fetched discovery configuration"
                return 0
            else
                echo "Failed to parse discovery config from response"
            fi
        else
            echo "Failed to fetch discovery config. HTTP status: $http_code"
        fi

        retry_count=$((retry_count + 1))

        if [[ $retry_count -lt $max_retries ]]; then
            echo "Retrying in 5 seconds..."
            sleep 5
        fi
    done

    handle_error "Failed to fetch discovery config after $max_retries attempts"
}

save_to_storage() {
    local file_path="$1"
    local file_name
    file_name=$(basename "$file_path")
    local dest_dir="${ARTIFACTS_STORAGE_PATH}/${ARTIFACTS_PREFIX}/${REQUEST_ID}"
    local dest_path="${dest_dir}/${file_name}"

    if [[ ! -f "$file_path" ]]; then
        handle_error "Output file not found: $file_path. Query/Benchmark might have failed to generate output."
        return 1
    fi

    if [[ ! -s "$file_path" ]]; then
        handle_error "Output file is empty: $file_path. Query/Benchmark might have failed to generate results."
        return 1
    fi

    echo "Saving results to $dest_path"
    mkdir -p "$dest_dir"
    cp "$file_path" "$dest_path" 2> /tmp/save_error
    local save_exit=$?
    if [[ $save_exit -ne 0 ]]; then
        local error_msg
        error_msg=$(cat /tmp/save_error)
        handle_error "Failed to publish results: $error_msg"
        return 1
    fi

    echo "Successfully Published $file_name"
    return 0
}

handle_error() {
    local error_message="$1"
    echo "Error: $error_message"
    update_error_details "$error_message"
    update_task_state "failed" "$error_message"
    exit 1
}

setup_query_engine() {
    # Downloaded from Turbot at the pinned version (nothing Turbot ships is in this image)
    install_query_engine || handle_error "Failed to download the query engine"
    echo "Query engine: $(sp --version 2>/dev/null | head -1)"

    # A version-pinned plugin is only usable when the connection names that version
    # (plugin = "aws@1.38.2"); PLUGIN_VERSION is this release's version (bundle.json).
    local plugin_ref="$CLOUD_PLATFORM@${PLUGIN_VERSION#v}"

    # Azure plugins read credentials from these variables
    if [[ "$CLOUD_PLATFORM" == "azure" ]]; then
        export AZURE_SUBSCRIPTION_ID="$CLOUD_ACCOUNT_ID"
        export AZURE_CLIENT_ID="$ARM_CLIENT_ID"
        export AZURE_CLIENT_SECRET="$ARM_CLIENT_SECRET"
        export AZURE_TENANT_ID="$ARM_TENANT_ID"
    fi

    # The azuread connection names the image's version
    local baked_azuread
    baked_azuread="$(bundle_get '.plugins.azuread')"
    AZUREAD_REF="azuread@${baked_azuread#v}"

    # Plugins are installed from Turbot's registry at the pinned versions
    install_plugin "$CLOUD_PLATFORM" > /tmp/plugin_error 2>&1 \
        || handle_error "Failed to install query engine plugin $plugin_ref: $(tail -c 500 /tmp/plugin_error)"
    if [[ "$CLOUD_PLATFORM" == "azure" ]]; then
        install_plugin azuread > /tmp/plugin_error 2>&1 \
            || handle_error "Failed to install query engine plugin $AZUREAD_REF: $(tail -c 500 /tmp/plugin_error)"
    fi
    # Remove default connection files a plugin install may create; the job writes its own
    rm -f "${STEAMPIPE_INSTALL_DIR:-$HOME/.steampipe}/config/"{aws,gcp,azure,azuread}.spc 2>/dev/null
    echo "Query engine plugin $plugin_ref installed"

    write_connection_config "$plugin_ref"
}

# Connection files go where the query engine reads them: $STEAMPIPE_INSTALL_DIR/config
# (v2 no longer reads $STEAMPIPE_HOME/config). Written after plugin install, so the
# default file a plugin install creates can't replace ours, and so the connection
# doesn't depend on that install having happened in this container.
write_connection_config() {
    local plugin_ref="$1"
    local config_dir="${STEAMPIPE_INSTALL_DIR:-$HOME/.steampipe}/config"
    mkdir -p "$config_dir" || handle_error "Failed to create query engine config directory $config_dir"

    if [[ "$CLOUD_PLATFORM" == "aws" ]]; then
        echo "Creating AWS plugin configuration..."
        # Every region enabled in the account ("*"), so discovery and compliance see
        # resources outside the default region. AWS_DEFAULT_REGION (sent by the app)
        # stays the home region for global API calls.
        {
            echo 'connection "aws" {'
            echo "    plugin = \"$plugin_ref\""
            echo '    regions = ["*"]'
            echo '}'
        } > "$config_dir/aws.spc" || handle_error "Failed to create AWS plugin configuration file"
    elif [[ "$CLOUD_PLATFORM" == "azure" ]]; then
        echo "Creating Azure plugin configuration..."
        printf 'connection "azure" {\n    plugin = "%s"\n}\n' "$plugin_ref" > "$config_dir/azure.spc" \
            || handle_error "Failed to create Azure plugin configuration file"
        printf 'connection "azuread" {\n    plugin = "%s"\n}\n' "${AZUREAD_REF:-azuread}" > "$config_dir/azuread.spc" \
            || handle_error "Failed to create Azure AD plugin configuration file"
    elif [[ "$CLOUD_PLATFORM" == "gcp" ]]; then
        echo "Creating GCP plugin configuration..."
        {
            echo 'connection "gcp" {'
            echo "    plugin = \"$plugin_ref\""
            [[ -n "$CLOUD_ACCOUNT_ID" ]] && echo "    project = \"$CLOUD_ACCOUNT_ID\""
            [[ -n "$GOOGLE_CREDENTIALS_FILE" ]] && echo "    credentials = \"$GOOGLE_CREDENTIALS_FILE\""
            echo '}'
        } > "$config_dir/gcp.spc" || handle_error "Failed to create GCP plugin configuration file"
    fi
}

start_query_engine_service() {
    echo "Starting query engine service..."

    local max_start_attempts=2
    local start_attempt=1

    # Jobs only query their own database, so it listens on localhost only, with a
    # random password per job (the image's built-in database would otherwise share
    # one password across every install).
    local db_password
    db_password="$(head -c 32 /dev/urandom | base64 | tr -dc 'A-Za-z0-9' | head -c 24)"

    while [[ $start_attempt -le $max_start_attempts ]]; do
        sp service start --database-listen local --database-password "$db_password" 2> /tmp/service_error
        local service_start_exit=$?

        if [[ $service_start_exit -eq 0 ]]; then
            # Service start command succeeded, now wait for it to be ready
            echo "Waiting for query engine service to be ready..."
            local max_attempts=12
            local attempt=1

            while [[ $attempt -le $max_attempts ]]; do
                if sp service status | grep -qi "running"; then
                    echo "Query engine service is ready"
                    return 0
                fi

                if [[ $attempt -eq $max_attempts ]]; then
                    if [[ $start_attempt -lt $max_start_attempts ]]; then
                        echo "Query engine service failed to become ready. Retrying service start..."
                        break
                    else
                        handle_error "Query engine service failed to start after 60 seconds (after $max_start_attempts attempts)"
                    fi
                fi

                echo "Waiting for query engine service (attempt $attempt of $max_attempts)..."
                sleep 5
                attempt=$((attempt + 1))
            done
        else
            # Service start command itself failed
            if [[ $start_attempt -lt $max_start_attempts ]]; then
                local error_msg
                error_msg=$(cat /tmp/service_error)
                echo "Failed to start query engine service (attempt $start_attempt of $max_start_attempts, exit code: $service_start_exit, error: $error_msg)"
                echo "Retrying in 10 seconds..."
                sleep 10
            else
                local error_msg
                error_msg=$(cat /tmp/service_error)
                handle_error "Failed to start query engine service after $max_start_attempts attempts (exit code: $service_start_exit, error: $error_msg)"
            fi
        fi

        start_attempt=$((start_attempt + 1))
    done
}

# --- Credential pre-check ------------------------------------------------------
# Before scanning: are the credentials accepted, and do they reach the configured
# account/subscription/project? Stops the job with a specific reason instead of
# letting every query fail. Transient errors are retried; an error we can't classify
# stops the job with the provider's message (a scan we can't trust is worse than none).
# RUNNER_SKIP_CREDENTIAL_CHECK=true skips it (end-to-end tests with dummy credentials).

# Maps a provider error to "<CATEGORY>|<message for the user>"
classify_credential_error() {
    local cloud="$1" e
    e="$(echo "$2" | tr '[:upper:]' '[:lower:]')"
    case "$e" in
        *throttl*|*"rate exceeded"*|*"too many requests"*|*" 429"*|*"timed out"*|*timeout*|*"connection reset"*|*"connection refused"*|*"no such host"*|*"server misbehaving"*|*"temporary failure"*|*"service unavailable"*|*" 503"*|*" 502"*|*" 500"*|*"internal server error"*|*"tls handshake"*|*"unexpected eof"*|*"network is unreachable"*|*"request send failed"*|*"dial tcp"*|*"dial udp"*|*"no route to host"*)
            echo "TRANSIENT|Could not reach the $cloud API (network, throttling or a provider outage)"; return ;;
    esac
    case "$cloud" in
        aws) case "$e" in
            *invalidclienttokenid*|*unrecognizedclient*|*authfailure*|*"security token included in the request is invalid"*)
                echo "CREDENTIALS_REJECTED|AWS rejected the access key (unknown, deleted or deactivated key)" ;;
            *expiredtoken*|*"token has expired"*)
                echo "CREDENTIALS_EXPIRED|The AWS session token has expired" ;;
            *signaturedoesnotmatch*)
                echo "CREDENTIALS_REJECTED|AWS rejected the request signature: usually a wrong secret access key (or the runner's clock is off)" ;;
            *requestexpired*|*requesttimetooskewed*|*"signature expired"*)
                echo "CONFIGURATION_INVALID|AWS rejected the request time: the runner's clock is out of sync" ;;
            *accessdenied*|*"not authorized"*)
                echo "TARGET_ACCESS_DENIED|AWS accepted the key but denied access" ;;
            *) echo "INDETERMINATE|Could not verify the AWS credentials" ;;
            esac ;;
        azure) case "$e" in
            *aadsts7000215*) echo "CREDENTIALS_REJECTED|Azure rejected the client secret (wrong secret value)" ;;
            *aadsts7000222*) echo "CREDENTIALS_EXPIRED|The Azure client secret has expired" ;;
            *aadsts700016*)  echo "CONFIGURATION_INVALID|The Azure application (client ID) was not found in this tenant" ;;
            *aadsts7000112*|*aadsts700024*) echo "IDENTITY_DISABLED|The Azure application or its service principal is disabled" ;;
            *aadsts90002*|*aadsts900023*) echo "CONFIGURATION_INVALID|The Azure tenant ID is wrong or the tenant does not exist" ;;
            *aadsts53003*)   echo "AUTHENTICATION_POLICY_BLOCKED|An Entra ID Conditional Access policy blocked this service principal from signing in" ;;
            *aadsts65001*)   echo "CONFIGURATION_INVALID|Admin consent is missing for this application" ;;
            *aadsts700038*|*aadsts900021*) echo "CONFIGURATION_INVALID|The Azure client ID is not a valid application identifier" ;;
            *aadsts*)        echo "CREDENTIALS_REJECTED|Azure sign-in failed for this service principal" ;;
            *subscriptionnotfound*|*invalidsubscriptionid*) echo "TARGET_MISMATCH|The Azure subscription was not found or is not visible to this service principal" ;;
            *authorizationfailed*) echo "TARGET_ACCESS_DENIED|The service principal signed in but has no access to the subscription (assign the Reader role)" ;;
            *) echo "INDETERMINATE|Could not verify the Azure credentials" ;;
            esac ;;
        gcp) case "$e" in
            *service_disabled*|*"has not been used in project"*|*"api has not been used"*|*"it is disabled"*)
                echo "API_DISABLED|The Cloud Resource Manager API is not enabled in the project, so the project could not be verified" ;;
            *"reasonable timeframe"*|*"iat and exp"*) echo "CONFIGURATION_INVALID|Google rejected the key's signed token time: the runner's clock is out of sync" ;;
            *invalid_grant*|*"invalid jwt signature"*|*"private key"*|*"invalid_client"*|*"unauthorized_client"*)
                echo "CREDENTIALS_REJECTED|Google rejected the service-account key (wrong, deleted or disabled key)" ;;
            *"account not found"*|*"service account"*"disabled"*) echo "IDENTITY_DISABLED|The GCP service account is disabled or deleted" ;;
            *user_project_denied*) echo "CONFIGURATION_INVALID|The GCP quota project is invalid or not accessible" ;;
            *vpc*service*controls*|*"request is prohibited by organization's policy"*) echo "SECURITY_PERIMETER_DENIED|A VPC Service Controls perimeter or organization policy blocked access" ;;
            *permission_denied*|*"permission denied"*|*" 403"*) echo "TARGET_ACCESS_DENIED|The service account authenticated but cannot read the project (grant the Viewer role)" ;;
            *not_found*|*"not found"*) echo "TARGET_MISMATCH|The GCP project was not found or is not visible to this service account" ;;
            *) echo "INDETERMINATE|Could not verify the GCP credentials" ;;
            esac ;;
    esac
}

credential_preflight() {
    if [[ "$RUNNER_SKIP_CREDENTIAL_CHECK" == "true" ]]; then
        echo "Credential check skipped (RUNNER_SKIP_CREDENTIAL_CHECK=true)"
        return 0
    fi

    local sql expected field
    case "$CLOUD_PLATFORM" in
        aws)   sql="select account_id from aws_sts_caller_identity"; field="account_id" ;;   # needs no IAM permission
        azure) sql="select subscription_id, state from azure_subscription"; field="subscription_id" ;;
        gcp)   sql="select project_id from gcp_project"; field="project_id" ;;
    esac
    expected="$(echo "$CLOUD_ACCOUNT_ID" | tr '[:upper:]' '[:lower:]')"

    echo "Checking $CLOUD_PLATFORM credentials..."
    local attempt out err rc verdict category message
    for attempt in 1 2 3; do
        # Plugins retry unreachable endpoints internally for a long time; bound each attempt.
        out="$(timeout 120 sp query "$sql" --output json 2> /tmp/preflight_error)"; rc=$?
        err="$(tail -c 1500 /tmp/preflight_error)"
        [[ $rc -eq 124 ]] && err="request timed out after 120s. $err"
        if [[ $rc -eq 0 ]]; then
            local got
            got="$(echo "$out" | jq -r ".rows[0].$field // empty" 2>/dev/null | tr '[:upper:]' '[:lower:]')"
            if [[ -z "$got" ]]; then
                handle_error "Credential check: the credentials were accepted but the $CLOUD_PLATFORM account/subscription/project could not be read (no result). Check the configured ID and the scanning identity's access."
            fi
            # Compare only when the configured ID has the cloud's own format (it may be a
            # free-form label for AWS): 12-digit AWS account, Azure subscription GUID, GCP project.
            local comparable=false
            case "$CLOUD_PLATFORM" in
                aws)   [[ "$expected" =~ ^[0-9]{12}$ ]] && comparable=true ;;
                azure) [[ "$expected" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] && comparable=true ;;
                gcp)   [[ -n "$expected" ]] && comparable=true ;;
            esac
            if [[ "$comparable" == true && "$got" != "$expected" ]]; then
                handle_error "Credential check: these credentials belong to $CLOUD_PLATFORM account/subscription/project '$got', but this cloud account is configured as '$CLOUD_ACCOUNT_ID'"
            elif [[ "$comparable" != true ]]; then
                echo "Credential check: configured ID '$CLOUD_ACCOUNT_ID' is not a $CLOUD_PLATFORM account number; skipping the account match"
            fi
            if [[ "$CLOUD_PLATFORM" == "azure" ]]; then
                local state
                state="$(echo "$out" | jq -r '.rows[0].state // empty' 2>/dev/null)"
                [[ -n "$state" && "$state" != "Enabled" ]] && echo "WARNING: Azure subscription state is '$state'; some resources may not be readable"
            fi
            echo "Credentials OK: $CLOUD_PLATFORM $field = $got"
            return 0
        fi
        verdict="$(classify_credential_error "$CLOUD_PLATFORM" "$err")"
        category="${verdict%%|*}"; message="${verdict#*|}"
        if [[ "$category" == "TRANSIENT" && $attempt -lt 3 ]]; then
            echo "Credential check: $message; retrying in $((attempt * 10))s..."
            sleep $((attempt * 10))
            continue
        fi
        break
    done

    if [[ "$category" == "API_DISABLED" ]]; then
        echo "WARNING: credential check: $message. Continuing; tables that need it will be reported as skipped."
        return 0
    fi
    handle_error "Credential check failed [$category]: $message. Provider error: $(echo "$err" | tr '\n' ' ' | cut -c1-600)"
}

setup_repository() {
    if [[ -n "$GITHUB_REPO_URL" ]]; then
        echo "Cloning GitHub repository: $GITHUB_REPO_URL"
        if ! mkdir -p /workspace/repo; then
            handle_error "Failed to create workspace directory"
        fi
        
        if [[ -n "$GITHUB_TOKEN" ]]; then
            git clone --branch "$GITHUB_BRANCH" "https://${GITHUB_TOKEN}@${GITHUB_REPO_URL#https://}" /workspace/repo 2> /tmp/git_error
            local clone_exit=$?
            if [[ $clone_exit -ne 0 ]]; then
                local error_msg
                error_msg=$(cat /tmp/git_error)
                handle_error "Failed to clone repository with token (exit code: $clone_exit, error: $error_msg)"
            fi
        else
            git clone --branch "$GITHUB_BRANCH" "$GITHUB_REPO_URL" /workspace/repo 2> /tmp/git_error
            local clone_exit=$?
            if [[ $clone_exit -ne 0 ]]; then
                local error_msg
                error_msg=$(cat /tmp/git_error)
                handle_error "Failed to clone repository (exit code: $clone_exit, error: $error_msg)"
            fi
        fi
    fi
}

run_query_mode() {
    if [[ -z "$CLOUD_QUERIES_PATH" ]]; then
        handle_error "CLOUD_QUERIES_PATH is required for query type"
    fi

    if ! cd "/workspace/repo/$CLOUD_QUERIES_PATH"; then
        handle_error "Failed to navigate to queries path: $CLOUD_QUERIES_PATH"
    fi

    echo "Running all SQL queries in the directory..."

    for query_file in *.sql; do
        if [[ -f "$query_file" ]]; then
            echo "Executing query: $query_file"
            local timestamp
            timestamp=$(date +%H%M%S)
            local output_file="${OUTPUT_DIR}/${query_file%.sql}_${timestamp}.csv"
            sp query "$query_file" --output csv > "$output_file" 2> /tmp/query_error
            local query_exit=$?
            
            if [[ -f "$output_file" ]]; then
                save_to_storage "$output_file"
            fi

            if [[ $query_exit -ne 0 ]]; then
                local error_msg
                error_msg=$(cat /tmp/query_error)
                handle_error "Query execution failed for file: $query_file (exit code: $query_exit, error: $error_msg)"
            fi
        fi
    done
}

setup_compliance_engine() {
    # Downloaded from Turbot at the pinned version (nothing Turbot ships is in this image)
    install_compliance_engine || handle_error "Failed to download the compliance engine"
    echo "Compliance engine: $(pp --version 2>/dev/null | head -1)"
}

run_auto_benchmark() {
    echo "Setting up auto benchmark..."
    local timestamp
    timestamp=$(date +%H%M%S)
    local benchmark_output="${OUTPUT_DIR}/benchmark_${BENCHMARK_ID}_${timestamp}.csv"
    
    # The mod is installed from its official repository at this release's pinned version.
    local mod_repo="${MOD_GITHUB_URL%@*}"
    local pinned_mod
    pinned_mod="$(bundle_get ".mods[\"$mod_repo\"]")"
    [[ -n "$pinned_mod" ]] || handle_error "Mod $mod_repo has no tested version in this release (see discovery_runner/bundle.json)"
    if [[ "$MOD_GITHUB_URL" == *@* && "${MOD_GITHUB_URL##*@}" != "$pinned_mod" ]]; then
        echo "WARNING: mod $MOD_GITHUB_URL requested, but this release uses $mod_repo@$pinned_mod; using $pinned_mod"
    fi
    mkdir -p "$HOME/mods" && cd "$HOME/mods" || handle_error "Failed to create the mods workspace"
    if [[ ! -f mod.pp ]]; then
        pp mod init < /dev/null 2> /tmp/mod_error || handle_error "Failed to initialize compliance mod workspace: $(cat /tmp/mod_error)"
    fi
    echo "Installing mod $mod_repo@$pinned_mod..."
    pp mod install "$mod_repo@$pinned_mod" < /dev/null 2> /tmp/mod_error \
        || handle_error "Failed to install mod $mod_repo@$pinned_mod: $(tail -c 500 /tmp/mod_error)"

    # Run the specific benchmark with JSON output
    local FULL_BENCHMARK_ID="${MOD_NAME}.benchmark.${BENCHMARK_ID}"
    local json_output="${benchmark_output%.csv}.json"

    echo "Running benchmark: $FULL_BENCHMARK_ID"
    pp benchmark run "$FULL_BENCHMARK_ID" --export "$json_output" --output json 2> /tmp/benchmark_error

    local benchmark_exit=$?

    # Upload JSON output
    if [[ -f "$json_output" ]]; then
        save_to_storage "$json_output"
    fi

    # Handle exit codes:
    # 0 = all checks passed - benchmark succeeded
    # 2 = found violations - benchmark failed (NORMAL)
    # 1 = may be violations OR an update notice on stderr - check if output was produced
    # other = benchmark execution error
    if [[ $benchmark_exit -eq 0 ]]; then
        echo "Benchmark Succeeded: All checks passed (exit code: 0)"
        if ! update_task_state "benchmark succeeded"; then
            handle_error "Failed to update task state to benchmark succeeded"
        fi
        exit 0
    elif [[ $benchmark_exit -eq 2 ]]; then
        echo "Benchmark Failed - found violations/issues (exit code: 2)"
        if ! update_task_state "benchmark failed"; then
            handle_error "Failed to update task state to benchmark failed"
        fi
        exit 0
    elif [[ $benchmark_exit -eq 1 ]] && [[ -f "$json_output" ]] && [[ -s "$json_output" ]]; then
        # Exit code 1 but output was produced - benchmark ran, treat as violations found
        echo "Benchmark completed with exit code 1 but output was produced - treating as benchmark failed"
        if ! update_task_state "benchmark failed"; then
            handle_error "Failed to update task state to benchmark failed"
        fi
        exit 0
    else
        local error_msg
        error_msg=$(cat /tmp/benchmark_error)
        handle_error "Execution Failed (exit code: $benchmark_exit, error: $error_msg)"
    fi
}

run_custom_benchmark() {
    if [[ -z "$CUSTOM_BENCHMARK_PATH" ]]; then
        handle_error "CUSTOM_BENCHMARK_PATH is required when USE_AUTO_BENCHMARK is false"
    fi

    if ! cd "/workspace/repo/$CUSTOM_BENCHMARK_PATH"; then
        handle_error "Failed to navigate to custom benchmark path: $CUSTOM_BENCHMARK_PATH"
    fi

    # A mod repo already has mod.pp; `pp mod init` would ask to overwrite it and,
    # with no terminal, cancel. Only create one when the folder has none.
    if [[ ! -f mod.pp ]]; then
        pp mod init < /dev/null 2> /tmp/mod_error
        local init_exit=$?
        if [[ $init_exit -ne 0 ]]; then
            local error_msg
            error_msg=$(cat /tmp/mod_error)
            handle_error "Failed to initialize compliance mod (exit code: $init_exit, error: $error_msg)"
        fi
    fi

    # Install the mod's own dependencies (from its mod.pp require block, if any)
    pp mod install < /dev/null 2> /tmp/mod_error
    local mod_install_exit=$?
    if [[ $mod_install_exit -ne 0 ]]; then
        local error_msg
        error_msg=$(cat /tmp/mod_error)
        handle_error "Failed to install custom mod dependencies (exit code: $mod_install_exit, error: $error_msg)"
    fi

    # Top-level benchmarks of the mod. `pp benchmark list` prints a table
    # (MOD NAME TYPE); NAME is "top_a" on older versions and "custom.benchmark.top_a"
    # on newer ones, so qualify short names with the mod name.
    local BENCHMARKS
    BENCHMARKS=$(pp benchmark list 2>/dev/null | awk 'NR>1 && NF>=2 { n=$2; if (n !~ /\.benchmark\./) n=$1 ".benchmark." n; print n }')
    if [[ -z "$BENCHMARKS" ]]; then
        handle_error "No benchmarks found in custom mod"
    fi

    # Run every benchmark, then report one result for the job:
    # any execution error -> failed; else any violations -> benchmark failed; else succeeded.
    local violations=0
    local exec_errors=()
    while IFS= read -r benchmark; do
        if [[ -n "$benchmark" ]]; then
            # Create sanitized benchmark name for file
            local benchmark_name
            benchmark_name=$(echo "$benchmark" | tr ' /' '_')
            local timestamp
            timestamp=$(date +%H%M%S)
            local json_output="${OUTPUT_DIR}/benchmark_${benchmark_name}_${timestamp}.json"

            echo "Running benchmark: $benchmark"
            pp benchmark run "$benchmark" --export "$json_output" --output json 2> /tmp/benchmark_error

            local benchmark_exit=$?

            if [[ -f "$json_output" ]]; then
                save_to_storage "$json_output"
            fi

            # Same exit-code meaning as auto benchmark
            if [[ $benchmark_exit -eq 0 ]]; then
                echo "Benchmark '$benchmark' Succeeded: All checks passed"
            elif [[ $benchmark_exit -eq 2 ]]; then
                echo "Benchmark '$benchmark' Failed - found violations/issues"
                violations=$((violations + 1))
            elif [[ $benchmark_exit -eq 1 ]] && [[ -f "$json_output" ]] && [[ -s "$json_output" ]]; then
                echo "Benchmark '$benchmark' completed with exit code 1 but output was produced - treating as benchmark failed"
                violations=$((violations + 1))
            else
                local error_msg
                error_msg=$(tail -c 500 /tmp/benchmark_error)
                echo "Benchmark '$benchmark' execution failed (exit code: $benchmark_exit): $error_msg"
                exec_errors+=("$benchmark (exit code: $benchmark_exit, error: $error_msg)")
            fi
        fi
    done <<< "$BENCHMARKS"

    if [[ ${#exec_errors[@]} -gt 0 ]]; then
        handle_error "${#exec_errors[@]} benchmark(s) failed to run: ${exec_errors[*]}"
    elif [[ $violations -gt 0 ]]; then
        if ! update_task_state "benchmark failed"; then
            handle_error "Failed to update task state to benchmark failed"
        fi
    else
        if ! update_task_state "benchmark succeeded"; then
            handle_error "Failed to update task state to benchmark succeeded"
        fi
    fi
    exit 0
}

run_benchmark_mode() {
    setup_compliance_engine
    
    if [[ "$USE_AUTO_BENCHMARK" == "true" ]]; then
        run_auto_benchmark
    else
        run_custom_benchmark
    fi
}

run_discovery_mode() {
    echo "Running discovery mode..."

    # Fetch discovery configuration from API instead of environment variables
    # to avoid environment variable size limits
    fetch_discovery_config

    local timestamp
    timestamp=$(date +%Y%m%d_%H%M%S)
    
    local resources_file="${OUTPUT_DIR}/resources_${timestamp}.json"
    if [[ -s "$DISCOVERY_QUERIES_FILE" ]] && [[ "$(jq 'length' "$DISCOVERY_QUERIES_FILE")" -gt 0 ]]; then
        # One query per resource type: a failing type is recorded, not fatal.
        echo "Running resource discovery ($(jq 'length' "$DISCOVERY_QUERIES_FILE") resource types, one query each)..."
        python3 "$HOME/run_discovery.py" "$DISCOVERY_QUERIES_FILE" "$resources_file" 2> /tmp/discovery_error
        local discovery_exit=$?
        if [[ $discovery_exit -ne 0 ]]; then
            local error_msg
            error_msg=$(tail -c 2000 /tmp/discovery_error)
            handle_error "Resource discovery failed for every resource type (exit code: $discovery_exit, error: $error_msg)"
        fi
    else
        # Older app versions: a single combined query.
        echo "Running resource discovery query..."
        local discovery_sql_file="/tmp/discovery_query_$$.sql"
        printf '%s' "$DISCOVERY_QUERY" > "$discovery_sql_file"
        sp query "$discovery_sql_file" --output json > "$resources_file" 2> /tmp/discovery_error
        local discovery_exit=$?
        rm -f "$discovery_sql_file"

        if [[ $discovery_exit -ne 0 ]]; then
            local error_msg
            error_msg=$(cat /tmp/discovery_error)
            handle_error "Resource discovery query failed (exit code: $discovery_exit, error: $error_msg)"
        fi
    fi
    rm -f "$DISCOVERY_QUERIES_FILE"

    # Run cost discovery query — cost data is optional: a failure is recorded, not fatal.
    local costs_file="${OUTPUT_DIR}/costs_${timestamp}.json"
    local cost_exit=0
    if [[ -z "$(echo "$COST_QUERY" | tr -d '[:space:]')" ]]; then
        echo "No cost data source for $CLOUD_PLATFORM, skipping cost query"
        jq -n '{columns: [], rows: [], note: "cost data is not available for this cloud"}' > "$costs_file"
    else
        echo "Running cost discovery query..."
        local cost_sql_file="/tmp/cost_query_$$.sql"
        printf '%s' "$COST_QUERY" > "$cost_sql_file"
        sp query "$cost_sql_file" --output json > "$costs_file" 2> /tmp/cost_error
        cost_exit=$?
        rm -f "$cost_sql_file"
    fi

    if [[ $cost_exit -ne 0 ]]; then
        local error_msg
        error_msg=$(tail -c 1000 /tmp/cost_error)
        echo "WARNING: cost discovery query failed (exit code: $cost_exit): $error_msg"
        jq -n --arg e "$error_msg" '{columns: [], rows: [], error: $e}' > "$costs_file"
    fi
    
    # Combine results into single discovery file
    echo "Combining discovery results..."
    local discovery_file="${OUTPUT_DIR}/discovery_${timestamp}.json"
    jq -s '{discovered_at: (now | todate), resources: .[0], costs: .[1]}' \
        "$resources_file" "$costs_file" > "$discovery_file" 2> /tmp/jq_error
    
    if [[ $? -ne 0 ]]; then
        local error_msg
        error_msg=$(cat /tmp/jq_error)
        handle_error "Failed to combine discovery results (error: $error_msg)"
    fi
    
    # Save combined discovery file to storage
    if [[ -f "$discovery_file" ]]; then
        save_to_storage "$discovery_file"
    else
        handle_error "Discovery file not found: $discovery_file"
    fi
    
    # Clean up intermediate files
    rm -f "$resources_file" "$costs_file"
    
    echo "Discovery completed successfully"
}

main() {
    # Create output directory if it doesn't exist
    mkdir -p "$OUTPUT_DIR"

    # Start execution - mark as in progress
    update_task_state "in progress" || handle_error "Failed to update task state to in progress"

    # Validate cloud platform
    if [[ "$CLOUD_PLATFORM" != "aws" ]] && [[ "$CLOUD_PLATFORM" != "gcp" ]] && [[ "$CLOUD_PLATFORM" != "azure" ]]; then
        handle_error "Invalid cloud platform: $CLOUD_PLATFORM"
    fi

    # Handle GCP credentials if applicable
    if [[ "$CLOUD_PLATFORM" == "gcp" ]]; then
        if [[ -n "$GOOGLE_APPLICATION_CREDENTIALS_B64" ]]; then
            echo "Setting up GCP credentials..."
            
            # Create temporary file for credentials
            mkdir -p /tmp
            GOOGLE_CREDENTIALS_FILE=$(mktemp /tmp/google_credentials_XXXXXX.json) || handle_error "Failed to create temporary credentials file"
            chmod 600 "$GOOGLE_CREDENTIALS_FILE" || handle_error "Failed to set permissions on credentials file"
            
            # Ensure cleanup on script exit
            trap 'rm -f "$GOOGLE_CREDENTIALS_FILE"' EXIT
            
            # Decode credentials
            echo "$GOOGLE_APPLICATION_CREDENTIALS_B64" | base64 -d > "$GOOGLE_CREDENTIALS_FILE" 2> /tmp/gcp_error
            if [[ $? -ne 0 ]]; then
                local error_msg
                error_msg=$(cat /tmp/gcp_error)
                handle_error "Failed to decode GCP credentials (error: $error_msg)"
            fi
            
            # Validate JSON and required fields
            if ! jq -e '.type and .project_id and .private_key' "$GOOGLE_CREDENTIALS_FILE" >/dev/null 2>&1; then
                handle_error "Invalid or incomplete GCP credentials JSON"
            fi
            
            [[ -n "$CLOUD_ACCOUNT_ID" ]] || handle_error "CLOUD_ACCOUNT_ID is required but not set"

            # The gcp connection names the project and this key file explicitly
            # (write_connection_config). The environment variables are the plugin's
            # documented fallbacks; no Google Cloud CLI is involved.
            export GOOGLE_APPLICATION_CREDENTIALS="$GOOGLE_CREDENTIALS_FILE"
            export CLOUDSDK_CORE_PROJECT="$CLOUD_ACCOUNT_ID"
            echo "GCP credentials configured successfully"
        else
            handle_error "GCP credentials are required but GOOGLE_APPLICATION_CREDENTIALS_B64 is not set"
        fi
    fi

    if [[ "$CLOUD_PLATFORM" == "azure" ]]; then
        # First set the subscription ID
        export ARM_SUBSCRIPTION_ID="$CLOUD_ACCOUNT_ID"
        
        # Validate Azure credentials
        if [[ -z "$ARM_CLIENT_ID" ]] || [[ -z "$ARM_CLIENT_SECRET" ]] || [[ -z "$ARM_TENANT_ID" ]]; then
            handle_error "Azure credentials are required but one or more of ARM_CLIENT_ID, ARM_CLIENT_SECRET, ARM_TENANT_ID is not set"
        fi
        
        if [[ -z "$CLOUD_ACCOUNT_ID" ]]; then
            handle_error "CLOUD_ACCOUNT_ID is required for Azure but not set"
        fi
        
        echo "Azure credentials configured successfully"
    fi

    # Setup query engine and repository
    setup_query_engine
    start_query_engine_service
    credential_preflight
    setup_repository

    # Execute based on RUN_TYPE
    case "$RUN_TYPE" in
        "query")
            run_query_mode
            ;;
        "benchmark")
            run_benchmark_mode
            ;;
        "discovery")
            run_discovery_mode
            ;;            
        *)
            handle_error "Unsupported run type: $RUN_TYPE. Must be 'query' or 'benchmark'"
            ;;
    esac

    # Success - mark as completed
    if ! update_task_state "completed"; then
        handle_error "Failed to update task state to completed"
    fi

    echo "Task completed successfully. Results saved to ${ARTIFACTS_STORAGE_PATH}/${ARTIFACTS_PREFIX}/${REQUEST_ID}/"
}

# Execute main function
main "$@"