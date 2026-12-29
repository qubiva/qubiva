/* Qubiva MCP: setup instructions (API Tokens page) and the on/off switch
 * (Settings -> MCP Server page). Qubiva works with ANY AI app or agent that supports
 * MCP; the named apps below are only examples of where the same two values go.
 */
(function () {
    'use strict';

    const PLACEHOLDER = '<your-qubiva-api-token>';

    function esc(s) {
        return String(s).replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
    }

    async function getSetting() {
        const resp = await fetch('/api/v1/mcp/settings', { credentials: 'include' });
        if (!resp.ok) throw new Error('Could not load MCP settings');
        return resp.json();
    }

    function snippets(url, token) {
        const auth = `Bearer ${token}`;
        return [
            {
                id: 'any', label: 'Any MCP client',
                note: 'Qubiva works with any AI app or agent that supports MCP (Streamable HTTP transport). '
                    + 'Give it these two values:',
                code: `Server URL:  ${url}\nHeader:      Authorization: ${auth}`,
            },
            {
                id: 'cursor', label: 'Cursor',
                note: 'Example. Add to ~/.cursor/mcp.json (all projects) or .cursor/mcp.json (one project):',
                code: JSON.stringify({ mcpServers: { qubiva: { url, headers: { Authorization: auth } } } }, null, 2),
            },
            {
                id: 'vscode', label: 'VS Code',
                note: 'Example. Add to .vscode/mcp.json in your workspace:',
                code: JSON.stringify({ servers: { qubiva: { type: 'http', url, headers: { Authorization: auth } } } }, null, 2),
            },
            {
                id: 'cli-agent', label: 'Claude Code',
                note: 'Example. Run once in a terminal:',
                code: `claude mcp add --transport http qubiva ${url} --header "Authorization: ${auth}"`,
            },
            {
                id: 'desktop-app', label: 'Claude Desktop',
                note: 'Example. Desktop apps that only start local servers can use the mcp-remote bridge (needs Node.js). '
                    + 'Add to claude_desktop_config.json:',
                code: JSON.stringify({
                    mcpServers: {
                        qubiva: {
                            command: 'npx',
                            args: ['-y', 'mcp-remote', url, '--header', 'Authorization:${QUBIVA_AUTH}'],
                            env: { QUBIVA_AUTH: auth },
                        },
                    },
                }, null, 2),
            },
        ];
    }

    function renderConnect(container, setting, token) {
        const list = snippets(setting.endpoint, token || PLACEHOLDER);
        const tabs = list.map((s, i) => `
            <li class="nav-item"><a class="nav-link${i === 0 ? ' active' : ''}" data-toggle="tab" href="#mcp-tab-${s.id}" role="tab">${esc(s.label)}</a></li>`).join('');
        const panes = list.map((s, i) => `
            <div class="tab-pane fade${i === 0 ? ' show active' : ''}" id="mcp-tab-${s.id}" role="tabpanel">
                <p class="text-muted small mb-2">${esc(s.note)}</p>
                <div class="position-relative">
                    <pre class="mcp-snippet p-3 mb-0" style="background:#1e1e2e; color:#cdd6f4; border-radius:6px; white-space:pre-wrap; word-break:break-all; font-size:0.8rem;"><code style="color:inherit;">${esc(s.code)}</code></pre>
                    <button type="button" class="btn btn-sm btn-outline-secondary mcp-copy" style="position:absolute; top:6px; right:6px;"><i class="fas fa-copy mr-1"></i>Copy</button>
                </div>
            </div>`).join('');

        container.innerHTML = `
            ${setting.enabled ? '' : '<div class="alert alert-warning"><i class="fas fa-ban mr-1"></i>MCP is turned off for your organisation. An org admin can turn it on in Settings → MCP Server.</div>'}
            <p class="mb-2">Ask your AI assistant about your cloud — inventory, costs, compliance results, alerts and
            ${window.QubivaEngine || 'OpenTofu'} runs — using <strong>your</strong> Qubiva permissions. Nothing is ever applied or destroyed
            through MCP; plans are approved by a person in Qubiva.</p>
            <p class="small mb-3">${token
                ? '<i class="fas fa-check-circle text-success mr-1"></i>Filled in with the token you just created (it is not stored on this page).'
                : `Create a token above (read-only is recommended unless the assistant should start benchmarks or plan runs), then replace <code>${esc(PLACEHOLDER)}</code>.`}</p>
            <ul class="nav nav-tabs" role="tablist">${tabs}</ul>
            <div class="tab-content border border-top-0 rounded-bottom p-3">${panes}</div>
            <p class="small text-muted mt-2 mb-0">The named apps are only examples: any other MCP client
            (other IDEs, desktop assistants, or your own agent built with an MCP SDK) connects the same way with the
            server URL and header. The AI client must be able to reach <code>${esc(setting.endpoint)}</code>.
            See <a href="https://github.com/qubiva/qubiva/blob/main/docs/mcp.md" target="_blank" rel="noopener">the MCP guide</a>.</p>`;

        container.querySelectorAll('.mcp-copy').forEach(btn => btn.addEventListener('click', () => {
            const text = btn.parentElement.querySelector('code').textContent;
            navigator.clipboard.writeText(text).then(() => {
                btn.innerHTML = '<i class="fas fa-check mr-1"></i>Copied';
                setTimeout(() => { btn.innerHTML = '<i class="fas fa-copy mr-1"></i>Copy'; }, 2000);
            });
        }));
    }

    async function initConnect() {
        const container = document.getElementById('mcp-connect');
        if (!container) return;
        let setting;
        try {
            setting = await getSetting();
        } catch (e) {
            container.innerHTML = '<p class="text-muted mb-0">MCP settings could not be loaded.</p>';
            return;
        }
        renderConnect(container, setting, null);
        // After a token is created, offer to fill it into the snippets (memory only).
        window.Qubiva = window.Qubiva || {};
        window.Qubiva.fillMcpSnippets = (token) => {
            renderConnect(container, setting, token);
            container.scrollIntoView({ behavior: 'smooth', block: 'start' });
        };
    }

    async function initSwitch() {
        const box = document.getElementById('mcp-switch-card');
        if (!box) return;
        const toggle = document.getElementById('mcp-enabled-switch');
        const status = document.getElementById('mcp-switch-status');
        let setting;
        try {
            setting = await getSetting();
        } catch (e) {
            status.textContent = 'Could not load the MCP setting.';
            return;
        }
        const show = (s) => {
            toggle.checked = s.enabled;
            toggle.disabled = !s.can_change || !s.deployment_enabled;
            document.getElementById('mcp-endpoint').textContent = s.endpoint;
            status.innerHTML = !s.deployment_enabled
                ? '<span class="text-danger">Off in the deployment settings (Helm <code>mcp.enabled=false</code>).</span>'
                : s.enabled ? '<span class="text-success">On — users can connect AI assistants with their API tokens.</span>'
                    : '<span class="text-muted">Off — MCP requests are refused.</span>';
        };
        show(setting);
        toggle.addEventListener('change', async () => {
            toggle.disabled = true;
            try {
                const resp = await fetch('/api/v1/mcp/settings', {
                    method: 'PUT', credentials: 'include',
                    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'XMLHttpRequest' },
                    body: JSON.stringify({ enabled: toggle.checked }),
                });
                const data = await resp.json().catch(() => ({}));
                if (!resp.ok) throw new Error(data.detail || 'Could not change the setting');
                setting = { ...setting, enabled: data.enabled };
                if (window.toastr) toastr.success(`MCP turned ${data.enabled ? 'on' : 'off'}`);
            } catch (e) {
                if (window.toastr) toastr.error(e.message);
            }
            show(setting);
        });
    }

    document.addEventListener('DOMContentLoaded', () => { initConnect(); initSwitch(); });
})();
