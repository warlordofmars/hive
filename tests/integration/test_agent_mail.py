# Copyright (c) 2026 John Carter. All rights reserved.
"""
Integration tests for agent-mail sessions (#756) against DynamoDB Local.

Covers the client binding's ``{name: last check-in}`` map with real
conditional writes (concurrent check-ins, migration of a pre-#756
``agents`` string set), the mail flag picking a client's most recently
checked-in names, ``checkout`` and ``agents(include_gone=...)``.
"""

from __future__ import annotations

import contextlib
import os
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import MagicMock

import pytest

DYNAMO_ENDPOINT = os.environ.get("DYNAMODB_ENDPOINT")

pytestmark = pytest.mark.skipif(
    not DYNAMO_ENDPOINT,
    reason="DYNAMODB_ENDPOINT not set — skipping integration tests",
)

_TABLE = "hive-agent-mail-integration"
_LOCAL = {
    "endpoint_url": DYNAMO_ENDPOINT,
    "aws_access_key_id": "local",
    "aws_secret_access_key": "local",
}


def _create_table() -> None:
    import boto3

    ddb = boto3.client("dynamodb", region_name="us-east-1", **_LOCAL)
    with contextlib.suppress(Exception):
        ddb.delete_table(TableName=_TABLE)
    ddb.create_table(
        TableName=_TABLE,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "GSI1PK", "AttributeType": "S"},
            {"AttributeName": "GSI1SK", "AttributeType": "S"},
            {"AttributeName": "GSI2PK", "AttributeType": "S"},
            {"AttributeName": "GSI2SK", "AttributeType": "S"},
            {"AttributeName": "GSI4PK", "AttributeType": "S"},
            {"AttributeName": "GSI5PK", "AttributeType": "S"},
            {"AttributeName": "GSI5SK", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "KeyIndex",
                "KeySchema": [
                    {"AttributeName": "GSI1PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI1SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
            {
                "IndexName": "TagIndex",
                "KeySchema": [
                    {"AttributeName": "GSI2PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI2SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
            {
                "IndexName": "UserEmailIndex",
                "KeySchema": [{"AttributeName": "GSI4PK", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            },
            {
                "IndexName": "WorkspaceMemberIndex",
                "KeySchema": [
                    {"AttributeName": "GSI5PK", "KeyType": "HASH"},
                    {"AttributeName": "GSI5SK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def _new_storage() -> Any:
    from hive.storage import HiveStorage

    return HiveStorage(table_name=_TABLE, region="us-east-1", **_LOCAL)


@dataclass
class Env:
    storage: Any
    workspace_id: str
    user_id: str

    def connect(self, name: str = "client") -> tuple[str, MagicMock]:
        """Register an OAuth client + token for the user; return ``(client_id, ctx)``."""
        from hive.auth.tokens import issue_jwt
        from hive.models import OAuthClient, Token

        client = OAuthClient(client_name=name, owner_user_id=self.user_id)
        self.storage.put_client(client)
        now = datetime.now(timezone.utc)
        token = Token(
            client_id=client.client_id,
            scope="memories:read memories:write",
            issued_at=now,
            expires_at=now + timedelta(hours=1),
        )
        self.storage.put_token(token)
        ctx = MagicMock()
        ctx.request_context = MagicMock()
        ctx.request_context.meta = {"Authorization": f"Bearer {issue_jwt(token)}"}
        return client.client_id, ctx

    def send(self, key: str, to: str) -> None:
        from hive.models import Memory

        self.storage.put_memory(
            Memory(
                key=key,
                value=f"msg {key}",
                tags=[f"for:{to}", "from:sender"],
                owner_client_id="sender-client",
                owner_user_id=self.user_id,
                workspace_id=self.workspace_id,
            )
        )

    def raw_binding(self, client_id: str) -> dict[str, Any] | None:
        return self.storage.table.get_item(
            Key={"PK": f"CLIENTAGENTS#{client_id}", "SK": "META"}, ConsistentRead=True
        ).get("Item")


@pytest.fixture(scope="module")
def env() -> Iterator[Env]:
    from hive.models import User

    previous = os.environ.get("HIVE_TABLE_NAME")
    _create_table()
    os.environ["HIVE_TABLE_NAME"] = _TABLE
    storage = _new_storage()
    user = User(user_id="mail-user", email="mail-user@example.com", display_name="Mail")
    storage.put_user(user)
    workspace = storage.ensure_personal_workspace(user)
    yield Env(storage, workspace.workspace_id, user.user_id)
    if previous is None:
        os.environ.pop("HIVE_TABLE_NAME", None)
    else:
        os.environ["HIVE_TABLE_NAME"] = previous


@pytest.fixture(autouse=True)
def _fresh_mail_flag_cache() -> Iterator[None]:
    import hive.server as server

    server._MAIL_FLAG_CACHE.clear()
    yield
    server._MAIL_FLAG_CACHE.clear()


@pytest.mark.asyncio
class TestAgentMailSessions:
    async def test_flag_reports_most_recent_of_thirty_names(self, env):
        """#756 acceptance: check-in order differs from alphabetical order and
        the newest name sorts past the first 25."""
        from hive.server import checkin, ping

        _, ctx = env.connect("chats")
        order = [f"chat-{(i * 7 + 3) % 30:02d}" for i in range(30)]
        assert sorted(order).index(order[-1]) >= 25
        for name in order:
            await checkin(name, inboxes=[f"for:{name}", "for:chat"], ctx=ctx)
        env.send("for-newest", to=order[-1])
        result = await ping(ctx=ctx)
        names = [s["agent"] for s in result.meta["hive"]["mail"]]
        assert names == list(reversed(order[-4:]))
        assert f"{order[-1]} has 1 unread" in result.content[1].text

    async def test_expired_records_never_take_a_slot(self, env):
        from hive.server import checkin, ping

        _, ctx = env.connect("expiring")
        older = [f"x{n:02d}" for n in range(25, 30)]
        newer = [f"x{n:02d}" for n in range(25)]
        for name in older + newer:
            await checkin(name, ctx=ctx)
        for name in newer:
            env.storage.table.delete_item(
                Key={"PK": f"AGENTS#{env.workspace_id}", "SK": f"AGENT#{name}"}
            )
        env.send("for-x29", to="x29")
        result = await ping(ctx=ctx)
        assert [s["agent"] for s in result.meta["hive"]["mail"]] == ["x29", "x28", "x27", "x26"]

    async def test_concurrent_checkins_keep_every_name(self, env):
        client_id = "concurrent-client"
        names = [f"c{n}" for n in range(8)]
        # One storage (boto3 resource) per thread, built up front: creating
        # resources from the default session isn't thread-safe.
        storages = [_new_storage() for _ in names]

        def bind(pair: tuple[Any, str]) -> None:
            pair[0].bind_client_agent(client_id, env.workspace_id, pair[1])

        with ThreadPoolExecutor(max_workers=len(names)) as pool:
            list(pool.map(bind, zip(storages, names, strict=True)))
        binding = env.storage.get_client_agents(client_id)
        assert binding is not None
        assert binding[0] == env.workspace_id
        assert sorted(binding[1]) == names
        raw = env.raw_binding(client_id)
        assert raw is not None
        assert int(raw["version"]) == len(names)

    async def test_legacy_binding_migrates_on_checkin(self, env):
        from hive.server import checkin

        client_id, ctx = env.connect("legacy")
        await checkin("old-a", ctx=ctx)
        legacy_at = datetime.now(timezone.utc).isoformat()
        env.storage.table.put_item(
            Item={
                "PK": f"CLIENTAGENTS#{client_id}",
                "SK": "META",
                "workspace_id": env.workspace_id,
                "agents": {"old-a", "old-b"},
                "updated_at": legacy_at,
            }
        )
        assert env.storage.get_client_agents(client_id) == (
            env.workspace_id,
            ["old-a", "old-b"],
        )
        await checkin("fresh", ctx=ctx)
        raw = env.raw_binding(client_id)
        assert raw is not None
        assert "agents" not in raw
        assert raw["checkins"]["old-a"] == raw["checkins"]["old-b"] == legacy_at
        assert env.storage.get_client_agents(client_id) == (
            env.workspace_id,
            ["fresh", "old-a", "old-b"],
        )

    async def test_checkout_round_trip(self, env):
        from fastmcp.exceptions import ToolError

        from hive.server import agents, checkin, checkout, inbox

        client_id, ctx = env.connect("session")
        await checkin("sess-1", inboxes=["for:sess-1", "for:sess-role"], ctx=ctx)
        env.send("role-1", to="sess-role")
        body = (await checkout("sess-1", ctx=ctx)).structured_content
        assert body["agent"] == "sess-1"
        assert body["inboxes"] == ["for:sess-1"]
        record = env.storage.get_agent(env.workspace_id, "sess-1")
        assert record is not None
        assert record.ended_at is not None
        assert record.is_live is False
        assert record.inboxes == ["for:sess-1"]
        binding = env.storage.get_client_agents(client_id)
        assert binding is None or "sess-1" not in binding[1]

        listed = (await agents(ctx=ctx)).structured_content
        assert "sess-1" not in [a["agent"] for a in listed["agents"]]
        assert listed["hidden"] >= 1
        everyone = (await agents(include_gone=True, ctx=ctx)).structured_content
        ended = next(a for a in everyone["agents"] if a["agent"] == "sess-1")
        assert ended["ended_at"] is not None
        assert ended["listening"] == "none"
        assert ended["unread"] == 0

        with pytest.raises(ToolError, match="already checked out"):
            await checkout("sess-1", ctx=ctx)
        with pytest.raises(ToolError, match="hasn't checked in as 'sess-1'"):
            await inbox("sess-1", ctx=ctx)

        # Checking in again starts a new session; the role mail is still unread.
        again = (
            await checkin("sess-1", inboxes=["for:sess-1", "for:sess-role"], ctx=ctx)
        ).structured_content
        assert again["unread"] == 1
        assert again["listening"] == "polling"
        record = env.storage.get_agent(env.workspace_id, "sess-1")
        assert record is not None
        assert record.ended_at is None
        assert record.is_live

    async def test_checkin_with_empty_inboxes_resets_to_own(self, env):
        from hive.server import checkin

        _, ctx = env.connect("reset")
        await checkin("resetter", inboxes=["for:resetter", "for:role"], ctx=ctx)
        body = (await checkin("resetter", inboxes=[], ctx=ctx)).structured_content
        assert body["inboxes"] == ["for:resetter"]
