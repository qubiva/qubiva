/* Coverage checks for a cloud account. The Dashboard flags an account when discovery
 * hasn't run or is out of date, when benchmarks haven't run or are out of date, and when
 * alerts aren't being sent to Qubiva. Each flag can be turned off for an account (a
 * sandbox, say): discovery, benchmarks and alerts keep working, the Dashboard just stops
 * flagging that gap; real problems on the account still show.
 * Shared by the cloud account page and the project page.
 *
 *   Qubiva.coverage.render($el, {project, cloud_platform, account, exclusions, onChange})
 *
 * One line per flag: a switch labelled with what it does (as App Settings does). Who may
 * not edit the account sees the state without a switch; the server checks the same
 * permission.
 */
Qubiva.coverage = (function ($) {
    'use strict';

    var AREAS = [
        { key: 'inventory', title: 'Flag when discovery hasn’t run or is out of date' },
        { key: 'compliance', title: 'Flag when benchmarks haven’t run or are out of date' },
        { key: 'alerts', title: 'Flag when alerts aren’t being sent to Qubiva' },
    ];

    function esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }

    function when(iso) {
        var t = Date.parse(iso || '');
        if (isNaN(t)) return '';
        var d = Math.round((Date.now() - t) / 86400000);
        return d <= 0 ? 'today' : (d === 1 ? 'yesterday' : d + ' days ago');
    }

    function render($el, opts) {
        var ex = opts.exclusions || {};
        var canEdit = !!(window.Qubiva && Qubiva.can && Qubiva.can(['project_cloud_account_edit']));
        var rows = AREAS.map(function (a) {
            var mark = ex[a.key], on = !mark, id = 'cov-' + Math.random().toString(36).slice(2, 9) + '-' + a.key;
            var who = mark ? 'Turned off by ' + esc(mark.by || 'someone') + (mark.at ? ', ' + esc(when(mark.at)) : '') : '';
            var control = canEdit
                ? '<div class="custom-control custom-switch cov-switch"><input type="checkbox" class="custom-control-input" id="' + id +
                  '" data-area="' + a.key + '"' + (on ? ' checked' : '') + '><label class="custom-control-label" for="' + id + '">' +
                  esc(a.title) + '</label></div>'
                : '<span class="cov-read"><i class="cov-icon fas ' + (on ? 'fa-toggle-on' : 'fa-toggle-off') + '" title="' +
                  (on ? 'On' : 'Off') + '"></i>' + esc(a.title) + '</span>';
            return '<div class="cov-item' + (on ? '' : ' off') + '">' + control +
                (who ? '<span class="cov-who">' + who + '</span>' : '') + '</div>';
        }).join('');
        $el.html('<div class="cov-list">' + rows + '</div><div class="cov-help">Turning one off only stops the Dashboard flagging ' +
            'this account, for example a sandbox. Discovery, benchmarks and alerts keep working, and real problems like ' +
            'violations still show.</div>');
        $el.off('change.cov').on('change.cov', '.cov-switch input', function () {
            var input = this, on = input.checked;
            input.disabled = true;
            $.ajax({
                url: '/api/v1/projects/' + encodeURIComponent(opts.project) + '/cloud_accounts/' +
                    encodeURIComponent(opts.cloud_platform) + '/' + encodeURIComponent(opts.account) + '/coverage',
                type: 'PUT', contentType: 'application/json',
                data: JSON.stringify({ area: $(input).data('area'), excluded: !on })
            }).done(function () {
                if (opts.onChange) opts.onChange();
            }).fail(function (xhr) {
                input.checked = !on;   // back to how it was
                input.disabled = false;
                var msg = (window.Qubiva.extractError) ? Qubiva.extractError(xhr, 'Could not save.') : 'Could not save.';
                $el.find('.cov-help').text(msg).addClass('text-danger');
            });
        });
    }

    return { render: render, AREAS: AREAS };
})(jQuery);
