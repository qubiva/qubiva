#!/bin/bash
# Feeds documented provider error texts to the runner credential-check classifier.
# Runs inside the runner image: /repo is the repository.
eval "$(sed -n '/^classify_credential_error() {/,/^}/p' /repo/discovery_runner/runner.sh)"
pass=0; fail=0
t() { local got; got="$(classify_credential_error "$1" "$2")"; got="${got%%|*}"
      if [[ "$got" == "$3" ]]; then pass=$((pass+1)); else fail=$((fail+1)); echo "MISMATCH [$1] expected $3, got $got :: $2"; fi; }
t aws "operation error STS: GetCallerIdentity, https response error StatusCode: 403, api error InvalidClientTokenId: The security token included in the request is invalid." CREDENTIALS_REJECTED
t aws "api error ExpiredToken: The security token included in the request is expired" CREDENTIALS_EXPIRED
t aws "api error SignatureDoesNotMatch: The request signature we calculated does not match" CREDENTIALS_REJECTED
t aws "api error RequestTimeTooSkewed: The difference between the request time and the current time is too large" CONFIGURATION_INVALID
t aws "operation error STS: GetCallerIdentity, exceeded maximum number of attempts, 3, https response error StatusCode: 400, api error Throttling: Rate exceeded" TRANSIENT
t aws "dial tcp: lookup sts.eu-west-1.amazonaws.com: no such host" TRANSIENT
t aws "operation error STS: GetCallerIdentity, exceeded maximum number of attempts, 9, https response error StatusCode: 0, RequestID: , request send failed, Post \"https://sts.eu-west-1.amazonaws.com/\": lookup sts.eu-west-1.amazonaws.com on 192.168.65.7:53: dial udp 192.168.65.7:53: connect: network is unreachable" TRANSIENT
t gcp "Get \"https://cloudresourcemanager.googleapis.com/v1/projects/x\": dial tcp 142.250.0.1:443: connect: no route to host" TRANSIENT
t azure "Post \"https://login.microsoftonline.com/t/oauth2/token\": dial tcp: lookup login.microsoftonline.com: no such host" TRANSIENT
t aws "something nobody has seen before" INDETERMINATE
t azure "AADSTS7000215: Invalid client secret provided." CREDENTIALS_REJECTED
t azure "AADSTS7000222: The provided client secret keys for app are expired." CREDENTIALS_EXPIRED
t azure "AADSTS700016: Application with identifier was not found in the directory" CONFIGURATION_INVALID
t azure "AADSTS7000112: Application is disabled." IDENTITY_DISABLED
t azure "AADSTS90002: Tenant not found." CONFIGURATION_INVALID
t azure "AADSTS53003: Access has been blocked by Conditional Access policies." AUTHENTICATION_POLICY_BLOCKED
t azure "Code=\"AuthorizationFailed\" Message=\"The client does not have authorization to perform action 'Microsoft.Resources/subscriptions/read'\"" TARGET_ACCESS_DENIED
t azure "Code=\"SubscriptionNotFound\" Message=\"The subscription could not be found.\"" TARGET_MISMATCH
t gcp "oauth2: cannot fetch token: 400 Bad Request Response: {\"error\":\"invalid_grant\",\"error_description\":\"Invalid JWT Signature.\"}" CREDENTIALS_REJECTED
t gcp "googleapi: Error 403: Cloud Resource Manager API has not been used in project 123 before or it is disabled. Enable it by visiting ..., SERVICE_DISABLED" API_DISABLED
t gcp "googleapi: Error 403: The caller does not have permission, forbidden PERMISSION_DENIED" TARGET_ACCESS_DENIED
t gcp "googleapi: Error 429: Quota exceeded for quota metric, rateLimitExceeded" TRANSIENT
t gcp "Request is prohibited by organization's policy. vpcServiceControlsUniqueIdentifier: abc" SECURITY_PERIMETER_DENIED

t gcp "Invalid JWT: Token must be a short-lived token (60 minutes) and in a reasonable timeframe. Check your iat and exp values" CONFIGURATION_INVALID
echo "classifier total: $pass passed, $fail mismatched"
[[ $fail -eq 0 ]]
