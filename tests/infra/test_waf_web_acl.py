# Copyright (c) 2026 John Carter. All rights reserved.
"""
Synth-level assertions on the HiveStack WAF web ACL (#761).

These synthesize the CDK stack in-process, so they need the ``infra``
dependency group (aws-cdk-lib, cdk-nag, constructs) and Node.js for the jsii
runtime. They are skipped wherever CDK isn't installed (the unit and
integration CI jobs) and run in CI's Infra Synth job:

    uv sync --group dev --group infra
    uv run pytest tests/infra -v
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

cdk = pytest.importorskip("aws_cdk")

INFRA_DIR = Path(__file__).resolve().parents[2] / "infra"

# URI-path prefixes exempted from AWSManagedRulesCommonRuleSet by its
# scope-down NOT (OR ...) statement, in template order. /.well-known/ was
# hand-applied to prod for #760 and backfilled into CDK by #761: without it a
# deploy reverts the hot-fix and no-User-Agent MCP clients break again.
EXPECTED_EXEMPT_PREFIXES = ["/mcp", "/oauth/", "/.well-known/"]


def _synth_web_acl(env_name: str) -> dict[str, Any]:
    """Synthesize HiveStack for ``env_name`` and return its single WebACL resource."""
    if str(INFRA_DIR) not in sys.path:
        sys.path.insert(0, str(INFRA_DIR))
    from aws_cdk.assertions import Template
    from stacks.hive_stack import HiveStack

    app = cdk.App(
        context={
            "env": env_name,
            # Skip Docker bundling of the Lambda asset: only the template matters.
            "aws:cdk:bundling-stacks": [],
        }
    )
    # The Lambda asset path is relative to infra/, as it is for `cdk synth`.
    cwd = os.getcwd()
    os.chdir(INFRA_DIR)
    try:
        stack = HiveStack(
            app,
            "HiveStack" if env_name == "prod" else f"HiveStack-{env_name}",
            env_name=env_name,
            hosted_zone_id="ZTESTHOSTEDZONE",
            env=cdk.Environment(account=cdk.Aws.ACCOUNT_ID, region="us-east-1"),
        )
        web_acls = Template.from_stack(stack).find_resources("AWS::WAFv2::WebACL")
    finally:
        os.chdir(cwd)

    assert len(web_acls) == 1, f"expected one WebACL, got {sorted(web_acls)}"
    return next(iter(web_acls.values()))


@pytest.fixture(scope="module", params=["prod", "dev"])
def common_rule_set_exemptions(request) -> list[dict[str, Any]]:
    """The OR-ed statements in AWSManagedRulesCommonRuleSet's scope-down NOT."""
    web_acl = _synth_web_acl(request.param)
    rules = {rule["Name"]: rule for rule in web_acl["Properties"]["Rules"]}
    managed = rules["AWSManagedRulesCommonRuleSet"]["Statement"]["ManagedRuleGroupStatement"]
    assert managed["VendorName"] == "AWS"
    assert managed["Name"] == "AWSManagedRulesCommonRuleSet"
    not_stmt = managed["ScopeDownStatement"]["NotStatement"]["Statement"]
    return not_stmt["OrStatement"]["Statements"]


def test_common_rule_set_exempts_exactly_mcp_oauth_and_well_known(common_rule_set_exemptions):
    prefixes = [s["ByteMatchStatement"]["SearchString"] for s in common_rule_set_exemptions]
    assert prefixes == EXPECTED_EXEMPT_PREFIXES


def test_common_rule_set_exemptions_are_uri_path_prefix_matches(common_rule_set_exemptions):
    for statement in common_rule_set_exemptions:
        assert set(statement) == {"ByteMatchStatement"}
        byte_match = statement["ByteMatchStatement"]
        assert byte_match["FieldToMatch"] == {"UriPath": {}}
        assert byte_match["PositionalConstraint"] == "STARTS_WITH"
        assert byte_match["TextTransformations"] == [{"Priority": 0, "Type": "NONE"}]
