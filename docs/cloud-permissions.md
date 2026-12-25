# Cloud permissions for scanning

Qubiva scans cloud accounts (discovery, compliance/cost/perimeter benchmarks, and the Cloud Analyst) with the credentials you add to a cloud account. This page lists what those credentials need.

> **Verification status.** These recommendations come from the cloud providers' and Turbot's (Steampipe/Powerpipe) published documentation and role definitions. They have **not yet been verified end to end against live accounts** for every resource type and benchmark Qubiva ships. Missing permissions don't fail a scan: affected resource types are listed under *"could not be scanned"* on the discovery dashboard, and affected controls show as errors, never as passed.

**Use read-only, metadata-level access.** The Cloud Analyst can run any SQL against the connected account, so the scanning identity's permissions are the real boundary on what Qubiva can see. Prefer the roles below over broad "read everything" roles that also expose data contents (object bodies, database items, secret values).

---

## AWS

**Recommended**

| Grant | Why |
|---|---|
| AWS managed policy `SecurityAudit` | Security configuration metadata (compliance and perimeter benchmarks) |
| AWS managed policy `ViewOnlyAccess` | Resource inventory (discovery) |
| The supplementary policy below | Costs and utilisation metrics, which the managed policies above don't include |

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "QubivaCostAndMetrics",
      "Effect": "Allow",
      "Action": [
        "ce:GetCostAndUsage",
        "cloudwatch:GetMetricData",
        "cloudwatch:GetMetricStatistics",
        "cloudwatch:ListMetrics"
      ],
      "Resource": "*"
    }
  ]
}
```

**Notes**

- **Regions.** Qubiva scans every region enabled in the account. Region listing (`ec2:DescribeRegions`) is included in both managed policies. If a Service Control Policy restricts regions, scans of the denied regions are reported as skipped.
- **Costs.** Cost Explorer must be enabled for the account. In AWS Organizations, the management account's Cost Explorer settings can hide costs from member accounts regardless of IAM.
- **IAM credential report.** Compliance controls that check IAM users (for example MFA) read the IAM credential report. AWS only returns a report that already exists; Qubiva does not generate one. Generate it periodically (`iam:GenerateCredentialReport`, e.g. from the IAM console) or those controls will error.
- **`ReadOnlyAccess`** also works and covers more resource types, but it can read data contents (S3 objects, DynamoDB items, SSM Parameter Store values, Lambda code, CloudWatch Logs). Use it only if you accept that the Cloud Analyst could read them.
- **Credential check.** Before scanning, Qubiva calls `sts:GetCallerIdentity` (needs no permission) and, when the cloud account ID is the 12-digit account number, confirms the credentials belong to that account.

## Azure

**Recommended**

| Grant | Scope | Why |
|---|---|---|
| `Reader` (Azure RBAC) | Subscription | Resource discovery, compliance and perimeter benchmarks, Defender for Cloud reads |
| `Cost Management Reader` (Azure RBAC) | Subscription | Cost data |
| `Key Vault Reader` (Azure RBAC) | Key vaults you want assessed | Key, secret and certificate **metadata** (not values) |
| Microsoft Graph **application** permissions, with admin consent | Tenant | Entra ID tables (users, groups, apps, policies), used by the Cloud Analyst and by some Azure compliance controls |

Microsoft Graph application permissions (from Turbot's azuread plugin documentation): `Application.Read.All`, `AuditLog.Read.All`, `Directory.Read.All`, `Domain.Read.All`, `Group.Read.All`, `IdentityProvider.Read.All`, `Policy.Read.All`, `User.Read.All`. Add `AccessReview.Read.All` if you want access-review tables.

**Notes**

- Some Azure CIS controls combine subscription data with Entra ID data, so `Reader` alone cannot complete the full Azure compliance benchmark.
- Key Vaults using the legacy access-policy model need *List* on keys, secrets and certificates instead of `Key Vault Reader`. Don't grant secret *Get*: it allows reading secret values.
- Storage account keys and blob contents are not needed and not recommended (`listKeys`, `Storage Blob Data Reader`).
- Cost visibility can also depend on billing settings (for Enterprise Agreements, "AO view charges").
- **Credential check.** Before scanning, Qubiva reads the subscription and confirms it matches the configured subscription ID. Sign-in failures (invalid or expired secret, unknown app, wrong tenant, Conditional Access block) are reported with the Entra error code.

## GCP

**Recommended**

| Grant | Scope | Why |
|---|---|---|
| `roles/viewer` | Project | Resource discovery and benchmarks |
| `roles/iam.securityReviewer` | Project | IAM policies on resources (public-access and privilege checks); several are not in Viewer, e.g. `storage.buckets.getIamPolicy`, `pubsub.topics.getIamPolicy` |

Optional, only for the matching features: `roles/cloudasset.viewer` (Cloud Asset tables), `roles/logging.viewer`, `roles/orgpolicy.policyViewer` (organization policies), `roles/serviceusage.serviceUsageConsumer` on a quota project if you configure one.

**Notes**

- **APIs.** Each GCP service's API must be enabled in the project for its tables to return data (for example `compute.googleapis.com`, `storage.googleapis.com`, `iam.googleapis.com`). At minimum enable `cloudresourcemanager.googleapis.com` and `serviceusage.googleapis.com`. Qubiva never enables APIs; resource types whose API is disabled are reported as skipped.
- An unreadable IAM policy is reported as an error, not as "private".
- The service account may belong to a different project than the one scanned.
- **Costs.** GCP cost data is not available: it requires a BigQuery billing export, which Qubiva does not read yet.
- **Credential check.** Before scanning, Qubiva reads the configured project. Rejected keys, disabled service accounts, missing permissions and disabled APIs are reported separately.

---

## When a scan is stopped by the credential check

| Reason shown | Meaning | What to do |
|---|---|---|
| `CREDENTIALS_REJECTED` | The cloud rejected the key, secret or service-account key | Re-enter or rotate the credentials |
| `CREDENTIALS_EXPIRED` | Session token or client secret expired | Issue new credentials |
| `IDENTITY_DISABLED` | The app, service principal or service account is disabled | Re-enable it or use another identity |
| `AUTHENTICATION_POLICY_BLOCKED` | A Conditional Access policy blocks sign-in | Exclude the scanning identity in Entra ID |
| `CONFIGURATION_INVALID` | Wrong tenant/client ID, missing consent, or the runner's clock is off | Check the cloud account settings |
| `TARGET_MISMATCH` | Credentials work but reach a different account/subscription/project | Check the configured ID |
| `TARGET_ACCESS_DENIED` | Signed in, but no read access to the account/subscription/project | Grant the roles above |
| `SECURITY_PERIMETER_DENIED` | A VPC Service Controls perimeter or organization policy blocked access | Allow the scanning identity through the perimeter |
| `TRANSIENT` | Network, throttling or provider outage (retried 3 times) | Retry later |
| `INDETERMINATE` | An error the check doesn't recognise; the provider's message is shown | Read the provider error |

## Sources

- AWS managed policies: [SecurityAudit](https://docs.aws.amazon.com/aws-managed-policy/latest/reference/SecurityAudit.html), [ReadOnlyAccess](https://docs.aws.amazon.com/aws-managed-policy/latest/reference/ReadOnlyAccess.html)
- [Turbot AWS plugin](https://hub.steampipe.io/plugins/turbot/aws), [Azure plugin](https://github.com/turbot/steampipe-plugin-azure/blob/main/docs/index.md), [Azure AD plugin](https://hub.steampipe.io/plugins/turbot/azuread), [GCP plugin](https://hub.steampipe.io/plugins/turbot/gcp)
