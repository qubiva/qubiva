/* Workspaces list: one row per workspace with its last run, repository, cloud account and
 * engine version (the same cells as the project page: utils/status-cells.js), from
 * GET /api/v1/lists/projects/{p}/workspaces. Search, chips, sorting and paging on the server
 * (utils/list-page.js). Edit and Delete show only for users who may use them; the server
 * checks the same permissions. */
$(document).ready(function () {
    var esc = Qubiva.listPage.esc, st = Qubiva.accountStatus;
    var projectName = Qubiva.url.projectName();
    var base = '/dashboard/projects/' + encodeURIComponent(projectName);
    var last = null;
    let workspaceToDelete = null;

    function row(w) {
        var can = (last && last.can) || {};
        var name = '<div class="ql-first"><a href="' + esc(w.url) + '" class="ql-name">' + esc(w.workspace) + '</a>' +
            (w.description ? '<div class="ql-sub" title="' + esc(w.description) + '">' + esc(w.description) + '</div>' : '') + '</div>';
        var lastRun = last && last.runs_visible
            ? '<a href="' + esc(w.url) + '" data-label="Last run">' + st.lastRun(w.last_run) + '</a>' : '';
        var acts = (can.edit ? '<a href="' + esc(w.url) + '/edit" class="ql-act" title="Edit workspace" aria-label="Edit ' +
                esc(w.workspace) + '"><i class="fas fa-pen"></i></a>' : '') +
            (can.delete ? '<button type="button" class="ql-act danger delete-action" data-workspace="' + esc(w.workspace) +
                '" title="Delete workspace" aria-label="Delete ' + esc(w.workspace) + '"><i class="fas fa-trash-alt"></i></button>' : '');
        return '<div class="ql-row">' + name + lastRun +
            '<span data-label="Repository">' + esc(w.repository || '—') + '</span>' +
            '<span data-label="Cloud account">' + esc(w.account || '—') + '</span>' +
            '<span data-label="' + esc((last && last.engine) || 'Version') + '">' + esc(w.version || '—') + '</span>' +
            '<span class="ql-acts">' + acts + '</span></div>';
    }

    var list = Qubiva.listPage({
        root: '#workspaces-list',
        endpoint: '/api/v1/lists/projects/' + encodeURIComponent(projectName) + '/workspaces',
        search: '#workspace-search-box',
        layout: function (d) {
            last = d;
            var engine = d.engine || 'Version';
            return d.runs_visible
                ? { cols: 'minmax(0, 1.6fr) minmax(0, 1.4fr) minmax(0, 1fr) minmax(0, 1fr) 100px 70px',
                    columns: [{ label: 'Workspace', sort: 'name' }, { label: 'Last run', sort: 'activity' }, { label: 'Repository' },
                        { label: 'Cloud account' }, { label: engine }, { label: '' }] }
                : { cols: 'minmax(0, 1.6fr) minmax(0, 1fr) minmax(0, 1fr) 100px 70px',
                    columns: [{ label: 'Workspace', sort: 'name' }, { label: 'Repository' }, { label: 'Cloud account' },
                        { label: engine }, { label: '' }] };
        },
        chips: [{ key: 'all', label: 'All' }, { key: 'attention', label: 'Needs attention' }],
        defaults: { sort: 'attention', chip: 'all', size: 50 },
        row: row,
        rendered: function (d) { $('#ws-add').prop('hidden', !(d.can && d.can.add)); },
        empty: function (state) {
            if (state.q) return 'No workspaces match “' + esc(state.q) + '”.';
            if (state.chip === 'attention') return 'Nothing needs attention.';
            return 'No workspaces yet.';
        }
    });
    $('#ws-add').attr('href', base + '/workspaces/create');

    // ---- delete: the same confirmation and API as before -------------------------------

    $(document).on('click', '.delete-action', function (e) {
        e.preventDefault();
        // attr, not data(): a name like "123" must stay text to match what is typed
        workspaceToDelete = $(this).attr('data-workspace');
        $('#workspaceNameDisplay').text(workspaceToDelete);
        $('#confirmWorkspaceNameInput').val('');
        $('#confirmWorkspaceCheck').prop('checked', false);
        $('#deleteWorkspaceBtn').prop('disabled', true);
        $('#confirmationError').addClass('d-none');
        $('#deleteWorkspaceModal').modal('show');
    });

    $('#confirmWorkspaceNameInput, #confirmWorkspaceCheck').on('input change', function () {
        const inputName = $('#confirmWorkspaceNameInput').val();
        const isConfirmed = $('#confirmWorkspaceCheck').is(':checked');

        if (inputName === workspaceToDelete && isConfirmed) {
            $('#deleteWorkspaceBtn').prop('disabled', false);
            $('#confirmationError').addClass('d-none');
        } else {
            $('#deleteWorkspaceBtn').prop('disabled', true);
            if (inputName !== workspaceToDelete) {
                $('#confirmationError').removeClass('d-none').text('Workspace name does not match.');
            } else if (!isConfirmed) {
                $('#confirmationError').removeClass('d-none').text('Please confirm that the action is irreversible.');
            } else {
                $('#confirmationError').addClass('d-none');
            }
        }
    });

    $('#deleteWorkspaceBtn').on('click', function () {
        if (!workspaceToDelete) return;
        $.ajax({
            url: `/api/v1/projects/${encodeURIComponent(projectName)}/workspaces/${encodeURIComponent(workspaceToDelete)}/delete`,
            type: 'DELETE',
            success: function () {
                $('#deleteWorkspaceModal').modal('hide');
                showMessageModal("Success", `Workspace "${workspaceToDelete}" deleted successfully.`);
                list.reload();
            },
            error: function () {
                $('#deleteWorkspaceModal').modal('hide');
                showMessageModal("Error", `Failed to delete workspace "${workspaceToDelete}". Please try again.`);
            },
            complete: function () {
                workspaceToDelete = null;
            }
        });
    });

    function showMessageModal(title, message) {
        if (title === "Success") {
            $('#successModalLabel').text(title);
            $('#modalMessage').text(message);
            $('#successModal').modal('show');
        } else {
            $('#failureModalLabel').text(title);
            $('#failureModalMessage').text(message);
            $('#failureModal').modal('show');
        }
    }

    $('#deleteWorkspaceModal .btn-secondary, #deleteWorkspaceModal .close').on('click', function () {
        $('#deleteWorkspaceModal').modal('hide');
    });
    $('#successModal .btn-secondary, #successModal .close').on('click', function () {
        $('#successModal').modal('hide');
    });
    $('#failureModal .btn-secondary, #failureModal .close').on('click', function () {
        $('#failureModal').modal('hide');
    });
});
