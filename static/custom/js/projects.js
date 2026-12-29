/* Projects list: one row per project, from GET /api/v1/lists/projects (search, chips,
 * sorting and paging on the server; see utils/list-page.js). Edit and Delete show only
 * when the user may use them; the server checks the same permissions. */
$(document).ready(function () {
    var esc = Qubiva.listPage.esc;
    var deleteProjectName = '';

    function count(n, href, label) {
        if (n === null || n === undefined) return '<span></span>';   // the user can't see this part of the project
        return '<a href="' + esc(href) + '" class="ql-cell ql-num" data-label="' + label + '">' + esc(n.toLocaleString()) + '</a>';
    }

    function row(p) {
        var attention = p.attention
            ? '<a href="' + esc(p.url) + '" class="ql-cell bad ql-num" data-label="Needs attention" title="Open the project to see them">' +
              '<i class="fas fa-exclamation-circle"></i>' + esc(p.attention.toLocaleString()) + '</a>'
            : '<span class="ql-cell ok" data-label="Needs attention"><i class="fas fa-check"></i>None</span>';
        var roles = p.roles || [];
        var role = roles.length
            ? '<span data-label="My role" title="' + esc(roles.join(', ')) + '">' + esc(roles[0]) +
              (roles.length > 1 ? ' <span class="ql-muted">+' + (roles.length - 1) + '</span>' : '') + '</span>'
            : '<span></span>';
        var acts = (p.can.edit ? '<a href="' + esc(p.url) + '/edit" class="ql-act" title="Edit project" aria-label="Edit ' +
                esc(p.project) + '"><i class="fas fa-pen"></i></a>' : '') +
            (p.can.delete ? '<button type="button" class="ql-act danger delete-project" data-project="' + esc(p.project) +
                '" title="Delete project" aria-label="Delete ' + esc(p.project) + '"><i class="fas fa-trash-alt"></i></button>' : '');
        return '<div class="ql-row"><div class="ql-first"><a href="' + esc(p.url) + '" class="ql-name">' + esc(p.project) + '</a>' +
            (p.description ? '<div class="ql-sub" title="' + esc(p.description) + '">' + esc(p.description) + '</div>' : '') + '</div>' +
            attention + count(p.accounts, p.url + '/cloud_accounts', 'Cloud accounts') +
            count(p.workspaces, p.url + '/workspaces', 'Workspaces') + role +
            '<span class="ql-acts">' + acts + '</span></div>';
    }

    var list = Qubiva.listPage({
        root: '#projects-list',
        endpoint: '/api/v1/lists/projects',
        search: '#qubiva-projects-search-box',
        cols: 'minmax(0, 2.4fr) 140px 130px 110px minmax(0, 1fr) 70px',
        columns: [{ label: 'Project', sort: 'name' }, { label: 'Needs attention', sort: 'attention' },
            { label: 'Cloud accounts', sort: 'accounts' }, { label: 'Workspaces', sort: 'workspaces' },
            { label: 'My role' }, { label: '' }],
        chips: [{ key: 'all', label: 'All' }, { key: 'attention', label: 'Needs attention' }, { key: 'member', label: 'Member of' }],
        defaults: { sort: 'attention', chip: 'all', size: 50 },
        row: row,
        empty: function (state, d) {
            if (state.q) return 'No projects match “' + esc(state.q) + '”.';
            if (state.chip === 'attention') return 'Nothing needs attention.';
            if (state.chip === 'member') return 'You aren’t a member of any project.';
            // nothing to see and no way to create one: say how to get in, not "no projects"
            if (d && !d.can_create) return 'You’re not a member of any project yet. Ask a project admin or your Qubiva admin to add you.';
            return 'No projects yet.';
        }
    });

    // ---- delete: the same confirmation and API as before -------------------------------

    function showDeleteProjectConfirmationModal(projectName) {
        deleteProjectName = projectName;
        $('#projectNameDisplay').text(projectName);
        $('#confirmationProjectName').val('');
        $('#confirmProjectIrreversibleAction').prop('checked', false);
        $('#confirmationProjectError').addClass('d-none');
        $('#confirmProjectDeleteBtn').prop('disabled', true);
        $('#deleteProjectConfirmationModal').modal('show');
    }

    function showMessageModal(title, message) {
        $('#messageModalLabel').text(title);
        $('#messageModalBody').text(message);
        $('#messageModal').modal('show');
    }

    function deleteProject(projectName) {
        $.ajax({
            url: `/api/v1/org/projects/${encodeURIComponent(projectName)}/delete`,
            type: 'DELETE',
            success: function () {
                $('#deleteProjectConfirmationModal').modal('hide');
                showMessageModal("Success", "Project deleted successfully.");
                list.reload();
            },
            error: function (error) {
                $('#deleteProjectConfirmationModal').modal('hide');
                let errorMessage = 'An error occurred while deleting the project. Please try again.';
                if (error.responseJSON && error.responseJSON.detail) {
                    errorMessage = error.responseJSON.detail;
                }
                showMessageModal("Error", errorMessage);
            }
        });
    }

    $(document).on('click', '.delete-project', function (e) {
        e.preventDefault();
        // attr, not data(): a name like "123" must stay text to match what is typed
        showDeleteProjectConfirmationModal($(this).attr('data-project'));
    });

    $('#confirmationProjectName, #confirmProjectIrreversibleAction').on('input change', function () {
        const inputName = $('#confirmationProjectName').val();
        const isConfirmed = $('#confirmProjectIrreversibleAction').is(':checked');

        if (inputName === deleteProjectName && isConfirmed) {
            $('#confirmProjectDeleteBtn').prop('disabled', false);
            $('#confirmationProjectError').addClass('d-none');
        } else {
            $('#confirmProjectDeleteBtn').prop('disabled', true);
            if (inputName !== deleteProjectName) {
                $('#confirmationProjectError').removeClass('d-none').text('Project name does not match.');
            } else if (!isConfirmed) {
                $('#confirmationProjectError').removeClass('d-none').text('Please confirm that the action is irreversible.');
            } else {
                $('#confirmationProjectError').addClass('d-none');
            }
        }
    });

    $('#confirmProjectDeleteBtn').on('click', function () {
        deleteProject(deleteProjectName);
    });

    $('#deleteProjectConfirmationModal .close, #deleteProjectConfirmationModal .btn-secondary').on('click', function () {
        $('#deleteProjectConfirmationModal').modal('hide');
    });
});
