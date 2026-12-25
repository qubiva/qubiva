"""Discovery dashboard: skipped resource types and cost status from the runner's output."""
from app.discovery_dashboard import DiscoveryDashboard
from app.models import Models


def parse(discovery):
    d = DiscoveryDashboard.__new__(DiscoveryDashboard)
    return d._parse_discovery_data_enhanced(discovery, "req-1", "2026-12-25T00:00:00Z")


def test_skipped_types_and_reasons_are_reported():
    data = parse({
        "resources": {
            "rows": [{"resource_type": "aws_s3_bucket", "resource_id": "b1", "resource_name": "b1",
                      "region": "us-east-1", "tags": "{}", "account_id": "1"}],
            "failed": [
                {"resource_type": "aws_iam_role", "error": "operation error IAM: ListRoles, StatusCode: 403, AccessDenied"},
                {"resource_type": "aws_ec2_instance", "error": "Throttling: Rate exceeded"},
                {"resource_type": "aws_foo", "error": 'relation "aws_foo" does not exist'},
            ],
        },
        "costs": {"rows": [], "error": "operation error Cost Explorer: AccessDeniedException"},
    })
    s = data["summary"]
    assert s["total_resources"] == 1
    reasons = {x["resource_type"]: x["reason"] for x in s["skipped_resource_types"]}
    assert reasons == {"aws_iam_role": "Missing permission", "aws_ec2_instance": "Throttled by the cloud provider",
                       "aws_foo": "Not available in this version"}
    assert s["cost_status"] == "Cost data could not be retrieved: Missing permission"
    # the API response model keeps the new fields
    model = Models.DiscoverySummary(**s)
    assert len(model.skipped_resource_types) == 3 and model.cost_status


def test_clean_discovery_has_no_warnings():
    s = parse({"resources": {"rows": []}, "costs": {"rows": [{"service": "EC2", "total_cost": 3.5}]}})["summary"]
    assert s["skipped_resource_types"] == [] and s["cost_status"] is None and s["total_cost"] == 3.5


def test_cloud_without_cost_source_explains_it():
    s = parse({"resources": {"rows": []}, "costs": {"rows": [], "note": "cost data is not available for this cloud"}})["summary"]
    assert s["cost_status"] == "cost data is not available for this cloud"
