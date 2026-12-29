/* Credentials list: one row per credential with its cloud, kind and the cloud accounts that
 * use it, from GET /api/v1/lists/projects/{p}/credentials (names and kinds only, never a
 * secret value). Search, chips, sorting and paging on the server (utils/list-page.js).
 * Edit and Delete show only for users who may use them; the server checks the same
 * permissions. */
$(document).ready(function () {
    var esc = Qubiva.listPage.esc;
    var projectName = Qubiva.url.projectName();
    var base = '/dashboard/projects/' + encodeURIComponent(projectName);
    var last = null;
    let deleteCredentialName = '';

    function row(c) {
        var can = (last && last.can) || {};
        var used = c.used_by.length
            ? '<span class="ql-cell ok" data-label="Used by" title="' + esc(c.used_by.join(', ')) + '"><i class="fas fa-cloud"></i>' +
              esc(c.used_by.length === 1 ? c.used_by[0] : c.used_by.length + ' cloud accounts') + '</span>'
            : '<span class="ql-cell muted" data-label="Used by"><i class="fas fa-minus-circle"></i>not used by a cloud account</span>';
        var acts = (can.edit ? '<a href="' + base + '/credentials/' + encodeURIComponent(c.credential) + '/edit" class="ql-act" ' +
                'title="Edit credential" aria-label="Edit ' + esc(c.credential) + '"><i class="fas fa-pen"></i></a>' : '') +
            (can.delete ? '<button type="button" class="ql-act danger delete-credential" data-credential="' + esc(c.credential) +
                '" title="Delete credential" aria-label="Delete ' + esc(c.credential) + '"><i class="fas fa-trash-alt"></i></button>' : '');
        return '<div class="ql-row"><div class="ql-first"><span class="ql-name">' + esc(c.credential) + '</span></div>' +
            '<span class="ql-muted" data-label="Cloud">' + esc(c.cloud) + '</span>' +
            '<span data-label="Type">' + esc(c.kind) + '</span>' + used + '<span class="ql-acts">' + acts + '</span></div>';
    }

    var list = Qubiva.listPage({
        root: '#credentials-list',
        endpoint: '/api/v1/lists/projects/' + encodeURIComponent(projectName) + '/credentials',
        search: '#credential-search-box',
        layout: function (d) {
            last = d;
            return { cols: 'minmax(0, 1.6fr) 70px minmax(0, 1.2fr) minmax(0, 1.4fr) 70px',
                     columns: [{ label: 'Credential', sort: 'name' }, { label: 'Cloud' }, { label: 'Type' },
                         { label: 'Used by', sort: 'used' }, { label: '' }] };
        },
        chips: [{ key: 'all', label: 'All' }, { key: 'unused', label: 'Not used by a cloud account' },
            { key: 'aws', label: 'AWS' }, { key: 'azure', label: 'Azure' }, { key: 'gcp', label: 'GCP' }],
        defaults: { sort: 'name', chip: 'all', size: 50 },
        row: row,
        rendered: function (d) { $('#cred-add').prop('hidden', !(d.can && d.can.add)); },
        empty: function (state) {
            if (state.q) return 'No credentials match “' + esc(state.q) + '”.';
            if (state.chip === 'unused') return 'Every credential is used by a cloud account.';
            if (state.chip !== 'all') return 'No ' + esc(state.chip.toUpperCase()) + ' credentials.';
            return 'No credentials yet.';
        }
    });
    $('#cred-add').attr('href', base + '/credentials/create');

    // ---- delete: the same confirmation and API as before -------------------------------

    $(document).on('click', '.delete-credential', function (e) {
        e.preventDefault();
        // attr, not data(): a name like "123" must stay text to match what is typed
        showDeleteCredentialConfirmationModal($(this).attr('data-credential'));
    });

    function showDeleteCredentialConfirmationModal(credentialName) {
        deleteCredentialName = credentialName;
        $('#credentialNameDisplay').text(credentialName);
        $('#confirmationCredentialName').val('');
        $('#confirmCredentialIrreversibleAction').prop('checked', false);
        $('#confirmationCredentialError').addClass('d-none');
        $('#confirmCredentialDeleteBtn').prop('disabled', true);
        $('#deleteCredentialConfirmationModal').modal('show');
    }

    function showMessageModal(title, message) {
        $('#messageModalLabel').text(title);
        $('#messageModalBody').text(message);
        $('#messageModal').modal('show');
    }

    $('#messageModal .close, #messageModal .btn-secondary').on('click', function () {
        $('#messageModal').modal('hide');
    });

    function deleteCredential(credentialName) {
        const deleteUrl = `/api/v1/projects/${encodeURIComponent(projectName)}/credentials/${encodeURIComponent(credentialName)}`;
        $.ajax({
            url: deleteUrl,
            type: 'DELETE',
            success: function () {
                $('#deleteCredentialConfirmationModal').modal('hide');
                showMessageModal("Success", "Credential deleted successfully.");
                list.reload();
            },
            error: function (error) {
                $('#deleteCredentialConfirmationModal').modal('hide');
                showMessageModal("Error", Qubiva.extractError(error, 'An error occurred while deleting the credential. Please try again.'));
            }
        });
    }

    $('#confirmationCredentialName, #confirmCredentialIrreversibleAction').on('input change', function () {
        const inputName = $('#confirmationCredentialName').val();
        const isConfirmed = $('#confirmCredentialIrreversibleAction').is(':checked');

        if (inputName === deleteCredentialName && isConfirmed) {
            $('#confirmCredentialDeleteBtn').prop('disabled', false);
            $('#confirmationCredentialError').addClass('d-none');
        } else {
            $('#confirmCredentialDeleteBtn').prop('disabled', true);
            if (inputName !== deleteCredentialName) {
                $('#confirmationCredentialError').removeClass('d-none').text('Credential name does not match.');
            } else if (!isConfirmed) {
                $('#confirmationCredentialError').removeClass('d-none').text('Please confirm that the action is irreversible.');
            } else {
                $('#confirmationCredentialError').addClass('d-none');
            }
        }
    });

    $('#confirmCredentialDeleteBtn').on('click', function () {
        deleteCredential(deleteCredentialName);
    });

    $('#deleteCredentialConfirmationModal .close, #deleteCredentialConfirmationModal .btn-secondary').on('click', function () {
        $('#deleteCredentialConfirmationModal').modal('hide');
    });
});
