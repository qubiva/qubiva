/* Home: renders /api/v1/home. The server decides what this user may see; a section
 * missing from the response is not shown at all. */
(function () {
    'use strict';

    var state = { data: null, showAll: false, filter: null, loadedAt: 0 };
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
        var tag = o.url ? 'a' : 'div';
        return '<' + tag + ' class="home-row"' + (o.url ? ' href="' + esc(o.url) + '"' : '') + '>' +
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
                sub: [i.project, platform(i.cloud_platform), i.since ? 'oldest ' + ago(i.since) : ''].filter(Boolean).join(' · '),
                go: 'Open' });
        }
        if (i.kind === 'failure') {
            return row({ url: i.url, icon: 'fas fa-times-circle', tone: 'danger', badge: reason(i.reason, 'danger'),
                title: i.type_name + (i.benchmark ? ' (' + i.benchmark + ')' : '') + ' · ' + i.target,
                sub: [i.project, i.state_name, i.failures > 1 ? plural(i.failures, 'failure') + ' in 7 days' : '',
                      ago(i.requested_on)].filter(Boolean).join(' · '), go: 'Open' });
        }
        if (i.kind === 'coverage') {
            var failed = i.status === 'failed';
            return row({ url: i.url, icon: 'fas fa-satellite-dish', tone: failed ? 'danger' : 'warn',
                badge: reason(i.reason, failed ? 'danger' : 'warn'), title: 'Inventory · ' + i.target,
                sub: [i.project, platform(i.cloud_platform), failed ? 'discovery failed ' + ago(i.last_attempt) : '',
                      i.last_good ? 'last good discovery ' + ago(i.last_good) : 'no good data yet',
                      i.every ? 'scheduled every ' + span(i.every) : (failed ? '' : 'no schedule')].filter(Boolean).join(' · '),
                go: 'Open' });
        }
        if (i.kind === 'task') {
            return row({ url: i.url, icon: 'fas fa-tasks', tone: 'warn', badge: reason(i.reason, 'warn'), title: i.title,
                sub: [i.project, i.due ? 'due ' + i.due : ''].filter(Boolean).join(' · '), go: 'Open' });
        }
        return '';
    }

    function renderAttention(sec, coverage) {
        var items = sec.items || [];
        if (state.filter) items = items.filter(function (i) { return i.kind === state.filter; });
        $('#home-attention-count').text(sec.items.length ? '(' + sec.items.length + ')' : '');
        var html = '';
        if (state.filter) {
            html += '<div class="home-unavailable home-muted" style="border-top:0">Showing discovery coverage only · ' +
                '<a href="#" id="home-clear-filter">Show everything</a></div>';
        }
        if (!items.length) {
            var note = 'No open items in the latest available data.';
            var never = coverage && coverage.accounts > 1 && coverage.counts && coverage.counts.never;
            html += empty('fas fa-check-circle text-success', note) +
                (never ? '<div class="home-unavailable">' + esc(plural(never, 'cloud account') +
                    ' never discovered, so not covered here.') + '</div>' : '');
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

    // ------------------------------------------------------------------ coverage line
    // Inventory: "Inventory  18 of 20 accounts current · ..." on the left, the problem
    // counts (links that show those accounts below) on the right.
    function renderCoverage(cov) {
        var $c = $('#home-coverage');
        if (!cov) { $c.addClass('d-none'); return; }
        var label = function (tone) {
            return '<span class="label ' + (tone || '') + '"><i class="fas fa-satellite-dish"></i>Inventory</span>';
        };
        if (cov.status === 'error') {
            $c.removeClass('d-none').html('<div class="inv-left">' + label() + '<span>unavailable right now</span></div>');
            return;
        }
        if (!cov.accounts) { $c.addClass('d-none'); return; }
        var n = cov.counts || {}, left = [], right = [];
        var allCurrent = n.current === cov.accounts;
        if (cov.accounts === 1) {
            left.push('<span>' + esc(n.current ? 'current' : n.stale ? 'stale' : n.failed ? 'discovery failed' :
                n.running ? 'discovery running' : 'not discovered yet') + '</span>');
            if (cov.last_discovery) left.push('<span>' + esc('last discovery ' + ago(cov.last_discovery)) + '</span>');
        } else {
            left.push('<span>' + esc(n.current + ' of ' + cov.accounts + ' accounts current') + '</span>');
            if (n.stale && cov.oldest_stale) left.push('<span>' + esc('oldest data ' + ago(cov.oldest_stale)) + '</span>');
            if (n.never) left.push('<span>' + esc(n.never + ' never discovered') + '</span>');
            if (n.running) left.push('<span>' + esc(n.running + ' running') + '</span>');
            if (cov.truncated) left.push('<span>' + esc('first ' + cov.accounts + ' accounts') + '</span>');
        }
        if (n.stale) right.push('<a href="#" class="warn" data-filter="coverage">' + esc(n.stale + ' stale') + '</a>');
        if (n.failed) right.push('<a href="#" class="bad" data-filter="coverage">' + esc(n.failed + ' failed') + '</a>');
        $c.removeClass('d-none')
            .attr('title', 'Current: discovered successfully within its schedule, or within ' + cov.fresh_days +
                ' days when it has no schedule.')
            .html('<div class="inv-left">' + label(allCurrent ? 'ok' : '') + left.join('<span class="home-muted">·</span>') +
                '</div>' + (right.length ? '<div class="inv-right">' + right.join('') + '</div>' : ''));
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
        var body = '';
        if (c.create_project) {
            body = '<div class="home-track"><div class="home-step"><i class="far fa-circle"></i><a href="' + esc(c.create_project.url) +
                '">' + esc(c.create_project.title) + '</a></div><div class="home-muted mt-1">Projects hold cloud accounts, ' +
                'workspaces and the people who work on them.</div></div>';
        } else {
            body = c.tracks.map(function (t) {
                return '<div class="home-track"><h6>' + esc(t.title) + '</h6>' + t.steps.map(function (s) {
                    return '<div class="home-step' + (s.done ? ' done' : '') + '"><i class="' + (s.done ? 'fas fa-check-circle' : 'far fa-circle') +
                        '"></i>' + (s.done ? esc(s.title) : '<a href="' + esc(s.url) + '">' + esc(s.title) + '</a>') + '</div>';
                }).join('') + '</div>';
            }).join('');
        }
        $card.removeClass('d-none').html(
            '<div class="card-header"><h3 class="card-title"><i class="fas fa-flag-checkered mr-2"></i>Getting started</h3>' +
            '<div class="card-tools"><button type="button" class="btn btn-tool" id="home-checklist-hide" title="Hide Getting started">' +
            'Hide</button></div></div><div class="home-checklist-body">' + body + '</div>');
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
        renderScope(data.scope || {});
        $('#home-loading, #home-error').addClass('d-none');
        if (!data.scope.has_projects && !s.checklist) {
            $('#home-body').addClass('d-none');
            $('#home-no-projects').removeClass('d-none');
            $('#home-coverage').addClass('d-none');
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
        renderCoverage(s.coverage);
        renderAttention(s.attention || { items: [] }, s.coverage);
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
    $(document).on('click', '#home-clear-filter', function (e) { e.preventDefault(); state.filter = null; render(state.data); });
    $(document).on('click', '#home-retry', function (e) { e.preventDefault(); $('#home-error').addClass('d-none'); $('#home-loading').removeClass('d-none'); load(); });
    $(document).on('click', '#home-checklist-hide', function () {
        $.ajax({ url: '/api/v1/home/prefs', type: 'PUT', contentType: 'application/json', data: JSON.stringify({ checklist_hidden: true }) })
            .done(function () { $('#home-checklist').addClass('d-none'); });
    });
    // fresh data when coming back to the tab after a while
    document.addEventListener('visibilitychange', function () {
        if (document.visibilityState === 'visible' && state.data && Date.now() - state.loadedAt > 60000) {
            var p = state.data.scope.project;
            load(p ? { scope: p } : {});
        }
    });

    $(load);
})();
