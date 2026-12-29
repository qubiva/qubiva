"""Parsing of stored benchmark (compliance) results, shared by the compliance
dashboard endpoint and the AI tools."""

import json
import os
from typing import Optional


def benchmark_results_file(request_id: str) -> Optional[str]:
    """Path of a benchmark run's results JSON, or None if it has none."""
    base = os.path.join(
        os.environ.get("ARTIFACTS_STORAGE_PATH", "/app/data/artifacts"),
        os.environ.get("ARTIFACTS_PREFIX", "query-results"),
        request_id,
    )
    if not os.path.isdir(base):
        return None
    for name in os.listdir(base):
        if "benchmark_" in name and name.endswith(".json"):
            return os.path.join(base, name)
    return None


def load_benchmark_results(request_id: str) -> Optional[dict]:
    """Aggregated results of a benchmark run, or None if no results file exists."""
    path = benchmark_results_file(request_id)
    if not path:
        return None
    with open(path, "r") as f:
        return aggregate_benchmark_results(json.load(f))


def aggregate_benchmark_results(benchmark_data):
    """
    Parse benchmark JSON and extract actionable failed controls for remediation.
    Returns only ALARM and ERROR status controls with resource details.
    """
    # Validate input
    if not benchmark_data or not isinstance(benchmark_data, dict):
        raise ValueError("Invalid benchmark data: expected a dictionary")

    failed_controls = []
    summary_stats = {
        "alarm": 0,
        "ok": 0,
        "skip": 0,
        "error": 0,
        "info": 0
    }

    # Extract summary from root
    if 'summary' in benchmark_data and 'status' in benchmark_data['summary']:
        summary_stats = benchmark_data['summary']['status']

    # Detect credential/connectivity failure: nothing ran, every control errored
    total_ran = (summary_stats.get('alarm', 0) + summary_stats.get('ok', 0) +
                 summary_stats.get('skip', 0) + summary_stats.get('info', 0))
    if total_ran == 0 and summary_stats.get('error', 0) > 0:
        return {
            'credential_error': True,
            'summary': {
                'alarm': 0, 'ok': 0, 'skip': 0,
                'error': summary_stats.get('error', 0),
                'info': 0, 'total_applicable': 0, 'compliance_score': None
            },
            'benchmark_title': benchmark_data.get('title', 'Compliance Benchmark'),
            'failed_controls': [],
            'total_failed_controls': 0
        }

    # Recursively extract controls from groups
    def extract_controls(node, article_path=""):
        if 'groups' in node and node['groups']:
            for group in node.get('groups', []):
                # Build article/section path
                group_title = group.get('title', '')
                new_path = f"{article_path} > {group_title}" if article_path else group_title
                extract_controls(group, new_path)

        if 'controls' in node and node['controls']:
            for control in node.get('controls', []):
                control_summary = control.get('summary', {})
                alarm_count = control_summary.get('alarm', 0)
                error_count = control_summary.get('error', 0)
                ok_count = control_summary.get('ok', 0)
                skip_count = control_summary.get('skip', 0)

                # Extract service from tags
                service = control.get('tags', {}).get('service', 'Unknown')

                # Get affected resources (both failed and passed)
                affected_resources = []
                if control.get('results'):
                    for result in control.get('results', []):
                        if result.get('status') in ['alarm', 'error']:
                            affected_resources.append({
                                'resource': result.get('resource', 'N/A'),
                                'reason': result.get('reason', 'No reason provided'),
                                'status': result.get('status', 'unknown')
                            })

                # Determine overall status
                if alarm_count > 0 or error_count > 0:
                    status = 'alarm'
                elif ok_count > 0:
                    status = 'ok'
                elif skip_count > 0:
                    status = 'skip'
                else:
                    status = 'info'

                failed_controls.append({
                    'control_id': control.get('control_id', 'N/A'),
                    'title': control.get('title', 'No title'),
                    'description': control.get('description', ''),
                    'service': service,
                    'article': article_path if article_path else 'N/A',
                    'severity': control.get('severity', ''),
                    'alarm_count': alarm_count,
                    'error_count': error_count,
                    'ok_count': ok_count,
                    'skip_count': skip_count,
                    'total_failed': alarm_count + error_count,
                    'status': status,
                    'affected_resources': affected_resources
                })

    # Start extraction from root
    extract_controls(benchmark_data)

    # Score = passed out of what could be evaluated. Errors (a check that could not run) are
    # neither a pass nor a fail, so they are reported on their own, not counted against it.
    # Nothing evaluated: no score (None), not 0%.
    total_applicable = summary_stats['alarm'] + summary_stats['ok']
    compliance_score = round((summary_stats['ok'] / total_applicable * 100), 1) if total_applicable > 0 else None

    return {
        'summary': {
            'alarm': summary_stats['alarm'],
            'ok': summary_stats['ok'],
            'skip': summary_stats['skip'],
            'error': summary_stats['error'],
            'info': summary_stats.get('info', 0),
            'total_applicable': total_applicable,
            'compliance_score': compliance_score
        },
        'benchmark_title': benchmark_data.get('title', 'Compliance Benchmark'),
        'failed_controls': failed_controls,
        'total_failed_controls': len(failed_controls)
    }
