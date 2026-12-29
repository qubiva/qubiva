/* The project page, below the Dashboard's parts (home.js shows the tiles, Needs attention,
 * recent runs and your tasks for this project): the project's cloud accounts, workspaces,
 * repositories and credentials, each with its status. From /api/v1/projects/{p}/overview,
 * which leaves out what the user may not see. */
(function () {
    'use strict';

    var root = document.getElementById('home-root');
    var openRows = {};   // accounts whose coverage checks are expanded: kept open across reloads
    var project = root ? root.dataset.project : '';
    var base = '/dashboard/projects/' + encodeURIComponent(project);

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
    function action(href, text, perm) {
        return '<a href="' + esc(href) + '" class="home-action">' + (perm ? '<i class="fas fa-plus"></i> ' : '') + esc(text) + '</a>';
    }
    // a status cell: tone (ok | warn | bad | muted) and words
    function cell(tone, text, title) {
        var icon = { ok: 'fas fa-check-circle', warn: 'fas fa-exclamation-triangle', bad: 'fas fa-times-circle',
            muted: 'fas fa-minus-circle', wait: 'fas fa-pause-circle' }[tone] || 'fas fa-minus-circle';
        return '<span class="pp-cell ' + tone + '"' + (title ? ' title="' + esc(title) + '"' : '') + '><i class="' + icon +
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
    function alertsCell(a) {
        if (a.status === 'broken') return cell('bad', 'forwarding broken');
        if (a.open) return cell('warn', plural(a.open, 'open alert'));
        if (a.status === 'unmonitored') return cell('muted', 'not sending');
        if (a.status === 'excluded') return cell('muted', 'excluded from check');
        return cell('ok', 'none open');
    }

    function renderAccounts(d) {
        var $c = $('#pp-accounts').removeClass('d-none');
        $('#pp-accounts-count').text('(' + d.accounts.length + ')');
        $('#pp-accounts-tools').html(d.can.add_account ? action(base + '/cloud_accounts/create', 'Add cloud account', true) : '');
        if (!d.accounts.length) {
            $('#pp-accounts-list').html('<div class="home-empty"><i class="fas fa-cloud"></i>No cloud accounts yet.</div>');
            return;
        }
        var detailed = d.accounts_detailed;
        var head = '<div class="pp-row pp-head ' + (detailed ? 'acc' : 'acc-basic') + '"><span>Account</span><span>Cloud</span>' +
            (detailed ? '<span>Inventory</span><span>Compliance</span><span>Alerts</span><span>Schedules</span><span></span>' : '') + '</div>';
        var rows = d.accounts.map(function (a, i) {
            var name = '<a href="' + esc(a.url) + '" class="pp-name">' + esc(a.account) + '</a>';
            var cloud = '<span class="pp-cloud">' + esc((a.cloud_platform || '').toUpperCase()) + '</span>';
            if (!detailed) return '<div class="pp-row acc-basic">' + name + cloud + '</div>';
            var inv = (INVENTORY[a.inventory.status] || INVENTORY.never)(a.inventory);
            var cmp = (COMPLIANCE[a.compliance.status] || COMPLIANCE.never)(a.compliance);
            var needs = d.can.edit_account ? '<button type="button" class="pp-expand pp-needs" data-i="' + i +
                '" aria-expanded="false" aria-controls="pp-needs-' + i + '" title="Coverage checks for this account" ' +
                'aria-label="Coverage checks for ' + esc(a.account) + '"><i class="fas fa-chevron-right"></i></button>' : '';
            return '<div class="pp-row acc">' + name + cloud +
                '<a href="' + esc(a.url) + '" class="pp-link" data-label="Inventory">' + inv + '</a>' +
                '<a href="' + esc(a.url) + '" class="pp-link" data-label="Compliance">' + cmp + '</a>' +
                '<a href="' + esc(a.url) + '/alerts" class="pp-link" data-label="Alerts">' + alertsCell(a.alerts) + '</a>' +
                '<a href="' + esc(a.url) + '/scheduled_runs" class="pp-link" data-label="Schedules">' +
                (a.schedules ? cell('ok', a.schedules + ' active') : cell('muted', 'none')) + '</a>' +
                '<span class="pp-acts">' + needs + '</span></div>' +
                '<div class="pp-needs-row d-none" id="pp-needs-' + i + '"></div>';
        }).join('');
        $('#pp-accounts-list').html(head + rows);
        $c.data('accounts', d.accounts);
        d.accounts.forEach(function (a, i) { if (openRows[a.cloud_platform + '/' + a.account]) openNeeds(i, false); });
    }

    var RUN = { ok: ['ok', 'last run succeeded'], failing: ['bad', 'latest run failed'], never: ['muted', 'not run in 90 days'] };
    function renderWorkspaces(d) {
        $('#pp-workspaces').removeClass('d-none');
        $('#pp-workspaces-count').text('(' + d.workspaces.length + ')');
        $('#pp-workspaces-tools').html(d.can.create_workspace ? action(base + '/workspaces/create', 'Create workspace', true) : '');
        if (!d.workspaces.length) {
            $('#pp-workspaces-list').html('<div class="home-empty"><i class="fas fa-cube"></i>No workspaces yet.</div>');
            return;
        }
        var runs = d.runs_visible;
        var head = '<div class="pp-row pp-head ' + (runs ? 'ws' : 'ws-basic') + '"><span>Workspace</span>' + (runs ? '<span>Last run</span>' : '') +
            '<span>Repository</span><span>Account</span><span>' + esc(d.engine) + '</span></div>';
        var rows = d.workspaces.map(function (w) {
            var last = '';
            if (runs) {
                var lr = w.last_run;
                if (lr && lr.waiting) last = cell('wait', 'waiting for approval');
                else if (lr) last = cell(RUN[lr.status][0], (lr.status === 'never' ? RUN.never[1] : RUN[lr.status][1]) +
                    (lr.at && lr.status !== 'never' ? ' · ' + ago(lr.at) : ''));
                else last = cell('muted', 'not run');
                last = '<a href="' + esc(w.url) + '" class="pp-link" data-label="Last run">' + last + '</a>';
            }
            return '<div class="pp-row ' + (runs ? 'ws' : 'ws-basic') + '"><a href="' + esc(w.url) + '" class="pp-name">' + esc(w.workspace) +
                '</a>' + last + '<span data-label="Repository">' + esc(w.repository || '—') + '</span><span data-label="Account">' +
                esc(w.account || '—') + '</span><span data-label="' + esc(d.engine) + '">' + esc(w.version || '—') + '</span></div>';
        }).join('');
        $('#pp-workspaces-list').html(head + rows);
    }

    function renderRepos(d) {
        $('#pp-repos-count').text('(' + d.repositories.length + ')');
        $('#pp-repos-tools').html(d.can.link_repo ? action(base + '/git_repos/add', 'Link', true) : '');
        $('#pp-repos-list').html(d.repositories.length ? d.repositories.map(function (r) {
            return '<a class="home-row" href="' + base + '/git_repos"><span class="ic info"><i class="fab fa-github"></i></span>' +
                '<span class="main"><div class="title">' + esc(r.repository) + '</div><div class="sub">' + esc(r.branch || 'default branch') +
                '</div></span><span class="side">' + (r.used_by ? esc(plural(r.used_by, 'workspace')) : 'not used by a workspace') + '</span></a>';
        }).join('') : '<div class="home-empty"><i class="fab fa-github"></i>No repositories linked.</div>');
    }

    function renderCredentials(d) {
        var $c = $('#pp-credentials');
        if (!d.credentials) { $c.parent().addClass('d-none'); $('#pp-repos').parent().removeClass('col-lg-6').addClass('col-lg-12'); return; }
        $c.removeClass('d-none');
        $('#pp-credentials-count').text('(' + d.credentials.total + ')');
        $('#pp-credentials-tools').html(d.can.add_credential ? action(base + '/credentials/create', 'Add', true) : '');
        var clouds = Object.keys(d.credentials.by_cloud).sort();
        $('#pp-credentials-list').html(clouds.length ? '<a class="home-row" href="' + base + '/credentials"><span class="ic info"><i class="fas fa-key"></i></span>' +
            '<span class="main"><div class="title">' + clouds.map(function (c) { return esc(c) + ' ' + d.credentials.by_cloud[c]; }).join(' · ') +
            '</div><div class="sub">Shared sign-in details that cloud accounts can use</div></span></a>'
            : '<div class="home-empty"><i class="fas fa-key"></i>No credentials.</div>');
    }

    function renderHead(d) {
        // one chip for the highest role; the rest behind "+N more", so any number of roles stays on one line
        var first = d.roles[0], rest = d.roles.slice(1);
        var roles = first ? '<span class="pp-role"><i class="fas fa-user-shield"></i>' + esc(first) + '</span>'
            : '<span class="pp-role none">No role</span>';
        if (rest.length) {
            roles += '<span class="pp-more"><button type="button" class="pp-role more" aria-haspopup="true" aria-expanded="false">+' +
                rest.length + ' more <i class="fas fa-caret-down"></i></button><span class="pp-more-menu" role="menu" hidden>' +
                d.roles.map(function (r) { return '<span class="pp-more-item" role="menuitem"><i class="fas fa-user-shield"></i>' + esc(r) + '</span>'; }).join('') +
                '</span></span>';
        }
        $('#pp-head-right').html('<span class="pp-roles" aria-label="Your roles"><span class="pp-roles-label">Your roles</span>' +
            roles + '</span>' + (d.can.edit_project ? action(base + '/edit', 'Edit project') : ''));
        $('#pp-sub').text([d.description, plural(d.members, 'member')].filter(Boolean).join(' · '));
    }

    function load() {
        $.getJSON('/api/v1/projects/' + encodeURIComponent(project) + '/overview').done(function (d) {
            renderHead(d);
            renderAccounts(d);
            renderWorkspaces(d);
            renderRepos(d);
            renderCredentials(d);
            $('#pp-body').removeClass('d-none');
        }).fail(function () {
            $('#pp-body').removeClass('d-none').html('<div class="alert alert-light border">The project’s resources could not be loaded.</div>');
        });
    }

    // an account's coverage checks (Qubiva.coverage, as on the account page)
    function openNeeds(i, focus) {
        var a = $('#pp-accounts').data('accounts')[i], $row = $('#pp-needs-' + i);
        $row.removeClass('d-none');
        $('.pp-needs[data-i="' + i + '"]').attr('aria-expanded', 'true');
        Qubiva.coverage.render($row, { project: project, cloud_platform: a.cloud_platform, account: a.account,
            exclusions: a.exclusions, onChange: function () { load(); if (Qubiva.home) Qubiva.home.reload(); } });
        if (focus) $row.find('input, button').first().trigger('focus');
    }
    $(document).on('click', '.pp-needs', function () {
        var i = $(this).data('i'), a = $('#pp-accounts').data('accounts')[i], key = a.cloud_platform + '/' + a.account;
        if ($('#pp-needs-' + i).hasClass('d-none')) {
            openRows[key] = true;
            openNeeds(i, false);
        } else {
            delete openRows[key];
            $('#pp-needs-' + i).addClass('d-none');
            $(this).attr('aria-expanded', 'false');
        }
    });

    $(document).on('click', '.pp-role.more', function (e) {
        e.stopPropagation();
        var $m = $(this).siblings('.pp-more-menu'), open = $m.prop('hidden');
        $m.prop('hidden', !open).css({ left: '', right: '' });
        $(this).attr('aria-expanded', open);
        if (open) {   // keep the list on screen wherever the chip wrapped to
            var r = $m[0].getBoundingClientRect(), edge = document.documentElement.clientWidth - 8;
            if (r.right > edge) $m.css({ left: 'auto', right: 0 });
            r = $m[0].getBoundingClientRect();
            if (r.left < 8) $m.css({ left: (8 - r.left) + 'px', right: 'auto' });
        }
    });
    $(document).on('click', function (e) {
        if (!$(e.target).closest('.pp-more').length) $('.pp-more-menu').prop('hidden', true).siblings('.pp-role.more').attr('aria-expanded', 'false');
    });
    $(document).on('keydown', function (e) { if (e.key === 'Escape') $('.pp-more-menu').prop('hidden', true); });

    if (project) $(load);
})();
