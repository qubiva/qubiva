/* Cloud accounts list: one row per account with its inventory, compliance, alerts and
 * schedules (the same cells as the project page: utils/status-cells.js), from
 * GET /api/v1/lists/projects/{p}/cloud_accounts. Search, chips, sorting and paging on the
 * server (utils/list-page.js). Coverage checks, Edit and Delete show only for users who
 * may use them; the server checks the same permissions. */
$(document).ready(function () {
    var esc = Qubiva.listPage.esc, st = Qubiva.accountStatus;
    var projectName = Qubiva.url.projectName();
    var base = '/dashboard/projects/' + encodeURIComponent(projectName);
    var openRows = {};   // accounts whose coverage checks are open: kept open across reloads
    var last = null;
    let deleteAccountId = '';
    let deleteAccountName = '';
    let deleteCloudPlatform = '';

    function key(a) { return (a.cloud_platform || '') + '/' + a.account; }

    function row(a) {
        var can = (last && last.can) || {};
        var name = '<div class="ql-first"><a href="' + esc(a.url) + '" class="ql-name">' + esc(a.account) + '</a></div>';
        var cloud = '<span class="ql-muted" data-label="Cloud">' + esc((a.cloud_platform || '').toUpperCase()) + '</span>';
        var acts = (can.edit ? '<a href="' + esc(a.url) + '/edit" class="ql-act" title="Edit cloud account" aria-label="Edit ' +
                esc(a.account) + '"><i class="fas fa-pen"></i></a>' : '') +
            (can.delete ? '<button type="button" class="ql-act danger delete-account" data-account="' + esc(a.account) +
                '" data-cloud="' + esc(a.cloud_platform) + '" title="Delete cloud account" aria-label="Delete ' + esc(a.account) +
                '"><i class="fas fa-trash-alt"></i></button>' : '');
        if (!last || !last.detailed) {
            return '<div class="ql-row">' + name + cloud + '<span class="ql-acts">' + acts + '</span></div>';
        }
        var open = !!openRows[key(a)];
        var chevron = can.edit ? '<button type="button" class="pp-expand ca-cov" data-key="' + esc(key(a)) + '" aria-expanded="' +
            open + '" title="Coverage checks for this account" aria-label="Coverage checks for ' + esc(a.account) +
            '"><i class="fas fa-chevron-right"></i></button>' : '';
        return '<div class="ql-row">' + name + cloud +
            '<a href="' + esc(a.url) + '" data-label="Inventory">' + st.inventory(a.inventory) + '</a>' +
            '<a href="' + esc(a.url) + '" data-label="Compliance">' + st.compliance(a.compliance) + '</a>' +
            '<a href="' + esc(a.url) + '/alerts" data-label="Alerts">' + st.alerts(a.alerts) + '</a>' +
            '<a href="' + esc(a.url) + '/scheduled_runs" data-label="Schedules">' + st.schedules(a.schedules) + '</a>' +
            '<span class="ql-acts">' + chevron + acts + '</span></div>' +
            '<div class="ca-cov-row" data-key="' + esc(key(a)) + '"' + (open ? '' : ' hidden') + '></div>';
    }

    function renderCoverage($row, a) {
        Qubiva.coverage.render($row, {
            project: projectName, cloud_platform: a.cloud_platform, account: a.account,
            exclusions: a.exclusions || {}, onChange: function () { list.reload(); }
        });
    }

    var list = Qubiva.listPage({
        root: '#cloud-accounts-list',
        endpoint: '/api/v1/lists/projects/' + encodeURIComponent(projectName) + '/cloud_accounts',
        search: '#cloud-account-search-box',
        layout: function (d) {
            last = d;
            return d.detailed
                ? { cols: 'minmax(0, 1.6fr) 70px repeat(4, minmax(0, 1fr)) 104px',
                    columns: [{ label: 'Account', sort: 'name' }, { label: 'Cloud', sort: 'cloud' }, { label: 'Inventory' },
                        { label: 'Compliance' }, { label: 'Alerts' }, { label: 'Schedules' }, { label: '' }] }
                : { cols: 'minmax(0, 1fr) 100px 70px',
                    columns: [{ label: 'Account', sort: 'name' }, { label: 'Cloud', sort: 'cloud' }, { label: '' }] };
        },
        chips: [{ key: 'all', label: 'All' }, { key: 'attention', label: 'Needs attention' },
            { key: 'aws', label: 'AWS' }, { key: 'azure', label: 'Azure' }, { key: 'gcp', label: 'GCP' }],
        defaults: { sort: 'attention', chip: 'all', size: 50 },
        row: row,
        rendered: function (d) {
            $('#ca-add').prop('hidden', !(d.can && d.can.add));
            (d.items || []).forEach(function (a) {
                if (openRows[key(a)]) renderCoverage($('.ca-cov-row').filter(function () { return $(this).attr('data-key') === key(a); }), a);
            });
        },
        empty: function (state) {
            if (state.q) return 'No cloud accounts match “' + esc(state.q) + '”.';
            if (state.chip === 'attention') return 'Nothing needs attention.';
            if (state.chip !== 'all') return 'No ' + esc(state.chip.toUpperCase()) + ' accounts.';
            return 'No cloud accounts yet.';
        }
    });
    $('#ca-add').attr('href', base + '/cloud_accounts/create');

    $(document).on('click', '.ca-cov', function () {
        var k = $(this).attr('data-key'), $row = $('.ca-cov-row').filter(function () { return $(this).attr('data-key') === k; });
        var open = $(this).attr('aria-expanded') !== 'true';
        $(this).attr('aria-expanded', open ? 'true' : 'false');
        if (open) {
            openRows[k] = true;
            var a = (last.items || []).filter(function (x) { return key(x) === k; })[0];
            if (a) renderCoverage($row, a);
            $row.prop('hidden', false);
        } else {
            delete openRows[k];
            $row.prop('hidden', true).empty();
        }
    });

    // ---- delete: the same confirmation and API as before -------------------------------

    $('#confirmDeleteBtn').on('click', function () {
        deleteCloudAccount(deleteAccountId, deleteCloudPlatform);
    });

    $('#confirmationAccountName, #confirmIrreversibleAction').on('input change', function () {
        const inputName = $('#confirmationAccountName').val();
        const isConfirmed = $('#confirmIrreversibleAction').is(':checked');

        if (inputName === deleteAccountName && isConfirmed) {
            $('#confirmDeleteBtn').prop('disabled', false);
            $('#confirmationError').addClass('d-none');
        } else {
            $('#confirmDeleteBtn').prop('disabled', true);
            if (inputName !== deleteAccountName) {
                $('#confirmationError').removeClass('d-none').text('Account name does not match.');
            } else if (!isConfirmed) {
                $('#confirmationError').removeClass('d-none').text('Please confirm that the action is irreversible.');
            } else {
                $('#confirmationError').addClass('d-none');
            }
        }
    });

    function showDeleteConfirmationModal(accountId, accountName, cloudPlatform) {
        deleteAccountId = accountId;
        deleteAccountName = accountName;
        deleteCloudPlatform = cloudPlatform;
        $('#accountNameDisplay').text(accountName);
        $('#confirmationAccountName').val('');
        $('#confirmIrreversibleAction').prop('checked', false);
        $('#confirmationError').addClass('d-none');
        $('#confirmDeleteBtn').prop('disabled', true);
        $('#deleteConfirmationModal').modal('show');
    }

    function showMessageModal(title, message) {
        $('#messageModalLabel').text(title);
        $('#messageModalBody').text(message);
        $('#messageModal').modal('show');
    }

    $('#messageModal .btn-secondary, #messageModal .close').on('click', function () {
        $('#messageModal').modal('hide');
    });

    function deleteCloudAccount(accountId, cloudPlatform) {
        const deleteUrl = `/api/v1/projects/${encodeURIComponent(projectName)}/cloud_accounts/${encodeURIComponent(cloudPlatform)}/${encodeURIComponent(accountId)}/delete`;
        $.ajax({
            url: deleteUrl,
            type: 'DELETE',
            success: function () {
                $('#deleteConfirmationModal').modal('hide');
                showMessageModal("Success", "Cloud account deleted successfully.");
                list.reload();
            },
            error: function (error) {
                $('#deleteConfirmationModal').modal('hide');
                showMessageModal("Error", Qubiva.extractError(error, 'An error occurred while deleting the cloud account. Please try again.'));
            }
        });
    }

    $('#deleteConfirmationModal .close, #deleteConfirmationModal .btn-secondary').on('click', function () {
        $('#deleteConfirmationModal').modal('hide');
    });

    $(document).on('click', '.delete-account', function (e) {
        e.preventDefault();
        // attr, not data(): an ID like "123456789012" must stay text to match what is typed
        var id = $(this).attr('data-account');
        showDeleteConfirmationModal(id, id, $(this).attr('data-cloud'));
    });
});
