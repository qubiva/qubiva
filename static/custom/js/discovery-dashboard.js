/**
 * Discovery section of the cloud account page: summary tiles, findings, charts and the
 * resource and cost lists. Styles follow the Dashboard (home.css): neutral tiles, only
 * problems coloured, and a plain line in place of any chart or list with nothing to show.
 *
 * Chart.js here is 2.9: options use the v2 names (legend, scales.yAxes).
 * Every value from the API goes in through esc() or .text().
 */

window.dashboardCharts = window.dashboardCharts || {
    costPie: null,
    resourceDonut: null,
    regionBar: null,
    costTrend: null
};

$(document).ready(function () {
    loadDashboard();
    $('#refresh-dashboard-btn').click(function () { loadDashboard(); });
});

function loadDashboard() {
    $('#dashboard-loading').show();
    $('#dashboard-no-data').hide();
    $('#dashboard-content').hide();

    try {
        const projectName = Qubiva.url.projectName();
        const cloudPlatformType = Qubiva.url.cloudPlatform();
        const accountId = Qubiva.url.accountId();

        if (!projectName || !cloudPlatformType || !accountId) {
            $('#dashboard-loading').hide();
            $('#dashboard-no-data').show();
            console.error('Missing path segments:', { projectName, cloudPlatformType, accountId });
            return;
        }

        $.ajax({
            url: `/api/v1/projects/${encodeURIComponent(projectName)}/cloud_accounts/${encodeURIComponent(cloudPlatformType)}/${encodeURIComponent(accountId)}/dashboard`,
            method: 'GET',
            success: renderDashboard,
            error: handleDashboardError
        });
    } catch (e) {
        $('#dashboard-loading').hide();
        $('#dashboard-no-data').show();
        console.error('loadDashboard failed:', e);
    }
}

function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
        return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
}

/* Amounts carry no currency symbol: the billing currency isn't collected, and one account
   is billed in one currency, which the people looking at it know. */
function money(n) {
    return Number(n || 0).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function plural(n, one, many) {
    return n.toLocaleString() + ' ' + (n === 1 ? one : (many || one + 's'));
}

/* Cost is known when the discovery collected it: no note (no cost source) and no error.
   No rows without either is a genuine zero. */
function costKnown(summary) {
    return !summary.cost_status;
}

/* No cost data source for this cloud at all (GCP today): the cost parts are hidden rather
   than saying "not available" for something nobody can fix. */
function hasCostSource(summary) {
    return summary.has_cost_source !== false;
}

function renderDashboard(data) {
    $('#dashboard-loading').hide();
    $('#dashboard-content').show();
    const summary = data.summary || {};
    const costs = hasCostSource(summary);
    $('.disc-cost').toggle(costs);
    $('#dashboard-content .home-tiles').attr('data-count', costs ? '4' : '3');
    populateSummary(summary, data.discovered_at);
    populateNotices(summary, data.insights || {});
    renderCharts(summary, data.chart_data || {});
    populateResourceTable(data.resources || [], summary.type_labels || {});
    populateCostTable(summary);
}

function populateSummary(summary, discoveredAt) {
    const types = Object.keys(summary.by_type || {}).length;
    $('#summary-resources').text((summary.total_resources || 0).toLocaleString());
    const skipped = (summary.skipped_resource_types || []).length;
    const $resLine = $('#summary-resources-line').removeClass('warn muted');
    if (skipped) {
        $resLine.addClass('warn').text(plural(skipped, 'type') + ' couldn’t be scanned');
    } else {
        $resLine.addClass('muted').text('across ' + plural(types, 'type'));
    }

    if (costKnown(summary)) {
        $('#summary-cost').text(money(summary.total_cost));
        $('#summary-cost-line').text(Object.keys(summary.by_service_cost || {}).length
            ? 'across ' + plural(Object.keys(summary.by_service_cost).length, 'service')
            : 'no spend reported');
    } else {
        $('#summary-cost').text('Not available');
        $('#summary-cost-line').text(costReason(summary));
    }

    const t = summary.tagging || {};
    $('#summary-tagging').text((t.tagged || 0).toLocaleString() + ' of ' + (t.total || 0).toLocaleString());

    const when = new Date(discoveredAt);
    $('#summary-date').text(isNaN(when) ? '-' : timeAgo(when));
    $('#summary-date-line').text(isNaN(when) ? '' : when.toLocaleString(undefined,
        { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }));
}

function timeAgo(date) {
    const s = Math.max(0, Math.floor((Date.now() - date) / 1000));
    if (s < 60) return 'just now';
    if (s < 3600) return Math.floor(s / 60) + ' min ago';
    if (s < 86400) return plural(Math.floor(s / 3600), 'hour') + ' ago';
    if (s < 86400 * 30) return plural(Math.floor(s / 86400), 'day') + ' ago';
    return plural(Math.floor(s / 86400 / 30), 'month') + ' ago';
}

/* One row per finding, as on the Dashboard. Resource types that couldn't be scanned open
   with the chevron (as rows do on the project page). No all-clear row: the card is hidden
   when there's nothing to say. */
function populateNotices(summary, insights) {
    const rows = [];
    const skipped = summary.skipped_resource_types || [];
    if (skipped.length) {
        const detail = skipped.map(function (s) {
            const label = (summary.type_labels || {})[s.resource_type] || s.resource_type;
            return '<div class="home-row disc-sub"><div class="main"><div class="title">' + esc(label) +
                ' <span class="disc-type">' + esc(s.resource_type) + '</span></div>' +
                (s.error ? '<div class="sub" title="' + esc(s.error) + '">' + esc(s.error) + '</div>' : '') +
                '</div><div class="side">' + esc(s.reason || '') + '</div></div>';
        }).join('');
        rows.push('<div class="home-row"><i class="ic warn fas fa-exclamation-triangle"></i><div class="main">' +
            '<div class="title">' + esc(plural(skipped.length, 'resource type') + ' couldn’t be scanned') + '</div>' +
            '<div class="sub">The counts and charts don’t include them. A missing permission is the usual cause.</div></div>' +
            '<button type="button" class="pp-expand" aria-expanded="false" aria-label="Show which types" title="Show which types">' +
            '<i class="fas fa-chevron-right"></i></button></div>' +
            '<div class="disc-subs" hidden>' + detail + '</div>');
    }
    const icons = { danger: 'fa-exclamation-circle', warn: 'fa-exclamation-triangle', info: 'fa-chart-line' };
    (insights.notices || []).forEach(function (n) {
        const level = icons[n.level] ? n.level : 'info';
        rows.push('<div class="home-row"><i class="ic ' + level + ' fas ' + icons[level] + '"></i><div class="main">' +
            '<div class="title">' + esc(n.title) + '</div>' + (n.sub ? '<div class="sub">' + esc(n.sub) + '</div>' : '') +
            '</div></div>');
    });

    const $card = $('#disc-notices');
    $('#disc-notices-body').html(rows.join(''));
    $card.prop('hidden', rows.length === 0);
    $card.off('click.disc').on('click.disc', '.pp-expand', function () {
        const open = $(this).attr('aria-expanded') !== 'true';
        $(this).attr('aria-expanded', open ? 'true' : 'false');
        $(this).closest('.home-row').next('.disc-subs').prop('hidden', !open);
    });
}

/* A chart, or a plain line saying why there isn't one. */
function showChart(key, canvasId, emptyId, data, message, build) {
    const has = data && data.labels && data.labels.length && data.datasets && data.datasets.length &&
        (data.datasets[0].data || []).some(function (v) { return Number(v) > 0; });
    const $wrap = $('#' + canvasId).parent();
    if (has) {
        $wrap.show();
        $('#' + emptyId).prop('hidden', true);
        dashboardCharts[key] = build(document.getElementById(canvasId).getContext('2d'), data);
    } else {
        $wrap.hide();
        $('#' + emptyId).html(message).prop('hidden', false);
    }
}

function emptyLine(icon, text) {
    return '<span>' + (icon ? '<i class="fas ' + icon + '"></i>' : '') + esc(text) + '</span>';
}

/* The runner's reason for missing cost data, as a sentence */
function costReason(summary) {
    const r = String(summary.cost_status || '').trim();
    return r ? r.charAt(0).toUpperCase() + r.slice(1) + (/[.!?]$/.test(r) ? '' : '.') : '';
}

function renderCharts(summary, chartData) {
    Object.keys(dashboardCharts).forEach(function (key) {
        if (dashboardCharts[key]) { dashboardCharts[key].destroy(); dashboardCharts[key] = null; }
    });
    const noCost = costKnown(summary)
        ? emptyLine(null, 'No spend reported for this month.')
        : emptyLine(null, 'No cost data for this account.');   // the reason is on the cost tile

    showChart('costPie', 'cost-pie-chart', 'cost-pie-empty', costKnown(summary) ? chartData.cost_pie : null, noCost,
        function (ctx, d) { return pieChart(ctx, 'pie', d, money); });
    showChart('resourceDonut', 'resource-donut-chart', 'resource-donut-empty', chartData.resource_donut,
        emptyLine('fa-cubes', 'The last discovery found no resources.'),
        function (ctx, d) { return pieChart(ctx, 'doughnut', d, function (v) { return v.toLocaleString(); }); });
    showChart('regionBar', 'region-bar-chart', 'region-bar-empty', chartData.region_bar,
        emptyLine('fa-globe', 'The last discovery found no resources.'), barChart);

    let trendMsg;
    if (!costKnown(summary)) trendMsg = noCost;
    else trendMsg = emptyLine('fa-chart-line', 'Shows once two or more discoveries have cost data.');
    showChart('costTrend', 'cost-trend-chart', 'cost-trend-empty', chartData.cost_trend_line, trendMsg, lineChart);
}

function narrow() { return window.matchMedia('(max-width: 575.98px)').matches; }

function pieChart(ctx, type, data, fmt) {
    return new Chart(ctx, {
        type: type,
        data: data,
        options: {
            responsive: true,
            maintainAspectRatio: false,
            legend: {
                position: narrow() ? 'bottom' : 'right',
                labels: {
                    boxWidth: 12, fontSize: 11,
                    // each label with its value, so small slices are still readable
                    generateLabels: function (chart) {
                        const base = Chart.defaults.doughnut.legend.labels.generateLabels(chart);
                        const values = chart.data.datasets[0].data;
                        return base.map(function (l, i) { l.text = l.text + '  ' + fmt(values[i]); return l; });
                    }
                }
            },
            tooltips: {
                callbacks: {
                    label: function (item, d) { return d.labels[item.index] + ': ' + fmt(d.datasets[0].data[item.index]); }
                }
            }
        }
    });
}

function barChart(ctx, data) {
    return new Chart(ctx, {
        type: 'bar',
        data: data,
        options: {
            responsive: true,
            maintainAspectRatio: false,
            legend: { display: false },
            scales: {
                yAxes: [{ ticks: { beginAtZero: true, precision: 0 } }],
                xAxes: [{ gridLines: { display: false }, maxBarThickness: 48 }]
            }
        }
    });
}

function lineChart(ctx, data) {
    return new Chart(ctx, {
        type: 'line',
        data: data,
        options: {
            responsive: true,
            maintainAspectRatio: false,
            legend: { display: false },
            scales: {
                yAxes: [{ ticks: { beginAtZero: true, callback: function (v) { return money(v); } } }],
                xAxes: [{ gridLines: { display: false } }]
            },
            tooltips: { callbacks: { label: function (item) { return money(item.yLabel); } } }
        }
    });
}

/* DataTables, with the download links styled like the rest of the app */
function downloadButtons(columns) {
    const opts = columns ? { columns: columns } : {};
    return {
        dom: { button: { className: 'home-action mr-1' }, container: { className: 'dt-buttons disc-dl' } },
        buttons: [
            { extend: 'csv', text: '<i class="fas fa-download"></i> CSV', exportOptions: opts },
            { extend: 'excel', text: '<i class="fas fa-download"></i> Excel', exportOptions: opts }
        ]
    };
}

function resetTable(id) {
    if ($.fn.DataTable.isDataTable(id)) $(id).DataTable().destroy();
    $(id + ' tbody').empty();
}

function populateResourceTable(resources, typeLabels) {
    resetTable('#resources-table');
    $('#resources-count').text(resources.length ? resources.length.toLocaleString() : '');
    if (!resources.length) {
        $('#resources-table').closest('.table-responsive').hide();
        $('#resources-empty').html(emptyLine('fa-cubes', 'The last discovery found no resources.')).prop('hidden', false);
        return;
    }
    $('#resources-table').closest('.table-responsive').show();
    $('#resources-empty').prop('hidden', true);

    const rows = resources.map(function (r) {
        const tags = Object.entries(r.tags || {});
        const tagHtml = tags.length
            ? tags.map(function (kv) { return '<span class="disc-tag">' + esc(kv[0]) + ': ' + esc(kv[1]) + '</span>'; }).join('')
            : '<span class="home-muted">–</span>';
        return '<tr><td>' + esc(typeLabels[r.resource_type] || r.resource_type) + '</td><td>' + esc(r.resource_name) +
            '</td><td>' + esc(r.region) + '</td><td>' + tagHtml + '</td></tr>';
    });
    $('#resources-table tbody').html(rows.join(''));
    $('#resources-table').DataTable({
        responsive: false,
        pageLength: 25,
        order: [[0, 'asc'], [1, 'asc']],
        dom: '<"disc-tools"Bf>rtip',
        buttons: downloadButtons([0, 1, 2]),
        language: { search: '', searchPlaceholder: 'Search resources' }
    });
}

function populateCostTable(summary) {
    resetTable('#costs-table');
    const byService = summary.by_service_cost || {};
    const services = Object.keys(byService);
    if (!costKnown(summary) || !services.length) {
        // nothing to list: the cost chart above already says why
        $('#costs-table').closest('.card').hide();
        return;
    }
    $('#costs-table').closest('.card').show();
    const total = summary.total_cost || 0;
    $('#costs-table tbody').html(services.map(function (s) {
        const cost = byService[s];
        const pct = total > 0 ? (cost / total * 100).toFixed(1) : '0.0';
        return '<tr><td>' + esc(s) + '</td><td data-order="' + cost + '">' + esc(money(cost)) + '</td><td>' + pct + '%</td></tr>';
    }).join(''));
    $('#costs-table').DataTable({
        responsive: false,
        pageLength: 25,
        order: [[1, 'desc']],
        dom: '<"disc-tools"Bf>rtip',
        buttons: downloadButtons(),
        language: { search: '', searchPlaceholder: 'Search services' }
    });
}

function handleDashboardError(xhr) {
    $('#dashboard-loading').hide();
    if (xhr.status === 404) {
        $('#dashboard-no-data').show();
    } else {
        toastr.error('Failed to load dashboard data. Please try again.', 'Error');
        console.error('Dashboard error:', xhr);
    }
}
