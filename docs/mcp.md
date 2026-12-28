# Use Qubiva from your AI assistant (MCP)

Qubiva has a built-in [MCP](https://modelcontextprotocol.io) server. Any AI app or agent that
supports MCP can use it to answer questions about your cloud — inventory, costs, compliance
results, alerts and Terraform/OpenTofu runs — with **your** Qubiva permissions.

- Works with any MCP client that supports the Streamable HTTP transport: IDEs, desktop
  assistants, coding agents, or your own agent built with an MCP SDK. The apps named below are
  only examples.
- Self-hosted: your cloud data is read by your Qubiva install; only the answers your assistant
  asks for leave it.
- Nothing is ever applied or destroyed through MCP. Assistants can start a benchmark or a
  plan-only run; approving a plan is always done by a person in Qubiva.

## What you can ask

- "What's in our AWS account by type and region, and what isn't tagged?"
- "What does the AWS account cost by service, and is the cost going up?"
- "Which CIS controls fail in prod, and on which resources?"
- "Run the public-access benchmark on the staging account and tell me when it's done."
- "Plan workspace `network-prod` and tell me what would change."
- "Which S3 buckets are public right now?" (live query)

## Set up (two steps)

**1. Create an API token.** In Qubiva, open **API Tokens** → **Create Token**. Tick
**Read-only** unless the assistant should start benchmarks or plan runs. A read-only token can
read everything you can, but can't start or change anything.

**2. Add Qubiva to your AI client.** Every MCP client needs the same two values:

```
Server URL:  https://<your-qubiva-address>/mcp
Header:      Authorization: Bearer <your-qubiva-api-token>
```

The **API Tokens** page shows ready-to-copy versions with your address filled in (and, right
after you create a token, with the token too). Examples for some popular clients:

<details>
<summary>Cursor</summary>

`~/.cursor/mcp.json` (all projects) or `.cursor/mcp.json` (one project):

```json
{
  "mcpServers": {
    "qubiva": {
      "url": "https://<your-qubiva-address>/mcp",
      "headers": { "Authorization": "Bearer <your-qubiva-api-token>" }
    }
  }
}
```
</details>

<details>
<summary>VS Code</summary>

`.vscode/mcp.json` in your workspace:

```json
{
  "servers": {
    "qubiva": {
      "type": "http",
      "url": "https://<your-qubiva-address>/mcp",
      "headers": { "Authorization": "Bearer <your-qubiva-api-token>" }
    }
  }
}
```
</details>

<details>
<summary>Claude Code</summary>

```bash
claude mcp add --transport http qubiva https://<your-qubiva-address>/mcp \
  --header "Authorization: Bearer <your-qubiva-api-token>"
```
</details>

<details>
<summary>Claude Desktop (and other apps that only start local servers)</summary>

Use the [mcp-remote](https://www.npmjs.com/package/mcp-remote) bridge (needs Node.js). In
`claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "qubiva": {
      "command": "npx",
      "args": ["-y", "mcp-remote", "https://<your-qubiva-address>/mcp",
               "--header", "Authorization:${QUBIVA_AUTH}"],
      "env": { "QUBIVA_AUTH": "Bearer <your-qubiva-api-token>" }
    }
  }
}
```
</details>

Any other client: put the server URL and header wherever it configures remote (HTTP) MCP
servers.

## Tools

| Tool | What it does | Needs (in the project) |
|---|---|---|
| `list_available_accounts` | Cloud accounts you can use | membership |
| `get_inventory_summary` | Resources by type and region, tag coverage, cost (latest discovery) | cloud account view |
| `find_resources` | Find resources by type, region, tag or name (latest discovery) | cloud account view |
| `get_costs` | Cost by service and the trend over recent discoveries (AWS and Azure; see below) | cloud account view |
| `get_compliance_results` | Latest benchmark results: score, failing controls, example resources | cloud account view |
| `list_open_alerts` | Open cloud alerts | membership |
| `list_project_workspaces` | Terraform/OpenTofu workspaces | membership |
| `get_request_history`, `get_request_details`, `get_request_logs` | Runs, their details and logs | workspace run |
| `get_run_status` | Live status of a run, with a link | depends on the run |
| `get_plan` | What a Terraform run will add, change, replace or destroy | workspace run |
| `get_project_members` | Who is in the project | membership |
| `get_audit_log` | Who changed what, who started and approved runs | project admin |
| `search_tables`, `get_table_schema` | Find the live-query tables and their columns | — |
| `connect_account`, `run_query` | Read-only SQL against the live cloud | Cloud Analyst |
| `list_benchmarks` | Benchmarks you can run, by category | cloud account view |
| `start_benchmark` ✱ | Start a compliance benchmark (background, a few minutes) | run queries |
| `start_plan` ✱ | Start a plan-only Terraform run (background) | workspace run |

✱ Starts a run. Hidden from and refused for read-only tokens. Started runs show in Qubiva's runs
list labelled *via MCP*, with live status; the tool returns a link to follow it.

Costs come from AWS and Azure cost data. Qubiva does not collect GCP billing (it is only
available through a BigQuery billing export), so for GCP accounts, and whenever cost data could
not be read, `get_costs` returns no cost (`null`) with the reason instead of $0. A real $0 stays $0.

Stored-data tools answer instantly from the latest discovery and benchmark runs and say when that
data is from. Live queries start a query engine for you on first use (about two minutes the first
time; the tool says "starting, try again shortly" meanwhile) and stop it after 15 idle minutes.

## Security

- **Your permissions, nothing more.** Each call runs as the token's user with the same project
  permissions as the Qubiva UI and API. Live SQL needs the Cloud Analyst permission; queries are
  limited to a single read-only `SELECT`.
- **Read-only tokens** can't start anything, through MCP or the REST API.
- **Revoking a token** (API Tokens → Revoke) stops it immediately.
- **Every tool call is audit-logged** (user, tool, arguments, client): see the Audit Log page,
  category *AI and MCP*.
- **Token only.** Browser cookies are ignored on `/mcp`, and browser requests from other sites are
  refused.

## Reaching Qubiva

The AI client connects to `https://<your-qubiva-address>/mcp` from wherever it runs. IDEs,
desktop apps and coding agents run on your computer, so they work whenever you can open the
Qubiva dashboard (including on a company network or VPN). Web-based chat apps connect from their
own servers instead, so they would need Qubiva on a public HTTPS address and OAuth sign-in, which
isn't supported yet.

The address shown on the API Tokens page comes from the Helm `publicUrl` value (or
`https://<ingress.host>` when ingress is enabled). If neither is set, it is the address your
browser used to open Qubiva. Set `publicUrl` if Qubiva is behind a proxy or load balancer, so the
address shown is the one your AI client should use.

## Turning MCP off

- **Org admins:** Settings → **MCP Server** switch. Takes effect within a minute.
- **For the whole deployment:** Helm `--set mcp.enabled=false` (the admin switch can't override it).

## Troubleshooting

| Symptom | Cause |
|---|---|
| `401` | Token missing, expired or revoked. Create a new one. |
| `403 MCP is turned off` | An admin turned MCP off (see above). |
| `403 Origin not allowed` | A web page tried to call MCP from another site. Use an MCP client. |
| "The live query engine is starting" | First live query: wait about two minutes and ask again. |
| "This API token is read-only" | Use a token without the read-only option to start runs. |
| "You do not have … permission" | Your Qubiva role in that project doesn't allow it; ask a project admin. |
