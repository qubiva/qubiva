/* Repositories list: one row per repository with its branch and the workspaces that use it,
 * from GET /api/v1/lists/projects/{p}/git_repos (never the token). Search, chips, sorting
 * and paging on the server (utils/list-page.js). Edit and Delete show only for users who
 * may use them; the server checks the same permissions. */
$(document).ready(function () {
    var esc = Qubiva.listPage.esc;
    var projectName = Qubiva.url.projectName();
    var base = '/dashboard/projects/' + encodeURIComponent(projectName);
    var last = null;
    let deleteRepoName = '';

    function row(r) {
        var can = (last && last.can) || {};
        var name = '<div class="ql-first"><span class="ql-name">' + esc(r.repository) + '</span>' +
            (r.url ? '<div class="ql-sub" title="' + esc(r.url) + '">' + esc(r.url) + '</div>' : '') + '</div>';
        // workspaces (all their runs) and schedules of custom queries and benchmarks
        var bits = [];
        if (r.used_by) bits.push('<a href="' + esc(r.workspaces_url) + '"><i class="fas fa-cube"></i>' +
            esc(r.used_by + (r.used_by === 1 ? ' workspace' : ' workspaces')) + '</a>');
        if (r.schedules) bits.push('<span title="Scheduled custom queries or benchmarks of cloud accounts"><i class="fas fa-clock"></i>' +
            esc(r.schedules + (r.schedules === 1 ? ' schedule' : ' schedules')) + '</span>');
        var used = bits.length
            ? '<span class="ql-cell ok" data-label="Used by">' + bits.join(' \u00b7 ') + '</span>'
            : '<span class="ql-cell muted" data-label="Used by"><i class="fas fa-minus-circle"></i>not used</span>';
        var acts = (can.edit ? '<a href="' + base + '/git_repos/' + encodeURIComponent(r.repository) + '/edit" class="ql-act" ' +
                'title="Edit repository" aria-label="Edit ' + esc(r.repository) + '"><i class="fas fa-pen"></i></a>' : '') +
            (can.delete ? '<button type="button" class="ql-act danger delete-repo" data-repo="' + esc(r.repository) +
                '" title="Delete repository" aria-label="Delete ' + esc(r.repository) + '"><i class="fas fa-trash-alt"></i></button>' : '');
        return '<div class="ql-row">' + name + '<span data-label="Branch">' + esc(r.branch || 'default branch') + '</span>' +
            used + '<span class="ql-acts">' + acts + '</span></div>';
    }

    var list = Qubiva.listPage({
        root: '#repos-list',
        endpoint: '/api/v1/lists/projects/' + encodeURIComponent(projectName) + '/git_repos',
        search: '#github-repo-search-box',
        layout: function (d) {
            last = d;
            return { cols: 'minmax(0, 2.2fr) minmax(0, 1fr) minmax(0, 1.2fr) 70px',
                     columns: [{ label: 'Repository', sort: 'name' }, { label: 'Branch' }, { label: 'Used by', sort: 'used' }, { label: '' }] };
        },
        chips: [{ key: 'all', label: 'All' }, { key: 'unused', label: 'Not used' }],
        defaults: { sort: 'used', chip: 'all', size: 50 },
        row: row,
        rendered: function (d) { $('#repo-add').prop('hidden', !(d.can && d.can.add)); },
        empty: function (state) {
            if (state.q) return 'No repositories match “' + esc(state.q) + '”.';
            if (state.chip === 'unused') return 'Every repository is used by a workspace or a schedule.';
            return 'No repositories linked yet.';
        }
    });
    $('#repo-add').attr('href', base + '/git_repos/add');

    // ---- delete: the same confirmation and API as before -------------------------------

    $(document).on('click', '.delete-repo', function (e) {
        e.preventDefault();
        // attr, not data(): a name like "123" must stay text to match what is typed
        showDeleteRepoConfirmationModal($(this).attr('data-repo'));
    });

    function showDeleteRepoConfirmationModal(repoName) {
        deleteRepoName = repoName;
        $('#repoNameDisplay').text(repoName);
        $('#confirmationRepoName').val('');
        $('#confirmRepoIrreversibleAction').prop('checked', false);
        $('#confirmationRepoError').addClass('d-none');
        $('#confirmRepoDeleteBtn').prop('disabled', true);
        $('#deleteRepoConfirmationModal').modal('show');
    }

    function showMessageModal(title, message) {
        $('#messageModalLabel').text(title);
        $('#messageModalBody').text(message);
        $('#messageModal').modal('show');
    }

    $('#messageModal .close, #messageModal .btn-secondary').on('click', function () {
        $('#messageModal').modal('hide');
    });

    function deleteGitHubRepository(repoName) {
        const deleteUrl = `/api/v1/projects/${encodeURIComponent(projectName)}/git_repos/${encodeURIComponent(repoName)}/delete`;
        $.ajax({
            url: deleteUrl,
            type: 'DELETE',
            success: function () {
                $('#deleteRepoConfirmationModal').modal('hide');
                showMessageModal("Success", "GitHub repository deleted successfully.");
                list.reload();
            },
            error: function (error) {
                $('#deleteRepoConfirmationModal').modal('hide');
                showMessageModal("Error", Qubiva.extractError(error, 'An error occurred while deleting the repository. Please try again.'));
            }
        });
    }

    $('#confirmationRepoName, #confirmRepoIrreversibleAction').on('input change', function () {
        const inputName = $('#confirmationRepoName').val();
        const isConfirmed = $('#confirmRepoIrreversibleAction').is(':checked');

        if (inputName === deleteRepoName && isConfirmed) {
            $('#confirmRepoDeleteBtn').prop('disabled', false);
            $('#confirmationRepoError').addClass('d-none');
        } else {
            $('#confirmRepoDeleteBtn').prop('disabled', true);
            if (inputName !== deleteRepoName) {
                $('#confirmationRepoError').removeClass('d-none').text('Repository name does not match.');
            } else if (!isConfirmed) {
                $('#confirmationRepoError').removeClass('d-none').text('Please confirm that the action is irreversible.');
            } else {
                $('#confirmationRepoError').addClass('d-none');
            }
        }
    });

    $('#confirmRepoDeleteBtn').on('click', function () {
        deleteGitHubRepository(deleteRepoName);
    });

    $('#deleteRepoConfirmationModal .close, #deleteRepoConfirmationModal .btn-secondary').on('click', function () {
        $('#deleteRepoConfirmationModal').modal('hide');
    });
});
