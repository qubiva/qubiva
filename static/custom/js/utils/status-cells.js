/* Status cells, in one place, so the project page and the list pages always say the same
 * thing: a cloud account's inventory, compliance, alerts and schedules, and a workspace's
 * last run. The rows come from app/lists.py (account_rows, workspace_rows).
 *
 *   var st = Qubiva.accountStatus;
 *   st.inventory(row.inventory)  st.compliance(row.compliance)  st.alerts(row.alerts)
 *   st.schedules(row.schedules)  st.lastRun(workspace.last_run)  st.cell(tone, text, title)
 */
(function () {
    'use strict';

    function esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }
    function ago(iso) {
        var t = Date.parse(iso || '');
        if (isNaN(t)) return '';
        var s = Math.max(0, (Date.now() - t) / 1000);
        if (s < 60) return 'just now';
        if (s < 3600) return Math.round(s / 60) + ' min ago';
        if (s < 86400) return Math.round(s / 3600) + ' h ago';
        return Math.round(s / 86400) + ' d ago';
    }
    function plural(n, one, many) { return n + ' ' + (n === 1 ? one : (many || one + 's')); }

    // a status cell: tone (ok | warn | bad | muted | wait) and words
    function cell(tone, text, title) {
        var icon = { ok: 'fas fa-check-circle', warn: 'fas fa-exclamation-triangle', bad: 'fas fa-times-circle',
            muted: 'fas fa-minus-circle', wait: 'fas fa-pause-circle' }[tone] || 'fas fa-minus-circle';
        return '<span class="ql-cell ' + tone + '"' + (title ? ' title="' + esc(title) + '"' : '') + '><i class="' + icon +
            '"></i>' + esc(text) + '</span>';
    }

    var INVENTORY = {
        current: function (r) { return cell('ok', ago(r.last_good) || 'up to date'); },
        stale: function (r) { return cell('warn', 'out of date', r.last_good ? 'last good discovery ' + ago(r.last_good) : ''); },
        failed: function () { return cell('bad', 'failed'); },
        never: function () { return cell('muted', 'never discovered'); },
        running: function () { return cell('muted', 'running'); },
        excluded: function () { return cell('muted', 'excluded from check'); },
    };
    var COMPLIANCE = {
        passing: function (r) { return cell('ok', 'passing', r.newest ? 'latest result ' + ago(r.newest) : ''); },
        violations: function (r) { return cell('bad', 'violations', (r.violations || []).join(', ')); },
        couldnt_run: function () { return cell('bad', 'couldn’t run'); },
        unknown: function () { return cell('warn', 'result unknown'); },
        stale: function () { return cell('warn', 'out of date'); },
        never: function () { return cell('muted', 'never benchmarked'); },
        excluded: function () { return cell('muted', 'excluded from check'); },
    };

    window.Qubiva = window.Qubiva || {};
    Qubiva.accountStatus = {
        cell: cell, esc: esc, ago: ago, plural: plural,
        inventory: function (r) { r = r || {}; return (INVENTORY[r.status] || INVENTORY.never)(r); },
        compliance: function (r) { r = r || {}; return (COMPLIANCE[r.status] || COMPLIANCE.never)(r); },
        alerts: function (a) {
            a = a || {};
            if (a.status === 'broken') return cell('bad', 'forwarding broken');
            if (a.open) return cell('warn', plural(a.open, 'open alert'));
            if (a.status === 'unmonitored') return cell('muted', 'not sending');
            if (a.status === 'excluded') return cell('muted', 'excluded from check');
            return cell('ok', 'none open');
        },
        schedules: function (n) { return n ? cell('ok', n + ' active') : cell('muted', 'none'); },
        // a workspace's latest run: waiting for approval, succeeded or failed (with when), or none
        lastRun: function (lr) {
            if (!lr) return cell('muted', 'not run');
            if (lr.waiting) return cell('wait', 'waiting for approval');
            if (lr.status === 'failing') return cell('bad', 'latest run failed' + (lr.at ? ' · ' + ago(lr.at) : ''));
            if (lr.status === 'ok') return cell('ok', 'last run succeeded' + (lr.at ? ' · ' + ago(lr.at) : ''));
            return cell('muted', 'not run in 90 days');
        },
    };
})();
