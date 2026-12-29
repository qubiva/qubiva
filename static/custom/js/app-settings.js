/* App Settings: renders /api/v1/org/settings, one card per group, one row per setting.
 * The settings, their limits and help come from the server (app/app_settings.py). */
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
    function shown(s, v) {
        if (s.kind === 'secret') return s.is_set ? 'set' : 'not set';
        if (s.kind === 'bool') return v ? 'On' : 'Off';
        if (s.kind === 'text') return v ? '“' + v + '”' : 'none';
        return v + (s.unit ? ' ' + s.unit : '');
    }

    var ICONS = { 'Warm runners': 'fas fa-fire', 'Runs': 'fas fa-play-circle', 'Dashboard': 'fas fa-tachometer-alt',
        'History': 'fas fa-history', 'Appearance': 'fas fa-bullhorn', 'Cloud Analyst': 'fas fa-robot' };

    function source(s) {
        if (s.source === 'locked') {
            return '<span class="tag locked">Locked in Helm</span>Change it in Helm' + (s.helm ? ' (' + esc(s.helm) + ')' : '') +
                ' or remove it from settings.locked.';
        }
        if (s.source === 'qubiva') {
            return '<span class="tag qubiva">Set here</span>by ' + esc(s.by || 'someone') + ', ' + esc(ago(s.at)) +
                ' · without it: ' + esc(shown(s, s.without_override));
        }
        if (s.source === 'env') {
            return '<span class="tag locked">Set in Helm</span>' + esc(s.env) + ' is set, and that key is used. ' +
                'Change it in Helm' + (s.helm ? ' (' + esc(s.helm) + ')' : '') + '.';
        }
        if (s.source === 'helm') return '<span class="tag helm">From Helm</span>' + (s.helm ? esc(s.helm) : '');
        return '<span class="tag default">Qubiva default</span>';
    }

    function control(s) {
        var dis = s.source === 'locked' || s.source === 'env' ? ' disabled' : '';
        var input;
        if (s.kind === 'secret') {
            // write-only: the value is never sent to the page
            if (s.source === 'env') return '<div class="as-control"><span class="as-secret-state"><i class="fas fa-lock mr-1"></i>Set in Helm</span></div>';
            input = '<div class="line"><input type="password" class="form-control form-control-sm as-input" id="as-' + esc(s.key) +
                '" autocomplete="new-password" maxlength="' + esc(s.max_length) + '" placeholder="' +
                (s.is_set ? 'A key is set. Enter a new one to replace it' : 'Not set') + '" aria-label="' + esc(s.label) + '"></div>';
            var sacts = '<div class="acts"><button type="button" class="home-action as-save" disabled>Save</button>' +
                (s.source === 'qubiva' ? '<button type="button" class="home-action as-reset" title="Remove the key saved here">Remove</button>' : '') +
                '</div>';
            return '<div class="as-control">' + input + sacts + '<div class="as-msg" role="status"></div></div>';
        }
        if (s.kind === 'bool') {
            input = '<div class="custom-control custom-switch"><input type="checkbox" class="custom-control-input as-input" id="as-' +
                esc(s.key) + '"' + (s.value ? ' checked' : '') + dis + '><label class="custom-control-label" for="as-' + esc(s.key) +
                '">' + (s.value ? 'On' : 'Off') + '</label></div>';
        } else if (s.kind === 'int') {
            input = '<div class="line"><input type="number" class="form-control form-control-sm as-input" id="as-' + esc(s.key) +
                '" value="' + esc(s.value) + '" min="' + esc(s.min) + '" max="' + esc(s.max) + '" step="1"' + dis +
                ' aria-label="' + esc(s.label) + '"><span class="unit">' + esc(s.unit) + '</span></div>';
        } else {
            input = '<input type="text" class="form-control form-control-sm as-input" id="as-' + esc(s.key) + '" maxlength="' +
                esc(s.max_length) + '" value="' + esc(s.value) + '"' + dis + ' aria-label="' + esc(s.label) + '">';
        }
        // a switch saves when flipped (no Save button for an on/off setting)
        var acts = s.source === 'locked' ? '' : s.kind === 'bool'
            ? '<div class="acts">' + (s.source === 'qubiva' ? '<button type="button" class="home-action as-reset" title="Back to ' +
                esc(shown(s, s.without_override)) + '">Reset</button>' : '') + '</div>'
            : '<div class="acts"><button type="button" class="home-action as-save" disabled>Save</button>' +
            (s.source === 'qubiva' ? '<button type="button" class="home-action as-reset" title="Back to ' +
                esc(shown(s, s.without_override)) + '">Reset</button>' : '') + '</div>';
        return '<div class="as-control">' + input + acts + '<div class="as-msg" role="status"></div></div>';
    }

    function row(s) {
        var limits = s.kind === 'int' ? ' Allowed: ' + s.min + '–' + s.max + (s.unit ? ' ' + s.unit : '') + '.' : '';
        return '<div class="as-row" data-key="' + esc(s.key) + '"><div><label class="as-label" for="as-' + esc(s.key) + '">' +
            esc(s.label) + '</label><div class="as-help">' + esc(s.help) + esc(limits) + '</div><div class="as-source">' +
            source(s) + '</div></div>' + control(s) + '</div>';
    }

    var settings = [];

    function render() {
        var groups = [];
        settings.forEach(function (s) { if (groups.indexOf(s.group) < 0) groups.push(s.group); });
        $('#as-groups').html(groups.map(function (g) {
            return '<div class="card as-group"><div class="card-header"><h3 class="card-title"><i class="' + (ICONS[g] || 'fas fa-cog') +
                ' mr-2"></i>' + esc(g) + '</h3></div><div class="card-body p-0">' +
                settings.filter(function (s) { return s.group === g; }).map(row).join('') + '</div></div>';
        }).join(''));
        // a link like /dashboard/app-settings#runner_pools.iac.pool_size opens on that setting
        var target = decodeURIComponent(location.hash.slice(1));
        if (target) {
            var el = document.querySelector('.as-row[data-key="' + CSS.escape(target) + '"]');
            if (el) { el.scrollIntoView({ block: 'center' }); el.style.background = '#fff8e1'; }
        }
    }

    function valueOf($row, s) {
        var $i = $row.find('.as-input');
        return s.kind === 'bool' ? $i.is(':checked') : $i.val();
    }

    function replace(updated) {
        settings = settings.map(function (s) { return s.key === updated.key ? updated : s; });
        render();
    }

    function send($row, method, body) {
        var key = $row.data('key'), $msg = $row.find('.as-msg').removeClass('ok bad').text('Saving…');
        $row.find('button').prop('disabled', true);
        $.ajax({ url: '/api/v1/org/settings/' + encodeURIComponent(key), type: method,
            contentType: 'application/json', data: body ? JSON.stringify(body) : undefined })
            .done(function (r) {
                replace(r.setting);
                $('.as-row[data-key="' + CSS.escape(key) + '"] .as-msg').addClass('ok').text('Saved. Applies within a minute.');
            })
            .fail(function (xhr) {
                $row.find('button').prop('disabled', false);
                $msg.addClass('bad').text((window.Qubiva && Qubiva.extractError) ? Qubiva.extractError(xhr, 'Could not save.') : 'Could not save.');
            });
    }

    $(document).on('input change', '.as-input', function (e) {
        var $row = $(this).closest('.as-row'), s = settings.find(function (x) { return x.key === $row.data('key'); });
        if (s.kind === 'bool') $row.find('.custom-control-label').text(this.checked ? 'On' : 'Off');
        var v = valueOf($row, s);
        if (s.kind === 'bool') { if (e.type === 'change' && v !== s.value) send($row, 'PUT', { value: v }); return; }
        var changed = s.kind === 'secret' ? !!String(v).trim()
            : s.kind === 'int' ? String(v) !== String(s.value) : v !== s.value;
        $row.find('.as-save').prop('disabled', !changed);
        $row.find('.as-msg').removeClass('ok bad').text('');
    });
    $(document).on('click', '.as-save', function () {
        var $row = $(this).closest('.as-row'), s = settings.find(function (x) { return x.key === $row.data('key'); });
        send($row, 'PUT', { value: valueOf($row, s) });
    });
    $(document).on('click', '.as-reset', function () { send($(this).closest('.as-row'), 'DELETE'); });

    $(function () {
        $.getJSON('/api/v1/org/settings').done(function (r) {
            settings = r.settings || [];
            $('#as-loading').addClass('d-none');
            render();
        }).fail(function () {
            $('#as-loading').addClass('d-none');
            $('#as-error').removeClass('d-none');
        });
    });
})();
