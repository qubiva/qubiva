/* Qubiva UI permissions.
 *
 * Any element with data-permission='["perm_a", "perm_b"]' is hidden unless the
 * user holds all listed permissions: what you can't use is not shown, rather than
 * shown greyed out. window.userPermissions comes from the server (the user's org +
 * project roles on this page).
 *
 * Matching follows the server (app/rbac.py, fnmatch): "*" matches anything, so
 * "project_*" and "project_workspace_*" grant every permission they cover.
 *
 * Elements added later by page scripts (run rows, table buttons) are handled
 * too, so JS that renders buttons only needs to add the data-permission
 * attribute. Pages can also ask directly: Qubiva.can(['project_workspace_execute']),
 * and mark an element they decided to block with data-permission-denied.
 *
 * data-permission-anywhere='["perm"]' asks whether the user holds the permission
 * anywhere: org-wide or in at least one project (window.userAnywherePermissions, from
 * the server). For links that don't belong to one project, such as the Audit Log.
 *
 * In the sidebar, a menu whose items are all hidden is hidden too, and so is a
 * section header with nothing left under it.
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

    function hide(element) {
        element.classList.add('permission-hidden');
        element.setAttribute('aria-hidden', 'true');
    }

    function applyTo(element) {
        if (element.dataset.permissionApplied === '1') return;
        element.dataset.permissionApplied = '1';
        // Scripts that already checked permissions themselves mark the element.
        if (element.hasAttribute('data-permission-denied')) {
            hide(element);
            return;
        }
        var anywhere = element.hasAttribute('data-permission-anywhere');
        var required;
        try {
            required = JSON.parse(element.getAttribute(anywhere ? 'data-permission-anywhere' : 'data-permission'));
        } catch (e) {
            return;
        }
        var held = anywhere
            ? userPerms().concat(Array.isArray(window.userAnywherePermissions) ? window.userAnywherePermissions : [])
            : undefined;
        if (!can(required, held)) hide(element);
    }

    function isHidden(el) {
        return el.classList.contains('permission-hidden');
    }

    // A sidebar menu with every item hidden goes too; so does a header (and the
    // divider before it) with no visible item before the next header.
    function tidySidebar() {
        var nav = document.querySelector('.nav-sidebar');
        if (!nav) return;
        nav.querySelectorAll('li.nav-item').forEach(function (item) {
            var sub = item.querySelector(':scope > ul.nav-treeview');
            if (!sub) return;
            var items = sub.querySelectorAll(':scope > li.nav-item:not(.nav-divider)');
            if (items.length && Array.prototype.every.call(items, isHidden)) hide(item);
        });
        nav.querySelectorAll('li.nav-header').forEach(function (header) {
            var visible = false;
            for (var el = header.nextElementSibling; el && !el.classList.contains('nav-header'); el = el.nextElementSibling) {
                if (el.classList.contains('nav-item') && !el.classList.contains('nav-divider') && !isHidden(el)) {
                    visible = true;
                    break;
                }
            }
            if (!visible) {
                hide(header);
                var before = header.previousElementSibling;
                if (before && before.classList.contains('nav-divider')) hide(before);
            }
        });
    }

    function apply(root) {
        root = root || document;
        var selector = '[data-permission], [data-permission-denied], [data-permission-anywhere]';
        if (root.nodeType === 1 && root.matches(selector)) applyTo(root);
        if (root.querySelectorAll) root.querySelectorAll(selector).forEach(applyTo);
    }

    window.Qubiva = window.Qubiva || {};
    window.Qubiva.can = can;
    window.Qubiva.applyPermissions = apply;

    function start() {
        apply(document);
        tidySidebar();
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
    style.textContent = '.permission-hidden { display: none !important; }';
    document.head.appendChild(style);
})();
