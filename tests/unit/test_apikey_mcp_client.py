# Copyright (c) 2026 John Carter. All rights reserved.
"""API-key callers get a synthetic client record (#746).

API keys authenticate as ``apikey:<key_id>`` but have no ``CLIENT#`` item;
``HiveStorage.get_client`` now synthesises an owner-bound record so MCP tools
that load the caller's client (``remember``, ``list_tags``, …) work.
"""

from __future__ import annotations

import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock

import pytest
from moto import mock_aws

from tests.unit.test_server import _create_table

TABLE = "hive-unit-server"


@pytest.fixture()
def storage(monkeypatch):
    monkeypatch.setenv("HIVE_TABLE_NAME", TABLE)
    with mock_aws():
        _create_table(TABLE)
        from hive.storage import HiveStorage

        yield HiveStorage(table_name=TABLE, region="us-east-1")


def _user(storage, user_id: str = "u1", *, workspace: bool = True):
    from hive.models import User

    user = User(user_id=user_id, email=f"{user_id}@example.com", display_name=user_id)
    storage.put_user(user)
    if workspace:
        storage.ensure_personal_workspace(user)
    return user


def _api_key(storage, owner: str = "u1", **overrides):
    from hive.models import ApiKey

    raw = "hive_sk_" + secrets.token_hex(16)
    fields = {
        "owner_user_id": owner,
        "name": "bridge",
        "key_hash": hashlib.sha256(raw.encode()).hexdigest(),
        "scope": "memories:read memories:write",
    }
    fields.update(overrides)
    key = ApiKey(**fields)
    storage.put_api_key(key)
    return key, raw


class TestSyntheticApiKeyClient:
    def test_valid_key_yields_owner_bound_client(self, storage):
        _user(storage)
        key, _ = _api_key(storage)
        client = storage.get_client(f"apikey:{key.key_id}")
        assert client is not None
        assert client.client_id == f"apikey:{key.key_id}"
        assert client.client_name == "API key: bridge"
        assert client.owner_user_id == "u1"
        assert client.scope == "memories:read memories:write"
        assert client.workspace_id == storage.get_personal_workspace("u1").workspace_id
        # Never persisted as a CLIENT# item.
        item = storage.table.get_item(Key={"PK": f"CLIENT#apikey:{key.key_id}", "SK": "META"})
        assert "Item" not in item

    def test_owner_without_personal_workspace(self, storage):
        _user(storage, workspace=False)
        key, _ = _api_key(storage)
        client = storage.get_client(f"apikey:{key.key_id}")
        assert client is not None
        assert client.workspace_id is None

    def test_unknown_key_is_none(self, storage):
        assert storage.get_client("apikey:does-not-exist") is None

    def test_revoked_key_is_none(self, storage):
        _user(storage)
        key, _ = _api_key(storage, revoked=True)
        assert storage.get_client(f"apikey:{key.key_id}") is None

    def test_expired_key_is_none(self, storage):
        _user(storage)
        key, _ = _api_key(storage, expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
        assert storage.get_client(f"apikey:{key.key_id}") is None

    def test_regular_clients_unaffected(self, storage):
        from hive.models import OAuthClient

        client = OAuthClient(client_name="Claude Code", owner_user_id="u1")
        storage.put_client(client)
        assert storage.get_client(client.client_id).client_name == "Claude Code"
        assert storage.get_client("missing-client") is None


class TestApiKeyCallerUsesMcpTools:
    @pytest.fixture(autouse=True)
    def _env(self, monkeypatch):
        monkeypatch.setenv("HIVE_JWT_SECRET", os.environ.get("HIVE_JWT_SECRET", "unit-test"))

    def _ctx(self, raw: str) -> MagicMock:
        ctx = MagicMock()
        ctx.request_context.meta = {"Authorization": f"Bearer {raw}"}
        ctx.report_progress = AsyncMock()
        return ctx

    async def test_remember_recall_and_list_tags(self, storage):
        from hive.server import list_tags, recall, remember

        _user(storage)
        _, raw = _api_key(storage)
        ctx = self._ctx(raw)
        result = await remember("bridge/k1", "hello", ["for:someone"], ctx=ctx)
        assert "Stored memory 'bridge/k1'" in result.content[0].text
        memory = storage.get_memory_by_key("bridge/k1")
        assert memory.owner_user_id == "u1"
        assert memory.workspace_id == storage.get_personal_workspace("u1").workspace_id
        recalled = await recall("bridge/k1", ctx=ctx)
        assert recalled.content[0].text == "hello"
        tags = await list_tags(ctx=ctx)
        assert "for:someone" in tags.structured_content["tags"]
