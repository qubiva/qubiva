/* Audit Log page: filters, paging ("Load more"), CSV export and auto-refresh.
 * The server decides what this user may see; this script only asks for it. */
(function () {
    'use strict';

    var REFRESH_MS = 30000;
    var state = { nextBefore: null, newest: null, loading: false, timer: null, newCount: 0 };
    var $ = function (id) { return document.getElementById(id); };

    function el(tag, attrs, children) {
        var node = document.createElement(tag);
        Object.keys(attrs || {}).forEach(function (k) {
            if (k === 'text') node.textContent = attrs[k];
            else if (k === 'className') node.className = attrs[k];
            else node.setAttribute(k, attrs[k]);
        });
        (children || []).forEach(function (c) { if (c) node.appendChild(c); });
        return node;
    }

    function filters() {
        var p = new URLSearchParams();
        var range = $('audit-range').value;
        if (range === 'custom') {
            p.set('range', 'custom');
            if (state.customStart) p.set('start', state.customStart);
            if (state.customEnd) p.set('end', state.customEnd);
        } else {
            p.set('range', range);
        }
        [['category', 'audit-category'], ['severity', 'audit-severity'], ['project', 'audit-project'], ['q', 'audit-q']]
            .forEach(function (pair) {
                var v = $(pair[1]).value.trim();
                if (v) p.set(pair[0], v);
            });
        return p;
    }

    async function getJson(url) {
        var resp = await fetch(url, { credentials: 'include', headers: { 'X-Requested-With': 'XMLHttpRequest' } });
        var body = null;
        try { body = await resp.json(); } catch (e) { /* not JSON */ }
        if (!resp.ok) throw new Error((body && body.detail) || ('Request failed (' + resp.status + ')'));
        return body;
    }

    // Filled from /api/v1/audit/scope: the severities Qubiva declares (text and colour).
    var SEVERITY = {};

    function pad(n) { return (n < 10 ? '0' : '') + n; }

    // Entries show only the time; the day is the header above them.
    function timeOf(iso) {
        var d = new Date(iso);
        return isNaN(d) ? '' : pad(d.getHours()) + ':' + pad(d.getMinutes()) + ':' + pad(d.getSeconds());
    }

    function dayKey(iso) {
        var d = new Date(iso);
        return isNaN(d) ? '' : d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate());
    }

    function dayLabel(iso) {
        var d = new Date(iso);
        if (isNaN(d)) return '';
        var today = new Date(), yesterday = new Date(Date.now() - 86400000);
        var full = d.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric', month: 'short', year: 'numeric' });
        if (dayKey(iso) === dayKey(today.toISOString())) return 'Today \u00b7 ' + full;
        if (dayKey(iso) === dayKey(yesterday.toISOString())) return 'Yesterday \u00b7 ' + full;
        return full;
    }

    // What the entry was about, after the action:
    // "IaC run · Plan only · workspace001 · via MCP", "API token · auditcheck", "password · 127.0.0.1"
    function subject(e) {
        var d = e.details || {};
        var parts = [];
        if (e.run_title) {
            parts.push(e.run_title);
            if (e.target_id) parts.push(e.target_id);
            if (d.started_via && d.started_via !== 'Qubiva') parts.push('via ' + d.started_via);
        } else if (e.category === 'sign_in') {
            if (d.method) parts.push(d.method === 'sso' ? 'single sign-on' : 'password');
            if (d.reason) parts.push(d.reason);
        } else if (e.target_type !== 'org' && e.target_type !== 'sso') {
            // org-wide settings (MCP switch, SSO) say it all in the action
            if (e.target_label) parts.push(e.target_label);
            if (e.target_id) parts.push(e.target_id);
        }
        if (Array.isArray(d.changes) && d.changes.length) parts.push(d.changes.join('; '));
        return parts.join(' \u00b7 ');
    }

    function runLink(e) {
        var d = e.details || {};
        if (!d.run_id || !e.project) return null;
        if (e.target_type === 'workspace' && e.target_id) {
            return '/dashboard/projects/' + encodeURIComponent(e.project) + '/workspaces/' +
                encodeURIComponent(e.target_id) + '/logs/' + encodeURIComponent(d.run_id);
        }
        return null;
    }

    // The entry's fields, one per line, as a log view shows a payload.
    function fields(e) {
        var box = el('div', { className: 'audit-fields' });
        var line = function (k, v, node) {
            box.appendChild(el('span', { className: 'k', text: k }));
            var val = el('span', { className: 'v' });
            if (node) val.appendChild(node); else val.textContent = v;
            box.appendChild(val);
            box.appendChild(document.createTextNode('\n'));
        };
        var local = new Date(e.timestamp);
        line('time', (isNaN(local) ? '' : local.toLocaleString() + '   ') + e.timestamp);
        line('user', e.user);
        line('action', e.action + '   (' + e.action_label + ')');
        line('category', e.category_label);
        if (e.target_type || e.target_id) line('target', (e.target_type || '') + (e.target_id ? ' / ' + e.target_id : ''));
        if (e.project) line('project', e.project);
        if (e.ip) line('ip', e.ip);
        line('severity', e.severity);
        var d = e.details || {};
        Object.keys(d).sort().forEach(function (k) {
            var v = d[k];
            var text = Array.isArray(v) && v.every(function (x) { return typeof x !== 'object'; })
                ? v.join(', ') : (v !== null && typeof v === 'object') ? JSON.stringify(v) : String(v);
            var href = k === 'run_id' ? runLink(e) : null;
            line(k, text, href ? el('a', { href: href, text: text }) : null);
        });
        return box;
    }

    function entry(e) {
        var icon = el('i', { className: 'fas ' + (e.category_icon || 'fa-circle') + ' cat', title: e.category_label });
        icon.style.color = e.category_colour || '';
        var sev = SEVERITY[e.severity] || { short: (e.severity || '').toUpperCase(), colour: '' };
        var notable = e.severity && e.severity !== 'info';
        var row = el('div', { className: 'audit-entry', title: e.timestamp }, [
            icon,
            el('span', { className: 't', text: timeOf(e.timestamp) }),
            el('span', { className: 'sev', text: sev.short }),
            el('span', { className: 'what', text: e.action_label }),
            e.outcome && e.outcome !== 'success'
                ? el('span', { className: 'outcome', text: e.outcome.toUpperCase() }) : null,
            el('span', { className: 'obj', text: subject(e) }),
            el('span', { className: 'who', text: e.user }),
            el('span', { className: 'proj-slot' }, [e.project ? el('span', { className: 'proj', text: e.project })
                : el('span', { className: 'proj-none', text: 'N/A', title: 'Organization-wide, not in a project' })]),
        ]);
        // severity colours come from the API, not from this page
        if (notable) {
            row.style.borderLeftColor = sev.colour;
            row.querySelector('.what').style.color = sev.colour;
        }
        row.querySelector('.sev').style.color = sev.colour;
        var tag = row.querySelector('.outcome');
        if (tag) { tag.style.color = sev.colour; tag.style.borderColor = sev.colour; }
        var open = null;
        row.addEventListener('click', function (ev) {
            if (ev.target.closest('a')) return;
            if (open) { open.remove(); open = null; row.classList.remove('open'); return; }
            open = fields(e);
            row.after(open);
            row.classList.add('open');
        });
        return row;
    }

    function setStatus(text) { $('audit-status').textContent = text || ''; }

    async function load(reset) {
        // A filter change always wins: it starts a new load, and the answer to any
        // older one is dropped. "Load more" waits for the current load instead.
        if (state.loading && !reset) return;
        var seq = state.seq = (state.seq || 0) + 1;
        state.loading = true;
        var params = filters();
        if (!reset && state.nextBefore) params.set('before', state.nextBefore);
        if (reset) {
            $('audit-body').innerHTML = '';
            state.lastDay = null;
            state.nextBefore = null;
            state.newest = null;
            hideNewBar();
        }
        setStatus('Loading…');
        $('audit-more').classList.add('d-none');
        try {
            var data = await getJson('/api/v1/audit/events?' + params.toString());
            if (seq !== state.seq) return;  // the filters changed meanwhile
            var frag = document.createDocumentFragment();
            data.events.forEach(function (e) {
                var day = dayKey(e.timestamp);
                if (day !== state.lastDay) {  // a header when the day changes (also across "Load more")
                    frag.appendChild(el('div', { className: 'audit-day', text: dayLabel(e.timestamp) }));
                    state.lastDay = day;
                }
                frag.appendChild(entry(e));
            });
            $('audit-body').appendChild(frag);
            if (reset && data.events.length) state.newest = data.events[0].ts;
            if (reset && !data.events.length && $('audit-range').value !== 'custom') state.newest = String(Date.now() * 1e6);
            state.nextBefore = data.next_before;
            var shown = $('audit-body').querySelectorAll('.audit-entry').length;
            if (!shown) $('audit-body').appendChild(el('div', { className: 'audit-empty', text: 'No events match these filters.' }));
            setStatus(shown ? ('Showing ' + shown + ' event' + (shown === 1 ? '' : 's') +
                (state.nextBefore ? ' (more available)' : '')) : '');
            $('audit-more').classList.toggle('d-none', !state.nextBefore);
        } catch (err) {
            if (seq !== state.seq) return;
            setStatus('');
            if (window.toastr) toastr.error(err.message); else alert(err.message);
        } finally {
            if (seq === state.seq) state.loading = false;
        }
    }

    function hideNewBar() {
        state.newCount = 0;
        $('audit-new-bar').classList.add('d-none');
    }

    async function checkNew() {
        if (!state.newest || state.loading || document.hidden) return;
        var params = filters();
        if (params.get('range') === 'custom') return;  // a fixed range gets no new events
        params.set('after', state.newest);
        params.set('limit', '100');
        try {
            var data = await getJson('/api/v1/audit/events?' + params.toString());
            var n = data.events.length;
            if (n) {
                var bar = $('audit-new-bar');
                bar.textContent = (n >= 100 ? '100+' : n) + ' new event' + (n === 1 ? '' : 's') + ' — click to show';
                bar.classList.remove('d-none');
            }
        } catch (e) { /* try again next time */ }
    }

    function setAuto(on) {
        if (state.timer) { clearInterval(state.timer); state.timer = null; }
        if (on) state.timer = setInterval(checkNew, REFRESH_MS);
        try { localStorage.setItem('qubiva.audit.auto', on ? '1' : '0'); } catch (e) { /* private window */ }
    }

    function exportCsv() {
        window.location.href = '/api/v1/audit/export?' + filters().toString();
    }

    function debounce(fn, ms) {
        var t = null;
        return function () { clearTimeout(t); t = setTimeout(fn, ms); };
    }

    async function start() {
        var scope;
        try {
            scope = await getJson('/api/v1/audit/scope');
        } catch (err) {
            setStatus(err.message);
            return;
        }
        if (!scope.has_access) {
            $('audit-no-access').classList.remove('d-none');
            return;
        }
        $('audit-main').classList.remove('d-none');
        $('audit-scope-note').textContent = scope.org_admin
            ? 'You see every event in the organization.'
            : 'You see the events of the projects you administer.';
        $('audit-retention').textContent = 'Events are kept for ' + scope.retention_days + ' days.';
        if (scope.delayed_events) {
            $('audit-delayed').textContent = scope.delayed_events +
                ' event(s) are waiting to be stored (the log store was unavailable); they will appear shortly.';
            $('audit-delayed').classList.remove('d-none');
        }
        scope.categories.forEach(function (c) {
            $('audit-category').appendChild(el('option', { value: c.key, text: c.label }));
        });
        (scope.severities || []).forEach(function (s) {
            SEVERITY[s.key] = s;
            $('audit-severity').appendChild(el('option', { value: s.key, text: s.label }));
        });

        var reload = function () { load(true); };

        // Project: type to filter the list, pick one (as on the other Select2 fields).
        var jq = window.jQuery;
        if (jq && jq.fn.select2) {
            var clearing = false;
            // Projects are looked up as you type (never all of them at once), as on Qubiva's other searches.
            jq('#audit-project').select2({
                theme: 'bootstrap4', placeholder: 'All projects', allowClear: true, width: '100%',
                minimumInputLength: 1,
                ajax: {
                    url: '/api/v1/audit/projects', dataType: 'json', delay: 250, cache: false,
                    data: function (params) { return { q: params.term }; },
                    processResults: function (data) {
                        return { results: (data.projects || []).map(function (n) { return { id: n, text: n }; }) };
                    }
                }
            })
                .on('change', reload)
                // Clearing (×) should just clear, not open the list as Select2 does by default.
                .on('select2:unselecting', function () { clearing = true; })
                .on('select2:opening', function (ev) { if (clearing) { clearing = false; ev.preventDefault(); } });
        } else {
            $('audit-project').addEventListener('change', reload);
        }
        // Custom range: the same date-range picker, with the same settings, as the Alerts page.
        var FORMAT = 'YYYY-MM-DD HH:mm';
        var setCustom = function (start, end) {
            state.customStart = start ? start.toISOString() : null;
            state.customEnd = end ? end.toISOString() : null;
            $('audit-custom-range').value = start ? start.format(FORMAT) + ' - ' + end.format(FORMAT) : '';
        };
        if (jq && jq.fn.daterangepicker) {
            jq('#audit-custom-range').daterangepicker({
                timePicker: true,
                autoUpdateInput: false,
                opens: 'right',  // the field is the leftmost filter (Alerts opens left: its field is wide)
                showDropdowns: true,
                startDate: moment().subtract(7, 'days'),
                endDate: moment(),
                locale: { format: FORMAT, cancelLabel: 'Clear', applyLabel: 'Apply' }
            }).on('apply.daterangepicker', function (ev, picker) {
                setCustom(picker.startDate, picker.endDate);
                reload();
            }).on('cancel.daterangepicker', function () {
                setCustom(null, null);
                reload();
            });
        }
        $('audit-range').addEventListener('change', function () {
            var custom = this.value === 'custom';
            document.querySelectorAll('.audit-custom').forEach(function (n) { n.classList.toggle('d-none', !custom); });
            if (custom && !state.customStart) {
                setCustom(moment().subtract(7, 'days'), moment());  // until a range is picked: the last 7 days
            }
            reload();
            if (custom && jq && jq.fn.daterangepicker) jq('#audit-custom-range').data('daterangepicker').show();
        });
        ['audit-category', 'audit-severity'].forEach(function (id) {
            $(id).addEventListener('change', reload);
        });
        $('audit-q').addEventListener('input', debounce(reload, 400));
        $('audit-reload').addEventListener('click', reload);
        $('audit-more').addEventListener('click', function () { load(false); });
        $('audit-export').addEventListener('click', exportCsv);
        $('audit-new-bar').addEventListener('click', reload);
        $('audit-auto').addEventListener('change', function () { setAuto(this.checked); });

        var auto = false;
        try { auto = localStorage.getItem('qubiva.audit.auto') === '1'; } catch (e) { /* private window */ }
        $('audit-auto').checked = auto;
        setAuto(auto);
        load(true);
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
    else start();
})();
