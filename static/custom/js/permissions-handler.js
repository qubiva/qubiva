/* Qubiva UI permissions.
 *
 * Any element with data-permission='["perm_a", "perm_b"]' is greyed out and
 * disabled unless the user holds all listed permissions. window.userPermissions
 * comes from the server (the user's org + project roles on this page).
 *
 * Matching follows the server (app/rbac.py, fnmatch): "*" matches anything, so
 * "project_*" and "project_workspace_*" grant every permission they cover.
 *
 * Elements added later by page scripts (run rows, table buttons) are handled
 * too, so JS that renders buttons only needs to add the data-permission
 * attribute. Pages can also ask directly: Qubiva.can(['project_workspace_execute']),
 * and mark an element they decided to block with data-permission-denied.
 *
 * This is for clarity only. The server enforces every permission.
 */
(function () {
    'use strict';

    function globToRegex(glob) {
        return new RegExp('^' + String(glob).replace(/[.+?^${}()|[\]\\]/g, '\\$&').replace(/\*/g, '.*') + '$');
    }

    function userPerms() {
        return Array.isArray(window.userPermissions) ? window.userPermissions : [];
    }

    function hasOne(required, perms) {
        var req = globToRegex(required);
        return perms.some(function (p) {
            return p === '*' || globToRegex(p).test(required) || req.test(p);
        });
    }

    // can(required) checks the page's permissions; can(required, perms) checks
    // another set, e.g. a project's own permissions on an org-level list page.
    function can(requiredPermissions, perms) {
        var list = Array.isArray(requiredPermissions) ? requiredPermissions : [requiredPermissions];
        var have = Array.isArray(perms) ? perms : userPerms();
        return list.every(function (r) { return hasOne(r, have); });
    }

    function restrict(element) {
        element.classList.add('permission-restricted');
        element.style.pointerEvents = 'none';
        element.setAttribute('aria-disabled', 'true');
        element.setAttribute('tabindex', '-1');
        element.setAttribute('title', "You don't have permission to do this");
        var controls = [element].concat(Array.prototype.slice.call(
            element.querySelectorAll('button, input, select, textarea, a')));
        controls.forEach(function (el) {
            if ('disabled' in el) el.disabled = true;
            if (el.tagName === 'A') el.style.pointerEvents = 'none';
        });
    }

    function applyTo(element) {
        if (element.dataset.permissionApplied === '1') return;
        // Scripts that already checked permissions themselves mark the element.
        if (element.hasAttribute('data-permission-denied')) {
            element.dataset.permissionApplied = '1';
            restrict(element);
            return;
        }
        var required;
        try {
            required = JSON.parse(element.getAttribute('data-permission'));
        } catch (e) {
            return;
        }
        element.dataset.permissionApplied = '1';
        if (!can(required)) restrict(element);
    }

    function apply(root) {
        root = root || document;
        if (root.nodeType === 1 && root.hasAttribute('data-permission')) applyTo(root);
        if (root.nodeType === 1 && root.hasAttribute('data-permission-denied')) applyTo(root);
        if (root.querySelectorAll) {
            root.querySelectorAll('[data-permission], [data-permission-denied]').forEach(applyTo);
        }
    }

    window.Qubiva = window.Qubiva || {};
    window.Qubiva.can = can;
    window.Qubiva.applyPermissions = apply;

    function start() {
        apply(document);
        // Buttons rendered later by page scripts (lists, run rows, modals).
        new MutationObserver(function (mutations) {
            mutations.forEach(function (m) {
                m.addedNodes.forEach(function (node) {
                    if (node.nodeType === 1) apply(node);
                });
            });
        }).observe(document.body, { childList: true, subtree: true });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', start);
    } else {
        start();
    }

    var style = document.createElement('style');
    style.textContent = [
        '.permission-restricted { opacity: 0.5; cursor: not-allowed !important; filter: grayscale(1); user-select: none; -webkit-user-select: none; }',
        '.permission-restricted * { cursor: not-allowed !important; }',
        '.permission-restricted button, .permission-restricted input, .permission-restricted select,',
        '.permission-restricted textarea, .permission-restricted a { opacity: 0.7; }'
    ].join('\n');
    document.head.appendChild(style);
})();
