---
marp: true
theme: qubiva
paginate: true
footer: "alcyreon.com/qubiva"
---

<!-- _class: lead -->
<!-- _paginate: false -->
<!-- _footer: "" -->

# Qubiva

## One platform to govern all your clouds

---

<!-- _class: statement -->
<!-- _paginate: false -->

# Your cloud team juggles *five tools*,
# *five logins*, and *five bills*
# — with **zero visibility.**

---

## Every Cloud Team Knows This Pain

You're stitching together a fragile patchwork:

- **IaC execution** — Terraform Cloud, Spacelift, Env0
- **Resource inventory** — AWS Config, Steampipe, manual scripts
- **Compliance** — Prowler, ScoutSuite, spreadsheets
- **Policy enforcement** — OPA, Sentinel, custom glue code
- **AI access** — every team wiring its own LLM keys and scripts
- **Task tracking** — Jira, Asana, yet another tool

Each tool brings its own credentials, RBAC, billing, and learning curve.

**More tools ≠ more visibility.** It's the opposite.

---

## The Real Cost

> **Wasted spend** — resources nobody can see are resources nobody turns off

> **Compliance risk** — evidence scattered across tools is evidence you can't produce in an audit

> **Lost productivity** — engineers switching consoles instead of shipping

> **Ungoverned AI** — assistants and scripts reaching cloud data with no permissions or audit trail

The more tools you add, the more fragile the stack becomes.

---

<!-- _class: divider -->

# What if one platform replaced them all?

---

<!-- _class: compact -->

## Everything Your Cloud Team Needs

> **IaC Execution** — OpenTofu/Terraform plans and applies, state, real-time logs, approvals

> **Cloud Discovery** — Inventory and live SQL queries across every account

> **Compliance** — 89 prebuilt benchmarks: CIS, SOC 2, HIPAA, PCI DSS, NIST 800-53, FedRAMP and more

> **Policy Enforcement** — OPA/Conftest checks before anything deploys

> **Cloud Analyst + MCP** — Ask about your cloud in plain English, in Qubiva or from your own AI assistant

> **AI Governance** — One LLM gateway: virtual keys, budgets, rate limits, spend tracking

> **Workflows** — Tasks, sprints, comments with @mentions, alerts, schedules

One set of credentials. One RBAC model. One audit trail.

---

## Cloud Analyst — Talk to Your Infrastructure

Ask anything about your cloud in plain English:

> *"Which S3 buckets are public right now?"*

> *"What does our GCP project cost by service, and is it going up?"*

> *"Which CIS controls fail in prod — and on which resources?"*

> *"Run the CIS benchmark on staging and tell me when it's done."*

Answers come from real cloud data. Runs it starts show **live status and a link**.
**Bring your own LLM** — OpenAI, Azure OpenAI, Groq, Gemini, and more.

---

## Use Qubiva from Any AI Assistant (MCP)

Qubiva has a built-in **MCP server**. Any AI app or agent that supports MCP —
IDEs, desktop assistants, coding agents, your own agents — can use it.

- **Your permissions, nothing more** — each person connects with their own API token
- **Read-only tokens** — read everything you can, start nothing
- **Nothing is ever applied or destroyed** — plans are approved by a person in Qubiva
- **Every call audit-logged** — who, which tool, which AI client
- **Self-hosted** — your cloud data is read inside your cluster
- **One switch** for org admins to turn it off

---

## One Pane of Glass — AWS, Azure, GCP

Every capability works identically across all three clouds:

- **IaC Execution** — Plan, apply, and destroy across any provider
- **Resource Discovery** — Inventory and SQL queries, any account
- **Compliance** — Industry benchmarks for every cloud, same workflow
- **AI Querying** — Natural language across your entire fleet
- **Credential Management** — One vault, all clouds

No more switching consoles. No more stitching outputs.

---

## Architecture — Built for Kubernetes

```
   Browser  |  REST API  |  AI assistants (MCP)
                        |
                        v
+------------------------------------------------+
|                   Qubiva App                   |
|    FastAPI, RBAC, audit log, /mcp endpoint     |
|    MongoDB (replica set), artifacts on PVC     |
+------------------------------------------------+
        |                |                |
        v                v                v
+--------------+ +--------------+ +--------------+
| IaC and      | | Query engine | | AI Gateway   |
| discovery    | | pods         | | LLM keys,    |
| runners      | | (live SQL)   | | budgets      |
| (K8s Jobs)   | |              | |              |
+--------------+ +--------------+ +--------------+
```

Runners are **isolated K8s Jobs** — no shared state, no blast radius.
Runs on any Kubernetes cluster.

---

<!-- _class: compact -->

## Enterprise Ready — From Day One

- **SAML 2.0 SSO** — Azure AD, Okta, any identity provider
- **RBAC** — Organization and project-level roles with granular permissions
- **Audit Trail** — Every action logged, including every AI tool call
- **API Tokens** — Revocable, with a read-only option
- **Scheduled Automation** — Cron-based discovery, compliance, and IaC runs
- **Alerts** — Cloud alerts and email notifications
- **GitHub Integration** — Connect IaC repos via GitHub App

Security isn't an upgrade. **It's included from day one.**

---

## Open Source, On Your Terms

- **Self-hosted** — your Kubernetes cluster, your VPC, your rules
- **No vendor lock-in** — OpenTofu by default, Terraform optional; bring your own LLM
- **No usage metering** — no per-user, per-run, or per-resource pricing
- **AGPL-3.0 licensed** — free to use, forever

> *"We built the platform we wished existed when managing
> multi-cloud infrastructure across dozens of accounts."*

---

## Business Model

### Qubiva — Free, forever

> The **full platform** — IaC, Discovery, Compliance, Policy, Cloud Analyst, MCP, AI Governance, Tasks
> Unlimited users, projects, and cloud accounts
> Self-hosted on any K8s cluster — AGPL-3.0 licensed

### Alcyreon — Services around it

> **Deployment and configuration** — production install, SSO, cloud accounts
> **Compliance and Rego policy work** — your frameworks, your policies
> **Ongoing support** — as your infrastructure and requirements change

**Free is not a trial.** The community edition is the real product.

---

## See It Live — Right Now

**One click — fully loaded demo with sample cloud data:**

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/qubiva/qubiva?quickstart=1)

Click **"Create new codespace"**, wait for setup, and the app opens automatically.
If your browser blocks the popup, go to the **Ports** tab and click the URL for port 80.

**Or run locally:**
`git clone https://github.com/qubiva/qubiva.git && cd qubiva && docker compose up`
Open **http://localhost** — login: `admin@qubiva.local` / `Demo@2026`

> Demo uses realistic sample data to emulate a real multi-cloud environment.

---

<!-- _class: cta -->
<!-- _paginate: false -->

# Let's Talk

## vijay@alcyreon.com · vpgvijay@yahoo.com

GitHub: [github.com/qubiva/qubiva](https://github.com/qubiva/qubiva) · Web: [alcyreon.com/qubiva](https://alcyreon.com/qubiva/)

Built by **Alcyreon OÜ**. Evaluating for your team or exploring an investment —
we'd love to hear from you.
