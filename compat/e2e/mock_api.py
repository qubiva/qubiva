"""Fake Qubiva internal API for the runner end-to-end tests.

Serves a discovery config (built with the app's own discovery SQL) and records every
state/error update the runner posts, to /tmp/e2e/api_calls.log.

  MOCK_CLOUD=aws|azure  python3 mock_api.py [--legacy]

--legacy serves an old-style config (single combined query, no per-type queries).
"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

sys.path.insert(0, "/repo")
from app import discovery_query  # noqa: E402

CLOUD = os.environ.get("MOCK_CLOUD", "aws")
TYPES = {
    "aws": ["aws_s3_bucket", "aws_ec2_instance", "aws_iam_role", "aws_table_that_does_not_exist"],
    "azure": ["azure_storage_account", "azure_compute_virtual_machine", "azure_table_that_does_not_exist"],
    "gcp": ["gcp_storage_bucket", "gcp_compute_instance", "gcp_table_that_does_not_exist"],
}[CLOUD]
queries = discovery_query.build_table_queries(CLOUD, TYPES)
# One row that needs no cloud access, so a successful result can be checked end to end
queries.append({"resource_type": "synthetic", "sql": (
    "SELECT 'synthetic' AS resource_type, 'id-1' AS resource_id, 'name-1' AS resource_name, "
    "'us-east-1' AS region, '{}' AS tags, '123' AS account_id")})
CONFIG = {"status": "success", "discovery_config": {
    "discovery_query": discovery_query.build_discovery_query(CLOUD, TYPES),
    "cost_query": discovery_query.build_cost_query(CLOUD),
    **({} if "--legacy" in sys.argv else {"discovery_queries": queries}),
}}
LOG = "/tmp/e2e/api_calls.log"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = json.dumps(CONFIG).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        data = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        with open(LOG, "a") as f:
            f.write(json.dumps({"path": self.path, "body": data}) + "\n")
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"{}")


if __name__ == "__main__":
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    HTTPServer(("127.0.0.1", 8080), Handler).serve_forever()
