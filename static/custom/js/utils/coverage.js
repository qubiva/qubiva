/* What a cloud account needs: discovery, benchmarks, alert forwarding.
 *
 * An account marked "not needed" for one of these is left out of the Dashboard's
 * blind-spot counts (never discovered, never benchmarked, not sending alerts); real
 * problems on it still show. Shared by the cloud account page and the project page.
 *
 *   Qubiva.coverage.render($el, {project, cloud_platform, account, exclusions, onChange})
 *
 * The buttons carry data-permission, so only people who may edit the account see them
 * (permissions-handler.js); the server checks the same permission.
 */
Qubiva.coverage = (function ($) {
    'use strict';

    var AREAS = [
        { key: 'inventory', title: 'Discovery' },
        { key: 'compliance', title: 'Benchmarks' },
        { key: 'alerts', title: 'Alert forwarding' },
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
        var rows = AREAS.map(function (a) {
            var mark = ex[a.key];
            var state = mark
                ? '<span class="cov-state off">Not needed</span><span class="cov-by">marked by ' + esc(mark.by || 'someone') +
                  (mark.at ? ', ' + esc(when(mark.at)) : '') + '</span>'
                : '<span class="cov-state on">Needed</span>';
            var btn = '<button type="button" class="home-action cov-toggle" data-permission=\'["project_cloud_account_edit"]\' ' +
                'data-area="' + a.key + '" data-excluded="' + (!mark) + '">' + (mark ? 'Include again' : 'Not needed') + '</button>';
            return '<div class="cov-row"><span class="cov-area">' + esc(a.title) + '</span>' + state + btn + '</div>';
        }).join('');
        $el.html('<div class="cov-rows">' + rows + '</div><div class="cov-help">“Not needed” leaves the account out of the ' +
            'Dashboard’s blind-spot counts. Real problems, like violations or a failed discovery, still show.</div>');
        if (window.Qubiva.applyPermissions) window.Qubiva.applyPermissions($el[0]);
        $el.off('click.cov').on('click.cov', '.cov-toggle', function () {
            var $b = $(this).prop('disabled', true);
            $.ajax({
                url: '/api/v1/projects/' + encodeURIComponent(opts.project) + '/cloud_accounts/' +
                    encodeURIComponent(opts.cloud_platform) + '/' + encodeURIComponent(opts.account) + '/coverage',
                type: 'PUT', contentType: 'application/json',
                data: JSON.stringify({ area: $b.data('area'), excluded: String($b.data('excluded')) === 'true' })
            }).done(function () {
                if (opts.onChange) opts.onChange();
            }).fail(function (xhr) {
                $b.prop('disabled', false);
                var msg = (window.Qubiva.extractError) ? Qubiva.extractError(xhr, 'Could not save.') : 'Could not save.';
                $el.find('.cov-help').text(msg).addClass('text-danger');
            });
        });
    }

    return { render: render, AREAS: AREAS };
})(jQuery);
