/* Home: renders /api/v1/home. The server decides what this user may see; a section
 * missing from the response is not shown at all. */
(function () {
    'use strict';

    var state = { data: null, showAll: false, filter: null, loadedAt: 0 };
    // On a project page the same parts show that one project: no scope picker, and
    // nothing org-wide (Platform health). <div id="home-root" data-project="...">
    var FIXED = (document.getElementById('home-root') || {}).dataset ? document.getElementById('home-root').dataset.project : '';
    var SHOW = 6;

    function esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }

    function ago(iso) {
        if (!iso) return '';
        var t = Date.parse(iso);
        if (isNaN(t)) return '';
        var s = Math.round((Date.now() - t) / 1000);
        if (Math.abs(s) < 60) return 'just now';
        if (s < 0) return 'in ' + span(-s);
        return span(s) + ' ago';
    }
    function span(s) {
        if (s < 3600) return Math.round(s / 60) + ' min';
        if (s < 86400) return Math.round(s / 3600) + ' h';
        return Math.round(s / 86400) + ' d';
    }
    function plural(n, one, many) { return n + ' ' + (n === 1 ? one : (many || one + 's')); }
    function platform(p) { return (p || '').toUpperCase(); }

    function row(o) {
        var tag = o.url || o.list ? 'a' : 'div';
        var attrs = o.url ? ' href="' + esc(o.url) + '"' :
            (o.list ? ' href="#" data-list="' + esc(JSON.stringify(o.list)) + '"' : '');
        return '<' + tag + ' class="home-row"' + attrs + '>' +
            '<span class="ic ' + (o.tone || '') + '"><i class="' + esc(o.icon) + '"></i></span>' +
            '<span class="main"><div class="title">' + (o.badge || '') + esc(o.title) + (o.extra || '') + '</div>' +
            (o.sub ? '<div class="sub">' + esc(o.sub) + '</div>' : '') + '</span>' +
            (o.side ? '<span class="side">' + esc(o.side) + '</span>' : '') +
            (o.go ? '<span class="go">' + esc(o.go) + ' <i class="fas fa-arrow-right"></i></span>' : '') +
            '</' + tag + '>';
    }
    function reason(text, tone) { return '<span class="home-reason ' + tone + '">' + esc(text) + '</span>'; }
    function empty(icon, text) { return '<div class="home-empty"><i class="' + icon + '"></i>' + esc(text) + '</div>'; }

    // ------------------------------------------------------------------ needs attention
    var TRIGGERS = { webhook_push: 'from a push', webhook_pr: 'from a pull request', manual: '', schedule: 'scheduled' };

    function attentionRow(i) {
        if (i.kind === 'review') {
            var c = i.changes, chg = '';
            if (c) {
                chg = ' <span class="home-chg"><span class="add">+' + c.add + '</span> <span class="chg">~' + c.change +
                    '</span> <span class="del">−' + (c.destroy + (c.replace || 0)) + '</span></span>';
            }
            return row({ url: i.url, icon: 'fas fa-clipboard-check', tone: i.destroys ? 'danger' : 'info',
                badge: reason(i.reason, i.destroys ? 'danger' : 'info'), title: 'Plan · ' + i.target, extra: chg,
                sub: [i.project, i.type_name, i.requested_by ? 'by ' + i.requested_by : '', TRIGGERS[i.trigger] || '',
                      ago(i.requested_on)].filter(Boolean).join(' · '), go: 'Review' });
        }
        if (i.kind === 'alerts') {
            return row({ url: i.url, icon: 'fas fa-bell', tone: 'warn', badge: reason(i.reason, 'warn'),
                title: plural(i.count, 'open alert') + ' · ' + i.target,
                sub: [i.project, platform(i.cloud_platform), i.since ? 'oldest ' + ago(i.since) : ''].filter(Boolean).join(' · ') });
        }
        if (i.kind === 'failure') {
            return row({ url: i.url, icon: 'fas fa-times-circle', tone: 'danger', badge: reason(i.reason, 'danger'),
                title: i.type_name + (i.benchmark ? ' (' + i.benchmark + ')' : '') + ' · ' + i.target,
                sub: [i.project, i.state_name, i.failures > 1 ? plural(i.failures, 'failure') + ' in 7 days' : '',
                      ago(i.requested_on)].filter(Boolean).join(' · ') });
        }
        if (i.kind === 'coverage') {
            var failed = i.status === 'failed';
            return row({ url: i.url, icon: 'fas fa-satellite-dish', tone: failed ? 'danger' : 'warn',
                badge: reason(i.reason, failed ? 'danger' : 'warn'), title: 'Inventory · ' + i.target,
                sub: [i.project, platform(i.cloud_platform), failed ? 'discovery failed ' + ago(i.last_attempt) : '',
                      i.last_good ? 'last good discovery ' + ago(i.last_good) : 'no good data yet',
                      i.every ? 'scheduled every ' + span(i.every) : (failed ? '' : 'no schedule')].filter(Boolean).join(' · ') });
        }
        if (i.kind === 'task') {
            return row({ url: i.url, icon: 'fas fa-tasks', tone: 'warn', badge: reason(i.reason, 'warn'), title: i.title,
                sub: [i.project, i.due ? 'due ' + i.due : ''].filter(Boolean).join(' · ') });
        }
        if (i.kind === 'compliance') {
            var many = i.accounts > 1;
            var what = i.status === 'couldnt_run' ? 'couldn\u2019t run on ' : 'violations on ';
            return row({ url: i.url, list: i.list ? $.extend({ title: i.benchmark + ' · ' + what.trim() }, i.list) : null,
                icon: 'fas fa-shield-alt', tone: 'danger', badge: reason(i.reason, 'danger'),
                title: i.benchmark + ' · ' + (many ? what + i.accounts + ' accounts' : i.target),
                sub: many ? '' :
                    [i.project, platform(i.cloud_platform), i.status === 'couldnt_run' ? 'the benchmark could not run' :
                     (i.since ? 'latest result ' + ago(i.since) : '')].filter(Boolean).join(' · ') });
        }
        if (i.kind === 'token') {
            return row({ url: i.url, icon: 'fas fa-key', tone: i.expired ? 'danger' : 'warn',
                badge: reason(i.reason, i.expired ? 'danger' : 'warn'), title: 'Your API token “' + i.title + '”',
                sub: (i.expired ? 'expired ' : 'expires ') + ago(i.expires) });
        }
        return '';
    }

    function renderAttention(sec, coverage) {
        var items = sec.items || [];
        if (state.filter) items = items.filter(function (i) { return i.kind === state.filter; });
        $('#home-attention-count').text(sec.items.length ? '(' + sec.items.length + ')' : '');
        var html = '';
        if (state.filter) {
            html += '<div class="home-unavailable home-muted" style="border-top:0">Showing ' +
                esc(FILTER_LABELS[state.filter] || state.filter) + ' only · <a href="#" id="home-clear-filter">Show everything</a></div>';
        }
        if (!items.length) {
            html += empty('fas fa-check-circle text-success', 'No open items in the latest available data.');
        } else {
            var shown = state.showAll ? items : items.slice(0, SHOW);
            html += shown.map(attentionRow).join('');
            if (items.length > shown.length) {
                html += '<button type="button" class="home-more" id="home-more">Show all (' + items.length + ')</button>';
            }
        }
        (sec.unavailable || []).forEach(function (name) {
            html += '<div class="home-unavailable"><i class="fas fa-exclamation-triangle mr-1"></i>' + esc(name) +
                ' unavailable right now; this list may be incomplete.</div>';
        });
        $('#home-attention-list').html(html);
    }

    // ------------------------------------------------------------------ status tiles
    // Four tiles, counted in accounts or workspaces. Each line is a problem (coloured),
    // a blind spot (no data at all) or plain context; a number opens the list behind it.
    var FILTER_LABELS = { review: 'plans to review', alerts: 'open alerts', compliance: 'compliance findings',
        coverage: 'inventory problems' };

    function line(n, text, tone, open, tip) {
        if (!n) return '';
        var inner = '<b>' + n + '</b> ' + esc(text);
        var t = tip ? ' title="' + esc(tip) + '"' : '';
        if (open) {
            return '<a href="#" class="tile-line ' + tone + '" ' + open + t + '>' + inner + '</a>';
        }
        return '<div class="tile-line ' + tone + '"' + t + '>' + inner + '</div>';
    }
    function listAttr(tile, st) {
        return 'data-list="' + esc(JSON.stringify({ tile: tile, state: st })) + '"';
    }
    function unit(n, word) { return n === 1 ? word : word + 's'; }
    function tile(key, icon, title, main, lines, foot, tip) {
        return '<div class="home-tile" data-tile="' + key + '"' + (tip ? ' title="' + esc(tip) + '"' : '') + '>' +
            '<div class="tile-head"><i class="' + icon + '"></i>' + esc(title) + '</div>' +
            '<div class="tile-main">' + esc(main) + '</div>' + lines.join('') +
            (foot ? '<div class="tile-foot">' + esc(foot) + '</div>' : '') + '</div>';
    }
    function unavailable(icon, title) {
        return '<div class="home-tile"><div class="tile-head"><i class="' + icon + '"></i>' + esc(title) +
            '</div><div class="tile-line muted">Unavailable right now</div></div>';
    }

    function renderTiles(tiles) {
        var $t = $('#home-tiles'), html = [];
        tiles = tiles || {};
        var inv = tiles.inventory, cmp = tiles.compliance, al = tiles.alerts, ch = tiles.changes;
        if (inv) {
            if (inv.status === 'error') html.push(unavailable('fas fa-satellite-dish', 'Inventory'));
            else if (!inv.accounts) html.push(tile('inventory', 'fas fa-satellite-dish', 'Inventory', 'No cloud accounts yet', []));
            else html.push(tile('inventory', 'fas fa-satellite-dish', 'Inventory',
                inv.current + ' of ' + (inv.accounts - (inv.excluded || 0)) + ' up to date',
                [
                    line(inv.stale, unit(inv.stale, 'account') + ' out of date', 'warn', listAttr('inventory', 'stale')),
                    line(inv.failed, unit(inv.failed, 'account') + ' failed', 'bad', listAttr('inventory', 'failed')),
                    line(inv.never, unit(inv.never, 'account') + ' never discovered', 'blind', listAttr('inventory', 'never'),
                        'No discovery in the last ' + inv.retention_days + ' days (runs are kept that long)'),
                    line(inv.running, unit(inv.running, 'account') + ' running', 'muted'),
                    line(inv.excluded, unit(inv.excluded, 'account') + ' excluded', 'muted', listAttr('inventory', 'excluded'))],
                '', 'Up to date: discovered successfully within its schedule, or within ' + inv.fresh_days +
                    ' days when it has no schedule.'));
        }
        if (cmp) {
            if (cmp.status === 'error') html.push(unavailable('fas fa-shield-alt', 'Compliance'));
            else if (!cmp.accounts) html.push(tile('compliance', 'fas fa-shield-alt', 'Compliance', 'No cloud accounts yet', []));
            else html.push(tile('compliance', 'fas fa-shield-alt', 'Compliance',
                cmp.never === cmp.accounts ? 'Not benchmarked yet' :
                    cmp.passing + ' of ' + (cmp.accounts - (cmp.excluded || 0)) + ' passing',
                [line(cmp.violations, unit(cmp.violations, 'account') + ' with violations', 'bad', listAttr('compliance', 'violations')),
                 line(cmp.couldnt_run, unit(cmp.couldnt_run, 'account') + ' couldn’t run', 'bad', listAttr('compliance', 'couldnt_run'),
                     'The latest benchmark attempt failed (for example, sign-in), so there is no result'),
                 line(cmp.unknown, unit(cmp.unknown, 'account') + ' with result unknown', 'warn', listAttr('compliance', 'unknown'),
                     'The benchmark finished without saying whether all checks passed'),
                 line(cmp.stale, unit(cmp.stale, 'account') + ' out of date', 'warn', listAttr('compliance', 'stale')),
                 line(cmp.never, unit(cmp.never, 'account') + ' never benchmarked', 'blind', listAttr('compliance', 'never'),
                     'No benchmark in the last ' + cmp.retention_days + ' days (runs are kept that long)'),
                 line(cmp.excluded, unit(cmp.excluded, 'account') + ' excluded', 'muted', listAttr('compliance', 'excluded'))],
                '', 'Passing: the latest result of every benchmark the account runs passed all checks, within its schedule ' +
                    'or ' + cmp.fresh_days + ' days.'));
        }
        if (al) {
            if (al.status === 'error') html.push(unavailable('fas fa-bell', 'Alerts'));
            else html.push(tile('alerts', 'fas fa-bell', 'Alerts',
                al.open ? plural(al.open, 'open alert') : 'No open alerts',
                [al.open ? line(al.accounts_with_open, al.accounts_with_open === 1 ? 'account affected' : 'accounts affected',
                    'bad', 'data-filter="alerts"') : '',
                 line(al.broken, unit(al.broken, 'account') + ' with alert forwarding broken', 'bad', listAttr('alerts', 'broken'),
                     'The alert setup for these accounts is marked invalid'),
                 line(al.unmonitored, unit(al.unmonitored, 'account') + ' not sending alerts', 'blind', listAttr('alerts', 'unmonitored'),
                     'Alerting has not been set up for these accounts'),
                 line(al.excluded, unit(al.excluded, 'account') + ' excluded', 'muted', listAttr('alerts', 'excluded'))], ''));
        }
        if (ch) {
            if (ch.status === 'error') html.push(unavailable('fas fa-cube', 'Changes'));
            else {
                var main = ch.to_review !== undefined ? (ch.to_review ? plural(ch.to_review, 'plan') + ' to review' : 'No plans to review')
                    : (ch.workspaces ? plural(ch.workspaces, 'workspace') : 'No workspaces yet');
                html.push(tile('changes', 'fas fa-cube', 'Changes', main,
                    [line(ch.destroys, (ch.destroys === 1 ? 'plan destroys' : 'plans destroy') + ' resources', 'bad', 'data-filter="review"'),
                     line(ch.failing, unit(ch.failing, 'workspace') + ' failing', 'bad', listAttr('changes', 'failing')),
                     line(ch.never, unit(ch.never, 'workspace') + ' not run in ' + ch.retention_days + ' days', 'blind',
                         listAttr('changes', 'never'))], ''));
            }
        }
        $t.toggleClass('d-none', !html.length).attr('data-count', html.length).html(html.join(''));
    }

    // ------------------------------------------------------------------ the list behind a number
    function openList(spec) {
        closeList();
        var $p = $('<div class="home-panel-backdrop"><div class="home-panel" role="dialog" aria-modal="true" aria-label="' +
            esc(spec.title || 'List') + '"><div class="home-panel-head"><span class="t">' + esc(spec.title || '') + '</span>' +
            '<input type="search" class="form-control form-control-sm" placeholder="Filter" aria-label="Filter">' +
            '<button type="button" class="home-action home-panel-close" aria-label="Close">Close</button></div>' +
            '<div class="home-panel-about d-none"></div>' +
            '<div class="home-panel-body"><div class="home-empty"><i class="fas fa-circle-notch fa-spin"></i>Loading…</div></div>' +
            '</div></div>');
        $('body').append($p).addClass('qp-open');
        var opener = document.activeElement, seq = 0, timer = null;
        $p.data('opener', opener);
        function fetch(q) {
            var mine = ++seq, scope = state.data && state.data.scope.project;
            $.getJSON('/api/v1/home/list', $.extend({ q: q || '' }, { tile: spec.tile, state: spec.state },
                spec.benchmark ? { benchmark: spec.benchmark } : {}, scope ? { scope: scope } : {}))
                .done(function (r) {
                    if (mine !== seq) return;
                    var title = spec.title || r.title;
                    $p.find('.t').text(title + ' (' + r.total + ')');
                    $p.find('.home-panel').attr('aria-label', title);
                    if (r.about) $p.find('.home-panel-about').text(r.about).removeClass('d-none');
                    var body = r.items.length ? r.items.map(function (i) { return listRow(i, r.action); }).join('')
                        : empty('fas fa-search', 'Nothing matches.');
                    if (r.total > r.items.length) {
                        body += '<div class="home-unavailable home-muted">and ' + (r.total - r.items.length) +
                            ' more: filter to narrow the list</div>';
                    }
                    $p.find('.home-panel-body').html(body);
                })
                .fail(function () { $p.find('.home-panel-body').html(empty('fas fa-exclamation-triangle', 'Could not load the list.')); });
        }
        $p.find('input').on('input', function () { clearTimeout(timer); var q = this.value; timer = setTimeout(function () { fetch(q); }, 150); })
            .focus();
        $p.data('refresh', function () { fetch($p.find('input').val()); });
        fetch('');
    }
    function listRow(i, action) {
        var ex = i.exclusion, buttons = '';
        if (ex) {
            buttons = '<button type="button" class="home-action" data-exclusion="' + esc(JSON.stringify(
                $.extend({}, ex, { excluded: !ex.excluded }))) + '">' + (ex.excluded ? 'Include' : 'Exclude') + '</button>';
        }
        return '<div class="home-row home-list-row"><span class="ic info"><i class="' +
            (i.kind === 'workspace' ? 'fas fa-cube' : 'fas fa-cloud') + '"></i></span>' +
            '<span class="main"><div class="title"><a href="' + esc(i.url) + '">' + esc(i.title) + '</a></div>' +
            (i.subtitle ? '<div class="sub">' + esc(i.subtitle) + '</div>' : '') + '</span>' +
            '<span class="acts">' + buttons + '<a class="home-action" href="' + esc(i.url) + '">' + esc(action || 'Open') +
            ' <i class="fas fa-arrow-right"></i></a></span></div>';
    }

    function closeList() {
        var $p = $('.home-panel-backdrop');
        if (!$p.length) return;
        var opener = $p.data('opener');
        $p.remove();
        $('body').removeClass('qp-open');
        if (opener && opener.focus) opener.focus();
    }

    // ------------------------------------------------------------------ platform health (org admins)
    var HEALTH = { ok: ['fas fa-check-circle', 'ok'], warn: ['fas fa-exclamation-triangle', 'warn'],
        error: ['fas fa-times-circle', 'danger'], off: ['fas fa-minus-circle', 'muted'], unknown: ['fas fa-question-circle', 'muted'] };

    function renderPlatform(sec) {
        var $c = $('#home-platform');
        if (!sec) { $c.addClass('d-none'); return; }
        $c.removeClass('d-none');
        if (sec.status === 'error') {
            $('#home-platform-list').html('<div class="home-unavailable" style="border-top:0">Platform health is unavailable right now.</div>');
            return;
        }
        var items = sec.items || [];
        var n = function (st) { return items.filter(function (i) { return st.indexOf(i.state) >= 0; }).length; };
        var problems = n(['warn', 'error']), off = n(['off']), healthy = n(['ok']);
        // optional features that are simply not set up are not counted as unhealthy
        var scoped = state.data && state.data.scope && state.data.scope.project && !state.data.scope.only_project;
        $('#home-platform-count').text('· ' + [scoped ? 'org-wide, not filtered by project' : '', problems ? problems + ' need' + (problems === 1 ? 's' : '') + ' a look' : '',
            off ? off + ' not set up' : '', healthy + ' healthy'].filter(Boolean).join(' · '));
        $('#home-platform-list').html(items.map(function (i) {
            var h = HEALTH[i.state] || HEALTH.unknown;
            return row({ url: i.url, icon: h[0], tone: h[1], title: i.title, sub: i.hint || '', side: i.detail });
        }).join(''));
    }

    // ------------------------------------------------------------------ other cards
    var KIND_ICONS = { project: 'fas fa-project-diagram', workspace: 'fas fa-cube', account: 'fas fa-cloud', run: 'fas fa-play-circle' };

    function renderRecent(sec) {
        if (!sec || sec.status === 'error') {
            $('#home-recent-list').html('<div class="home-unavailable" style="border-top:0">Recently opened is unavailable right now.</div>');
            return;
        }
        $('#home-recent-list').html(sec.items.length ? sec.items.map(function (r) {
            return row({ url: r.url, icon: KIND_ICONS[r.kind] || 'fas fa-history', tone: 'info', title: r.title, sub: r.subtitle,
                side: ago(r.at) });
        }).join('') : empty('fas fa-history', 'Projects, workspaces, accounts and runs you open will show here.'));
    }

    function renderProjects(sec) {
        var $card = $('#home-projects');
        if (!sec) { $card.addClass('d-none'); return; }
        $card.removeClass('d-none');
        if (sec.status === 'error') { $('#home-projects-list').html('<div class="home-unavailable" style="border-top:0">Projects are unavailable right now.</div>'); return; }
        $('#home-projects-count').text(sec.total ? '(' + sec.total + ')' : '');
        $('#home-projects-list').html(sec.items.length ? sec.items.map(function (p) {
            var bits = [plural(p.workspaces, 'workspace'), plural(p.accounts, 'account')];
            if (p.open_alerts) bits.push(plural(p.open_alerts, 'open alert'));
            return row({ url: p.url, icon: 'fas fa-project-diagram', tone: 'info', title: p.project,
                sub: p.description, side: bits.join(' · ') });
        }).join('') : empty('fas fa-project-diagram', 'No projects.'));
    }

    var RUN_TONES = { completed: 'ok', 'benchmark succeeded': 'ok', 'benchmark failed': 'warn', failed: 'danger',
        'execution failed': 'danger', 'timed out': 'danger', planned: 'info', queued: '', 'in progress': 'info' };
    var RUN_ICONS = { ok: 'fas fa-check-circle', warn: 'fas fa-exclamation-circle', danger: 'fas fa-times-circle',
        info: 'fas fa-circle-notch' };

    function renderRuns(sec) {
        var $card = $('#home-runs');
        if (!sec) { $card.addClass('d-none'); return; }
        $card.removeClass('d-none');
        if (sec.status === 'error') { $('#home-runs-list').html('<div class="home-unavailable" style="border-top:0">Recent runs are unavailable right now.</div>'); return; }
        $('#home-runs-list').html(sec.items.length ? sec.items.map(function (r) {
            var tone = RUN_TONES[r.state] || '';
            return row({ url: r.url, icon: RUN_ICONS[tone] || 'far fa-circle', tone: tone, title: r.type_name + ' · ' + r.target,
                extra: r.mine ? '<span class="home-mine">you</span>' : '',
                sub: [r.project, r.mine ? '' : r.requested_by].filter(Boolean).join(' · '),
                side: r.state_name + ' · ' + ago(r.requested_on) });
        }).join('') : empty('fas fa-play-circle', 'No runs yet.'));
    }

    function renderTasks(sec) {
        var $card = $('#home-tasks');
        if (!sec) { $card.addClass('d-none'); return; }
        $card.removeClass('d-none');
        if (sec.status === 'error') { $('#home-tasks-list').html('<div class="home-unavailable" style="border-top:0">Tasks are unavailable right now.</div>'); return; }
        $('#home-tasks-count').text(sec.total ? '(' + sec.total + ')' : '');
        $('#home-tasks-list').html(sec.items.length ? sec.items.map(function (t) {
            return row({ url: t.url, icon: 'fas fa-tasks', title: t.title,
                sub: [t.project, (t.status || '').replace('_', ' '), t.due ? 'due ' + t.due : ''].filter(Boolean).join(' · ') });
        }).join('') : empty('fas fa-check', sec.total ? 'Blocked and overdue tasks are under Needs attention.' : 'Nothing assigned to you.'));
    }

    function renderChecklist(c) {
        var $card = $('#home-checklist');
        if (!c) { $card.addClass('d-none').empty(); return; }
        var body = '', n = 0;
        var step = function (s) {
            n += 1;
            return '<div class="home-step' + (s.done ? ' done' : '') + '">' +
                (s.done ? '<i class="fas fa-check-circle"></i>' : '<span class="home-stepnum">' + n + '</span>') +
                (s.done ? esc(s.title) : '<a href="' + esc(s.url) + '">' + esc(s.title) + '</a>') + '</div>';
        };
        if (c.create_project) {
            body = '<div class="home-track">' + step(c.create_project) + '<div class="home-muted mt-1">Projects hold ' +
                'cloud accounts, workspaces and the people who work on them.</div></div>';
        } else {
            body = c.tracks.map(function (t) {
                n = 0;
                return '<div class="home-track"><h6>' + esc(t.title) + '</h6>' + t.steps.map(step).join('') + '</div>';
            }).join('');
        }
        var progress = c.done + ' of ' + c.total + ' done';
        $card.removeClass('d-none').toggleClass('collapsed', !!c.collapsed).html(
            '<div class="card-header"><h3 class="card-title"><i class="fas fa-flag-checkered mr-2"></i>Getting started' +
            '<span class="home-count">· ' + esc(progress) + '</span></h3>' +
            '<div class="card-tools"><button type="button" class="btn btn-tool" id="home-checklist-toggle" aria-expanded="' +
            (!c.collapsed) + '">' + (c.collapsed ? 'Show' : 'Collapse') + '</button></div></div>' +
            '<div class="home-checklist-body"' + (c.collapsed ? ' hidden' : '') + '>' + body + '</div>');
    }

    // ------------------------------------------------------------------ scope
    function renderScope(scope) {
        var $s = $('#home-scope');
        if (scope.only_project) {
            $s.html('<span class="home-muted">Project: ' + esc(scope.project) + '</span>');
            return;
        }
        $s.html('<span class="home-scope-label" id="home-scope-label">Scope</span>' +
            '<button type="button" class="home-scope-btn" id="home-scope-btn" aria-haspopup="listbox" aria-expanded="false" aria-labelledby="home-scope-label home-scope-btn">' +
            '<i class="fas fa-filter home-muted"></i><span class="name">' + esc(scope.project || 'All accessible projects') +
            '</span><i class="fas fa-caret-down home-muted"></i></button>');
    }

    function openScopeMenu() {
        closeScopeMenu();
        var $m = $('<div class="home-scope-menu" role="dialog" aria-label="Choose a project"><input type="search" class="form-control form-control-sm" ' +
            'placeholder="Find a project" aria-label="Find a project"><div class="opts" role="listbox"></div></div>');
        $('#home-scope').append($m);
        $('#home-scope-btn').attr('aria-expanded', 'true');
        var $input = $m.find('input'), timer = null, seq = 0;
        function load(q) {
            var mine = ++seq;
            $.getJSON('/api/v1/home/scopes', { q: q }).done(function (r) {
                if (mine !== seq) return;
                var cur = (state.data && state.data.scope.project) || '';
                var html = '<button type="button" class="opt' + (cur ? '' : ' active') + '" data-scope="">All accessible projects</button><div class="sep"></div>';
                html += (r.projects || []).map(function (p) {
                    return '<button type="button" class="opt' + (p === cur ? ' active' : '') + '" data-scope="' + esc(p) + '">' + esc(p) + '</button>';
                }).join('') || '<div class="home-muted px-2 py-1">No matching project</div>';
                if (r.more) {
                    html += '<div class="home-muted px-2 py-1 small">' + (r.more_exact
                        ? esc('Type to find the other ' + plural(r.more, 'project'))
                        : 'More projects match: keep typing') + '</div>';
                }
                $m.find('.opts').html(html);
            });
        }
        $input.on('input', function () { clearTimeout(timer); var q = this.value; timer = setTimeout(function () { load(q); }, 150); });
        $input.on('keydown', function (e) { if (e.key === 'Escape') { closeScopeMenu(); $('#home-scope-btn').focus(); } });
        load('');
        $input.focus();
    }
    function closeScopeMenu() { $('.home-scope-menu').remove(); $('#home-scope-btn').attr('aria-expanded', 'false'); }

    function setScope(project) {
        closeScopeMenu();
        $.ajax({ url: '/api/v1/home/prefs', type: 'PUT', contentType: 'application/json', data: JSON.stringify({ scope: project }) })
            .always(function () { load(project ? { scope: project } : { all: true }); });
    }

    // ------------------------------------------------------------------ load

    function render(data) {
        state.data = data;
        var s = data.sections || {};
        if (!FIXED) renderScope(data.scope || {});
        $('#home-loading, #home-error').addClass('d-none');
        if (!data.scope.has_projects && !s.checklist) {
            $('#home-body').addClass('d-none');
            $('#home-no-projects').removeClass('d-none');
            $('#home-tiles').addClass('d-none');
            $('#home-scope').empty();
            return;
        }
        $('#home-no-projects').addClass('d-none');
        $('#home-body').removeClass('d-none');
        renderChecklist(s.checklist);
        if (!data.scope.has_projects) {   // only "create a project" to show
            $('#home-attention, #home-recent').closest('.card').addClass('d-none');
            $('#home-recent').closest('.row').addClass('d-none');
            return;
        }
        renderTiles(s.tiles);
        renderAttention(s.attention || { items: [] }, s.coverage);
        if (!FIXED) renderPlatform(s.platform);
        renderRecent(s.recent);
        renderProjects(s.projects);
        renderRuns(s.runs);
        renderTasks(s.tasks);
        // a card the user can't see takes its column with it; its neighbour gets the row
        pair('#home-runs', '#home-tasks', 'col-lg-8', 'col-lg-4', !!s.runs, !!s.tasks);
        pair('#home-recent', '#home-projects', 'col-lg-6', 'col-lg-6', true, !!s.projects);
    }

    function pair(a, b, wa, wb, showA, showB) {
        var $a = $(a).parent(), $b = $(b).parent();
        $a.toggleClass('d-none', !showA).toggleClass(wa, showA && showB).toggleClass('col-lg-12', showA && !showB);
        $b.toggleClass('d-none', !showB).toggleClass(wb, showA && showB).toggleClass('col-lg-12', showB && !showA);
    }

    function load(params) {
        if (FIXED) params = { scope: FIXED };
        $.getJSON('/api/v1/home', params || {}).done(function (data) {
            state.loadedAt = Date.now();
            render(data);
        }).fail(function () {
            $('#home-loading').addClass('d-none');
            $('#home-error').removeClass('d-none');
        });
    }

    $(document).on('click', '#home-scope-btn', function (e) {
        e.stopPropagation();
        if ($('.home-scope-menu').length) closeScopeMenu(); else openScopeMenu();
    });
    $(document).on('click', '.home-scope-menu .opt', function () { setScope($(this).data('scope') || ''); });
    $(document).on('click', function (e) { if (!$(e.target).closest('.home-scope').length) closeScopeMenu(); });
    $(document).on('click', '#home-more', function () { state.showAll = true; render(state.data); });
    $(document).on('click', '[data-filter]', function (e) {
        e.preventDefault(); state.filter = $(this).data('filter'); state.showAll = true; render(state.data);
        document.getElementById('home-attention').scrollIntoView({ behavior: 'smooth', block: 'start' });
    });
    $(document).on('click', '[data-list]', function (e) {
        e.preventDefault();
        try { openList(JSON.parse(this.getAttribute('data-list'))); } catch (err) { /* malformed: ignore */ }
    });
    $(document).on('click', '.home-panel-close', closeList);
    $(document).on('click', '[data-exclusion]', function () {
        var ex = JSON.parse(this.getAttribute('data-exclusion')), $b = $(this).prop('disabled', true);
        $.ajax({ url: '/api/v1/projects/' + encodeURIComponent(ex.project) + '/cloud_accounts/' +
                encodeURIComponent(ex.cloud_platform) + '/' + encodeURIComponent(ex.account) + '/coverage',
            type: 'PUT', contentType: 'application/json', data: JSON.stringify({ area: ex.area, excluded: ex.excluded }) })
            .done(function () {
                var refresh = $('.home-panel-backdrop').data('refresh');
                if (refresh) refresh();
                var sc = state.data && state.data.scope.project;
                load(sc ? { scope: sc } : {});
            })
            .fail(function (xhr) {
                $b.prop('disabled', false);
                alert((window.Qubiva && Qubiva.extractError) ? Qubiva.extractError(xhr, 'Could not save.') : 'Could not save.');
            });
    });
    $(document).on('mousedown', '.home-panel-backdrop', function (e) { if (e.target === this) closeList(); });
    $(document).on('keydown', function (e) { if (e.key === 'Escape' && $('.home-panel-backdrop').length) closeList(); });
    $(document).on('click', '#home-clear-filter', function (e) { e.preventDefault(); state.filter = null; render(state.data); });
    $(document).on('click', '#home-retry', function (e) { e.preventDefault(); $('#home-error').addClass('d-none'); $('#home-loading').removeClass('d-none'); load(); });
    $(document).on('click', '#home-checklist-toggle', function () {
        var c = state.data && state.data.sections && state.data.sections.checklist;
        if (!c) return;
        c.collapsed = !c.collapsed;
        renderChecklist(c);
        $('#home-checklist-toggle').focus();
        $.ajax({ url: '/api/v1/home/prefs', type: 'PUT', contentType: 'application/json',
            data: JSON.stringify({ checklist_collapsed: c.collapsed }) });
    });
    // fresh data when coming back to the tab after a while
    document.addEventListener('visibilitychange', function () {
        if (document.visibilityState === 'visible' && state.data && Date.now() - state.loadedAt > 60000) {
            var p = state.data.scope.project;
            load(p ? { scope: p } : {});
        }
    });

    $(function () { load(); });

    window.Qubiva = window.Qubiva || {};
    window.Qubiva.home = { reload: function () { load(); } };
})();
