# Copyright (c) 2026 John Carter. All rights reserved.
"""
E2E tests for the deployed OAuth 2.1 authorization server.
"""

from __future__ import annotations

import base64
import hashlib
import os
import secrets
from urllib.parse import urlsplit

import pytest

API_URL = os.environ.get("HIVE_API_URL")
# Public CloudFront URL (custom domain). The WAF web ACL is attached to the
# distribution, so WAF behaviour can only be exercised through this URL, never
# through the raw Lambda Function URL in HIVE_API_URL.
UI_URL = os.environ.get("HIVE_UI_URL", "")

pytestmark = pytest.mark.skipif(
    not API_URL,
    reason="HIVE_API_URL not set — skipping e2e tests",
)


def _pkce_pair():
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    digest = hashlib.sha256(verifier.encode()).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return verifier, challenge


@pytest.mark.asyncio
class TestOAuthE2E:
    async def test_discovery_document(self):
        import httpx

        async with httpx.AsyncClient(base_url=API_URL, timeout=30.0) as http:
            resp = await http.get("/.well-known/oauth-authorization-server")
            assert resp.status_code == 200
            data = resp.json()
            assert "authorization_endpoint" in data
            assert "token_endpoint" in data
            assert "S256" in data["code_challenge_methods_supported"]

    async def test_dcr_and_token_flow(self):
        import httpx

        async with httpx.AsyncClient(
            base_url=API_URL, follow_redirects=False, timeout=30.0
        ) as http:
            # Register
            reg = await http.post(
                "/oauth/register",
                json={"client_name": "E2E Client", "redirect_uris": ["http://localhost/cb"]},
            )
            assert reg.status_code == 201
            client_id = reg.json()["client_id"]

            # Authorize
            verifier, challenge = _pkce_pair()
            auth = await http.get(
                "/oauth/authorize",
                params={
                    "response_type": "code",
                    "client_id": client_id,
                    "redirect_uri": "http://localhost/cb",
                    "code_challenge": challenge,
                    "code_challenge_method": "S256",
                },
            )
            assert auth.status_code == 302
            location = auth.headers.get("location", "")
            if "accounts.google.com" in location:
                pytest.skip(
                    "Google OAuth required — cannot complete token flow in CI without bypass"
                )
            code = location.split("code=")[1].split("&")[0]

            # Exchange
            token = await http.post(
                "/oauth/token",
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": "http://localhost/cb",
                    "client_id": client_id,
                    "code_verifier": verifier,
                },
            )
            assert token.status_code == 200
            assert token.json()["access_token"]


@pytest.mark.asyncio
class TestWellKnownWithoutUserAgentE2E:
    """OAuth discovery through CloudFront + WAF with no User-Agent header (#760, #761).

    MCP clients such as the GitHub Copilot app send no User-Agent. Unless
    /.well-known/ is exempt from AWSManagedRulesCommonRuleSet, the managed
    NoUserAgent_HEADER rule 403s the request and CloudFront's SPA error
    fallback turns it into index.html with status 200, so the client fails
    with "error decoding response body".
    """

    @pytest.mark.parametrize(
        ("path", "required_fields"),
        [
            # RFC 8414 authorization server metadata
            (
                "/.well-known/oauth-authorization-server",
                ("issuer", "authorization_endpoint", "token_endpoint"),
            ),
            # RFC 9728 protected resource metadata, path-inserted for /mcp
            (
                "/.well-known/oauth-protected-resource/mcp",
                ("resource", "authorization_servers"),
            ),
        ],
    )
    async def test_discovery_without_user_agent_returns_json(self, path, required_fields):
        import httpx

        if not UI_URL:
            pytest.skip("HIVE_UI_URL not set — the WAF only fronts the CloudFront URL")
        if urlsplit(UI_URL).hostname in ("localhost", "127.0.0.1"):
            pytest.skip("Local dev stack has no CloudFront/WAF in front of /.well-known")

        async with httpx.AsyncClient(base_url=UI_URL, timeout=30.0) as http:
            # httpx sends "User-Agent: python-httpx/<version>" by default.
            # Deleting the client default leaves the header off the wire.
            del http.headers["User-Agent"]
            resp = await http.get(path)

        assert "user-agent" not in resp.request.headers
        assert resp.status_code == 200, resp.text[:200]
        content_type = resp.headers.get("content-type", "")
        assert content_type.startswith("application/json"), (
            f"{path} without a User-Agent returned {content_type!r} — "
            "likely the SPA fallback for a WAF 403 (NoUserAgent_HEADER)"
        )
        data = resp.json()
        for field in required_fields:
            assert data.get(field), f"{path} is missing {field!r}: {data}"
