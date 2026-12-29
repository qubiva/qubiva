/* A list page: search, quick-filter chips with counts, sortable column headers, paging,
 * and the state in the address bar (so a filtered list can be bookmarked or linked to).
 * The server does the work (app/lists.py), so totals, chips and pages always agree with
 * the search, at any size.
 *
 *   Qubiva.listPage({
 *     root: '#projects-list',            // where the list goes
 *     endpoint: '/api/v1/lists/projects',
 *     search: '#qubiva-projects-search-box',   // optional: an existing search box to drive it
 *     columns: [{label: 'Project', sort: 'name'}, {label: 'My role'}, ...],
 *     cols: 'minmax(0, 2fr) 120px ...',  // CSS grid columns, header and rows alike
 *     chips: [{key: 'all', label: 'All'}, ...],
 *     defaults: {sort: 'attention', chip: 'all', size: 50},
 *     row: function (item) { return '<div class="ql-row">...</div>'; },
 *     layout: function (d) { return {columns: [...], cols: '...'}; },   // optional: columns that depend
 *                                       // on the response (e.g. fewer for users who see less)
 *     empty: function (state) { return 'No projects yet.'; },
 *   })  -> {reload: function () {}}
 *
 * Every value from the server must go through Qubiva.listPage.esc in row().
 */
(function ($) {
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
        if (s < 3600) return Math.floor(s / 60) + ' min ago';
        if (s < 86400) return Math.floor(s / 3600) + ' h ago';
        var d = Math.floor(s / 86400);
        return d === 1 ? 'yesterday' : d + ' days ago';
    }

    function listPage(opts) {
        var $root = $(opts.root);
        var defaults = $.extend({ sort: '', chip: 'all', size: 50, page: 1 }, opts.defaults || {});
        var params = new URLSearchParams(window.location.search);
        var state = {
            q: params.get('q') || '',
            chip: params.get('chip') || defaults.chip,
            sort: params.get('sort') || defaults.sort,
            page: parseInt(params.get('page'), 10) || 1,
            size: parseInt(params.get('size'), 10) || defaults.size
        };
        var seq = 0, timer = null, $search = opts.search ? $(opts.search) : null;
        if ($search) {
            // the box shows the search in use (from the address), never what a browser filled in
            // by itself (a saved sign-in email), until the user clicks into it
            var touched = false;
            $search.val(state.q).one('focus keydown', function () { touched = true; });
            [300, 1000, 2500].forEach(function (ms) {
                setTimeout(function () { if (!touched && $search.val() !== state.q) $search.val(state.q); }, ms);
            });
        }

        function headHtml(columns) {
            return columns.map(function (c) {
                return c.sort
                    ? '<button type="button" class="ql-sort" data-sort="' + esc(c.sort) + '">' + esc(c.label) +
                      '<i class="fas fa-caret-down"></i></button>'
                    : '<span>' + esc(c.label || '') + '</span>';
            }).join('');
        }
        $root.html('<div class="ql-chips" hidden></div><div class="ql-note" hidden></div>' +
            '<div class="ql-table" style="--ql-cols:' + esc(opts.cols || '') + '">' +
            '<div class="ql-row ql-head">' + headHtml(opts.columns || []) +
            '</div><div class="ql-body"><div class="ql-empty">Loading…</div></div></div>' +
            '<div class="ql-foot" hidden><span class="ql-range"></span><span class="ql-pager"></span>' +
            '<label class="ql-size">Show <select>' + [25, 50, 100].map(function (n) {
                return '<option value="' + n + '">' + n + '</option>';
            }).join('') + '</select></label></div>');

        function writeUrl() {
            var p = new URLSearchParams(window.location.search);
            [['q', state.q, ''], ['chip', state.chip, defaults.chip], ['sort', state.sort, defaults.sort],
             ['page', String(state.page), '1'], ['size', String(state.size), String(defaults.size)]].forEach(function (kv) {
                if (kv[1] && kv[1] !== kv[2]) p.set(kv[0], kv[1]); else p.delete(kv[0]);
            });
            var qs = p.toString();
            try { history.replaceState(null, '', window.location.pathname + (qs ? '?' + qs : '')); } catch (e) { /* ignore */ }
        }

        function render(d) {
            state.page = d.page || 1; state.sort = d.sort || state.sort; state.chip = d.chip || state.chip;
            writeUrl();
            if (opts.layout) {
                var l = opts.layout(d);
                $root.find('.ql-table').css('--ql-cols', l.cols);
                $root.find('.ql-head').html(headHtml(l.columns));
            }
            // chips: counts for the current search; a chip with nothing in it is left out unless it's chosen
            var chips = (opts.chips || []).filter(function (c) {
                return d.chips && d.chips[c.key] !== undefined && (d.chips[c.key] > 0 || c.key === 'all' || c.key === state.chip);
            });
            $root.find('.ql-chips').prop('hidden', chips.length < 2).html(chips.map(function (c) {
                return '<button type="button" class="ql-chip' + (c.key === state.chip ? ' on' : '') + '" data-chip="' +
                    esc(c.key) + '" aria-pressed="' + (c.key === state.chip) + '">' + esc(c.label) +
                    ' <span class="n">' + esc((d.chips[c.key] || 0).toLocaleString()) + '</span></button>';
            }).join(''));
            $root.find('.ql-sort').each(function () {
                var on = $(this).data('sort') === state.sort;
                $(this).toggleClass('on', on).attr('aria-pressed', on);
            });
            var note = (d.unavailable || []).length
                ? 'Some counts couldn’t be worked out right now (' + d.unavailable.map(esc).join(', ') + '). Reload to try again.' : '';
            $root.find('.ql-note').prop('hidden', !note).html(note);
            $root.find('.ql-body').html(d.items.length ? d.items.map(opts.row).join('')
                : '<div class="ql-empty">' + opts.empty(state, d) + '</div>');
            var from = d.total ? (d.page - 1) * d.size + 1 : 0, to = Math.min(d.total, d.page * d.size);
            $root.find('.ql-foot').prop('hidden', !d.total);
            $root.find('.ql-range').text(d.total ? 'Showing ' + from.toLocaleString() + '–' + to.toLocaleString() +
                ' of ' + d.total.toLocaleString() : '');
            var pages = d.pages || 1;
            $root.find('.ql-pager').html(pages > 1
                ? '<button type="button" class="home-action" data-page="' + (d.page - 1) + '"' + (d.page <= 1 ? ' hidden' : '') +
                  '><i class="fas fa-chevron-left"></i> Previous</button><span class="ql-pageno">Page ' + d.page + ' of ' + pages +
                  '</span><button type="button" class="home-action" data-page="' + (d.page + 1) + '"' + (d.page >= pages ? ' hidden' : '') +
                  '>Next <i class="fas fa-chevron-right"></i></button>' : '');
            $root.find('.ql-size select').val(String(d.size));
            if (opts.rendered) opts.rendered(d);
        }

        function load() {
            var mine = ++seq;
            $root.find('.ql-table').addClass('busy');
            // skipDimmer: no full-page dimmer on every keystroke (the 401 redirect to login still applies)
            $.ajax({ url: opts.endpoint, data: { q: state.q, chip: state.chip, sort: state.sort, page: state.page, size: state.size },
                     skipDimmer: true })
                .done(function (d) { if (mine === seq) render(d); })
                .fail(function (xhr) {
                    if (mine !== seq) return;
                    var msg = window.Qubiva && Qubiva.extractError ? Qubiva.extractError(xhr, 'Could not load the list.') : 'Could not load the list.';
                    $root.find('.ql-body').html('<div class="ql-empty text-danger">' + esc(msg) + '</div>');
                    $root.find('.ql-foot').prop('hidden', true);
                })
                .always(function () { if (mine === seq) $root.find('.ql-table').removeClass('busy'); });
        }

        $root.on('click', '.ql-chip', function () { state.chip = $(this).data('chip'); state.page = 1; load(); });
        $root.on('click', '.ql-sort', function () { state.sort = $(this).data('sort'); state.page = 1; load(); });
        $root.on('click', '.ql-pager [data-page]', function () {
            state.page = parseInt($(this).data('page'), 10) || 1; load();
            var top = $root.offset().top - 80;
            if (window.scrollY > top) window.scrollTo(0, top);
        });
        $root.on('change', '.ql-size select', function () { state.size = parseInt($(this).val(), 10); state.page = 1; load(); });
        if ($search) {
            // as you type, and when the box is cleared with its x
            $search.on('input', function () {
                var v = $(this).val();
                clearTimeout(timer);
                timer = setTimeout(function () { if (v !== state.q) { state.q = v; state.page = 1; load(); } }, 250);
            });
            $search.closest('form').on('submit', function (e) {
                e.preventDefault();
                clearTimeout(timer); state.q = $search.val(); state.page = 1; load();
            });
        }
        load();
        return { reload: load, state: state };
    }

    window.Qubiva = window.Qubiva || {};
    Qubiva.listPage = listPage;
    Qubiva.listPage.esc = esc;
    Qubiva.listPage.ago = ago;
})(jQuery);
