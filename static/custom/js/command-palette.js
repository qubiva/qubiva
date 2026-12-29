/* Global search (Ctrl/Cmd+K, "/" or the top-bar button).
 *
 * Results come from /api/v1/search, which only returns what this user may open.
 * ">" lists commands; a command that needs a target (a workspace, an account, a
 * project) asks for it next (/api/v1/search/pick). Commands only open a page or a
 * form: nothing is run, approved or deleted from here.
 * Keyboard: arrows move, Enter opens (Ctrl/Cmd+Enter in a new tab), Escape closes and
 * returns focus, Backspace on an empty box leaves a command.
 */
(function () {
    'use strict';

    var GROUPS = { recent: 'Recent', command: 'Commands', project: 'Projects', workspace: 'Workspaces', account: 'Cloud accounts',
        repo: 'Git repositories', task: 'Tasks', run: 'Runs', page: 'Pages' };
    var $root, $input, $list, $chips, $hint, opener = null, seq = 0, timer = null, items = [], active = -1;
    var pick = null;      // the command waiting for its target
    var limit = 8;

    function esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }

    function currentProject() {
        var m = location.pathname.match(/^\/dashboard\/projects\/([^/]+)/);
        return m && m[1] !== 'create' ? decodeURIComponent(m[1]) : '';
    }

    function build() {
        $root = $(
            '<div class="qp-backdrop" hidden>' +
            '<div class="qp" role="dialog" aria-modal="true" aria-label="Search Qubiva">' +
            '<div class="qp-top"><i class="fas fa-search qp-glass" aria-hidden="true"></i>' +
            '<span class="qp-chips"></span>' +
            '<input type="search" class="qp-input" role="combobox" aria-expanded="true" aria-controls="qp-list" aria-autocomplete="list" ' +
            'autocomplete="off" spellcheck="false" placeholder="Search projects, workspaces, accounts, runs, pages…" aria-label="Search">' +
            '<button type="button" class="qp-esc" aria-label="Close search">Esc</button></div>' +
            '<div class="qp-list" id="qp-list" role="listbox" aria-label="Results"></div>' +
            '<div class="qp-foot"><span><kbd>↑</kbd><kbd>↓</kbd> move</span><span><kbd>↵</kbd> open</span>' +
            '<span><kbd>&gt;</kbd> commands</span><span class="qp-syntax">project: type: run: filters</span></div>' +
            '<div class="sr-only" aria-live="polite" id="qp-status"></div>' +
            '</div></div>');
        $('body').append($root);
        $input = $root.find('.qp-input');
        $list = $root.find('.qp-list');
        $chips = $root.find('.qp-chips');
        $hint = $root.find('#qp-status');

        $root.on('mousedown', function (e) { if (e.target === $root[0]) close(); });
        $root.find('.qp-esc').on('click', close);
        $input.on('input', function () { limit = 8; schedule(); });
        $input.on('keydown', onKey);
        $list.on('mousemove', '.qp-item', function () { setActive(+$(this).data('i'), false); });
        $list.on('click', '.qp-item', function (e) { choose(+$(this).data('i'), e.ctrlKey || e.metaKey); });
        $list.on('click', '.qp-all', function () { limit = 50; query(); $input.focus(); });
        $chips.on('click', '.qp-chip button', function () {
            var key = $(this).data('key');
            if (key === 'pick') { pick = null; } else {
                $input.val($input.val().replace(new RegExp('(^|\\s)' + key + ':("[^"]*"|\\S+)', 'i'), ' ').trim());
            }
            schedule(); $input.focus();
        });
    }

    function open() {
        if (!$root) build();
        if (!$root.prop('hidden')) return;
        opener = document.activeElement;
        pick = null; limit = 8;
        $root.prop('hidden', false);
        $('body').addClass('qp-open');
        $input.val('').focus();
        query();
    }

    function close() {
        if (!$root || $root.prop('hidden')) return;
        $root.prop('hidden', true);
        $('body').removeClass('qp-open');
        seq++;   // late answers are ignored
        if (opener && opener.focus) opener.focus();
    }

    function schedule() { clearTimeout(timer); timer = setTimeout(query, 120); }

    function query() {
        var mine = ++seq, q = $input.val();
        var req = pick ? $.getJSON('/api/v1/search/pick', { command: pick.key, q: q })
            : $.getJSON('/api/v1/search', { q: q, ctx: currentProject(), limit: limit });
        $list.attr('aria-busy', 'true');
        req.done(function (r) { if (mine === seq) show(r, q); })
            .fail(function () { if (mine === seq) { items = []; $list.html('<div class="qp-empty">Search is unavailable right now.</div>'); } })
            .always(function () { if (mine === seq) $list.attr('aria-busy', 'false'); });
    }

    function show(r, q) {
        var prevUrl = items[active] && items[active].url;
        items = (r.results || []).slice();
        if (r.mode === 'recent') {
            items = items.map(function (i) { i.group = 'recent'; return i; }).concat((r.commands || []).map(function (c) { c.group = 'command'; return c; }));
        } else {
            items.forEach(function (i) { i.group = i.type; });
        }
        // filter chips
        var chips = '';
        if (pick) chips += '<span class="qp-chip">' + esc(pick.title) + ' <button type="button" data-key="pick" aria-label="Leave this command">×</button></span>';
        var f = r.filters || {};
        ['project', 'type'].forEach(function (k) {
            if (f[k]) chips += '<span class="qp-chip">' + k + ': ' + esc(f[k]) + ' <button type="button" data-key="' + k + '" aria-label="Remove ' + k + ' filter">×</button></span>';
        });
        $chips.html(chips);
        $input.attr('placeholder', pick ? ('Choose a ' + (pick.pick === 'account' ? 'cloud account' : pick.pick) + '…')
            : 'Search projects, workspaces, accounts, runs, pages…');

        if (!items.length) {
            var msg = pick ? 'Nothing you can use this command on matches.'
                : (q.trim() ? 'No results for “' + esc(q.trim()) + '”.' : 'Type to search. Start with > for commands.');
            $list.html('<div class="qp-empty">' + msg + '</div>');
            $hint.text(pick ? 'No matches' : 'No results');
            active = -1;
            return;
        }
        var html = '', last = null;
        items.forEach(function (i, n) {
            var g = pick ? 'pick' : i.group;
            if (g !== last) {
                html += '<div class="qp-group" role="presentation">' + esc(pick ? 'Choose' : (GROUPS[g] || g)) + '</div>';
                last = g;
            }
            html += '<div class="qp-item" role="option" id="qp-o' + n + '" data-i="' + n + '" aria-selected="false">' +
                '<i class="' + esc(i.icon || 'fas fa-circle') + ' qp-ic" aria-hidden="true"></i>' +
                '<span class="qp-t">' + esc(i.title) + '</span>' +
                (i.subtitle ? '<span class="qp-s">' + esc(i.subtitle) + '</span>' : '') +
                (i.pick ? '<span class="qp-s">choose a ' + esc(i.pick === 'account' ? 'cloud account' : i.pick) + ' ›</span>' : '') +
                '</div>';
        });
        if (r.mode === 'search' && items.length >= limit && limit < 50) {
            html += '<button type="button" class="qp-all">Show more results</button>';
        }
        $list.html(html);
        $hint.text(items.length + (items.length === 1 ? ' result' : ' results'));
        // keep the same row selected when results refresh
        var keep = prevUrl ? items.findIndex(function (i) { return i.url === prevUrl; }) : -1;
        setActive(keep >= 0 ? keep : 0, false);
    }

    function setActive(n, scroll) {
        if (!items.length) return;
        active = (n + items.length) % items.length;
        $list.find('.qp-item').attr('aria-selected', 'false').removeClass('on');
        var $el = $list.find('#qp-o' + active).attr('aria-selected', 'true').addClass('on');
        $input.attr('aria-activedescendant', 'qp-o' + active);
        if (scroll !== false && $el[0]) $el[0].scrollIntoView({ block: 'nearest' });
    }

    function choose(n, newTab) {
        var i = items[n];
        if (!i) return;
        if (i.type === 'command' && i.pick) {
            pick = { key: i.key, title: i.title, pick: i.pick };
            $input.val('');
            query();
            return;
        }
        if (!i.url) return;
        if (newTab) { window.open(i.url, '_blank', 'noopener'); return; }
        close();
        window.location.href = i.url;
    }

    function onKey(e) {
        if (e.isComposing) return;   // typing with an input method
        if (e.key === 'ArrowDown') { e.preventDefault(); setActive(active + 1); }
        else if (e.key === 'ArrowUp') { e.preventDefault(); setActive(active - 1); }
        else if (e.key === 'Enter') { e.preventDefault(); clearTimeout(timer); choose(active, e.ctrlKey || e.metaKey); }
        else if (e.key === 'Escape') { e.preventDefault(); if (pick) { pick = null; $input.val('>'); query(); } else close(); }
        else if (e.key === 'Backspace' && pick && !$input.val()) { e.preventDefault(); pick = null; $input.val('>'); query(); }
        else if (e.key === 'Tab') { e.preventDefault(); }   // focus stays in the dialog
    }

    function editable(el) {
        return el && (el.isContentEditable || /^(input|textarea|select)$/i.test(el.tagName));
    }

    document.addEventListener('keydown', function (e) {
        if (e.isComposing) return;
        if ((e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && (e.key === 'k' || e.key === 'K')) {
            // leave Ctrl+K to editors that use it (the code editors on some pages)
            if (e.target && e.target.closest && e.target.closest('.CodeMirror, .monaco-editor, .xterm')) return;
            e.preventDefault();
            if ($root && !$root.prop('hidden')) close(); else open();
        } else if (e.key === '/' && !e.ctrlKey && !e.metaKey && !e.altKey && !editable(e.target) && (!$root || $root.prop('hidden'))) {
            e.preventDefault();
            open();
        }
    });

    $(document).on('click', '#qp-trigger, #home-search', function (e) { e.preventDefault(); open(); });
    // typing on a focused search button starts the search with that text
    $(document).on('keydown', '#qp-trigger, #home-search', function (e) {
        if (e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey && !e.isComposing) {
            e.preventDefault();
            open();
            $input.val(e.key);
            schedule();
        }
    });

    // Show the right shortcut for the platform
    $(function () {
        if (/Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent)) $('.qp-key-mod').text('⌘');
    });

    window.Qubiva = window.Qubiva || {};
    window.Qubiva.openSearch = open;
})();
