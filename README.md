# Qubiva

[![License: AGPL v3](https://img.shields.io/badge/License-AGPL_v3-blue.svg)](LICENSE)
[![CI](https://github.com/Qubiva/qubiva/actions/workflows/ci.yaml/badge.svg)](https://github.com/Qubiva/qubiva/actions/workflows/ci.yaml)

Open-source Kubernetes-native platform for OpenTofu/Terraform operations, cloud governance, compliance, resource discovery, AI-assisted infrastructure analysis, and LLM spend governance.

Qubiva helps platform teams stop stitching together separate tools for IaC execution, cloud inventory, policy enforcement, compliance scanning, dashboards, and operational workflows.

Built for AWS, Azure, and GCP with self-hosted deployment, unified RBAC, SSO, audit trails, automation, and bring-your-own LLM support.

---

## Getting Started

**Evaluating Qubiva?** Use the demo — no cloud account or Kubernetes cluster needed. Pre-loaded with sample data so you can explore the full UI immediately.

**Ready to deploy?** Install on Kubernetes using the Helm chart. This is the only path that connects to real cloud accounts and runs actual IaC operations.

---

## Try the Demo

### Demo Option 1 — GitHub Codespaces (no setup at all)

Launch a fully working demo instantly in GitHub Codespaces.

- No cloud account required
- No Kubernetes setup required
- Pre-loaded with sample infrastructure data
- Explore discovery, compliance, IaC runs, AI querying, LLM governance, tasks, and more immediately

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/qubiva/qubiva?quickstart=1)

Click the button above, then **"Create new codespace"**. Wait for setup to complete. A browser tab will open automatically with the app.

If your browser blocks the popup, go to the **Ports** tab in the Codespaces editor and open the URL for port 80.

#### Demo credentials

```text
Email: admin@qubiva.local
Password: Demo@2026
```

> Codespaces is free for up to 60 hours/month. Remember to delete your codespace at https://github.com/codespaces when you're done to conserve your free hours.

### Demo Option 2 — Run locally with Docker

```bash
git clone https://github.com/qubiva/qubiva.git
cd qubiva
docker compose up
```

Then open:

```text
http://localhost
```

Use the same demo credentials above.

> Both demo options run with pre-loaded sample data for evaluation only. Neither connects to real cloud accounts or executes live IaC operations. For a real deployment, use the Helm chart below.

---

## Deploy on Kubernetes (Full Deployment)

Install Qubiva on any Kubernetes cluster using the Helm chart. This is the full deployment — connects to real cloud accounts, executes OpenTofu/Terraform operations, and persists all data.

```bash
helm install qubiva oci://ghcr.io/qubiva/charts/qubiva \
  --namespace qubiva --create-namespace
```

Encryption keys and secrets are auto-generated on first install and preserved across upgrades.

### Upgrading

```bash
helm upgrade qubiva oci://ghcr.io/qubiva/charts/qubiva \
  --namespace qubiva --reuse-values
```

Notes for specific versions:

- **v0.8.0:** the Cloud Analyst is now switched on by hand. It is off until you set
  `cloudAnalyst.enabled: true` (or turn it on in **Settings > App Settings**), and it also needs a
  model and an API key. If you set up a model through Helm, switch it on after upgrading.

### Provide your own encryption key

```bash
# Generate a Fernet-compatible encryption key
python3 -c 'import base64, os; print(base64.urlsafe_b64encode(os.urandom(32)).decode())'

# Pass it during install
helm install qubiva oci://ghcr.io/qubiva/charts/qubiva \
  --namespace qubiva --create-namespace \
  --set secrets.localEncryptionKey="YOUR_KEY_HERE"
```

### Access the dashboard

**Quick access (port-forward):**

```bash
kubectl port-forward -n qubiva svc/qubiva 8000:80
```

Open `http://localhost:8000`. This is fine for initial setup but not for ongoing use.

**Using Ingress:**

If you have an ingress controller running in your cluster, you can expose Qubiva via a Kubernetes Ingress resource. Any ingress controller works (nginx, Traefik, Contour, HAProxy, etc.).

Via `--set` flags:

```bash
helm install qubiva oci://ghcr.io/qubiva/charts/qubiva \
  --namespace qubiva --create-namespace \
  --set ingress.enabled=true \
  --set ingress.host=qubiva.yourdomain.com \
  --set ingress.className=<your-ingress-class>
```

Or via a `values.yaml` file:

```yaml
ingress:
  enabled: true
  host: qubiva.yourdomain.com
  className: ""  # leave empty to use the cluster's default ingress class
```

This creates a Kubernetes Ingress resource only — it does not install an ingress controller.

**Other ingress methods:**

If your cluster uses a service mesh, cloud load balancer, or another ingress method, skip `ingress.enabled` and expose the `qubiva` service (port 80) using whatever approach fits your environment. Then tell Qubiva the address people use:

```bash
--set publicUrl=https://qubiva.yourdomain.com
```

**Public URL:** email links, SSO (SAML), cloud alert webhooks and the MCP setup instructions use this address. With ingress enabled it defaults to `https://<ingress.host>` (when `ingress.tls` is set); otherwise set `publicUrl`. The install notes warn when it is missing.

**Retrieve the generated admin password:**

```bash
kubectl get secret qubiva-initial-admin-secret -n qubiva \
  -o jsonpath='{.data.password}' | base64 -d
```

---

## Why Qubiva?

Modern platform teams often end up stitching together:

- Terraform/OpenTofu execution tools
- Cloud inventory and discovery tools
- Compliance scanners
- OPA policy enforcement
- Internal dashboards
- Operational workflows and approvals
- AI tooling bolted onto infrastructure later

Qubiva brings these capabilities together into a single self-hosted Kubernetes-native platform with unified credentials, consistent RBAC, centralized auditability, and no vendor lock-in.

### What Qubiva provides

- A Dashboard of what needs attention across every project, and search for anything (Ctrl/Cmd+K)
- Infrastructure as Code execution
- Multi-cloud resource discovery using SQL
- Compliance benchmarks and policy enforcement
- AI-powered infrastructure querying
- MCP server: use Qubiva from any AI assistant, with your permissions
- LLM spend governance and virtual key access control
- Operational workflows and task management
- Shared credentials and project isolation
- Scheduled automation and alerts
- SSO, RBAC, and audit trails
- App Settings: everyday configuration changed in the app, not only in Helm

---

## Screenshots

[![Qubiva dashboard](screenshots/screenshot_01_dashboard.png?v=0.8.0)](https://qubiva.github.io/qubiva/screenshots/)

**[View all screenshots →](https://qubiva.github.io/qubiva/screenshots/)**

---

## Core Features

### Infrastructure as Code

- Execute OpenTofu/Terraform plans and applies
- State management
- Run history
- Real-time log streaming
- Kubernetes Job-based isolated execution

### Cloud Discovery

- Query live cloud resources using SQL
- Multi-cloud inventory visibility
- Shared cloud credentials across projects
- AWS, Azure, and GCP support

### Compliance & Policy Enforcement

- CIS, SOC 2, HIPAA, PCI DSS, NIST 800-53, and more
- OPA/Conftest policy checks
- Pre-deployment policy enforcement
- Scheduled compliance automation

### Cloud Analyst (Bring Your Own LLM)

Query infrastructure in natural language using any OpenAI-compatible provider.

- Live, read-only SQL against your cloud accounts
- Instant answers from stored data: inventory, costs, compliance results, open alerts, run status and plans
- Starts compliance benchmarks and plan-only Terraform/OpenTofu runs when you ask, with a live status card and a link to the run (nothing is applied without a person approving it)

Supports:

- OpenAI
- Azure OpenAI
- Groq
- Google Gemini
- Other OpenAI-compatible APIs

### Use Qubiva from your AI assistant (MCP)

Qubiva has a built-in MCP server at `/mcp`. Any AI app or agent that supports MCP (IDEs, desktop
assistants, coding agents, your own agents) can ask about your inventory, costs, compliance
results, alerts and Terraform/OpenTofu runs, using an API token and **your** permissions.
Read-only tokens, every call audit-logged, and nothing is ever applied or destroyed through MCP.
Setup: **API Tokens** page in Qubiva, or [docs/mcp.md](docs/mcp.md).

### AI Governance

Manage and control LLM access across your organisation through an integrated AI Gateway (LiteLLM proxy).

- **Model management** — configure and route across multiple LLM providers from one place
- **Virtual keys** — issue scoped access keys to teams with per-key budget limits and rate limits
- **Spend tracking** — real-time and historical spend by model, by key, and per-request logs
- **Date-range filtering** — drill into spend for any time window with a visual trend chart
- **Spend log retention** — configurable automatic purge of old spend logs (default: 90 days)

Requires the AI Gateway (LiteLLM proxy) to be enabled in your Helm deployment. Fully visible in the demo with pre-generated spend data.

### Operational Workflows

- Tasks, sprints, priorities, assignments
- Comments with @mentions
- Email notifications
- Task relationships (blocks, parent/child, related)

### Enterprise Features

- SAML 2.0 SSO
- Organization and project-level RBAC
- Full audit trails (including every AI tool call)
- API tokens, revocable, with a read-only option
- Scheduled automation
- Email alerts
- GitHub integration
- App Settings for org admins (warm runners, run limits, retention, Cloud Analyst, banner); Helm can lock any of them

---

## Supported Clouds

| Capability | AWS | Azure | GCP |
|------------|-----|-------|-----|
| IaC execution (OpenTofu/Terraform) | ✓ | ✓ | ✓ |
| Resource discovery (SQL) | ✓ | ✓ | ✓ |
| Compliance benchmarks | ✓ | ✓ | ✓ |
| AI-powered querying | ✓ | ✓ | ✓ |
| MCP for AI assistants | ✓ | ✓ | ✓ |
| Credential management | ✓ | ✓ | ✓ |

Permissions the scanning credentials need: [docs/cloud-permissions.md](docs/cloud-permissions.md).

---

## Architecture

```text
┌─────────────────────────────────────────────┐
│                  Qubiva                    │
│ FastAPI + Jinja2 │ MongoDB Replica Set     │
│ Kubernetes-native │ Artifacts on PVC       │
└────────┬──────────┴──────────┬─────────────┘
         │                     │
    ┌────▼────┐          ┌─────▼─────┐
    │ IaC     │          │ Discovery │
    │ Runner  │          │ Runner    │
    │ (K8s    │          │ (K8s      │
    │ Jobs)   │          │ Jobs)     │
    └─────────┘          └───────────┘
```

### Components

- **App Deployment** — Serves UI/API and orchestrates workflows
- **IaC Runner Jobs** — Isolated OpenTofu/Terraform execution
- **Discovery Runner Jobs** — Cloud discovery and compliance execution
- **MongoDB** — Stores users, projects, tasks, credentials, and metadata
- **Loki** — Retains logs beyond Kubernetes pod lifetime

---

## Network Access

Qubiva needs **no inbound access from the internet**. The web UI loads nothing from outside: every script, stylesheet and font is served by Qubiva itself, so it works on isolated networks.

What reaches out from your cluster:

| Component | Connects to | When |
|---|---|---|
| Discovery and benchmark runners | Your cloud providers' APIs | Every discovery, query and benchmark |
| | GitHub releases (query and compliance engines), the plugin registry, GitHub (benchmark mods) | When a runner starts, unless already present |
| IaC runner | Your cloud providers' APIs, your Git host | Every run |
| | GitHub / releases.hashicorp.com (OpenTofu or Terraform), the provider registry (`tofu init`) | Every run |
| | GitHub (conftest) | When an org policy repository is set |
| AI Gateway (optional) | Your LLM provider's API | Cloud Analyst and MCP queries |
| Email (optional) | Your SMTP server | Notifications and password resets |
| GitHub App (optional) | api.github.com | Repository access and check runs |
| Installation | The container registry (ghcr.io/qubiva), or your mirror | Pulling images |

Inbound connections are needed only for optional webhooks: GitHub (pushes and pull requests) and cloud alert forwarding must be able to reach Qubiva's URL.

---

## Configuration

Qubiva uses a layered configuration system, the later winning:

1. Image defaults (`app_config.default.json`)
2. Helm values (rendered into the ConfigMap `/app/config/app_config.json`), plus environment variables and secrets
3. **App Settings** (Settings > App Settings): what an org admin changes in the app. Every change is audited.

To keep a setting as Helm says it (for GitOps), list it in `settings.locked`; App Settings then shows it read-only:

```yaml
settings:
  locked: ["runner_pools.iac.pool_size", "cloud_analyst.enabled"]
```

---

## IaC Engine

OpenTofu is the default engine. To use Terraform instead, set it when you install:

```yaml
iacEngine: terraform
```

**Choose the engine at install and don't change it afterwards.** Every workspace runs with the one
engine set here, so changing it switches all existing workspaces at their next run: their version
numbers then mean a different product, providers come from a different registry, and state written by
OpenTofu is not guaranteed to work with Terraform again.

---

## Cloud Analyst Configuration

Bring your own LLM: any OpenAI-compatible API.

The Cloud Analyst is **off until an admin switches it on**. A model and API key alone don't turn it
on. It works only when it is switched on *and* a model provider, model and API key are set; until
then nobody sees it.

With Helm:

```yaml
cloudAnalyst:
  enabled: true
  llm:
    provider: openai
    model: gpt-4o
    baseUrl: ""          # only for other providers or a gateway
secrets:
  llmApiKey: "<your key>"   # stored in the Kubernetes Secret as LLM_API_KEY
```

Or in the app: **Settings > App Settings > Cloud Analyst** has the switch, the provider, model and API
address, and the API key. A key entered there is stored encrypted and never shown again; a key set in
Helm (`LLM_API_KEY`) always wins. Retention for conversations (age, and how many per person) is there too.

---

## AI Governance Configuration

AI Governance requires the bundled LiteLLM AI Gateway. Enable it in your Helm values:

```yaml
aiGateway:
  enabled: true
  postgresql:
    enabled: true
```

The gateway URL and master key are wired automatically when `aiGateway.enabled: true`.

Spend records are kept for 90 days by default. Change it in **Settings > App Settings > History**
(*AI spend records kept for*).

---

## Helm Chart Values

| Value | Default | Description |
|-------|---------|-------------|
| `image.repository` | `ghcr.io/qubiva/qubiva` | App container image |
| `image.tag` | Chart appVersion | Image tag |
| `ingress.enabled` | `false` | Enable Ingress |
| `ingress.host` | `qubiva.local` | Ingress hostname |
| `iacEngine` | `tofu` | IaC engine (`tofu` or `terraform`); choose at install, don't change later |
| `cloudAnalyst.enabled` | `false` | Switch the Cloud Analyst on (it also needs a model and an API key) |
| `cloudAnalyst.llm.provider` / `.model` / `.baseUrl` | (empty) | The Cloud Analyst's model |
| `secrets.llmApiKey` | (empty) | The model's API key (wins over a key set in App Settings) |
| `mcp.enabled` | `true` | The MCP server at `/mcp` (off here means off for everyone) |
| `inventory.freshDays` | `7` | When an unscheduled account's inventory counts as out of date |
| `audit.retentionDays` | `365` | How long audit events are kept |
| `settings.locked` | `[]` | App Settings to keep as Helm says (shown read-only in the app) |
| `mongodb.enabled` | `true` | Deploy bundled MongoDB |
| `secrets.*` | (required) | Database URL, encryption keys, API keys |

See `helm/qubiva/values.yaml` for the complete list.

---

## Development Setup

### Local Helm development (Docker Desktop Kubernetes)

**Namespace:** `qubiva` | **Image:** `qubiva:dev` | **Release:** `qubiva`

Build and deploy:

```bash
docker build -t qubiva:dev .
helm upgrade qubiva ./helm/qubiva -n qubiva --reuse-values
kubectl rollout restart deployment/qubiva -n qubiva
kubectl rollout status deployment/qubiva -n qubiva
```

Port-forward (run this every session before opening the app):

```bash
kubectl port-forward svc/qubiva -n qubiva 8080:80
```

App is at **http://localhost:8080**

**Admin credentials — `admin@qubiva.local`**

On first install the password is stored in a K8s secret:

```bash
kubectl get secret qubiva-initial-admin-secret -n qubiva \
  -o jsonpath="{.data.password}" | python -c "import sys,base64; print(base64.b64decode(sys.stdin.read()).decode())"
```

If that secret is missing (admin existed from a prior install), reset via MongoDB:

```bash
kubectl exec -n qubiva deployment/qubiva -- python -c "
import asyncio, os, bcrypt
async def main():
    from motor.motor_asyncio import AsyncIOMotorClient
    client = AsyncIOMotorClient(os.environ['DATABASE_URL'])
    db = client['qubiva']
    hashed = bcrypt.hashpw(b'NewPassword123!', bcrypt.gensalt(rounds=12)).decode()
    await db.users.update_one({'username': 'admin@qubiva.local'}, {'\$set': {'hashed_password': hashed}})
    print('Password reset.')
asyncio.run(main())
"
```

---

### Prerequisites

- Python 3.11+
- MongoDB 7+ with replica set enabled

### Setup

```bash
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
python main.py
```

Windows:

```bash
venv\Scripts\activate
```

Required environment variables:

- `DATABASE_URL`
- `LOCAL_ENCRYPTION_KEY`
- `LOCAL_SIGNING_KEY`
- `JWT_SECRET`

---

## Project Structure

```text
app/
  app.py               # FastAPI entry point
  deps.py              # Shared dependencies and managers
  routes/              # Route modules
  llm/                 # LLM provider abstraction
  chat_manager.py      # Cloud Analyst orchestration
  runner_pool.py       # Pre-warmed K8s runner pools

helm/qubiva/           # Helm chart
iac_runner/            # IaC runner image
discovery_runner/      # Discovery/compliance runner image
pages/jinja2templates/ # UI templates
static/                # CSS, JS, images
```

---

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup and pull request guidelines.

---

## Security

To report a vulnerability, see [SECURITY.md](SECURITY.md).

---

## License

[GNU Affero General Public License v3.0](LICENSE)

See [THIRD-PARTY-LICENSES.md](THIRD-PARTY-LICENSES.md) for dependency attributions.
