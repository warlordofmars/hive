# Copyright (c) 2026 John Carter. All rights reserved.
"""
Unit tests for the storage layer using moto to mock DynamoDB.
"""

from __future__ import annotations

import os

import boto3
import pytest

# Must set env var before importing storage so TABLE_NAME picks it up
os.environ.setdefault("HIVE_TABLE_NAME", "hive-test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")

from moto import mock_aws

from hive.models import (
    ActivityEvent,
    ApiKey,
    EventType,
    Invite,
    Memory,
    OAuthClient,
    TokenType,
    User,
    UserResponse,
    Workspace,
    WorkspaceMember,
    WorkspaceRole,
)
from hive.storage import HiveStorage


@pytest.fixture()
def storage():
    """Provide a HiveStorage backed by a fresh moto-mocked DynamoDB table."""
    with mock_aws():
        _create_table()
        yield HiveStorage(table_name="hive-test", region="us-east-1")


def _create_table():
    ddb = boto3.client("dynamodb", region_name="us-east-1")
    ddb.create_table(
        TableName="hive-test",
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
            {"AttributeName": "key_hash", "AttributeType": "S"},
            {"AttributeName": "owner_user_id", "AttributeType": "S"},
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
                "KeySchema": [
                    {"AttributeName": "GSI4PK", "KeyType": "HASH"},
                ],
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
            {
                "IndexName": "ApiKeyHashIndex",
                "KeySchema": [
                    {"AttributeName": "key_hash", "KeyType": "HASH"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
            {
                "IndexName": "ApiKeyOwnerIndex",
                "KeySchema": [
                    {"AttributeName": "owner_user_id", "KeyType": "HASH"},
                    {"AttributeName": "PK", "KeyType": "RANGE"},
                ],
                "Projection": {"ProjectionType": "ALL"},
            },
        ],
        BillingMode="PAY_PER_REQUEST",
    )


# ---------------------------------------------------------------------------
# Memory tests
# ---------------------------------------------------------------------------


class TestMemoryStorage:
    def test_put_and_get_by_key(self, storage):
        m = Memory(key="hello", value="world", owner_client_id="c1")
        storage.put_memory(m)
        result = storage.get_memory_by_key("hello")
        assert result is not None
        assert result.value == "world"

    def test_get_nonexistent_key(self, storage):
        assert storage.get_memory_by_key("no-such-key") is None

    def test_get_by_id(self, storage):
        m = Memory(key="k", value="v", owner_client_id="c1")
        storage.put_memory(m)
        result = storage.get_memory_by_id(m.memory_id)
        assert result is not None
        assert result.memory_id == m.memory_id

    def test_delete(self, storage):
        m = Memory(key="to-delete", value="bye", owner_client_id="c1")
        storage.put_memory(m)
        assert storage.delete_memory(m.memory_id)
        assert storage.get_memory_by_key("to-delete") is None

    def test_delete_nonexistent(self, storage):
        assert not storage.delete_memory("fake-id")

    def test_list_by_tag(self, storage):
        m1 = Memory(key="a", value="1", tags=["x", "y"], owner_client_id="c1")
        m2 = Memory(key="b", value="2", tags=["y", "z"], owner_client_id="c1")
        m3 = Memory(key="c", value="3", tags=["z"], owner_client_id="c1")
        for m in [m1, m2, m3]:
            storage.put_memory(m)

        tagged_y, _ = storage.list_memories_by_tag("y")
        keys = {m.key for m in tagged_y}
        assert keys == {"a", "b"}

        tagged_z, _ = storage.list_memories_by_tag("z")
        keys_z = {m.key for m in tagged_z}
        assert keys_z == {"b", "c"}

    def test_list_distinct_tags_returns_sorted_unique(self, storage):
        for m in [
            Memory(
                key="a",
                value="1",
                tags=["zebra", "alpha"],
                owner_client_id="c1",
                owner_user_id="u1",
            ),
            Memory(
                key="b",
                value="2",
                tags=["alpha", "mango"],
                owner_client_id="c1",
                owner_user_id="u1",
            ),
            Memory(key="c", value="3", tags=[], owner_client_id="c1", owner_user_id="u1"),
        ]:
            storage.put_memory(m)

        assert storage.list_distinct_tags("u1") == ["alpha", "mango", "zebra"]

    def test_list_distinct_tags_scoped_to_account(self, storage):
        storage.put_memory(
            Memory(key="a", value="1", tags=["mine"], owner_client_id="c1", owner_user_id="u1")
        )
        storage.put_memory(
            Memory(key="b", value="2", tags=["theirs"], owner_client_id="c2", owner_user_id="u2")
        )

        assert storage.list_distinct_tags("u1") == ["mine"]
        assert storage.list_distinct_tags("u2") == ["theirs"]

    def test_list_distinct_tags_merges_clients_of_same_account(self, storage):
        # Two DCR clients of the same user account share one tag namespace (#666).
        storage.put_memory(
            Memory(key="a", value="1", tags=["from-c1"], owner_client_id="c1", owner_user_id="u1")
        )
        storage.put_memory(
            Memory(key="b", value="2", tags=["from-c2"], owner_client_id="c2", owner_user_id="u1")
        )

        assert storage.list_distinct_tags("u1") == ["from-c1", "from-c2"]

    def test_list_distinct_tags_empty_when_no_memories(self, storage):
        assert storage.list_distinct_tags("u1") == []

    def test_list_distinct_tags_follows_query_pages(self, storage):
        from unittest.mock import patch

        responses = iter(
            [
                {
                    "Items": [{"SK": "TAG#alpha#MEMORY#m1"}],
                    "LastEvaluatedKey": {"PK": "USERTAG#u1", "SK": "TAG#alpha#MEMORY#m1"},
                },
                {"Items": [{"SK": "TAG#beta#MEMORY#m2"}, {"SK": "NOT_A_TAG"}]},
            ]
        )
        with patch.object(storage.table, "query", side_effect=lambda **_kw: next(responses)):
            result = storage.list_distinct_tags("u1")

        assert result == ["alpha", "beta"]

    def test_update_replaces_tags(self, storage):
        m = Memory(key="k", value="v", tags=["old"], owner_client_id="c1")
        storage.put_memory(m)

        m.tags = ["new"]
        storage.put_memory(m)

        old_tagged, _ = storage.list_memories_by_tag("old")
        assert old_tagged == []
        new_tagged, _ = storage.list_memories_by_tag("new")
        assert len(new_tagged) == 1

    def test_upsert_by_key(self, storage):
        m = Memory(key="upsert-key", value="v1", tags=["a"], owner_client_id="c1")
        storage.put_memory(m)

        m2 = storage.get_memory_by_key("upsert-key")
        assert m2 is not None
        m2.value = "v2"
        m2.tags = ["b"]
        storage.put_memory(m2)

        result = storage.get_memory_by_key("upsert-key")
        assert result is not None
        assert result.value == "v2"
        assert result.tags == ["b"]
        assert result.memory_id == m.memory_id  # same item, not a new one

    def test_put_memory_too_large_raises_value_error(self, storage):
        from unittest.mock import patch

        from botocore.exceptions import ClientError

        oversized = Memory(key="big", value="x" * 1000, tags=[], owner_client_id="c1")
        error_response = {
            "Error": {
                "Code": "ValidationException",
                "Message": "Item size has exceeded the maximum allowed size",
            }
        }
        with patch.object(storage.table, "batch_writer") as mock_bw:
            mock_bw.return_value.__enter__.return_value.put_item.side_effect = ClientError(
                error_response, "PutItem"
            )
            with pytest.raises(ValueError, match="too large"):
                storage.put_memory(oversized)

    def test_put_memory_other_client_error_reraises(self, storage):
        from unittest.mock import patch

        from botocore.exceptions import ClientError

        m = Memory(key="err", value="v", tags=[], owner_client_id="c1")
        error_response = {
            "Error": {"Code": "ProvisionedThroughputExceededException", "Message": "slow"}
        }
        with patch.object(storage.table, "batch_writer") as mock_bw:
            mock_bw.return_value.__enter__.return_value.put_item.side_effect = ClientError(
                error_response, "PutItem"
            )
            with pytest.raises(ClientError):
                storage.put_memory(m)

    def test_put_memory_with_matching_version_succeeds(self, storage):
        """expected_version on put_memory matches stored updated_at → write succeeds."""
        from datetime import datetime, timezone

        # Tags are set so the conditional-write branch also rewrites tag items.
        m = Memory(key="ver-ok", value="v1", tags=["t1"], owner_client_id="c1")
        storage.put_memory(m)
        stored = storage.get_memory_by_id(m.memory_id)
        assert stored is not None

        stored.value = "v2"
        stored.tags = ["t1", "t2"]
        stored.updated_at = datetime.now(timezone.utc)  # mimics server.remember()
        storage.put_memory(stored, expected_version=m.version)
        result = storage.get_memory_by_id(m.memory_id)
        assert result.value == "v2"
        assert set(result.tags) == {"t1", "t2"}

    def test_put_memory_with_stale_version_raises(self, storage):
        from datetime import datetime, timedelta, timezone

        from hive.storage import VersionConflict

        m = Memory(key="ver-stale", value="v1", owner_client_id="c1")
        storage.put_memory(m)

        # Someone else writes first, moving the version forward (updated_at bumps).
        m2 = storage.get_memory_by_id(m.memory_id)
        m2.value = "v2"
        m2.updated_at = datetime.now(timezone.utc) + timedelta(seconds=1)
        storage.put_memory(m2)

        # Now a write pinned to the *original* version is rejected.
        m.value = "stale"
        with pytest.raises(VersionConflict) as exc_info:
            storage.put_memory(m, expected_version=m.version)
        assert exc_info.value.current_value == "v2"
        assert exc_info.value.current_version != m.version

    def test_put_memory_with_version_but_no_existing_item_raises(self, storage):
        """Passing expected_version on a brand-new memory is a conflict (there's
        nothing to lock against)."""
        from hive.storage import VersionConflict

        m = Memory(key="ver-missing", value="v1", owner_client_id="c1")
        with pytest.raises(VersionConflict) as exc_info:
            storage.put_memory(m, expected_version="2024-01-01T00:00:00+00:00")
        assert exc_info.value.current_value is None
        assert exc_info.value.current_version is None

    def test_put_memory_conditional_check_failure_surfaces_as_version_conflict(self, storage):
        """If the conditional put race fires after the pre-read, we re-read
        and surface the real current state in VersionConflict."""
        from datetime import datetime, timezone
        from unittest.mock import patch

        from botocore.exceptions import ClientError

        from hive.storage import VersionConflict

        m = Memory(key="ver-race", value="v1", owner_client_id="c1")
        storage.put_memory(m)
        stored = storage.get_memory_by_id(m.memory_id)

        stored.value = "v2"
        stored.updated_at = datetime.now(timezone.utc)

        # Only the conditional META put should fail; version-snapshot writes
        # (SK=VERSION#…) must still succeed so execution reaches the conditional.
        real_put = storage.table.put_item
        error_response = {
            "Error": {"Code": "ConditionalCheckFailedException", "Message": "mismatch"}
        }

        def selective(**kwargs):
            if "ConditionExpression" in kwargs:
                raise ClientError(error_response, "PutItem")
            return real_put(**kwargs)

        with (
            patch.object(storage.table, "put_item", side_effect=selective),
            pytest.raises(VersionConflict),
        ):
            storage.put_memory(stored, expected_version=m.version)

    def test_put_and_get_memory_with_ttl(self, storage):
        from datetime import datetime, timedelta, timezone

        expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
        m = Memory(key="ttl-key", value="ttl-val", owner_client_id="c1", expires_at=expires_at)
        storage.put_memory(m)
        result = storage.get_memory_by_id(m.memory_id)
        assert result is not None
        assert result.expires_at is not None
        assert abs((result.expires_at - expires_at).total_seconds()) < 1

    def test_get_expired_memory_returns_none(self, storage):
        from datetime import datetime, timedelta, timezone

        past = datetime.now(timezone.utc) - timedelta(seconds=1)
        m = Memory(key="expired-key", value="gone", owner_client_id="c1", expires_at=past)
        storage.put_memory(m)
        # DynamoDB TTL is eventually consistent; filter client-side
        result = storage.get_memory_by_id(m.memory_id)
        assert result is None

    def test_get_memory_by_key_expired_returns_none(self, storage):
        from datetime import datetime, timedelta, timezone

        past = datetime.now(timezone.utc) - timedelta(seconds=1)
        m = Memory(key="expired-key2", value="gone", owner_client_id="c1", expires_at=past)
        storage.put_memory(m)
        result = storage.get_memory_by_key("expired-key2")
        assert result is None

    def test_record_recall_increments_count_and_sets_timestamp(self, storage):
        m = Memory(key="recall-k", value="v", owner_client_id="c1")
        storage.put_memory(m)

        first = storage.record_recall("recall-k")
        assert first is not None
        assert first.recall_count == 1
        assert first.last_accessed_at is not None

        second = storage.record_recall("recall-k")
        assert second is not None
        assert second.recall_count == 2
        assert second.last_accessed_at is not None
        assert second.last_accessed_at >= first.last_accessed_at

    def test_record_recall_returns_none_for_missing_key(self, storage):
        assert storage.record_recall("does-not-exist") is None

    def test_record_recall_returns_none_for_expired_memory(self, storage):
        from datetime import datetime, timedelta, timezone

        past = datetime.now(timezone.utc) - timedelta(seconds=1)
        storage.put_memory(
            Memory(key="expired-recall", value="v", owner_client_id="c1", expires_at=past)
        )
        # update_item still runs, but record_recall returns None because the
        # memory is past its TTL (matches get_memory_by_key behaviour).
        assert storage.record_recall("expired-recall") is None

    def test_memory_serialise_ttl_in_dynamo(self):
        from datetime import datetime, timedelta, timezone

        expires_at = datetime.now(timezone.utc) + timedelta(hours=2)
        m = Memory(key="k", value="v", owner_client_id="c1", expires_at=expires_at)
        item = m.to_dynamo_meta()
        assert "expires_at" in item
        assert "ttl" in item
        assert item["ttl"] == int(expires_at.timestamp())

    def test_memory_deserialise_ttl_from_dynamo(self):
        from datetime import datetime, timedelta, timezone

        expires_at = datetime.now(timezone.utc) + timedelta(hours=2)
        m = Memory(key="k", value="v", owner_client_id="c1", expires_at=expires_at)
        item = m.to_dynamo_meta()
        restored = Memory.from_dynamo(item)
        assert restored.expires_at is not None
        assert abs((restored.expires_at - expires_at).total_seconds()) < 1

    def test_memory_is_expired_false_when_no_ttl(self):
        m = Memory(key="k", value="v", owner_client_id="c1")
        assert not m.is_expired

    def test_memory_is_expired_true_when_past(self):
        from datetime import datetime, timedelta, timezone

        past = datetime.now(timezone.utc) - timedelta(seconds=1)
        m = Memory(key="k", value="v", owner_client_id="c1", expires_at=past)
        assert m.is_expired

    def test_put_memory_saves_version_on_update(self, storage):
        """Updating an existing memory should create a version snapshot."""
        m = Memory(key="v-key", value="v1", owner_client_id="c1")
        storage.put_memory(m)
        m.value = "v2"
        storage.put_memory(m)
        versions = storage.list_memory_versions(m.memory_id)
        assert len(versions) == 1
        assert versions[0].value == "v1"

    def test_put_new_memory_does_not_create_version(self, storage):
        """Creating a brand-new memory should NOT create a version snapshot."""
        m = Memory(key="fresh", value="x", owner_client_id="c1")
        storage.put_memory(m)
        assert storage.list_memory_versions(m.memory_id) == []


# ---------------------------------------------------------------------------
# Atomic if-absent creation via key-claim items (#592)
# ---------------------------------------------------------------------------


class TestPutMemoryIfAbsent:
    """put_memory_if_absent arbitrates concurrent same-key creates with a
    conditional write on a KEYCLAIM item — the KeyIndex GSI can't enforce
    uniqueness, and the META item's PK is a fresh surrogate UUID."""

    @staticmethod
    def _claim_item(storage, key):
        resp = storage.table.get_item(Key={"PK": f"KEYCLAIM#{key}", "SK": "META"})
        return resp.get("Item")

    def test_creates_memory_and_claim_when_key_unclaimed(self, storage):
        m = Memory(key="ifa", value="v1", owner_client_id="c1")
        assert storage.put_memory_if_absent(m) is True
        stored = storage.get_memory_by_key("ifa")
        assert stored is not None
        assert stored.value == "v1"
        claim = self._claim_item(storage, "ifa")
        assert claim is not None
        assert claim["memory_id"] == m.memory_id
        # Claims never carry TTL attributes — lifetime is decoupled
        assert "ttl" not in claim
        assert "expires_at" not in claim

    def test_second_call_returns_false_and_does_not_overwrite(self, storage):
        first = Memory(key="ifa-dupe", value="original", owner_client_id="c1")
        assert storage.put_memory_if_absent(first) is True
        second = Memory(key="ifa-dupe", value="usurper", owner_client_id="c2")
        assert storage.put_memory_if_absent(second) is False
        stored = storage.get_memory_by_key("ifa-dupe")
        assert stored.value == "original"
        assert stored.memory_id == first.memory_id
        # The loser's memory was never written
        assert storage.get_memory_by_id(second.memory_id) is None

    def test_claim_write_is_conditional(self, storage):
        """Pin the wire-level contract: the claim put carries
        ``attribute_not_exists(PK)`` so a refactor can't silently drop the
        atomicity (#592). DynamoDB's server-side serialisation of
        conditional writes is what enforces single-create."""
        from unittest.mock import MagicMock

        captured: dict[str, object] = {}
        original = storage.table.put_item

        def _spy(**kwargs: object) -> object:
            if "ConditionExpression" in kwargs and not captured:
                captured.update(kwargs)
            return original(**kwargs)

        storage.table = MagicMock(wraps=storage.table)
        storage.table.put_item.side_effect = _spy

        m = Memory(key="ifa-cond", value="v", owner_client_id="c1")
        assert storage.put_memory_if_absent(m) is True

        assert captured["Item"]["PK"] == "KEYCLAIM#ifa-cond"
        assert captured["Item"]["SK"] == "META"
        expr = captured["ConditionExpression"].get_expression()
        assert expr["operator"] == "attribute_not_exists"
        assert expr["values"][0].name == "PK"

    def test_claim_lifetime_is_decoupled_from_memory_ttl(self, storage):
        """Claims never carry expires_at/ttl — liveness is resolved against
        the memory item at conflict time, so a TTL later added, extended,
        or removed via remember/the API can't strand or free the claim."""
        from datetime import datetime, timedelta, timezone

        expires = datetime.now(timezone.utc) + timedelta(hours=1)
        m = Memory(key="ifa-ttl", value="v", owner_client_id="c1", expires_at=expires)
        assert storage.put_memory_if_absent(m) is True
        claim = self._claim_item(storage, "ifa-ttl")
        assert "expires_at" not in claim
        assert "ttl" not in claim

    def test_expired_claim_is_taken_over(self, storage):
        """A claim whose memory has expired reads as absent everywhere else,
        so the stale-claim reclaim path lets a new create take it over."""
        from datetime import datetime, timedelta, timezone

        past = datetime.now(timezone.utc) - timedelta(hours=1)
        stale = Memory(key="ifa-exp", value="old", owner_client_id="c1", expires_at=past)
        assert storage.put_memory_if_absent(stale) is True
        fresh = Memory(key="ifa-exp", value="new", owner_client_id="c1")
        assert storage.put_memory_if_absent(fresh) is True
        claim = self._claim_item(storage, "ifa-exp")
        assert claim["memory_id"] == fresh.memory_id

    def test_orphaned_claim_past_grace_is_reclaimed(self, storage):
        """A claim with no backing memory older than the grace period is a
        crashed-create orphan — the key self-heals on the next create."""
        from datetime import timedelta

        from hive.storage import _now

        storage.table.put_item(
            Item={
                "PK": "KEYCLAIM#ifa-orphan",
                "SK": "META",
                "key": "ifa-orphan",
                "memory_id": "gone-forever",
                "created_at": (_now() - timedelta(seconds=120)).isoformat(),
            }
        )
        m = Memory(key="ifa-orphan", value="v", owner_client_id="c1")
        assert storage.put_memory_if_absent(m) is True
        assert self._claim_item(storage, "ifa-orphan")["memory_id"] == m.memory_id
        assert storage.get_memory_by_key("ifa-orphan").value == "v"

    def test_orphaned_claim_within_grace_blocks(self, storage):
        """A claim with no backing memory younger than the grace period may
        belong to an in-flight create — it must not be stolen."""
        from datetime import timedelta

        from hive.storage import _now

        storage.table.put_item(
            Item={
                "PK": "KEYCLAIM#ifa-inflight",
                "SK": "META",
                "key": "ifa-inflight",
                "memory_id": "being-written",
                "created_at": (_now() - timedelta(seconds=5)).isoformat(),
            }
        )
        m = Memory(key="ifa-inflight", value="v", owner_client_id="c1")
        assert storage.put_memory_if_absent(m) is False
        assert self._claim_item(storage, "ifa-inflight")["memory_id"] == "being-written"

    def test_orphaned_claim_without_created_at_is_reclaimed(self, storage):
        """A malformed claim missing created_at defaults to epoch age and is
        immediately reclaimable rather than blocking the key forever."""
        storage.table.put_item(
            Item={
                "PK": "KEYCLAIM#ifa-nodate",
                "SK": "META",
                "key": "ifa-nodate",
                "memory_id": "gone",
            }
        )
        m = Memory(key="ifa-nodate", value="v", owner_client_id="c1")
        assert storage.put_memory_if_absent(m) is True

    def test_orphaned_claim_without_memory_id_is_reclaimed(self, storage):
        """A malformed claim missing memory_id degrades to stale (its key
        self-heals) instead of raising KeyError in the reclaim path; the
        conditional delete requires the attribute still absent so a claim
        that changed hands is never cleared."""
        from datetime import timedelta

        from hive.storage import _now

        storage.table.put_item(
            Item={
                "PK": "KEYCLAIM#ifa-noid",
                "SK": "META",
                "key": "ifa-noid",
                "created_at": (_now() - timedelta(seconds=120)).isoformat(),
            }
        )
        m = Memory(key="ifa-noid", value="v", owner_client_id="c1")
        assert storage.put_memory_if_absent(m) is True
        assert self._claim_item(storage, "ifa-noid")["memory_id"] == m.memory_id

    def test_orphaned_claim_with_invalid_created_at_is_reclaimed(self, storage):
        """A claim whose created_at is not parseable ISO-8601 degrades to
        maximally old (reclaimable) instead of crashing the reclaim path and
        leaving the key permanently blocked."""
        storage.table.put_item(
            Item={
                "PK": "KEYCLAIM#ifa-badts",
                "SK": "META",
                "key": "ifa-badts",
                "memory_id": "gone",
                "created_at": "not-a-timestamp",
            }
        )
        m = Memory(key="ifa-badts", value="v", owner_client_id="c1")
        assert storage.put_memory_if_absent(m) is True

    def test_orphaned_claim_with_naive_created_at_is_assumed_utc(self, storage):
        """A timezone-naive created_at is assumed UTC — the aware-vs-naive
        subtraction must never raise, and a recent naive timestamp still
        counts as within the in-flight grace period."""
        from datetime import datetime, timedelta, timezone

        naive_recent = (
            (datetime.now(timezone.utc) - timedelta(seconds=5)).replace(tzinfo=None).isoformat()
        )
        storage.table.put_item(
            Item={
                "PK": "KEYCLAIM#ifa-naive",
                "SK": "META",
                "key": "ifa-naive",
                "memory_id": "being-written",
                "created_at": naive_recent,
            }
        )
        m = Memory(key="ifa-naive", value="v", owner_client_id="c1")
        assert storage.put_memory_if_absent(m) is False

    def test_reclaim_reads_are_strongly_consistent(self, storage):
        """Staleness must never be decided from an eventually-consistent
        replica — a lagging read could miss a just-committed memory and
        clear a live claim."""
        from unittest.mock import MagicMock

        first = Memory(key="ifa-consist", value="v", owner_client_id="c1")
        assert storage.put_memory_if_absent(first) is True

        calls: list[dict[str, object]] = []
        original = storage.table.get_item

        def _spy(**kwargs: object) -> object:
            calls.append(kwargs)
            return original(**kwargs)

        storage.table = MagicMock(wraps=storage.table)
        storage.table.get_item.side_effect = _spy

        rival = Memory(key="ifa-consist", value="x", owner_client_id="c1")
        assert storage.put_memory_if_absent(rival) is False
        reclaim_reads = [
            c for c in calls if str(c["Key"]["PK"]).startswith(("KEYCLAIM#", "MEMORY#"))
        ]
        assert len(reclaim_reads) >= 2
        assert all(c.get("ConsistentRead") is True for c in reclaim_reads)

    def test_reclaim_lost_conditional_delete_returns_false(self, storage):
        """If the stale claim changes hands between the read and the
        conditional delete, the reclaim backs off instead of clearing the
        new owner's claim."""
        from datetime import timedelta
        from unittest.mock import MagicMock

        from botocore.exceptions import ClientError

        from hive.storage import _now

        storage.table.put_item(
            Item={
                "PK": "KEYCLAIM#ifa-handoff",
                "SK": "META",
                "key": "ifa-handoff",
                "memory_id": "gone",
                "created_at": (_now() - timedelta(seconds=120)).isoformat(),
            }
        )
        lost = ClientError(
            error_response={"Error": {"Code": "ConditionalCheckFailedException"}},
            operation_name="DeleteItem",
        )
        storage.table = MagicMock(wraps=storage.table)
        storage.table.delete_item.side_effect = lost
        m = Memory(key="ifa-handoff", value="v", owner_client_id="c1")
        assert storage.put_memory_if_absent(m) is False

    def test_reclaim_unexpected_delete_error_reraises(self, storage):
        from datetime import timedelta
        from unittest.mock import MagicMock

        from botocore.exceptions import ClientError

        from hive.storage import _now

        storage.table.put_item(
            Item={
                "PK": "KEYCLAIM#ifa-delerr",
                "SK": "META",
                "key": "ifa-delerr",
                "memory_id": "gone",
                "created_at": (_now() - timedelta(seconds=120)).isoformat(),
            }
        )
        throttled = ClientError(
            error_response={"Error": {"Code": "ProvisionedThroughputExceededException"}},
            operation_name="DeleteItem",
        )
        storage.table = MagicMock(wraps=storage.table)
        storage.table.delete_item.side_effect = throttled
        m = Memory(key="ifa-delerr", value="v", owner_client_id="c1")
        with pytest.raises(ClientError):
            storage.put_memory_if_absent(m)

    def test_reclaim_vanished_claim_retries_put(self, storage):
        """If the claim disappears between the lost put and the resolution
        read (e.g. a concurrent forget released it), the conditional put is
        retried once and wins."""
        m = Memory(key="ifa-vanished", value="v", owner_client_id="c1")
        assert storage._reclaim_stale_key(m) is True
        assert self._claim_item(storage, "ifa-vanished")["memory_id"] == m.memory_id

    def test_live_ttl_claim_still_blocks(self, storage):
        from datetime import datetime, timedelta, timezone

        future = datetime.now(timezone.utc) + timedelta(hours=1)
        live = Memory(key="ifa-live", value="v", owner_client_id="c1", expires_at=future)
        assert storage.put_memory_if_absent(live) is True
        rival = Memory(key="ifa-live", value="x", owner_client_id="c1")
        assert storage.put_memory_if_absent(rival) is False

    def test_failed_memory_write_rolls_back_claim(self, storage):
        from unittest.mock import patch

        m = Memory(key="ifa-rollback", value="v", owner_client_id="c1")
        with (
            patch.object(storage.__class__, "put_memory", side_effect=ValueError("too big")),
            pytest.raises(ValueError, match="too big"),
        ):
            storage.put_memory_if_absent(m)
        assert self._claim_item(storage, "ifa-rollback") is None
        # The key is not poisoned — a subsequent create succeeds
        retry = Memory(key="ifa-rollback", value="v2", owner_client_id="c1")
        assert storage.put_memory_if_absent(retry) is True

    def test_unexpected_client_error_reraises(self, storage):
        """Only ConditionalCheckFailedException maps to False — anything else
        bubbles up so genuine AWS failures aren't masked as 'exists'."""
        from unittest.mock import MagicMock

        from botocore.exceptions import ClientError

        throttled = ClientError(
            error_response={"Error": {"Code": "ProvisionedThroughputExceededException"}},
            operation_name="PutItem",
        )
        storage.table = MagicMock(wraps=storage.table)
        storage.table.put_item.side_effect = throttled
        m = Memory(key="ifa-throttle", value="v", owner_client_id="c1")
        with pytest.raises(ClientError):
            storage.put_memory_if_absent(m)

    def test_delete_memory_releases_claim(self, storage):
        m = Memory(key="ifa-del", value="v", owner_client_id="c1")
        assert storage.put_memory_if_absent(m) is True
        assert storage.delete_memory(m.memory_id) is True
        assert self._claim_item(storage, "ifa-del") is None
        recreated = Memory(key="ifa-del", value="v2", owner_client_id="c1")
        assert storage.put_memory_if_absent(recreated) is True

    def test_delete_memory_without_claim_is_a_noop_release(self, storage):
        m = Memory(key="ifa-noclaim", value="v", owner_client_id="c1")
        storage.put_memory(m)  # plain create path — no claim written
        assert self._claim_item(storage, "ifa-noclaim") is None
        assert storage.delete_memory(m.memory_id) is True

    def test_delete_of_duplicate_key_memory_preserves_other_claim(self, storage):
        """Claim release is conditional on the owning memory_id: with
        duplicate same-key memories (possible via non-if-absent paths or the
        pre-#592 race), deleting one must not clear the claim that protects
        the other, still-live memory."""
        claimed = Memory(key="ifa-dupe-del", value="claimed", owner_client_id="c1")
        assert storage.put_memory_if_absent(claimed) is True
        # Simulate a duplicate created through a claim-less path
        rogue = Memory(key="ifa-dupe-del", value="rogue", owner_client_id="c1")
        storage.put_memory(rogue)

        assert storage.delete_memory(rogue.memory_id) is True
        # The claim still belongs to the if-absent memory
        assert self._claim_item(storage, "ifa-dupe-del")["memory_id"] == claimed.memory_id

        assert storage.delete_memory(claimed.memory_id) is True
        assert self._claim_item(storage, "ifa-dupe-del") is None

    def test_release_key_claim_failure_does_not_fail_delete(self, storage):
        """Claim cleanup is best-effort: a throttled release must not turn a
        successful memory delete into an error — the surviving claim
        self-heals via the next delete or the grace-based reclaim."""
        from unittest.mock import MagicMock

        from botocore.exceptions import ClientError

        m = Memory(key="ifa-relerr", value="v", owner_client_id="c1")
        assert storage.put_memory_if_absent(m) is True

        throttled = ClientError(
            error_response={"Error": {"Code": "ProvisionedThroughputExceededException"}},
            operation_name="DeleteItem",
        )
        original = storage.table.delete_item

        def _fail_claim_delete(**kwargs: object) -> object:
            if str(kwargs["Key"]["PK"]).startswith("KEYCLAIM#"):
                raise throttled
            return original(**kwargs)

        storage.table = MagicMock(wraps=storage.table)
        storage.table.delete_item.side_effect = _fail_claim_delete

        assert storage.delete_memory(m.memory_id) is True
        assert storage.get_memory_by_key("ifa-relerr") is None

    def test_delete_memories_by_tag_releases_claims(self, storage):
        m = Memory(key="ifa-tagged", value="v", tags=["t592"], owner_client_id="c1")
        assert storage.put_memory_if_absent(m) is True
        assert storage.delete_memories_by_tag("t592", owner_client_id="c1") == 1
        assert self._claim_item(storage, "ifa-tagged") is None
        recreated = Memory(key="ifa-tagged", value="v2", tags=["t592"], owner_client_id="c1")
        assert storage.put_memory_if_absent(recreated) is True


# ---------------------------------------------------------------------------
# Large-memory routing tests (#497)
# ---------------------------------------------------------------------------


class _FakeBlobStore:
    """In-memory stand-in for BlobStore — records put/get/delete."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}
        self.content_types: dict[tuple[str, str], str] = {}

    def put(self, owner, memory_id, body, content_type="text/plain; charset=utf-8"):
        self.objects[(owner, memory_id)] = body
        self.content_types[(owner, memory_id)] = content_type
        return f"s3://fake-bucket/{owner}/{memory_id}"

    def get(self, owner, memory_id):
        return self.objects[(owner, memory_id)]

    def delete(self, owner, memory_id):
        self.objects.pop((owner, memory_id), None)


@pytest.fixture()
def storage_with_blob_store(storage):
    """Storage fixture with a fake BlobStore wired in."""
    fake = _FakeBlobStore()
    storage._blob_store_override = fake
    return storage, fake


class TestLargeMemoryRouting:
    """#497 — oversized text values get offloaded to the blob store."""

    def test_small_text_memory_stays_inline(self, storage_with_blob_store):
        storage, fake = storage_with_blob_store
        m = Memory(key="small", value="hello", owner_client_id="c1")
        storage.put_memory(m)

        # No S3 object — stayed inline in DynamoDB.
        assert fake.objects == {}

        stored = storage.get_memory_by_key("small")
        assert stored is not None
        assert stored.value == "hello"
        assert stored.value_type == "text"
        assert stored.s3_uri is None
        # size_bytes gets set for future quota rollups (#500) even
        # on the inline path.
        assert stored.size_bytes == 5

    def test_large_text_memory_routes_to_s3(self, storage_with_blob_store):
        storage, fake = storage_with_blob_store
        # 500 KB > 100 KB threshold → gets promoted to text-large.
        big_value = "x" * (500 * 1024)
        m = Memory(
            key="big-doc",
            value=big_value,
            owner_client_id="c1",
            owner_user_id="u-1",
        )
        storage.put_memory(m)

        # Exactly one S3 object stored under owner_user_id / memory_id.
        assert list(fake.objects.keys()) == [("u-1", m.memory_id)]
        assert fake.objects[("u-1", m.memory_id)] == big_value.encode("utf-8")

        stored = storage.get_memory_by_key("big-doc")
        assert stored is not None
        assert stored.value_type == "text-large"
        assert stored.s3_uri == f"s3://fake-bucket/u-1/{m.memory_id}"
        assert stored.size_bytes == 500 * 1024
        assert stored.content_type == "text/plain; charset=utf-8"
        # Inline DynamoDB value is empty — authoritative bytes live in S3.
        assert stored.value == ""

    def test_owner_prefix_falls_back_to_client_when_user_missing(self, storage_with_blob_store):
        # Pre-user-migration memories (#482 pending) don't carry
        # owner_user_id. The routing uses owner_client_id so those
        # memories still land in a tenant-scoped prefix.
        storage, fake = storage_with_blob_store
        big_value = "y" * (200 * 1024)
        m = Memory(key="pre-user", value=big_value, owner_client_id="legacy-client")
        storage.put_memory(m)
        assert ("legacy-client", m.memory_id) in fake.objects

    def test_non_text_value_type_skips_the_router(self, storage_with_blob_store):
        # #499's remember_blob path supplies an image/blob with its
        # own s3_uri already set — the transparent-text router must
        # leave those alone.
        storage, fake = storage_with_blob_store
        m = Memory(
            key="img",
            value="",
            value_type="image",
            s3_uri="s3://some/other/path",
            content_type="image/png",
            size_bytes=1234,
            owner_client_id="c1",
        )
        storage.put_memory(m)
        # Router did not upload anything — binary upload is the
        # caller's responsibility for non-text types.
        assert fake.objects == {}

        stored = storage.get_memory_by_key("img")
        assert stored is not None
        assert stored.value_type == "image"
        assert stored.s3_uri == "s3://some/other/path"
        assert stored.content_type == "image/png"
        assert stored.size_bytes == 1234

    def test_value_type_text_with_none_value_skips_upload(self, storage_with_blob_store):
        # Defensive — Pydantic would coerce this to the default
        # empty string, but an explicit None must not crash the
        # router.
        storage, fake = storage_with_blob_store
        m = Memory(key="edge", owner_client_id="c1")
        m.value = None  # bypass pydantic default
        storage.put_memory(m)
        assert fake.objects == {}

    def test_value_exceeding_max_blob_size_raises(self, storage_with_blob_store):
        from hive.blob_store import INLINE_TEXT_THRESHOLD_BYTES, MAX_BLOB_SIZE_BYTES

        storage, _ = storage_with_blob_store
        big_value = "x" * (MAX_BLOB_SIZE_BYTES + 1)
        m = Memory(key="too-big", value=big_value, owner_client_id="c1")
        with pytest.raises(ValueError, match="exceeds the maximum"):
            storage._route_large_value(m)
        # Inline-threshold check must still pass before the size guard triggers.
        assert len(big_value.encode("utf-8")) > INLINE_TEXT_THRESHOLD_BYTES

    def test_blob_store_property_lazy_instantiates_real_blob_store(self, storage, monkeypatch):
        # Covers the lazy-init path (lines 147-151) when no override
        # is injected — the real BlobStore is constructed on first
        # access and cached for subsequent calls.
        monkeypatch.setenv("HIVE_BLOBS_BUCKET", "lazy-init-bucket")
        from hive.blob_store import BlobStore

        first = storage.blob_store
        assert isinstance(first, BlobStore)
        assert storage.blob_store is first  # cached — not re-created

    def test_delete_memory_removes_s3_blob(self, storage_with_blob_store):
        storage, fake = storage_with_blob_store
        big_value = "x" * (200 * 1024)
        m = Memory(key="big", value=big_value, owner_user_id="u1", owner_client_id="c1")
        storage.put_memory(m)
        assert ("u1", m.memory_id) in fake.objects

        storage.delete_memory(m.memory_id)
        assert ("u1", m.memory_id) not in fake.objects

    def test_delete_memory_s3_failure_is_nonfatal(self, storage_with_blob_store):
        storage, fake = storage_with_blob_store
        big_value = "x" * (200 * 1024)
        m = Memory(key="big2", value=big_value, owner_user_id="u1", owner_client_id="c1")
        storage.put_memory(m)

        def _raise(owner, memory_id):
            raise RuntimeError("S3 unavailable")

        fake.delete = _raise
        # Should not raise — DynamoDB item is gone; S3 failure is logged
        assert storage.delete_memory(m.memory_id)
        assert storage.get_memory_by_key("big2") is None

    def test_delete_memories_by_tag_removes_blobs(self, storage_with_blob_store):
        storage, fake = storage_with_blob_store
        big_value = "x" * (200 * 1024)
        m = Memory(
            key="bulk-big",
            value=big_value,
            tags=["bulk"],
            owner_user_id="u1",
            owner_client_id="c1",
        )
        storage.put_memory(m)
        assert ("u1", m.memory_id) in fake.objects

        storage.delete_memories_by_tag("bulk")
        assert ("u1", m.memory_id) not in fake.objects

    def test_update_text_large_memory_re_uploads_new_value(self, storage_with_blob_store):
        # Updating a text-large memory's value re-uploads to S3, overwriting
        # the old blob at the same key.
        storage, fake = storage_with_blob_store
        big_value = "x" * (200 * 1024)
        m = Memory(key="re-upload", value=big_value, owner_user_id="u1", owner_client_id="c1")
        storage.put_memory(m)
        assert ("u1", m.memory_id) in fake.objects
        assert fake.objects[("u1", m.memory_id)] == big_value.encode()

        updated_big = "y" * (200 * 1024)
        m.value = updated_big
        storage.put_memory(m)
        assert fake.objects[("u1", m.memory_id)] == updated_big.encode()

    def test_update_text_large_empty_value_skips_routing(self, storage_with_blob_store):
        # A text-large memory fetched from DynamoDB (value="") goes through
        # put_memory for metadata-only updates (e.g. tag changes). The router
        # must leave it untouched — the blob is already in S3.
        storage, fake = storage_with_blob_store
        big_value = "z" * (200 * 1024)
        m = Memory(
            key="skip-reupload",
            value=big_value,
            tags=["old"],
            owner_user_id="u1",
            owner_client_id="c1",
        )
        storage.put_memory(m)
        initial_calls = dict(fake.objects)

        # Simulate a tag-only update: fetch the memory (value="" in DynamoDB),
        # change tags, then put again. The router must not re-upload the blob.
        fetched = storage.get_memory_by_key("skip-reupload")
        assert fetched.value == ""  # inline value is empty for text-large
        fetched.tags = ["new"]
        storage.put_memory(fetched)
        # The S3 object is unchanged — the router skipped the empty-value memory
        assert fake.objects == initial_calls

    def test_fetch_blob_value_returns_full_text(self, storage_with_blob_store):
        storage, fake = storage_with_blob_store
        big_value = "hello blob " * 10_000
        m = Memory(key="fetch-test", value=big_value, owner_user_id="u1", owner_client_id="c1")
        storage.put_memory(m)
        assert m.value_type == "text-large"

        fetched = storage.fetch_blob_value(m)
        assert fetched == big_value

    def test_fetch_blob_value_propagates_s3_error(self, storage_with_blob_store):
        storage, fake = storage_with_blob_store
        big_value = "x" * (200 * 1024)
        m = Memory(key="fetch-fail", value=big_value, owner_user_id="u1", owner_client_id="c1")
        storage.put_memory(m)

        def _raise(owner, memory_id):
            raise RuntimeError("S3 unavailable")

        fake.get = _raise
        with pytest.raises(RuntimeError, match="S3 unavailable"):
            storage.fetch_blob_value(m)


class TestMemoryVersionStorage:
    def test_list_versions_newest_first(self, storage):

        m = Memory(key="hist", value="v1", owner_client_id="c1")
        storage.put_memory(m)
        # two updates → two version snapshots
        m.value = "v2"
        storage.put_memory(m)
        m.value = "v3"
        storage.put_memory(m)
        versions = storage.list_memory_versions(m.memory_id)
        assert len(versions) == 2
        # newest first (ScanIndexForward=False)
        assert versions[0].value == "v2"
        assert versions[1].value == "v1"

    def test_get_memory_version_found(self, storage):
        m = Memory(key="gv", value="original", owner_client_id="c1")
        storage.put_memory(m)
        m.value = "updated"
        storage.put_memory(m)
        versions = storage.list_memory_versions(m.memory_id)
        assert len(versions) == 1
        fetched = storage.get_memory_version(m.memory_id, versions[0].version_timestamp)
        assert fetched is not None
        assert fetched.value == "original"

    def test_get_memory_version_not_found(self, storage):
        m = Memory(key="missing-v", value="v", owner_client_id="c1")
        storage.put_memory(m)
        result = storage.get_memory_version(m.memory_id, "nonexistent-ts")
        assert result is None

    def test_version_serialise_deserialise(self):
        from hive.models import MemoryVersion

        m = Memory(key="ser", value="old-val", tags=["t1"], owner_client_id="c1")
        v = MemoryVersion.from_memory(m)
        item = v.to_dynamo()
        restored = MemoryVersion.from_dynamo(item)
        assert restored.memory_id == v.memory_id
        assert restored.value == "old-val"
        assert restored.tags == ["t1"]

    def test_version_response_from_version(self):
        from hive.models import MemoryVersion, MemoryVersionResponse

        m = Memory(key="resp", value="v", tags=[], owner_client_id="c1")
        v = MemoryVersion.from_memory(m)
        resp = MemoryVersionResponse.from_version(v)
        assert resp.memory_id == v.memory_id
        assert resp.version_timestamp == v.version_timestamp
        assert resp.value == "v"


# ---------------------------------------------------------------------------
# Client tests
# ---------------------------------------------------------------------------


class TestClientStorage:
    def test_put_and_get(self, storage):
        c = OAuthClient(client_name="Test")
        storage.put_client(c)
        result = storage.get_client(c.client_id)
        assert result is not None
        assert result.client_name == "Test"

    def test_delete(self, storage):
        c = OAuthClient(client_name="Delete Me")
        storage.put_client(c)
        assert storage.delete_client(c.client_id)
        assert storage.get_client(c.client_id) is None

    def test_delete_nonexistent_returns_false(self, storage):
        """Covers storage.py delete_client early-return False when item not found."""
        assert storage.delete_client("no-such-client") is False

    def test_list(self, storage):
        for i in range(3):
            storage.put_client(OAuthClient(client_name=f"App {i}"))
        clients, _ = storage.list_clients()
        assert len(clients) == 3

    def test_list_clients_with_cursor(self, storage):
        """Covers storage.py:220 — list_clients pagination cursor."""
        for i in range(4):
            storage.put_client(OAuthClient(client_name=f"PagApp {i}"))
        page1, cursor1 = storage.list_clients(limit=2)
        assert len(page1) == 2
        assert cursor1 is not None
        page2, cursor2 = storage.list_clients(limit=2, cursor=cursor1)
        assert len(page2) == 2


# ---------------------------------------------------------------------------
# Token tests
# ---------------------------------------------------------------------------


class TestTokenStorage:
    def test_create_and_get(self, storage):
        access, refresh = storage.create_token_pair("c1", "memories:read")
        fetched = storage.get_token(access.jti)
        assert fetched is not None
        assert fetched.client_id == "c1"
        assert fetched.token_type == TokenType.access

    def test_create_access_token_persists_access_only(self, storage):
        # The non-rotating refresh grant (#693) mints a lone access token and
        # leaves the refresh token untouched.
        access = storage.create_access_token("c1", "memories:read")
        assert access.token_type == TokenType.access
        fetched = storage.get_token(access.jti)
        assert fetched is not None
        assert fetched.client_id == "c1"
        assert fetched.scope == "memories:read"
        assert fetched.is_valid

    def test_revoke(self, storage):
        access, _ = storage.create_token_pair("c1", "s")
        storage.revoke_token(access.jti)
        fetched = storage.get_token(access.jti)
        assert fetched is not None
        assert fetched.revoked

    def test_revoke_token_silently_ignores_missing_token(self, storage):
        """revoke_token must not upsert a phantom row when the token is gone."""
        from unittest.mock import patch

        from botocore.exceptions import ClientError

        error = ClientError(
            {"Error": {"Code": "ConditionalCheckFailedException", "Message": ""}},
            "UpdateItem",
        )
        with patch.object(storage.table, "update_item", side_effect=error):
            # Should not raise.
            storage.revoke_token("nonexistent-jti")

    def test_revoke_token_reraises_unexpected_client_error(self, storage):
        """Non-ConditionalCheck ClientErrors must propagate."""
        from unittest.mock import patch

        from botocore.exceptions import ClientError

        error = ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": ""}},
            "UpdateItem",
        )
        with (
            patch.object(storage.table, "update_item", side_effect=error),
            pytest.raises(ClientError),
        ):
            storage.revoke_token("some-jti")


class TestAuthCodeAtomicRedemption:
    """#584 — OAuth authorization codes are single-use (RFC 6749 §10.5).

    `mark_auth_code_used` is the commit point of the redemption
    pipeline; it uses a conditional UpdateItem so concurrent
    redemptions of the same code can't both succeed.
    """

    def _create_code(self, storage) -> str:
        auth_code = storage.create_auth_code(
            client_id="c1",
            redirect_uri="https://app.example.com/cb",
            scope="memories:read",
            code_challenge="challenge",
        )
        return auth_code.code

    def test_first_redemption_flips_used(self, storage):
        from hive.storage import AuthCodeAlreadyUsed

        code = self._create_code(storage)
        storage.mark_auth_code_used(code)

        fetched = storage.get_auth_code(code)
        assert fetched is not None
        assert fetched.used is True

        # Sequential second call raises — the conditional write rejects
        # because `used = true` no longer matches the expected `false`.
        with pytest.raises(AuthCodeAlreadyUsed):
            storage.mark_auth_code_used(code)

    def test_missing_code_raises_already_used(self, storage):
        from hive.storage import AuthCodeAlreadyUsed

        # `attribute_exists(PK)` in the ConditionExpression guards
        # against forged codes — a caller cannot spin up new tokens
        # by passing a code that was never issued.
        with pytest.raises(AuthCodeAlreadyUsed):
            storage.mark_auth_code_used("never-issued-code")

    def test_update_uses_conditional_write_on_unused_state(self, storage):
        """The TOCTOU fix hinges on the conditional write — two
        redemptions that both read `used=False` can't both commit.

        Rather than spawning threads (moto's mock backend isn't a
        reliable concurrency harness), assert the wire-level contract:
        `mark_auth_code_used` issues an `UpdateItem` whose
        `ConditionExpression` requires `used = false` AND the item
        exists. DynamoDB's server-side serialisation of conditional
        writes is what actually enforces single-use; this test pins
        the condition so a future refactor can't silently drop it.
        """
        from unittest.mock import MagicMock

        code = self._create_code(storage)
        captured: dict[str, object] = {}

        original = storage.table.update_item

        def _spy(**kwargs: object) -> object:
            captured.update(kwargs)
            return original(**kwargs)

        storage.table = MagicMock(wraps=storage.table)
        storage.table.update_item.side_effect = _spy

        storage.mark_auth_code_used(code)

        assert "ConditionExpression" in captured
        cond = captured["ConditionExpression"]
        assert "attribute_exists(PK)" in cond
        assert "#u = :f" in cond
        assert captured["ExpressionAttributeNames"] == {"#u": "used"}
        assert captured["ExpressionAttributeValues"] == {":t": True, ":f": False}

    def test_unexpected_client_error_reraises(self, storage):
        """Only ConditionalCheckFailedException is translated to
        AuthCodeAlreadyUsed — every other ClientError bubbles up
        verbatim so accidental swallowing can't mask genuine AWS
        failures."""
        from unittest.mock import patch

        from botocore.exceptions import ClientError

        throttled = ClientError(
            error_response={"Error": {"Code": "ProvisionedThroughputExceededException"}},
            operation_name="UpdateItem",
        )
        with (
            patch.object(storage.table, "update_item", side_effect=throttled),
            pytest.raises(ClientError),
        ):
            storage.mark_auth_code_used("any-code")


class TestClientOwnerAtomicBind:
    """#648 — binding a DCR client to its owner is first-bind-wins and atomic.

    `bind_client_owner` uses a conditional UpdateItem so two concurrent OAuth
    callbacks for the same unowned client can't both win the bind (the
    read-modify-write race that would otherwise defeat first-bind-wins and the
    403 single-user guard).
    """

    def test_first_bind_sets_owner(self, storage):
        client = OAuthClient(client_name="Bind Me")
        storage.put_client(client)
        assert storage.bind_client_owner(client.client_id, "user-1") is True
        assert storage.get_client(client.client_id).owner_user_id == "user-1"

    def test_second_bind_returns_false_and_keeps_owner(self, storage):
        client = OAuthClient(client_name="Bind Once")
        storage.put_client(client)
        assert storage.bind_client_owner(client.client_id, "user-1") is True
        # A racing/later bind for a different user is rejected by the
        # conditional write; the first owner stands.
        assert storage.bind_client_owner(client.client_id, "user-2") is False
        assert storage.get_client(client.client_id).owner_user_id == "user-1"

    def test_bind_missing_client_returns_false(self, storage):
        # attribute_exists(PK) guards against binding a client that was never
        # registered (or was deleted) — no row is created.
        assert storage.bind_client_owner("never-registered", "user-1") is False
        assert storage.get_client("never-registered") is None

    def test_unexpected_client_error_reraises(self, storage):
        """Only ConditionalCheckFailedException maps to False; every other
        ClientError bubbles up so genuine AWS failures aren't swallowed."""
        from unittest.mock import patch

        from botocore.exceptions import ClientError

        throttled = ClientError(
            error_response={"Error": {"Code": "ProvisionedThroughputExceededException"}},
            operation_name="UpdateItem",
        )
        with (
            patch.object(storage.table, "update_item", side_effect=throttled),
            pytest.raises(ClientError),
        ):
            storage.bind_client_owner("any-client", "user-1")


# ---------------------------------------------------------------------------
# Activity log tests
# ---------------------------------------------------------------------------


class TestActivityLog:
    def test_log_and_query(self, storage):
        event = ActivityEvent(
            event_type=EventType.memory_created,
            client_id="c1",
            metadata={"key": "x"},
        )
        storage.log_event(event)

        date_str = event.timestamp.strftime("%Y-%m-%d")
        events = storage.get_events_for_date(date_str)
        assert len(events) == 1
        assert events[0].event_id == event.event_id


class TestAuditLog:
    def test_log_audit_event_sets_ttl_from_retention_env(self, storage):
        from datetime import datetime, timezone

        event = ActivityEvent(
            event_type=EventType.memory_created,
            client_id="c1",
            metadata={"key": "k1"},
            timestamp=datetime(2026, 4, 18, 12, 0, 0, tzinfo=timezone.utc),
        )
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("HIVE_AUDIT_RETENTION_DAYS", "30")
            storage.log_audit_event(event)

        # Re-read the raw item to verify TTL was written.
        date_hour_str = event.timestamp.strftime("%Y-%m-%d#%H")
        resp = storage.table.get_item(
            Key={
                "PK": f"AUDIT#{date_hour_str}",
                "SK": f"{event.timestamp.isoformat()}#{event.event_id}",
            }
        )
        item = resp["Item"]
        assert "ttl" in item
        assert int(item["ttl"]) == int(event.timestamp.timestamp()) + 30 * 86400

    def test_audit_events_separate_from_activity_events(self, storage):
        """Writing to the audit log must not leak into the activity log."""
        event = ActivityEvent(
            event_type=EventType.memory_created,
            client_id="c1",
            metadata={},
        )
        storage.log_audit_event(event)
        # No activity log entry should exist
        assert storage.get_events_for_date(event.timestamp.strftime("%Y-%m-%d")) == []

    def test_get_audit_events_filters_by_client_id_and_event_type(self, storage):
        from datetime import datetime, timezone

        ts = datetime.now(timezone.utc)
        events = [
            ActivityEvent(event_type=EventType.memory_created, client_id="c1", timestamp=ts),
            ActivityEvent(event_type=EventType.memory_deleted, client_id="c1", timestamp=ts),
            ActivityEvent(event_type=EventType.memory_created, client_id="c2", timestamp=ts),
        ]
        for e in events:
            storage.log_audit_event(e)

        dates = [ts.strftime("%Y-%m-%d")]

        all_events = storage.get_audit_events_for_dates(dates)
        assert len(all_events) == 3

        c1_only = storage.get_audit_events_for_dates(dates, client_id="c1")
        assert {e.client_id for e in c1_only} == {"c1"}

        created_only = storage.get_audit_events_for_dates(dates, event_type="memory_created")
        assert {e.event_type.value for e in created_only} == {"memory_created"}

        combined = storage.get_audit_events_for_dates(
            dates, client_id="c1", event_type="memory_created"
        )
        assert len(combined) == 1
        assert combined[0].client_id == "c1"
        assert combined[0].event_type == EventType.memory_created

    def test_get_audit_events_limit_and_sort(self, storage):
        from datetime import datetime, timedelta, timezone

        base = datetime.now(timezone.utc).replace(microsecond=0)
        for i in range(5):
            e = ActivityEvent(
                event_type=EventType.memory_created,
                client_id="c",
                timestamp=base - timedelta(seconds=i),
            )
            storage.log_audit_event(e)

        dates = [base.strftime("%Y-%m-%d")]
        events = storage.get_audit_events_for_dates(dates, limit=3)
        assert len(events) == 3
        # Newest-first
        assert events[0].timestamp > events[1].timestamp > events[2].timestamp

    def test_hour_sharded_pk(self, storage):
        """Events must be written to LOG#{date}#{hour} partitions."""
        event = ActivityEvent(
            event_type=EventType.memory_recalled,
            client_id="c1",
            metadata={},
        )
        storage.log_event(event)

        item = storage.table.get_item(
            Key={
                "PK": f"LOG#{event.timestamp.strftime('%Y-%m-%d#%H')}",
                "SK": f"{event.timestamp.isoformat()}#{event.event_id}",
            }
        ).get("Item")
        assert item is not None
        assert item["event_id"] == event.event_id

    def test_get_events_for_dates(self, storage):
        """get_events_for_dates aggregates across multiple days."""
        from datetime import timedelta

        now = __import__("datetime").datetime.now(__import__("datetime").timezone.utc)
        for days_ago in range(3):
            ts = now - timedelta(days=days_ago)
            storage.log_event(
                ActivityEvent(
                    event_type=EventType.memory_created,
                    client_id="c1",
                    metadata={},
                    timestamp=ts,
                )
            )
        dates = [(now - timedelta(days=i)).strftime("%Y-%m-%d") for i in range(3)]
        events = storage.get_events_for_dates(dates)
        assert len(events) == 3
        # Results are sorted newest-first
        assert events[0].timestamp >= events[-1].timestamp


# ---------------------------------------------------------------------------
# list_all_memories and count helpers
# ---------------------------------------------------------------------------


class TestListAllAndCounts:
    def test_list_all_memories(self, storage):
        storage.put_memory(Memory(key="x", value="1", owner_client_id="c1"))
        storage.put_memory(Memory(key="y", value="2", owner_client_id="c2"))
        all_mems, _ = storage.list_all_memories()
        keys = {m.key for m in all_mems}
        assert {"x", "y"}.issubset(keys)

    def test_list_all_memories_filtered_by_client(self, storage):
        storage.put_memory(Memory(key="a", value="1", owner_client_id="client-a"))
        storage.put_memory(Memory(key="b", value="2", owner_client_id="client-b"))
        mems, _ = storage.list_all_memories(client_id="client-a")
        assert all(m.owner_client_id == "client-a" for m in mems)
        assert any(m.key == "a" for m in mems)

    def test_count_memories(self, storage):
        assert storage.count_memories() == 0
        storage.put_memory(Memory(key="k1", value="v", owner_client_id="c1"))
        storage.put_memory(Memory(key="k2", value="v", owner_client_id="c1"))
        assert storage.count_memories() == 2

    def test_count_clients(self, storage):
        assert storage.count_clients() == 0
        from hive.models import OAuthClient

        storage.put_client(OAuthClient(client_name="A"))
        storage.put_client(OAuthClient(client_name="B"))
        assert storage.count_clients() == 2

    def test_count_users(self, storage):
        assert storage.count_users() == 0
        from hive.models import User

        storage.put_user(User(email="a@x.com", display_name="A"))
        storage.put_user(User(email="b@x.com", display_name="B"))
        assert storage.count_users() == 2

    def test_sum_storage_bytes_empty(self, storage):
        assert storage.sum_storage_bytes() == 0

    def test_sum_storage_bytes_sums_all(self, storage):
        # put_memory calls _route_large_value which sets size_bytes = len(encoded)
        m1 = Memory(key="s1", value="hi", owner_client_id="c1")  # 2 bytes
        m2 = Memory(key="s2", value="bye", owner_client_id="c1")  # 3 bytes
        storage.put_memory(m1)
        storage.put_memory(m2)
        assert storage.sum_storage_bytes() == 5

    def test_sum_storage_bytes_filtered_by_user(self, storage):
        m1 = Memory(key="su1", value="ab", owner_client_id="c1", owner_user_id="user-1")  # 2 bytes
        m2 = Memory(key="su2", value="xyz", owner_client_id="c1", owner_user_id="user-2")  # 3 bytes
        storage.put_memory(m1)
        storage.put_memory(m2)
        assert storage.sum_storage_bytes(owner_user_id="user-1") == 2
        assert storage.sum_storage_bytes() == 5

    def test_sum_storage_bytes_treats_missing_size_bytes_as_zero(self, storage):
        # Insert a legacy item directly (no size_bytes attribute) to simulate pre-migration data.
        storage.table.put_item(
            Item={
                "PK": "MEMORY#legacy-test",
                "SK": "META",
                "memory_id": "legacy-test",
                "owner_client_id": "c1",
                "key": "legacy-key",
                "value": "v",
                "value_type": "text",
                "tags": [],
            }
        )
        assert storage.sum_storage_bytes() == 0

    def test_sum_storage_bytes_paginates(self, storage):
        from unittest.mock import patch

        page1 = {
            "Items": [{"size_bytes": 10}],
            "LastEvaluatedKey": {"PK": "MEMORY#x", "SK": "META"},
        }
        page2 = {"Items": [{"size_bytes": 20}]}
        with patch.object(storage.table, "scan", side_effect=[page1, page2]) as mock_scan:
            total = storage.sum_storage_bytes()
        assert total == 30
        assert mock_scan.call_count == 2


# ---------------------------------------------------------------------------
# Pagination
# ---------------------------------------------------------------------------


class TestPagination:
    def test_list_all_memories_cursor(self, storage):
        for i in range(5):
            storage.put_memory(Memory(key=f"pg-{i}", value="v", owner_client_id="c1"))

        page1, cursor1 = storage.list_all_memories(limit=3)
        assert len(page1) == 3
        assert cursor1 is not None

        page2, cursor2 = storage.list_all_memories(limit=3, cursor=cursor1)
        assert len(page2) == 2
        assert cursor2 is None

        all_keys = {m.key for m in page1 + page2}
        assert all_keys == {f"pg-{i}" for i in range(5)}

    def test_list_memories_by_tag_skips_when_meta_deleted(self, storage):
        """A tag GSI entry whose META was removed mid-flight is skipped, not raised.

        The tag index is updated in a best-effort batch alongside the META, so
        a torn delete (META gone, TAG still present) can surface to the query.
        """
        m = Memory(key="k1", value="v", owner_client_id="c1", tags=["torn"])
        storage.put_memory(m)
        # Delete just the META, leaving the TAG item behind.
        storage.table.delete_item(Key={"PK": f"MEMORY#{m.memory_id}", "SK": "META"})
        result, _ = storage.list_memories_by_tag("torn")
        assert result == []

    def test_list_memories_by_tag_cursor(self, storage):
        for i in range(4):
            storage.put_memory(
                Memory(key=f"tpg-{i}", value="v", tags=["page"], owner_client_id="c1")
            )

        page1, cursor1 = storage.list_memories_by_tag("page", limit=2)
        assert len(page1) == 2
        assert cursor1 is not None

        page2, cursor2 = storage.list_memories_by_tag("page", limit=2, cursor=cursor1)
        assert len(page2) == 2
        assert cursor2 is None

    def test_list_memories_by_tag_owner_user_id_filters_cross_user(self, storage):
        """Cross-user memories sharing a tag must not be returned when owner_user_id is set."""
        from hive.models import OAuthClient

        client_a = OAuthClient(client_name="User-A Client", owner_user_id="user-a")
        client_b = OAuthClient(client_name="User-B Client", owner_user_id="user-b")
        storage.put_client(client_a)
        storage.put_client(client_b)

        storage.put_memory(
            Memory(
                key="a-mem",
                value="user-a value",
                tags=["shared"],
                owner_client_id=client_a.client_id,
                owner_user_id="user-a",
            )
        )
        storage.put_memory(
            Memory(
                key="b-mem",
                value="user-b value",
                tags=["shared"],
                owner_client_id=client_b.client_id,
                owner_user_id="user-b",
            )
        )

        # User A only sees their own memory
        mems_a, _ = storage.list_memories_by_tag("shared", owner_user_id="user-a")
        assert [m.key for m in mems_a] == ["a-mem"]

        # User B only sees their own memory
        mems_b, _ = storage.list_memories_by_tag("shared", owner_user_id="user-b")
        assert [m.key for m in mems_b] == ["b-mem"]

    def test_list_memories_by_tag_owner_user_id_cross_client_within_user(self, storage):
        """Within-user cross-client sharing: both clients of the same user see all memories."""
        from hive.models import OAuthClient

        client_1 = OAuthClient(client_name="User-A Client-1", owner_user_id="user-a")
        client_2 = OAuthClient(client_name="User-A Client-2", owner_user_id="user-a")
        storage.put_client(client_1)
        storage.put_client(client_2)

        storage.put_memory(
            Memory(
                key="from-c1",
                value="v1",
                tags=["work"],
                owner_client_id=client_1.client_id,
                owner_user_id="user-a",
            )
        )
        storage.put_memory(
            Memory(
                key="from-c2",
                value="v2",
                tags=["work"],
                owner_client_id=client_2.client_id,
                owner_user_id="user-a",
            )
        )

        mems, _ = storage.list_memories_by_tag("work", owner_user_id="user-a")
        assert {m.key for m in mems} == {"from-c1", "from-c2"}

    def test_list_memories_by_tag_no_owner_filter_returns_all(self, storage):
        """When owner_user_id is None, all memories matching the tag are returned."""
        storage.put_memory(
            Memory(
                key="xa", value="v", tags=["open"], owner_client_id="c-x", owner_user_id="user-x"
            )
        )
        storage.put_memory(
            Memory(
                key="ya", value="v", tags=["open"], owner_client_id="c-y", owner_user_id="user-y"
            )
        )

        mems, _ = storage.list_memories_by_tag("open")
        assert {m.key for m in mems} == {"xa", "ya"}

    def test_list_memories_by_tag_consistent_path_returns_own_memories(self, storage):
        """owner_user_id uses the USERTAG consistent path and filters cross-user (#568)."""
        storage.put_memory(
            Memory(key="mine", value="v", tags=["greet"], owner_client_id="c1", owner_user_id="u1")
        )
        storage.put_memory(
            Memory(key="other", value="v", tags=["greet"], owner_client_id="c2", owner_user_id="u2")
        )
        mems, cursor = storage.list_memories_by_tag("greet", owner_user_id="u1")
        assert [m.key for m in mems] == ["mine"]
        assert cursor is None  # only one item, no next page

    def test_list_memories_by_tag_consistent_path_write_then_read(self, storage):
        """USERTAG items written by put_memory are immediately visible via consistent read."""
        m = Memory(key="instant", value="v", tags=["now"], owner_client_id="c1", owner_user_id="u1")
        storage.put_memory(m)
        # Should find the memory immediately — no GSI propagation lag
        mems, _ = storage.list_memories_by_tag("now", owner_user_id="u1")
        assert len(mems) == 1
        assert mems[0].key == "instant"

    def test_list_memories_by_tag_consistent_path_deleted_memory_not_returned(self, storage):
        """USERTAG items are cleaned up on delete; deleted memories are not returned."""
        m = Memory(key="gone", value="v", tags=["fade"], owner_client_id="c1", owner_user_id="u1")
        storage.put_memory(m)
        storage.delete_memory(m.memory_id)
        mems, _ = storage.list_memories_by_tag("fade", owner_user_id="u1")
        assert mems == []

    def test_list_memories_by_tag_consistent_path_owner_client_id_filter(self, storage):
        """The strongly-consistent USERTAG path also honours owner_client_id:
        a same-user memory created by a different client is filtered out when
        owner_client_id is supplied (defence-in-depth for #654/GHSA scoping)."""
        storage.put_memory(
            Memory(key="ca", value="v", tags=["dual"], owner_client_id="cA", owner_user_id="u1")
        )
        storage.put_memory(
            Memory(key="cb", value="v", tags=["dual"], owner_client_id="cB", owner_user_id="u1")
        )
        mems, _ = storage.list_memories_by_tag("dual", owner_user_id="u1", owner_client_id="cB")
        assert [m.key for m in mems] == ["cb"]

    def test_list_memories_by_tag_consistent_path_update_replaces_old_tags(self, storage):
        """After a tag update, only the new tags appear via the consistent path."""
        m = Memory(
            key="shift",
            value="v",
            tags=["old-tag"],
            owner_client_id="c1",
            owner_user_id="u1",
        )
        storage.put_memory(m)
        updated = Memory(
            memory_id=m.memory_id,
            key="shift",
            value="v2",
            tags=["new-tag"],
            owner_client_id="c1",
            owner_user_id="u1",
        )
        storage.put_memory(updated)
        # old tag must be gone
        old_mems, _ = storage.list_memories_by_tag("old-tag", owner_user_id="u1")
        assert old_mems == []
        # new tag must be present
        new_mems, _ = storage.list_memories_by_tag("new-tag", owner_user_id="u1")
        assert len(new_mems) == 1 and new_mems[0].key == "shift"

    def test_list_memories_by_tag_no_owner_user_id_still_uses_gsi(self, storage):
        """When owner_user_id is absent, the GSI path is used (no ConsistentRead)."""
        storage.put_memory(Memory(key="gsi-mem", value="v", tags=["probe"], owner_client_id="c1"))
        # Must still return the memory via the GSI path
        mems, _ = storage.list_memories_by_tag("probe")
        assert [m.key for m in mems] == ["gsi-mem"]

    def test_list_memories_by_tag_cursor_routing(self, storage):
        """USERTAG cursor continues on consistent path; GSI cursor falls back to GSI."""
        import base64
        import json
        from unittest.mock import patch

        storage.put_memory(
            Memory(key="paged", value="v", tags=["page"], owner_client_id="c1", owner_user_id="u1")
        )

        # Build a valid USERTAG cursor (PK=USERTAG#...) — should stay on consistent path
        usertag_lek = {"PK": "USERTAG#u1", "SK": "TAG#page#MEMORY#no-such-id"}
        usertag_cursor = base64.urlsafe_b64encode(json.dumps(usertag_lek).encode()).decode()

        # Build a valid GSI cursor (GSI2PK=TAG#...) — should fall to GSI path
        gsi_lek = {
            "PK": "MEMORY#no-such-id",
            "SK": "TAG#page",
            "GSI2PK": "TAG#page",
            "GSI2SK": "no-such-id",
        }
        gsi_cursor = base64.urlsafe_b64encode(json.dumps(gsi_lek).encode()).decode()

        with patch.object(
            storage,
            "_list_memories_by_tag_consistent",
            wraps=storage._list_memories_by_tag_consistent,
        ) as mock_consistent:
            # no cursor + owner_user_id → consistent path (call #1)
            storage.list_memories_by_tag("page", owner_user_id="u1")
            assert mock_consistent.call_count == 1

            # USERTAG cursor + owner_user_id → consistent path continues (call #2)
            storage.list_memories_by_tag("page", owner_user_id="u1", cursor=usertag_cursor)
            assert mock_consistent.call_count == 2

            # GSI cursor + owner_user_id → GSI path, consistent NOT called again
            storage.list_memories_by_tag("page", owner_user_id="u1", cursor=gsi_cursor)
            assert mock_consistent.call_count == 2

    def test_consistent_path_rejects_cursor_for_different_owner(self, storage):
        """A USERTAG cursor whose PK belongs to a different owner must be rejected."""
        import base64
        import json

        storage.put_memory(
            Memory(key="m", value="v", tags=["t"], owner_client_id="c1", owner_user_id="u1")
        )
        forged_lek = {"PK": "USERTAG#u2", "SK": "TAG#t#MEMORY#anything"}
        forged_cursor = base64.urlsafe_b64encode(json.dumps(forged_lek).encode()).decode()

        with pytest.raises(ValueError, match="Invalid pagination cursor"):
            storage.list_memories_by_tag("t", owner_user_id="u1", cursor=forged_cursor)

    def test_consistent_path_rejects_cursor_for_different_tag(self, storage):
        """A USERTAG cursor whose SK targets a different tag must be rejected."""
        import base64
        import json

        storage.put_memory(
            Memory(key="m", value="v", tags=["t"], owner_client_id="c1", owner_user_id="u1")
        )
        forged_lek = {"PK": "USERTAG#u1", "SK": "TAG#other#MEMORY#anything"}
        forged_cursor = base64.urlsafe_b64encode(json.dumps(forged_lek).encode()).decode()

        with pytest.raises(ValueError, match="Invalid pagination cursor"):
            storage.list_memories_by_tag("t", owner_user_id="u1", cursor=forged_cursor)

    def test_consistent_path_skips_memory_when_meta_owner_differs(self, storage):
        """Defence-in-depth: stale USERTAG pointing at a re-owned memory is skipped."""
        # Create a memory owned by u1 with tag "shared"
        m = Memory(key="orig", value="v", tags=["shared"], owner_client_id="c1", owner_user_id="u1")
        storage.put_memory(m)

        # Forge a stale USERTAG row under u2's partition still pointing at u1's memory
        storage.table.put_item(
            Item={
                "PK": "USERTAG#u2",
                "SK": f"TAG#shared#MEMORY#{m.memory_id}",
                "memory_id": m.memory_id,
                "key": "orig",
                "owner_client_id": "c1",
                "owner_user_id": "u2",
            }
        )

        mems, _ = storage.list_memories_by_tag("shared", owner_user_id="u2")
        assert mems == [], "stale USERTAG must be filtered by META owner check"

    def test_gsi_path_skips_memory_when_meta_owner_client_differs(self, storage):
        """Defence-in-depth on the GSI path: a stale TagIndex item whose
        owner_client_id passes the server-side FilterExpression but whose
        hydrated META owner_client_id differs is still skipped by the
        post-hydration owner check (#654/GHSA-h9vh-rpcv-xqrr)."""
        m = Memory(key="orig", value="v", tags=["shared"], owner_client_id="c-real")
        storage.put_memory(m)
        # Forge the TAG item to claim owner_client_id "c-filter" (so it passes
        # the FilterExpression) while the memory's META keeps "c-real".
        storage.table.put_item(
            Item={
                "PK": f"MEMORY#{m.memory_id}",
                "SK": "TAG#shared",
                "memory_id": m.memory_id,
                "key": "orig",
                "owner_client_id": "c-filter",
                "GSI2PK": "TAG#shared",
                "GSI2SK": m.memory_id,
            }
        )
        mems, _ = storage.list_memories_by_tag("shared", owner_client_id="c-filter")
        assert mems == [], "stale TAG item must be rejected by the META owner check"

    def test_put_memory_without_owner_user_id_writes_no_usertag_items(self, storage):
        """Memories without owner_user_id must not write any USERTAG items."""
        import boto3
        from boto3.dynamodb.conditions import Attr as DAttr

        m = Memory(key="anon", value="v", tags=["t"], owner_client_id="c1")
        storage.put_memory(m)

        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.Table("hive-test")
        # Scan for any USERTAG# items referencing this memory_id — there
        # should be none, since the memory had no owner_user_id. A naive
        # query on PK="USERTAG#None" would vacuously pass even if the
        # code wrote items under a real user PK.
        resp = table.scan(
            FilterExpression=DAttr("PK").begins_with("USERTAG#")
            & DAttr("memory_id").eq(m.memory_id),
        )
        assert resp["Count"] == 0

    def test_put_memory_conditional_write_writes_usertag_items(self, storage):
        """expected_version path writes USERTAG items when owner_user_id is set (line 232)."""
        from datetime import datetime, timezone

        m = Memory(
            key="cond-ver",
            value="v1",
            tags=["tag-x"],
            owner_client_id="c1",
            owner_user_id="u-cond",
        )
        storage.put_memory(m)
        stored = storage.get_memory_by_id(m.memory_id)
        assert stored is not None

        stored.value = "v2"
        stored.updated_at = datetime.now(timezone.utc)
        storage.put_memory(stored, expected_version=m.version)

        # USERTAG item must exist for the updated memory
        mems, _ = storage.list_memories_by_tag("tag-x", owner_user_id="u-cond")
        assert len(mems) == 1 and mems[0].value == "v2"

    def test_list_memories_by_tag_gsi_path_filters_cross_user(self, storage):
        """GSI path's in-memory owner_user_id filter drops cross-user memories (line 505).

        We need a cursor to avoid the `decoded_cursor is None` short-circuit that always
        routes to the consistent path.  Use a cursor whose PK sorts *before* any real UUID
        so the GSI scan returns all items; then patch _is_usertag_cursor to return False
        so the routing stays on the GSI path.
        """
        import base64
        import json
        from unittest.mock import patch

        storage.put_memory(
            Memory(
                key="u1-cross2",
                value="v",
                tags=["cross2"],
                owner_client_id="c1",
                owner_user_id="u1",
            )
        )
        storage.put_memory(
            Memory(
                key="u2-cross2",
                value="v",
                tags=["cross2"],
                owner_client_id="c2",
                owner_user_id="u2",
            )
        )

        # Build a GSI cursor pointing before all real UUIDs (min UUID sorts first).
        # The GSI scan from this position returns all items for the tag.
        early_lek = {
            "PK": "MEMORY#00000000-0000-0000-0000-000000000000",
            "SK": "TAG#cross2",
            "GSI2PK": "TAG#cross2",
            "GSI2SK": "00000000-0000-0000-0000-000000000000",
        }
        early_cursor = base64.urlsafe_b64encode(json.dumps(early_lek).encode()).decode()

        # Patch _is_usertag_cursor → False so the GSI path is taken.
        # Without the patch: PK="MEMORY#..." → not a USERTAG cursor → GSI path already
        # (the "USERTAG#" prefix check catches the right shape).  But we patch anyway
        # to be explicit about what branch we're testing.
        with patch("hive.storage._is_usertag_cursor", return_value=False):
            mems, _ = storage.list_memories_by_tag(
                "cross2", owner_user_id="u1", cursor=early_cursor
            )

        assert [m.key for m in mems] == ["u1-cross2"]

    def test_list_memories_by_tag_consistent_skips_missing_meta(self, storage):
        """Consistent path skips USERTAG items whose META was deleted externally (line 543)."""
        import boto3

        m = Memory(
            key="orphan",
            value="v",
            tags=["phantom"],
            owner_client_id="c1",
            owner_user_id="u-orphan",
        )
        storage.put_memory(m)

        # Manually delete the META item to simulate an external tombstone,
        # leaving the USERTAG item intact.
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        table = ddb.Table("hive-test")
        table.delete_item(Key={"PK": f"MEMORY#{m.memory_id}", "SK": "META"})

        mems, _ = storage.list_memories_by_tag("phantom", owner_user_id="u-orphan")
        assert mems == []

    def test_list_memories_by_tag_consistent_filters_workspace(self, storage):
        """Consistent path drops memories whose workspace_id doesn't match (line 545)."""
        from hive.models import OAuthClient

        client = OAuthClient(client_name="ws-client", owner_user_id="u-ws")
        storage.put_client(client)

        storage.put_memory(
            Memory(
                key="ws-a-mem",
                value="v",
                tags=["wsfilter"],
                owner_client_id=client.client_id,
                owner_user_id="u-ws",
                workspace_id="ws-a",
            )
        )
        storage.put_memory(
            Memory(
                key="ws-b-mem",
                value="v",
                tags=["wsfilter"],
                owner_client_id=client.client_id,
                owner_user_id="u-ws",
                workspace_id="ws-b",
            )
        )

        mems, _ = storage.list_memories_by_tag(
            "wsfilter", owner_user_id="u-ws", workspace_id="ws-a"
        )
        assert [m.key for m in mems] == ["ws-a-mem"]

    def test_invalid_cursor_raises(self, storage):
        with pytest.raises(ValueError, match="Invalid pagination cursor"):
            storage.list_all_memories(cursor="not-valid-base64!!!")

    def test_non_dict_cursor_raises(self, storage):
        """A base64 cursor that decodes to a non-dict JSON value (e.g. a list) must raise."""
        import base64
        import json

        non_dict_cursor = base64.urlsafe_b64encode(
            json.dumps(["not", "a", "dict"]).encode()
        ).decode()
        with pytest.raises(ValueError, match="Invalid pagination cursor"):
            storage.list_all_memories(cursor=non_dict_cursor)

        string_cursor = base64.urlsafe_b64encode(json.dumps("just-a-string").encode()).decode()
        with pytest.raises(ValueError, match="Invalid pagination cursor"):
            storage.list_memories_by_tag("t", owner_user_id="u1", cursor=string_cursor)

    def test_list_all_memories_follows_scan_pages(self, storage):
        """Covers the scan-loop continuation path when DynamoDB returns LastEvaluatedKey."""
        from unittest.mock import patch

        mems = [Memory(key=f"paged-{i}", value="v", owner_client_id="c1") for i in range(3)]
        for m in mems:
            storage.put_memory(m)

        fake_lek = {"PK": f"MEMORY#{mems[0].memory_id}", "SK": "META"}
        page1_items = [mems[0].to_dynamo_meta()]
        page2_items = [mems[1].to_dynamo_meta(), mems[2].to_dynamo_meta()]
        responses = iter(
            [
                {"Items": page1_items, "LastEvaluatedKey": fake_lek},
                {"Items": page2_items},
            ]
        )

        with patch.object(storage.table, "scan", side_effect=lambda **_kw: next(responses)):
            result, cursor = storage.list_all_memories(limit=5)

        assert len(result) == 3
        assert cursor is None

    def test_list_clients_follows_scan_pages(self, storage):
        """Covers the scan-loop continuation path in list_clients."""
        from unittest.mock import patch

        from hive.models import OAuthClient

        clients = [OAuthClient(client_name=f"C{i}") for i in range(3)]
        for c in clients:
            storage.put_client(c)

        fake_lek = {"PK": f"CLIENT#{clients[0].client_id}", "SK": "META"}
        page1_items = [clients[0].to_dynamo()]
        page2_items = [clients[1].to_dynamo(), clients[2].to_dynamo()]
        responses = iter(
            [
                {"Items": page1_items, "LastEvaluatedKey": fake_lek},
                {"Items": page2_items},
            ]
        )

        with patch.object(storage.table, "scan", side_effect=lambda **_kw: next(responses)):
            result, cursor = storage.list_clients(limit=5)

        assert len(result) == 3
        assert cursor is None

    def test_activity_limit_respected(self, storage):
        from datetime import date

        from hive.models import ActivityEvent, EventType

        today = date.today().isoformat()
        for _i in range(10):
            storage.log_event(
                ActivityEvent(event_type=EventType.memory_recalled, client_id="c1", metadata={})
            )
        events = storage.get_events_for_dates([today], limit=5)
        assert len(events) <= 5


# ---------------------------------------------------------------------------
# Pending auth tests
# ---------------------------------------------------------------------------


class TestPendingAuthStorage:
    def test_create_and_get(self, storage):
        pending = storage.create_pending_auth(
            client_id="c1",
            redirect_uri="https://app.example.com/cb",
            scope="memories:read",
            code_challenge="abc123",
            code_challenge_method="S256",
            original_state="xyz",
        )
        assert pending.state
        fetched = storage.get_pending_auth(pending.state)
        assert fetched is not None
        assert fetched.client_id == "c1"
        assert fetched.scope == "memories:read"
        assert fetched.original_state == "xyz"

    def test_get_nonexistent_returns_none(self, storage):
        assert storage.get_pending_auth("no-such-state") is None

    def test_delete_pending_auth(self, storage):
        pending = storage.create_pending_auth(
            client_id="c1",
            redirect_uri="https://app.example.com/cb",
            scope="memories:read",
            code_challenge="abc",
            code_challenge_method="S256",
            original_state="",
        )
        storage.delete_pending_auth(pending.state)
        assert storage.get_pending_auth(pending.state) is None


# ---------------------------------------------------------------------------
# User storage
# ---------------------------------------------------------------------------


class TestUserStorage:
    def _user(self, email: str = "alice@example.com", role: str = "user") -> User:
        return User(email=email, display_name="Alice", role=role)

    def test_put_and_get_by_id(self, storage):
        u = self._user()
        storage.put_user(u)
        fetched = storage.get_user_by_id(u.user_id)
        assert fetched is not None
        assert fetched.email == u.email
        assert fetched.role == u.role

    def test_get_nonexistent_by_id_returns_none(self, storage):
        assert storage.get_user_by_id("no-such-id") is None

    def test_get_by_email(self, storage):
        u = self._user(email="bob@example.com")
        storage.put_user(u)
        fetched = storage.get_user_by_email("bob@example.com")
        assert fetched is not None
        assert fetched.user_id == u.user_id

    def test_get_nonexistent_by_email_returns_none(self, storage):
        assert storage.get_user_by_email("nobody@example.com") is None

    def test_delete(self, storage):
        u = self._user()
        storage.put_user(u)
        assert storage.delete_user(u.user_id) is True
        assert storage.get_user_by_id(u.user_id) is None

    def test_delete_nonexistent_returns_false(self, storage):
        assert storage.delete_user("no-such-id") is False

    def test_update_user_role(self, storage):
        u = self._user()
        u.role = "user"
        storage.put_user(u)
        assert storage.update_user_role(u.user_id, "admin") is True
        assert storage.get_user_by_id(u.user_id).role == "admin"

    def test_update_user_role_nonexistent_returns_false(self, storage):
        assert storage.update_user_role("no-such-id", "admin") is False

    def test_update_user_limits_sets_both_fields(self, storage):
        u = self._user()
        storage.put_user(u)
        assert storage.update_user_limits(u.user_id, 100, 5 * 1024 * 1024) is True
        fetched = storage.get_user_by_id(u.user_id)
        assert fetched.memory_limit == 100
        assert fetched.storage_bytes_limit == 5 * 1024 * 1024

    def test_update_user_limits_clears_fields_when_none(self, storage):
        u = User(
            email="limtest@example.com", display_name="L", memory_limit=50, storage_bytes_limit=999
        )
        storage.put_user(u)
        assert storage.update_user_limits(u.user_id, None, None) is True
        fetched = storage.get_user_by_id(u.user_id)
        assert fetched.memory_limit is None
        assert fetched.storage_bytes_limit is None

    def test_update_user_limits_nonexistent_returns_false(self, storage):
        assert storage.update_user_limits("no-such-id", 100, None) is False

    def test_update_user_limits_conditional_check_failure_returns_false(self, storage):
        from unittest.mock import patch

        from botocore.exceptions import ClientError

        u = self._user()
        storage.put_user(u)
        error = ClientError(
            {"Error": {"Code": "ConditionalCheckFailedException", "Message": ""}}, "UpdateItem"
        )
        with patch.object(storage.table, "update_item", side_effect=error):
            assert storage.update_user_limits(u.user_id, 50, None) is False

    def test_update_user_limits_unexpected_client_error_propagates(self, storage):
        from unittest.mock import patch

        from botocore.exceptions import ClientError

        u = self._user()
        storage.put_user(u)
        error = ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": ""}},
            "UpdateItem",
        )
        with (
            patch.object(storage.table, "update_item", side_effect=error),
            pytest.raises(ClientError),
        ):
            storage.update_user_limits(u.user_id, 50, None)

    def test_list_users(self, storage):
        storage.put_user(self._user("a@example.com"))
        storage.put_user(self._user("b@example.com"))
        users, cursor = storage.list_users()
        emails = {u.email for u in users}
        assert {"a@example.com", "b@example.com"}.issubset(emails)
        assert cursor is None

    def test_list_users_pagination(self, storage):
        for i in range(5):
            storage.put_user(self._user(f"user{i}@example.com"))
        page1, cursor1 = storage.list_users(limit=3)
        assert len(page1) == 3
        assert cursor1 is not None
        page2, cursor2 = storage.list_users(limit=3, cursor=cursor1)
        assert len(page2) == 2
        assert cursor2 is None

    def test_list_users_follows_scan_pages(self, storage):
        """Covers the scan-loop continuation path in list_users."""
        from unittest.mock import patch

        users = [User(email=f"u{i}@example.com", display_name=f"U{i}") for i in range(3)]
        for u in users:
            storage.put_user(u)

        fake_lek = {"PK": f"USER#{users[0].user_id}", "SK": "META"}
        page1_items = [users[0].to_dynamo()]
        page2_items = [users[1].to_dynamo(), users[2].to_dynamo()]
        responses = iter(
            [
                {"Items": page1_items, "LastEvaluatedKey": fake_lek},
                {"Items": page2_items},
            ]
        )

        with patch.object(storage.table, "scan", side_effect=lambda **_kw: next(responses)):
            result, cursor = storage.list_users(limit=5)

        assert len(result) == 3
        assert cursor is None

    def test_user_response_from_user(self):
        u = User(email="x@example.com", display_name="X", role="admin")
        resp = UserResponse.from_user(u)
        assert resp.user_id == u.user_id
        assert resp.email == u.email
        assert resp.display_name == u.display_name
        assert resp.role == "admin"


# ---------------------------------------------------------------------------
# MgmtPendingState storage
# ---------------------------------------------------------------------------


class TestMgmtPendingStateStorage:
    def test_create_and_get(self, storage):
        pending = storage.create_mgmt_pending_state()
        assert pending.state
        fetched = storage.get_mgmt_pending_state(pending.state)
        assert fetched is not None
        assert fetched.state == pending.state

    def test_get_nonexistent_returns_none(self, storage):
        assert storage.get_mgmt_pending_state("no-such-state") is None

    def test_delete(self, storage):
        pending = storage.create_mgmt_pending_state()
        storage.delete_mgmt_pending_state(pending.state)
        assert storage.get_mgmt_pending_state(pending.state) is None


# ---------------------------------------------------------------------------
# owner_user_id filtering
# ---------------------------------------------------------------------------


class TestOwnerUserIdFiltering:
    def test_list_all_memories_filtered_by_user(self, storage):
        storage.put_memory(Memory(key="a", value="1", owner_client_id="c1", owner_user_id="user-1"))
        storage.put_memory(Memory(key="b", value="2", owner_client_id="c2", owner_user_id="user-2"))
        mems, _ = storage.list_all_memories(owner_user_id="user-1")
        assert len(mems) == 1
        assert mems[0].key == "a"

    def test_list_clients_filtered_by_user(self, storage):
        storage.put_client(OAuthClient(client_name="A", owner_user_id="user-1"))
        storage.put_client(OAuthClient(client_name="B", owner_user_id="user-2"))
        clients, _ = storage.list_clients(owner_user_id="user-1")
        assert len(clients) == 1
        assert clients[0].client_name == "A"

    def test_count_memories_filtered_by_user(self, storage):
        storage.put_memory(Memory(key="x", value="v", owner_client_id="c1", owner_user_id="user-1"))
        storage.put_memory(Memory(key="y", value="v", owner_client_id="c1", owner_user_id="user-2"))
        assert storage.count_memories(owner_user_id="user-1") == 1
        assert storage.count_memories() == 2

    def test_count_clients_filtered_by_user(self, storage):
        storage.put_client(OAuthClient(client_name="C1", owner_user_id="user-1"))
        storage.put_client(OAuthClient(client_name="C2", owner_user_id="user-2"))
        assert storage.count_clients(owner_user_id="user-1") == 1
        assert storage.count_clients() == 2


# ---------------------------------------------------------------------------
# hydrate_memory_ids
# ---------------------------------------------------------------------------


class TestHydrateMemoryIds:
    def test_returns_memory_and_score_pairs(self, storage):
        m = Memory(key="h1", value="v1", owner_client_id="c1")
        storage.put_memory(m)
        pairs = [(m.memory_id, 0.95)]
        result = storage.hydrate_memory_ids(pairs)
        assert len(result) == 1
        mem, score = result[0]
        assert mem.key == "h1"
        assert score == 0.95

    def test_skips_missing_memory_ids(self, storage):
        m = Memory(key="h2", value="v2", owner_client_id="c1")
        storage.put_memory(m)
        pairs = [("nonexistent-id", 0.8), (m.memory_id, 0.7)]
        result = storage.hydrate_memory_ids(pairs)
        assert len(result) == 1
        assert result[0][1] == 0.7

    def test_returns_empty_for_empty_input(self, storage):
        assert storage.hydrate_memory_ids([]) == []

    def test_preserves_order(self, storage):
        m1 = Memory(key="ord-a", value="v", owner_client_id="c")
        m2 = Memory(key="ord-b", value="v", owner_client_id="c")
        storage.put_memory(m1)
        storage.put_memory(m2)
        pairs = [(m1.memory_id, 0.9), (m2.memory_id, 0.5)]
        result = storage.hydrate_memory_ids(pairs)
        assert result[0][0].key == "ord-a"
        assert result[1][0].key == "ord-b"


# ---------------------------------------------------------------------------
# API Key storage
# ---------------------------------------------------------------------------


@pytest.fixture()
def storage_no_apikey_index():
    """HiveStorage on a table without the API key GSIs — legacy-schema table.

    Exercises the graceful-degradation paths of get_api_key_by_hash
    (ApiKeyHashIndex) and list_api_keys_for_user (ApiKeyOwnerIndex): the
    GSI query fails with a real ValidationException and the lookup must
    fall back to the legacy full-table scan.
    """
    with mock_aws():
        ddb = boto3.client("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName="hive-test-noidx",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield HiveStorage(table_name="hive-test-noidx", region="us-east-1")


class TestApiKeyStorage:
    def _key(self, owner_user_id: str = "u1", name: str = "test") -> ApiKey:
        return ApiKey(owner_user_id=owner_user_id, name=name, key_hash="hash-" + name)

    def test_put_and_get_by_id(self, storage):
        k = self._key()
        storage.put_api_key(k)
        fetched = storage.get_api_key_by_id(k.key_id)
        assert fetched is not None
        assert fetched.key_id == k.key_id
        assert fetched.name == "test"

    def test_get_by_id_not_found(self, storage):
        assert storage.get_api_key_by_id("no-such-key") is None

    def test_get_by_hash(self, storage):
        k = self._key()
        storage.put_api_key(k)
        found = storage.get_api_key_by_hash("hash-test")
        assert found is not None
        assert found.key_id == k.key_id

    def test_get_by_hash_not_found(self, storage):
        assert storage.get_api_key_by_hash("nonexistent-hash") is None

    def test_get_by_hash_queries_gsi_not_scan(self, storage):
        """The lookup must hit ApiKeyHashIndex — never scan when the GSI works."""
        from unittest.mock import patch

        k = self._key()
        storage.put_api_key(k)
        with patch.object(storage.table, "scan") as mock_scan:
            found = storage.get_api_key_by_hash("hash-test")
        assert found is not None
        assert found.key_id == k.key_id
        mock_scan.assert_not_called()

    def test_get_by_hash_ignores_non_apikey_items_in_index(self, storage):
        """A foreign item carrying key_hash (invariant breach) is treated as a miss."""
        storage.table.put_item(Item={"PK": "OTHER#rogue", "SK": "META", "key_hash": "hash-rogue"})
        assert storage.get_api_key_by_hash("hash-rogue") is None

    def test_get_by_hash_paginates_past_foreign_items(self, storage):
        """A real key sharing the partition with a foreign item is still found.

        Limit=1 + FilterExpression means the first page can come back empty
        (DynamoDB applies Limit before the filter); the pagination loop must
        keep going until it reaches the genuine API key item.
        """
        storage.table.put_item(Item={"PK": "OTHER#rogue", "SK": "META", "key_hash": "hash-mixed"})
        k = ApiKey(owner_user_id="u1", name="mixed", key_hash="hash-mixed")
        storage.put_api_key(k)
        found = storage.get_api_key_by_hash("hash-mixed")
        assert found is not None
        assert found.key_id == k.key_id

    def test_get_by_hash_follows_last_evaluated_key(self, storage):
        """An empty-but-truncated page (Limit applied before the filter) keeps paging."""
        from unittest.mock import patch

        k = self._key("u1", "paged")
        pages = [
            {"Items": [], "LastEvaluatedKey": {"key_hash": "hash-paged"}},
            {"Items": [k.to_dynamo()]},
        ]
        with patch.object(storage.table, "query", side_effect=pages) as mock_query:
            found = storage.get_api_key_by_hash("hash-paged")
        assert found is not None
        assert found.key_id == k.key_id
        assert mock_query.call_count == 2
        assert mock_query.call_args_list[1].kwargs["ExclusiveStartKey"] == {
            "key_hash": "hash-paged"
        }

    def test_get_by_hash_falls_back_when_index_missing(self, storage_no_apikey_index):
        """A table without the GSI (legacy schema / backfilling) still resolves keys."""
        k = self._key()
        storage_no_apikey_index.put_api_key(k)
        found = storage_no_apikey_index.get_api_key_by_hash("hash-test")
        assert found is not None
        assert found.key_id == k.key_id

    def test_get_by_hash_fallback_not_found(self, storage_no_apikey_index):
        assert storage_no_apikey_index.get_api_key_by_hash("nonexistent-hash") is None

    def test_get_by_hash_falls_back_on_resource_not_found(self, storage):
        """ResourceNotFoundException from the GSI query also triggers the scan."""
        from unittest.mock import patch

        from botocore.exceptions import ClientError

        k = self._key()
        storage.put_api_key(k)
        with patch.object(
            storage.table,
            "query",
            side_effect=ClientError(
                {"Error": {"Code": "ResourceNotFoundException", "Message": "no index"}},
                "Query",
            ),
        ):
            found = storage.get_api_key_by_hash("hash-test")
        assert found is not None
        assert found.key_id == k.key_id

    def test_scan_fallback_follows_last_evaluated_key(self, storage):
        """The fallback scan pages past empty filtered pages — it must not false-negative."""
        from unittest.mock import patch

        k = self._key("u1", "scanpage")
        pages = [
            {"Items": [], "LastEvaluatedKey": {"PK": "x", "SK": "y"}},
            {"Items": [k.to_dynamo()]},
        ]
        with patch.object(storage.table, "scan", side_effect=pages) as mock_scan:
            found = storage._scan_api_key_by_hash("hash-scanpage")
        assert found is not None
        assert found.key_id == k.key_id
        assert mock_scan.call_count == 2
        assert mock_scan.call_args_list[1].kwargs["ExclusiveStartKey"] == {"PK": "x", "SK": "y"}

    def test_list_for_user_queries_gsi_not_scan(self, storage):
        """The listing must hit ApiKeyOwnerIndex — never scan when the GSI works."""
        from unittest.mock import patch

        k1 = self._key("u1", "gsi1")
        k2 = self._key("u1", "gsi2")
        storage.put_api_key(k1)
        storage.put_api_key(k2)
        with patch.object(storage.table, "scan") as mock_scan:
            result = storage.list_api_keys_for_user("u1")
        assert {k.name for k in result} == {"gsi1", "gsi2"}
        mock_scan.assert_not_called()

    def test_list_for_user_excludes_other_owned_entities(self, storage):
        """Non-APIKEY# items carrying owner_user_id never reach the result.

        ApiKeyOwnerIndex is not sparse — memories, clients and workspaces
        also carry ``owner_user_id`` — so the begins_with(PK, "APIKEY#")
        sort-key condition must exclude them (ApiKey.from_dynamo would
        raise on their shape if they leaked through).
        """
        storage.table.put_item(
            Item={"PK": "WORKSPACE#w1", "SK": "META", "owner_user_id": "u1", "name": "ws"}
        )
        storage.table.put_item(
            Item={"PK": "MEMORY#m1", "SK": "META", "owner_user_id": "u1", "key": "k"}
        )
        k = self._key("u1", "only-key")
        storage.put_api_key(k)
        result = storage.list_api_keys_for_user("u1")
        assert [r.name for r in result] == ["only-key"]

    def test_list_for_user_ignores_non_meta_apikey_items(self, storage):
        """A non-META row in an APIKEY# partition is filtered out defensively."""
        storage.table.put_item(Item={"PK": "APIKEY#rogue", "SK": "OTHER", "owner_user_id": "u1"})
        assert storage.list_api_keys_for_user("u1") == []

    def test_list_for_user_follows_last_evaluated_key(self, storage):
        """list_api_keys_for_user aggregates keys across query pages."""
        from unittest.mock import patch

        k1 = self._key("u9", "page1")
        k2 = self._key("u9", "page2")
        pages = [
            {"Items": [k1.to_dynamo()], "LastEvaluatedKey": {"PK": "x", "SK": "y"}},
            {"Items": [k2.to_dynamo()]},
        ]
        with patch.object(storage.table, "query", side_effect=pages) as mock_query:
            result = storage.list_api_keys_for_user("u9")
        assert {k.name for k in result} == {"page1", "page2"}
        assert mock_query.call_count == 2
        assert mock_query.call_args_list[1].kwargs["ExclusiveStartKey"] == {"PK": "x", "SK": "y"}

    def test_list_for_user_falls_back_when_index_missing(self, storage_no_apikey_index):
        """A table without the GSI (legacy schema / backfilling) still lists keys."""
        k1 = self._key("u1", "legacy1")
        k2 = self._key("u1", "legacy2")
        storage_no_apikey_index.put_api_key(k1)
        storage_no_apikey_index.put_api_key(k2)
        result = storage_no_apikey_index.list_api_keys_for_user("u1")
        assert {k.name for k in result} == {"legacy1", "legacy2"}

    def test_list_for_user_fallback_empty(self, storage_no_apikey_index):
        assert storage_no_apikey_index.list_api_keys_for_user("no-such-user") == []

    def test_list_for_user_falls_back_on_resource_not_found(self, storage):
        """ResourceNotFoundException from the GSI query also triggers the scan."""
        from unittest.mock import patch

        from botocore.exceptions import ClientError

        k = self._key("u1", "rnf")
        storage.put_api_key(k)
        with patch.object(
            storage.table,
            "query",
            side_effect=ClientError(
                {"Error": {"Code": "ResourceNotFoundException", "Message": "no index"}},
                "Query",
            ),
        ):
            result = storage.list_api_keys_for_user("u1")
        assert [r.name for r in result] == ["rnf"]

    def test_list_for_user_reraises_unrelated_errors(self, storage):
        """Only index-unavailable errors degrade to a scan — others propagate."""
        from unittest.mock import patch

        from botocore.exceptions import ClientError

        with (
            patch.object(
                storage.table,
                "query",
                side_effect=ClientError(
                    {"Error": {"Code": "InternalServerError", "Message": "boom"}},
                    "Query",
                ),
            ),
            pytest.raises(ClientError),
        ):
            storage.list_api_keys_for_user("u1")

    def test_scan_list_for_user_follows_last_evaluated_key(self, storage):
        """The fallback scan aggregates keys across filtered pages."""
        from unittest.mock import patch

        k1 = self._key("u9", "scan1")
        k2 = self._key("u9", "scan2")
        pages = [
            {"Items": [k1.to_dynamo()], "LastEvaluatedKey": {"PK": "x", "SK": "y"}},
            {"Items": [k2.to_dynamo()]},
        ]
        with patch.object(storage.table, "scan", side_effect=pages) as mock_scan:
            result = storage._scan_api_keys_for_user("u9")
        assert {k.name for k in result} == {"scan1", "scan2"}
        assert mock_scan.call_count == 2
        assert mock_scan.call_args_list[1].kwargs["ExclusiveStartKey"] == {"PK": "x", "SK": "y"}

    def test_get_by_hash_reraises_unrelated_errors(self, storage):
        """Only index-unavailable errors degrade to a scan — others propagate."""
        from unittest.mock import patch

        from botocore.exceptions import ClientError

        with (
            patch.object(
                storage.table,
                "query",
                side_effect=ClientError(
                    {"Error": {"Code": "InternalServerError", "Message": "boom"}},
                    "Query",
                ),
            ),
            pytest.raises(ClientError),
        ):
            storage.get_api_key_by_hash("hash-test")

    def test_list_for_user(self, storage):
        k1 = self._key("u1", "key1")
        k2 = self._key("u1", "key2")
        k3 = self._key("u2", "other")
        for k in (k1, k2, k3):
            storage.put_api_key(k)
        result = storage.list_api_keys_for_user("u1")
        names = {k.name for k in result}
        assert "key1" in names
        assert "key2" in names
        assert "other" not in names

    def test_list_for_user_empty(self, storage):
        assert storage.list_api_keys_for_user("no-such-user") == []

    def test_delete(self, storage):
        k = self._key()
        storage.put_api_key(k)
        assert storage.delete_api_key(k.key_id) is True
        assert storage.get_api_key_by_id(k.key_id) is None

    def test_delete_nonexistent(self, storage):
        assert storage.delete_api_key("no-such-key") is False


# ---------------------------------------------------------------------------
# Bulk memory operations
# ---------------------------------------------------------------------------


class TestBulkMemoryOperations:
    def test_delete_memories_by_tag_returns_count(self, storage):
        m1 = Memory(key="a", value="1", tags=["bulk"], owner_client_id="c1", owner_user_id="u1")
        m2 = Memory(key="b", value="2", tags=["bulk"], owner_client_id="c1", owner_user_id="u1")
        m3 = Memory(key="c", value="3", tags=["other"], owner_client_id="c1", owner_user_id="u1")
        for m in [m1, m2, m3]:
            storage.put_memory(m)
        deleted = storage.delete_memories_by_tag("bulk")
        assert deleted == 2
        assert storage.get_memory_by_key("a") is None
        assert storage.get_memory_by_key("b") is None
        assert storage.get_memory_by_key("c") is not None

    def test_delete_memories_by_tag_with_owner_filter(self, storage):
        m1 = Memory(key="x", value="1", tags=["t"], owner_client_id="c1", owner_user_id="u1")
        m2 = Memory(key="y", value="2", tags=["t"], owner_client_id="c2", owner_user_id="u2")
        for m in [m1, m2]:
            storage.put_memory(m)
        deleted = storage.delete_memories_by_tag("t", owner_user_id="u1")
        assert deleted == 1
        assert storage.get_memory_by_key("x") is None
        assert storage.get_memory_by_key("y") is not None

    def test_delete_memories_by_tag_with_owner_client_id_filter(self, storage):
        """Bulk delete scoped by owner_client_id removes only the calling
        client's memories — cross-tenant deletion guard (GHSA-h9vh-rpcv-xqrr).
        Both memories are unbound to a user (owner_user_id=None), the
        production DCR case, so scoping relies on owner_client_id via the GSI
        path."""
        m1 = Memory(key="mine", value="1", tags=["t"], owner_client_id="cA")
        m2 = Memory(key="theirs", value="2", tags=["t"], owner_client_id="cB")
        for m in [m1, m2]:
            storage.put_memory(m)
        deleted = storage.delete_memories_by_tag("t", owner_client_id="cA")
        assert deleted == 1
        assert storage.get_memory_by_key("mine") is None
        assert storage.get_memory_by_key("theirs") is not None

    def test_delete_memories_by_tag_empty(self, storage):
        assert storage.delete_memories_by_tag("no-such-tag") == 0

    def test_iter_all_memories_no_filter(self, storage):
        for i in range(3):
            storage.put_memory(Memory(key=f"k{i}", value=f"v{i}", owner_client_id="c1"))
        result = list(storage.iter_all_memories())
        assert len(result) == 3

    def test_iter_all_memories_with_tag(self, storage):
        m1 = Memory(key="tagged", value="1", tags=["export"], owner_client_id="c1")
        m2 = Memory(key="untagged", value="2", tags=[], owner_client_id="c1")
        storage.put_memory(m1)
        storage.put_memory(m2)
        result = list(storage.iter_all_memories(tag="export"))
        assert len(result) == 1
        assert result[0].key == "tagged"

    def test_iter_all_memories_with_owner_filter(self, storage):
        m1 = Memory(key="mine", value="1", owner_client_id="c1", owner_user_id="u1")
        m2 = Memory(key="theirs", value="2", owner_client_id="c2", owner_user_id="u2")
        storage.put_memory(m1)
        storage.put_memory(m2)
        result = list(storage.iter_all_memories(owner_user_id="u1"))
        assert len(result) == 1
        assert result[0].key == "mine"

    def test_iter_all_memories_tag_and_owner_filter(self, storage):
        m1 = Memory(key="a", value="1", tags=["t"], owner_client_id="c1", owner_user_id="u1")
        m2 = Memory(key="b", value="2", tags=["t"], owner_client_id="c2", owner_user_id="u2")
        storage.put_memory(m1)
        storage.put_memory(m2)
        result = list(storage.iter_all_memories(tag="t", owner_user_id="u2"))
        assert len(result) == 1
        assert result[0].key == "b"

    def test_iter_all_memories_follows_scan_pages(self, storage):
        """iter_all_memories should follow DynamoDB scan pages via ExclusiveStartKey."""

        memories = [Memory(key=f"page-{i}", value=f"v{i}", owner_client_id="c1") for i in range(3)]
        for m in memories:
            storage.put_memory(m)

        # Capture calls to prove pagination works by using real storage
        # (moto handles pagination internally, so just verify all items returned)
        result = list(storage.iter_all_memories())
        assert len(result) == 3

    def test_iter_all_memories_multi_page(self, storage):
        """iter_all_memories handles scan responses with ExclusiveStartKey."""
        from unittest.mock import patch

        from hive.models import Memory as _Memory

        m1 = _Memory(key="page1", value="v1", owner_client_id="c1")
        m1_item = m1.to_dynamo_meta()

        page1_resp = {
            "Items": [m1_item],
            "LastEvaluatedKey": {"PK": "MEMORY#page1", "SK": "META"},
        }
        m2 = _Memory(key="page2", value="v2", owner_client_id="c1")
        m2_item = m2.to_dynamo_meta()
        page2_resp = {"Items": [m2_item]}

        with patch.object(storage.table, "scan", side_effect=[page1_resp, page2_resp]):
            result = list(storage.iter_all_memories())

        assert len(result) == 2


# ---------------------------------------------------------------------------
# Workspaces (#490) — tenancy root
# ---------------------------------------------------------------------------


class TestWorkspaceStorage:
    def test_put_and_get(self, storage):
        ws = Workspace(name="Team Acme", owner_user_id="u1")
        storage.put_workspace(ws)
        fetched = storage.get_workspace(ws.workspace_id)
        assert fetched is not None
        assert fetched.name == "Team Acme"
        assert fetched.owner_user_id == "u1"
        assert fetched.is_personal is False

    def test_get_nonexistent_returns_none(self, storage):
        assert storage.get_workspace("no-such-ws") is None

    def test_rename(self, storage):
        ws = Workspace(name="Old Name", owner_user_id="u1")
        storage.put_workspace(ws)
        assert storage.rename_workspace(ws.workspace_id, "New Name") is True
        fetched = storage.get_workspace(ws.workspace_id)
        assert fetched.name == "New Name"

    def test_rename_nonexistent_returns_false(self, storage):
        assert storage.rename_workspace("no-such-ws", "Any") is False

    def test_rename_unexpected_client_error_propagates(self, storage):
        from unittest.mock import patch

        from botocore.exceptions import ClientError

        ws = Workspace(name="X", owner_user_id="u1")
        storage.put_workspace(ws)
        error = ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": ""}},
            "UpdateItem",
        )
        with (
            patch.object(storage.table, "update_item", side_effect=error),
            pytest.raises(ClientError),
        ):
            storage.rename_workspace(ws.workspace_id, "Y")

    def test_delete_removes_meta_and_members(self, storage):
        ws = Workspace(name="Doomed", owner_user_id="u1")
        storage.put_workspace(ws)
        storage.add_workspace_member(ws.workspace_id, "u1", WorkspaceRole.owner)
        storage.add_workspace_member(ws.workspace_id, "u2", WorkspaceRole.member)
        assert storage.delete_workspace(ws.workspace_id) is True
        assert storage.get_workspace(ws.workspace_id) is None
        assert storage.list_workspace_members(ws.workspace_id) == []

    def test_delete_nonexistent_returns_false(self, storage):
        assert storage.delete_workspace("no-such-ws") is False

    def test_delete_cleans_up_orphaned_members_when_meta_absent(self, storage):
        """MEMBER rows are deleted even when META is already gone (prevents orphaned GSI entries)."""
        ws_id = "ghost-ws"
        # Add member rows directly without a META item.
        storage.add_workspace_member(ws_id, "u1", WorkspaceRole.owner)
        storage.add_workspace_member(ws_id, "u2", WorkspaceRole.member)
        # META is absent → should return False but still clean up members.
        result = storage.delete_workspace(ws_id)
        assert result is False
        assert storage.list_workspace_members(ws_id) == []

    def test_personal_flag_roundtrips(self, storage):
        ws = Workspace(name="Me Personal", owner_user_id="u1", is_personal=True)
        storage.put_workspace(ws)
        fetched = storage.get_workspace(ws.workspace_id)
        assert fetched.is_personal is True

    def test_description_roundtrips(self, storage):
        ws = Workspace(name="Docs", owner_user_id="u1", description="Company-wide documentation")
        storage.put_workspace(ws)
        fetched = storage.get_workspace(ws.workspace_id)
        assert fetched.description == "Company-wide documentation"

    def test_put_workspace_overwrites_existing(self, storage):
        ws = Workspace(name="Original", owner_user_id="u1")
        storage.put_workspace(ws)
        updated = Workspace(
            workspace_id=ws.workspace_id,
            name="Updated",
            owner_user_id="u1",
            created_at=ws.created_at,
        )
        storage.put_workspace(updated)
        fetched = storage.get_workspace(ws.workspace_id)
        assert fetched is not None
        assert fetched.name == "Updated"


class TestWorkspaceMemberStorage:
    def test_add_and_get_member(self, storage):
        ws_id = "ws-1"
        member = storage.add_workspace_member(ws_id, "u1", WorkspaceRole.owner)
        assert member.role is WorkspaceRole.owner
        fetched = storage.get_workspace_member(ws_id, "u1")
        assert fetched is not None
        assert fetched.role is WorkspaceRole.owner

    def test_get_nonexistent_member_returns_none(self, storage):
        assert storage.get_workspace_member("ws-1", "u-missing") is None

    def test_default_role_is_member(self, storage):
        member = storage.add_workspace_member("ws-1", "u1")
        assert member.role is WorkspaceRole.member

    def test_add_member_no_overwrite_inserts_when_absent(self, storage):
        member = storage.add_workspace_member("ws-1", "u1", WorkspaceRole.admin, overwrite=False)
        assert member is not None
        assert member.role is WorkspaceRole.admin
        assert storage.get_workspace_member("ws-1", "u1").role is WorkspaceRole.admin

    def test_add_member_no_overwrite_preserves_existing_row(self, storage):
        storage.add_workspace_member("ws-1", "u1", WorkspaceRole.owner)
        result = storage.add_workspace_member("ws-1", "u1", WorkspaceRole.member, overwrite=False)
        assert result is None
        # The existing (higher) role is untouched.
        assert storage.get_workspace_member("ws-1", "u1").role is WorkspaceRole.owner

    def test_add_member_no_overwrite_reraises_non_conditional_errors(self, storage):
        from unittest.mock import patch

        from botocore.exceptions import ClientError

        error = ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": ""}},
            "PutItem",
        )
        with (
            patch.object(storage.table, "put_item", side_effect=error),
            pytest.raises(ClientError),
        ):
            storage.add_workspace_member("ws-1", "u1", overwrite=False)

    def test_list_members(self, storage):
        ws_id = "ws-1"
        storage.add_workspace_member(ws_id, "u1", WorkspaceRole.owner)
        storage.add_workspace_member(ws_id, "u2", WorkspaceRole.admin)
        storage.add_workspace_member(ws_id, "u3", WorkspaceRole.member)
        members = storage.list_workspace_members(ws_id)
        assert {m.user_id for m in members} == {"u1", "u2", "u3"}
        assert {m.role for m in members} == {
            WorkspaceRole.owner,
            WorkspaceRole.admin,
            WorkspaceRole.member,
        }

    def test_list_members_only_returns_target_workspace(self, storage):
        storage.add_workspace_member("ws-a", "u1", WorkspaceRole.member)
        storage.add_workspace_member("ws-b", "u2", WorkspaceRole.member)
        members = storage.list_workspace_members("ws-a")
        assert [m.user_id for m in members] == ["u1"]

    def test_remove_member(self, storage):
        storage.add_workspace_member("ws-1", "u1", WorkspaceRole.member)
        assert storage.remove_workspace_member("ws-1", "u1") is True
        assert storage.get_workspace_member("ws-1", "u1") is None

    def test_remove_nonexistent_member_returns_false(self, storage):
        assert storage.remove_workspace_member("ws-1", "u-missing") is False

    def test_update_member_role(self, storage):
        storage.add_workspace_member("ws-1", "u1", WorkspaceRole.member)
        assert storage.update_workspace_member_role("ws-1", "u1", WorkspaceRole.admin) is True
        fetched = storage.get_workspace_member("ws-1", "u1")
        assert fetched.role is WorkspaceRole.admin

    def test_update_member_role_nonexistent_returns_false(self, storage):
        assert (
            storage.update_workspace_member_role("ws-1", "u-missing", WorkspaceRole.admin) is False
        )

    def test_update_member_role_unexpected_client_error_propagates(self, storage):
        from unittest.mock import patch

        from botocore.exceptions import ClientError

        storage.add_workspace_member("ws-1", "u1", WorkspaceRole.member)
        error = ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": ""}},
            "UpdateItem",
        )
        with (
            patch.object(storage.table, "update_item", side_effect=error),
            pytest.raises(ClientError),
        ):
            storage.update_workspace_member_role("ws-1", "u1", WorkspaceRole.admin)

    def test_list_workspaces_for_user_via_gsi(self, storage):
        a = Workspace(name="A", owner_user_id="u1", is_personal=True)
        b = Workspace(name="B", owner_user_id="u2", is_personal=False)
        storage.put_workspace(a)
        storage.put_workspace(b)
        storage.add_workspace_member(a.workspace_id, "u1", WorkspaceRole.owner)
        storage.add_workspace_member(b.workspace_id, "u2", WorkspaceRole.owner)
        storage.add_workspace_member(b.workspace_id, "u1", WorkspaceRole.member)

        names = {ws.name for ws in storage.list_workspaces_for_user("u1")}
        assert names == {"A", "B"}

    def test_list_workspaces_for_user_skips_orphaned_members(self, storage):
        """Orphaned member rows (workspace META deleted) don't crash the list."""
        a = Workspace(name="Real", owner_user_id="u1")
        storage.put_workspace(a)
        storage.add_workspace_member(a.workspace_id, "u1", WorkspaceRole.owner)
        # Add a member for a workspace whose META never existed.
        storage.add_workspace_member("ghost-ws", "u1", WorkspaceRole.member)
        workspaces = storage.list_workspaces_for_user("u1")
        assert [w.workspace_id for w in workspaces] == [a.workspace_id]

    def test_list_workspaces_for_unknown_user_returns_empty(self, storage):
        assert storage.list_workspaces_for_user("u-nobody") == []

    def test_list_workspace_members_paginates(self, storage):
        """Covers the LastEvaluatedKey continuation path in list_workspace_members."""
        from unittest.mock import patch

        m1 = WorkspaceMember(workspace_id="ws-1", user_id="u1", role=WorkspaceRole.owner)
        m2 = WorkspaceMember(workspace_id="ws-1", user_id="u2", role=WorkspaceRole.member)
        page1 = {
            "Items": [m1.to_dynamo()],
            "LastEvaluatedKey": {"PK": "WORKSPACE#ws-1", "SK": "MEMBER#u1"},
        }
        page2 = {"Items": [m2.to_dynamo()]}
        with patch.object(storage.table, "query", side_effect=[page1, page2]) as mock_q:
            members = storage.list_workspace_members("ws-1")
        assert {m.user_id for m in members} == {"u1", "u2"}
        assert mock_q.call_count == 2

    def test_list_workspaces_for_user_paginates(self, storage):
        """Covers the LastEvaluatedKey continuation path in list_workspaces_for_user."""
        from unittest.mock import patch

        ws_a = Workspace(name="A", owner_user_id="u1")
        ws_b = Workspace(name="B", owner_user_id="u1")
        storage.put_workspace(ws_a)
        storage.put_workspace(ws_b)
        gsi_a = {
            "workspace_id": ws_a.workspace_id,
            "GSI5PK": "USER#u1",
            "GSI5SK": f"WORKSPACE#{ws_a.workspace_id}",
        }
        gsi_b = {
            "workspace_id": ws_b.workspace_id,
            "GSI5PK": "USER#u1",
            "GSI5SK": f"WORKSPACE#{ws_b.workspace_id}",
        }
        page1 = {
            "Items": [gsi_a],
            "LastEvaluatedKey": {"PK": f"WORKSPACE#{ws_a.workspace_id}", "SK": "MEMBER#u1"},
        }
        page2 = {"Items": [gsi_b]}
        with patch.object(storage.table, "query", side_effect=[page1, page2]) as mock_q:
            workspaces = storage.list_workspaces_for_user("u1")
        assert {ws.name for ws in workspaces} == {"A", "B"}
        assert mock_q.call_count == 2


class TestInviteStorage:
    def _invite(self, email: str = "invitee@example.com", workspace_id: str = "ws-1"):
        from datetime import datetime, timedelta, timezone

        return Invite(
            workspace_id=workspace_id,
            email=email,
            role=WorkspaceRole.member,
            invited_by_user_id="inviter",
            expires_at=datetime.now(timezone.utc) + timedelta(days=7),
        )

    def test_put_and_get(self, storage):
        inv = self._invite()
        storage.put_invite(inv)
        fetched = storage.get_invite(inv.invite_id)
        assert fetched is not None
        assert fetched.email == "invitee@example.com"
        assert fetched.role is WorkspaceRole.member

    def test_get_nonexistent_returns_none(self, storage):
        assert storage.get_invite("no-such-invite") is None

    def test_delete(self, storage):
        inv = self._invite()
        storage.put_invite(inv)
        assert storage.delete_invite(inv.invite_id) is True
        assert storage.get_invite(inv.invite_id) is None

    def test_delete_nonexistent_returns_false(self, storage):
        assert storage.delete_invite("no-such-invite") is False

    def test_claim_invite_consumes_once(self, storage):
        inv = self._invite()
        storage.put_invite(inv)
        assert storage.claim_invite(inv.invite_id) is True
        assert storage.get_invite(inv.invite_id) is None
        # A second claim loses — the conditional delete fails.
        assert storage.claim_invite(inv.invite_id) is False

    def test_claim_invite_missing_returns_false(self, storage):
        assert storage.claim_invite("no-such-invite") is False

    def test_claim_invite_reraises_unexpected_client_error(self, storage):
        """Non-ConditionalCheck ClientErrors must propagate."""
        from unittest.mock import patch

        from botocore.exceptions import ClientError

        error = ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": ""}},
            "DeleteItem",
        )
        with (
            patch.object(storage.table, "delete_item", side_effect=error),
            pytest.raises(ClientError),
        ):
            storage.claim_invite("any-invite")

    def test_list_pending_invites_for_email_filters_by_email(self, storage):
        a = self._invite(email="a@example.com")
        b = self._invite(email="b@example.com")
        storage.put_invite(a)
        storage.put_invite(b)
        invites = storage.list_pending_invites_for_email("a@example.com")
        assert [i.invite_id for i in invites] == [a.invite_id]

    def test_list_pending_invites_for_email_skips_expired(self, storage):
        from datetime import datetime, timedelta, timezone

        fresh = self._invite(email="a@example.com")
        expired = Invite(
            workspace_id="ws-1",
            email="a@example.com",
            role=WorkspaceRole.member,
            invited_by_user_id="inviter",
            expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        )
        storage.put_invite(fresh)
        storage.put_invite(expired)
        invites = storage.list_pending_invites_for_email("a@example.com")
        assert [i.invite_id for i in invites] == [fresh.invite_id]

    def test_list_pending_invites_for_workspace(self, storage):
        a = self._invite(email="a@example.com", workspace_id="ws-a")
        b = self._invite(email="b@example.com", workspace_id="ws-b")
        storage.put_invite(a)
        storage.put_invite(b)
        invites = storage.list_pending_invites_for_workspace("ws-a")
        assert [i.invite_id for i in invites] == [a.invite_id]

    def test_list_pending_invites_for_workspace_skips_expired(self, storage):
        from datetime import datetime, timedelta, timezone

        fresh = self._invite(email="a@example.com", workspace_id="ws-a")
        expired = Invite(
            workspace_id="ws-a",
            email="b@example.com",
            role=WorkspaceRole.member,
            invited_by_user_id="inviter",
            expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
        )
        storage.put_invite(fresh)
        storage.put_invite(expired)
        invites = storage.list_pending_invites_for_workspace("ws-a")
        assert [i.invite_id for i in invites] == [fresh.invite_id]

    def test_list_pending_invites_for_email_paginates(self, storage):
        """Covers the LastEvaluatedKey continuation path in list_pending_invites_for_email."""
        from unittest.mock import patch

        inv1 = self._invite(email="a@example.com")
        inv2 = self._invite(email="a@example.com")
        page1 = {
            "Items": [inv1.to_dynamo()],
            "LastEvaluatedKey": {"PK": f"INVITE#{inv1.invite_id}", "SK": "META"},
        }
        page2 = {"Items": [inv2.to_dynamo()]}
        with patch.object(storage.table, "scan", side_effect=[page1, page2]) as mock_scan:
            invites = storage.list_pending_invites_for_email("a@example.com")
        assert {i.invite_id for i in invites} == {inv1.invite_id, inv2.invite_id}
        assert mock_scan.call_count == 2

    def test_list_pending_invites_for_workspace_paginates(self, storage):
        """Covers the LastEvaluatedKey continuation path in list_pending_invites_for_workspace."""
        from unittest.mock import patch

        inv1 = self._invite(workspace_id="ws-1")
        inv2 = self._invite(workspace_id="ws-1")
        page1 = {
            "Items": [inv1.to_dynamo()],
            "LastEvaluatedKey": {"PK": f"INVITE#{inv1.invite_id}", "SK": "META"},
        }
        page2 = {"Items": [inv2.to_dynamo()]}
        with patch.object(storage.table, "scan", side_effect=[page1, page2]) as mock_scan:
            invites = storage.list_pending_invites_for_workspace("ws-1")
        assert {i.invite_id for i in invites} == {inv1.invite_id, inv2.invite_id}
        assert mock_scan.call_count == 2


class TestIterMemoriesForExport:
    """Single-scan union backing the GDPR export (#495)."""

    def test_unions_authored_and_workspace_memories(self, storage):
        mine_shared = Memory(
            key="mine-shared",
            value="v",
            owner_client_id="c1",
            owner_user_id="u1",
            workspace_id="ws-shared",
        )
        theirs_personal = Memory(
            key="theirs-personal",
            value="v",
            owner_client_id="c2",
            owner_user_id="u2",
            workspace_id="ws-personal",
        )
        theirs_shared = Memory(
            key="theirs-shared",
            value="v",
            owner_client_id="c2",
            owner_user_id="u2",
            workspace_id="ws-shared",
        )
        legacy_mine = Memory(key="legacy", value="v", owner_client_id="c1", owner_user_id="u1")
        for m in (mine_shared, theirs_personal, theirs_shared, legacy_mine):
            storage.put_memory(m)
        keys = {m.key for m in storage.iter_memories_for_export("u1", ["ws-personal"])}
        assert keys == {"mine-shared", "theirs-personal", "legacy"}

    def test_authored_in_personal_workspace_yields_once(self, storage):
        both = Memory(
            key="both", value="v", owner_client_id="c1", owner_user_id="u1", workspace_id="ws-p"
        )
        storage.put_memory(both)
        results = list(storage.iter_memories_for_export("u1", ["ws-p"]))
        assert [m.key for m in results] == ["both"]

    def test_empty_workspace_list_returns_only_authored(self, storage):
        mine = Memory(key="mine", value="v", owner_client_id="c1", owner_user_id="u1")
        theirs = Memory(
            key="theirs", value="v", owner_client_id="c2", owner_user_id="u2", workspace_id="ws-x"
        )
        storage.put_memory(mine)
        storage.put_memory(theirs)
        keys = [m.key for m in storage.iter_memories_for_export("u1", [])]
        assert keys == ["mine"]

    def test_paginates(self, storage):
        """Covers the LastEvaluatedKey continuation path."""
        from unittest.mock import patch

        m1 = Memory(key="m1", value="v", owner_client_id="c1", owner_user_id="u1")
        m2 = Memory(key="m2", value="v", owner_client_id="c1", owner_user_id="u1")
        page1 = {
            "Items": [m1.to_dynamo_meta()],
            "LastEvaluatedKey": {"PK": f"MEMORY#{m1.memory_id}", "SK": "META"},
        }
        page2 = {"Items": [m2.to_dynamo_meta()]}
        with patch.object(storage.table, "scan", side_effect=[page1, page2]) as mock_scan:
            memories = list(storage.iter_memories_for_export("u1", []))
        assert {m.key for m in memories} == {"m1", "m2"}
        assert mock_scan.call_count == 2


class TestWorkspaceIdFiltering:
    """Covers the new workspace_id filter on existing list / count methods."""

    def test_list_all_memories_filters_by_workspace_id(self, storage):
        m1 = Memory(key="m1", value="v", owner_client_id="c1", workspace_id="ws-a")
        m2 = Memory(key="m2", value="v", owner_client_id="c1", workspace_id="ws-b")
        storage.put_memory(m1)
        storage.put_memory(m2)
        items, _ = storage.list_all_memories(workspace_id="ws-a")
        assert [m.memory_id for m in items] == [m1.memory_id]

    def test_list_memories_by_tag_filters_by_workspace_id(self, storage):
        m1 = Memory(key="m1", value="v", owner_client_id="c1", workspace_id="ws-a", tags=["shared"])
        m2 = Memory(key="m2", value="v", owner_client_id="c1", workspace_id="ws-b", tags=["shared"])
        storage.put_memory(m1)
        storage.put_memory(m2)
        items, _ = storage.list_memories_by_tag("shared", workspace_id="ws-a")
        assert [m.memory_id for m in items] == [m1.memory_id]

    def test_iter_all_memories_filters_by_workspace_id(self, storage):
        m1 = Memory(key="m1", value="v", owner_client_id="c1", workspace_id="ws-a")
        m2 = Memory(key="m2", value="v", owner_client_id="c1", workspace_id="ws-b")
        storage.put_memory(m1)
        storage.put_memory(m2)
        items = list(storage.iter_all_memories(workspace_id="ws-a"))
        assert [m.memory_id for m in items] == [m1.memory_id]

    def test_iter_all_memories_by_tag_filters_by_workspace_id(self, storage):
        m1 = Memory(key="m1", value="v", owner_client_id="c1", workspace_id="ws-a", tags=["t"])
        m2 = Memory(key="m2", value="v", owner_client_id="c1", workspace_id="ws-b", tags=["t"])
        storage.put_memory(m1)
        storage.put_memory(m2)
        items = list(storage.iter_all_memories(workspace_id="ws-a", tag="t"))
        assert [m.memory_id for m in items] == [m1.memory_id]

    def test_delete_memories_by_tag_filters_by_workspace_id(self, storage):
        m1 = Memory(key="m1", value="v", owner_client_id="c1", workspace_id="ws-a", tags=["gone"])
        m2 = Memory(key="m2", value="v", owner_client_id="c1", workspace_id="ws-b", tags=["gone"])
        storage.put_memory(m1)
        storage.put_memory(m2)
        deleted = storage.delete_memories_by_tag("gone", workspace_id="ws-a")
        assert deleted == 1
        assert storage.get_memory_by_id(m1.memory_id) is None
        assert storage.get_memory_by_id(m2.memory_id) is not None

    def test_count_memories_filters_by_workspace_id(self, storage):
        storage.put_memory(Memory(key="m1", value="v", owner_client_id="c1", workspace_id="ws-a"))
        storage.put_memory(Memory(key="m2", value="v", owner_client_id="c1", workspace_id="ws-a"))
        storage.put_memory(Memory(key="m3", value="v", owner_client_id="c1", workspace_id="ws-b"))
        assert storage.count_memories(workspace_id="ws-a") == 2

    def test_count_clients_filters_by_workspace_id(self, storage):
        storage.put_client(OAuthClient(client_name="A", workspace_id="ws-a"))
        storage.put_client(OAuthClient(client_name="B", workspace_id="ws-b"))
        assert storage.count_clients(workspace_id="ws-a") == 1

    def test_sum_storage_bytes_filters_by_workspace_id(self, storage):
        # size_bytes is derived from value during put_memory, not set by the
        # caller; use distinguishable payload lengths per workspace so the
        # filter assertion is meaningful regardless of actual encoded length.
        m1 = Memory(key="m1", value="x" * 10, owner_client_id="c1", workspace_id="ws-a")
        m2 = Memory(key="m2", value="x" * 500, owner_client_id="c1", workspace_id="ws-b")
        storage.put_memory(m1)
        storage.put_memory(m2)
        assert storage.sum_storage_bytes(workspace_id="ws-a") == 10
        assert storage.sum_storage_bytes(workspace_id="ws-b") == 500

    def test_list_clients_filters_by_workspace_id(self, storage):
        storage.put_client(OAuthClient(client_name="A", workspace_id="ws-a"))
        storage.put_client(OAuthClient(client_name="B", workspace_id="ws-b"))
        clients, _ = storage.list_clients(workspace_id="ws-a")
        assert [c.client_name for c in clients] == ["A"]


class TestWorkspaceScopedFiltering:
    """The ``workspace_scoped=True`` compat filter used by the MCP tool
    handlers (#493): stamped-foreign memories are dropped, unstamped
    (pre-migration) memories stay visible, and a ``None`` workspace fails
    closed to unstamped memories only.
    """

    def _seed(self, storage):
        own = Memory(
            key="own",
            value="v",
            owner_client_id="c1",
            owner_user_id="u1",
            workspace_id="ws-a",
            tags=["shared"],
        )
        foreign = Memory(
            key="foreign",
            value="v",
            owner_client_id="c2",
            owner_user_id="u1",
            workspace_id="ws-b",
            tags=["shared"],
        )
        legacy = Memory(
            key="legacy",
            value="v",
            owner_client_id="c1",
            owner_user_id="u1",
            tags=["shared"],
        )
        for m in (own, foreign, legacy):
            storage.put_memory(m)
        return own, foreign, legacy

    def test_consistent_path_scoped_keeps_unstamped_drops_foreign(self, storage):
        own, foreign, legacy = self._seed(storage)
        items, _ = storage.list_memories_by_tag(
            "shared", owner_user_id="u1", workspace_id="ws-a", workspace_scoped=True
        )
        keys = {m.key for m in items}
        assert keys == {"own", "legacy"}

    def test_consistent_path_scoped_none_workspace_fails_closed(self, storage):
        self._seed(storage)
        items, _ = storage.list_memories_by_tag(
            "shared", owner_user_id="u1", workspace_id=None, workspace_scoped=True
        )
        assert {m.key for m in items} == {"legacy"}

    def test_gsi_path_scoped_keeps_unstamped_drops_foreign(self, storage):
        self._seed(storage)
        # No owner_user_id — exercises the TagIndex GSI branch of the filter.
        items, _ = storage.list_memories_by_tag(
            "shared", workspace_id="ws-a", workspace_scoped=True
        )
        assert {m.key for m in items} == {"own", "legacy"}

    def test_exact_match_default_still_drops_unstamped(self, storage):
        self._seed(storage)
        # Without workspace_scoped the literal filter applies: only ws-a rows.
        items, _ = storage.list_memories_by_tag("shared", owner_user_id="u1", workspace_id="ws-a")
        assert {m.key for m in items} == {"own"}

    def test_delete_by_tag_scoped_spares_foreign_workspace(self, storage):
        own, foreign, legacy = self._seed(storage)
        deleted = storage.delete_memories_by_tag(
            "shared", owner_user_id="u1", workspace_id="ws-a", workspace_scoped=True
        )
        assert deleted == 2
        assert storage.get_memory_by_id(own.memory_id) is None
        assert storage.get_memory_by_id(legacy.memory_id) is None
        assert storage.get_memory_by_id(foreign.memory_id) is not None


class TestListDistinctTagsWorkspaceScoped:
    """list_distinct_tags workspace filtering via stamped USERTAG items (#493)."""

    def _seed(self, storage):
        storage.put_memory(
            Memory(
                key="own",
                value="v",
                owner_client_id="c1",
                owner_user_id="u1",
                workspace_id="ws-a",
                tags=["tag-a"],
            )
        )
        storage.put_memory(
            Memory(
                key="foreign",
                value="v",
                owner_client_id="c2",
                owner_user_id="u1",
                workspace_id="ws-b",
                tags=["tag-b"],
            )
        )
        storage.put_memory(
            Memory(
                key="legacy",
                value="v",
                owner_client_id="c1",
                owner_user_id="u1",
                tags=["tag-legacy"],
            )
        )

    def test_scoped_hides_foreign_workspace_tags(self, storage):
        self._seed(storage)
        tags = storage.list_distinct_tags("u1", "ws-a", workspace_scoped=True)
        assert tags == ["tag-a", "tag-legacy"]

    def test_scoped_none_workspace_fails_closed_to_unstamped(self, storage):
        self._seed(storage)
        tags = storage.list_distinct_tags("u1", None, workspace_scoped=True)
        assert tags == ["tag-legacy"]

    def test_unscoped_default_returns_account_wide_tags(self, storage):
        self._seed(storage)
        assert storage.list_distinct_tags("u1") == ["tag-a", "tag-b", "tag-legacy"]


class TestRevokeAllTokens:
    """Bulk token revocation used by the workspaces migration (#490)."""

    def _issue_token(self, storage, client_id: str = "c1"):
        from datetime import datetime, timedelta, timezone

        from hive.models import Token

        now = datetime.now(timezone.utc)
        token = Token(
            client_id=client_id,
            scope="memories:read",
            issued_at=now,
            expires_at=now + timedelta(hours=1),
        )
        storage.put_token(token)
        return token

    def test_revoke_all_tokens_marks_every_token(self, storage):
        a = self._issue_token(storage)
        b = self._issue_token(storage)
        count = storage.revoke_all_tokens()
        assert count == 2
        assert storage.get_token(a.jti).revoked is True
        assert storage.get_token(b.jti).revoked is True

    def test_revoke_all_tokens_is_idempotent(self, storage):
        self._issue_token(storage)
        assert storage.revoke_all_tokens() == 1
        # Re-running still returns 1 (the already-revoked token is still counted)
        # but the item stays revoked without raising.
        assert storage.revoke_all_tokens() == 1

    def test_revoke_all_tokens_handles_empty_table(self, storage):
        assert storage.revoke_all_tokens() == 0

    def test_revoke_pre_workspace_tokens_skips_claim_bearing_and_revoked(self, storage):
        legacy = self._issue_token(storage)
        already = self._issue_token(storage)
        storage.revoke_token(already.jti)
        current = self._issue_token(storage)
        current.workspace_id = "ws-1"
        storage.put_token(current)
        assert storage.revoke_pre_workspace_tokens() == 1
        assert storage.get_token(legacy.jti).revoked is True
        assert storage.get_token(current.jti).revoked is False
        assert storage.revoke_pre_workspace_tokens() == 0

    def test_revoke_pre_workspace_tokens_paginates(self, storage):
        from unittest.mock import patch

        page1 = {"Items": [{"jti": "t1"}], "LastEvaluatedKey": {"PK": "TOKEN#t1", "SK": "META"}}
        page2 = {"Items": [{"jti": "t2"}]}
        with (
            patch.object(storage.table, "scan", side_effect=[page1, page2]),
            patch.object(storage.table, "update_item") as upd,
        ):
            assert storage.revoke_pre_workspace_tokens() == 2
        assert upd.call_count == 2

    def test_revoke_all_tokens_paginates(self, storage):
        from unittest.mock import patch

        page1 = {"Items": [{"jti": "t1"}], "LastEvaluatedKey": {"PK": "TOKEN#t1", "SK": "META"}}
        page2 = {"Items": [{"jti": "t2"}]}
        with (
            patch.object(storage.table, "scan", side_effect=[page1, page2]),
            patch.object(storage.table, "update_item") as upd,
        ):
            assert storage.revoke_all_tokens() == 2
        assert upd.call_count == 2


def _issue_token(storage, client_id: str, token_type=TokenType.access):
    from datetime import datetime, timedelta, timezone

    from hive.models import Token

    now = datetime.now(timezone.utc)
    token = Token(
        client_id=client_id,
        scope="memories:read",
        token_type=token_type,
        issued_at=now,
        expires_at=now + timedelta(hours=1),
    )
    storage.put_token(token)
    return token


class TestDeleteTokensForClients:
    """Bulk token deletion used by account deletion (#588)."""

    def test_deletes_access_and_refresh_tokens_for_given_clients(self, storage):
        access = _issue_token(storage, "c1")
        refresh = _issue_token(storage, "c1", token_type=TokenType.refresh)
        other = _issue_token(storage, "c2")

        assert storage.delete_tokens_for_clients({"c1"}) == 2
        assert storage.get_token(access.jti) is None
        assert storage.get_token(refresh.jti) is None
        # Another client's token must survive
        assert storage.get_token(other.jti) is not None

    def test_empty_client_set_is_a_noop(self, storage):
        token = _issue_token(storage, "c1")
        assert storage.delete_tokens_for_clients(set()) == 0
        assert storage.get_token(token.jti) is not None

    def test_paginates(self, storage):
        from unittest.mock import patch

        page1 = {
            "Items": [{"PK": "TOKEN#t1", "client_id": "c1"}],
            "LastEvaluatedKey": {"PK": "TOKEN#t1", "SK": "META"},
        }
        page2 = {
            "Items": [
                {"PK": "TOKEN#t2", "client_id": "c1"},
                {"PK": "TOKEN#t3", "client_id": "someone-else"},
            ]
        }
        with patch.object(storage.table, "scan", side_effect=[page1, page2]) as scan:
            assert storage.delete_tokens_for_clients({"c1"}) == 2
        assert "ExclusiveStartKey" in scan.call_args_list[1].kwargs
        # Security-critical sweep must be strongly consistent — an
        # eventually-consistent scan could miss just-minted tokens
        assert scan.call_args_list[0].kwargs["ConsistentRead"] is True

    def test_row_without_client_id_is_skipped(self, storage):
        from unittest.mock import patch

        page = {"Items": [{"PK": "TOKEN#orphan"}, {"PK": "TOKEN#t1", "client_id": "c1"}]}
        with patch.object(storage.table, "scan", side_effect=[page]):
            assert storage.delete_tokens_for_clients({"c1"}) == 1


class TestDeleteUserDataRevokesTokens:
    """Account deletion must revoke the user's outstanding tokens (#588)."""

    @staticmethod
    def _make_user_with_client(storage, user_id: str):
        storage.put_user(
            User(user_id=user_id, email=f"{user_id}@example.com", display_name=user_id)
        )
        client = OAuthClient(client_name=f"{user_id}-client", owner_user_id=user_id)
        storage.put_client(client)
        return client

    def test_deletes_tokens_for_the_users_clients_only(self, storage):
        client_a = self._make_user_with_client(storage, "user-a")
        client_b = self._make_user_with_client(storage, "user-b")

        a_access = _issue_token(storage, client_a.client_id)
        a_refresh = _issue_token(storage, client_a.client_id, token_type=TokenType.refresh)
        b_access = _issue_token(storage, client_b.client_id)

        counts = storage.delete_user_data("user-a")

        assert counts["deleted_clients"] == 1
        assert counts["deleted_tokens"] == 2
        assert storage.get_token(a_access.jti) is None
        assert storage.get_token(a_refresh.jti) is None
        # The other user's client and token are untouched
        assert storage.get_token(b_access.jti) is not None
        assert storage.get_client(client_b.client_id) is not None

    def test_user_without_clients_reports_zero_tokens(self, storage):
        storage.put_user(User(user_id="user-c", email="c@example.com", display_name="C"))
        stray = _issue_token(storage, "unrelated-client")

        counts = storage.delete_user_data("user-c")

        assert counts == {"deleted_memories": 0, "deleted_clients": 0, "deleted_tokens": 0}
        assert storage.get_token(stray.jti) is not None

    def test_token_minted_during_deletion_is_caught_by_second_sweep(self, storage):
        from unittest.mock import patch

        client = self._make_user_with_client(storage, "user-r")
        _issue_token(storage, client.client_id)

        real_delete_client = storage.delete_client
        late_tokens = []

        def _delete_client_with_race(client_id):
            # Simulate a concurrent refresh grant minting a token after the
            # first sweep has already run but before the client is deleted.
            late_tokens.append(_issue_token(storage, client_id))
            return real_delete_client(client_id)

        with patch.object(storage, "delete_client", side_effect=_delete_client_with_race):
            counts = storage.delete_user_data("user-r")

        assert counts["deleted_tokens"] == 2
        assert storage.get_token(late_tokens[0].jti) is None


class TestCostCacheStorage:
    """COST_CACHE# read/write for the Cost Explorer cache (#578)."""

    def test_put_and_get_roundtrip(self, storage):
        payload = {"currency": "USD", "monthly": [{"period": "2026-06-01", "total": 1.23}]}
        storage.put_cost_cache("hash-1", {"Granularity": "MONTHLY"}, payload, ttl_seconds=60)

        assert storage.get_cost_cache("hash-1") == payload

    def test_item_shape_matches_design(self, storage):
        import json as json_mod
        import time as time_mod

        storage.put_cost_cache("hash-shape", {"q": 1}, {"data": True}, ttl_seconds=300)

        item = storage.table.get_item(Key={"PK": "COST_CACHE#hash-shape", "SK": "META"})["Item"]
        assert item["SK"] == "META"
        assert json_mod.loads(item["query_params"]) == {"q": 1}
        assert json_mod.loads(item["response"]) == {"data": True}
        assert "cached_at" in item
        # ttl uses the table's configured TTL attribute name so DynamoDB
        # auto-expires the item.
        assert int(item["ttl"]) == pytest.approx(time_mod.time() + 300, abs=30)

    def test_get_missing_returns_none(self, storage):
        assert storage.get_cost_cache("no-such-hash") is None

    def test_expired_entry_returns_none(self, storage):
        # DynamoDB's TTL sweep is lazy — the read path must enforce expiry
        # itself. A ttl in the past reads as a miss even though the item
        # is still physically present.
        storage.put_cost_cache("hash-expired", {}, {"stale": True}, ttl_seconds=-10)

        assert storage.get_cost_cache("hash-expired") is None

    def test_corrupt_response_returns_none(self, storage):
        storage.table.put_item(
            Item={
                "PK": "COST_CACHE#hash-corrupt",
                "SK": "META",
                "response": "{not-valid-json",
                "ttl": 9999999999,
            }
        )

        assert storage.get_cost_cache("hash-corrupt") is None

    def test_non_dict_payload_returns_none(self, storage):
        storage.table.put_item(
            Item={
                "PK": "COST_CACHE#hash-list",
                "SK": "META",
                "response": '["valid", "json", "wrong", "shape"]',
                "ttl": 9999999999,
            }
        )

        assert storage.get_cost_cache("hash-list") is None

    def test_missing_ttl_attribute_returns_none(self, storage):
        # An item written without a ttl can never be auto-expired by
        # DynamoDB — treat it as unreadable rather than serving it forever.
        storage.table.put_item(Item={"PK": "COST_CACHE#hash-nottl", "SK": "META", "response": "{}"})

        assert storage.get_cost_cache("hash-nottl") is None

    def test_get_swallows_dynamo_errors(self, storage):
        from unittest.mock import patch

        with patch.object(storage, "table") as table:
            table.get_item.side_effect = RuntimeError("dynamo down")
            assert storage.get_cost_cache("hash-err") is None

    def test_put_swallows_dynamo_errors(self, storage):
        from unittest.mock import patch

        with patch.object(storage, "table") as table:
            table.put_item.side_effect = RuntimeError("dynamo down")
            # Must not raise — the caller already holds the live CE data.
            storage.put_cost_cache("hash-err", {}, {"x": 1}, ttl_seconds=60)


# ---------------------------------------------------------------------------
# Workspace auth foundation (#491) — client workspace binding, Personal
# workspace resolution, and workspace-stamped tokens
# ---------------------------------------------------------------------------


class TestClientWorkspaceAtomicBind:
    """#491 — binding a DCR client to a workspace is first-bind-wins and atomic,
    mirroring `bind_client_owner`."""

    def test_first_bind_sets_workspace(self, storage):
        client = OAuthClient(client_name="WS Bind Me")
        storage.put_client(client)
        assert storage.bind_client_workspace(client.client_id, "ws-1") is True
        assert storage.get_client(client.client_id).workspace_id == "ws-1"

    def test_second_bind_returns_false_and_keeps_workspace(self, storage):
        client = OAuthClient(client_name="WS Bind Once")
        storage.put_client(client)
        assert storage.bind_client_workspace(client.client_id, "ws-1") is True
        assert storage.bind_client_workspace(client.client_id, "ws-2") is False
        assert storage.get_client(client.client_id).workspace_id == "ws-1"

    def test_explicit_dcr_binding_is_not_overwritten(self, storage):
        client = OAuthClient(client_name="WS Pre-bound", workspace_id="ws-dcr")
        storage.put_client(client)
        assert storage.bind_client_workspace(client.client_id, "ws-other") is False
        assert storage.get_client(client.client_id).workspace_id == "ws-dcr"

    def test_bind_missing_client_returns_false(self, storage):
        assert storage.bind_client_workspace("never-registered", "ws-1") is False
        assert storage.get_client("never-registered") is None

    def test_unexpected_client_error_reraises(self, storage):
        from unittest.mock import patch

        from botocore.exceptions import ClientError

        err = ClientError(
            {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}},
            "UpdateItem",
        )
        with (
            patch.object(storage.table, "update_item", side_effect=err),
            pytest.raises(ClientError),
        ):
            storage.bind_client_workspace("client-x", "ws-1")


class TestPersonalWorkspace:
    def _user(self, user_id="pw-user-1", email="pw@example.com") -> User:
        return User(user_id=user_id, email=email, display_name="PW")

    def test_get_returns_none_when_absent(self, storage):
        assert storage.get_personal_workspace("nobody") is None

    def test_ensure_creates_deterministic_workspace_with_owner_member(self, storage):
        user = self._user()
        workspace = storage.ensure_personal_workspace(user)
        assert workspace.workspace_id == f"personal-{user.user_id}"
        assert workspace.name == "pw@example.com's Personal"
        assert workspace.is_personal is True
        assert workspace.owner_user_id == user.user_id
        member = storage.get_workspace_member(workspace.workspace_id, user.user_id)
        assert member is not None
        assert member.role is WorkspaceRole.owner

    def test_ensure_is_idempotent(self, storage):
        user = self._user()
        first = storage.ensure_personal_workspace(user)
        second = storage.ensure_personal_workspace(user)
        assert second.workspace_id == first.workspace_id
        assert [w.workspace_id for w in storage.list_workspaces_for_user(user.user_id)] == [
            first.workspace_id
        ]

    def test_ensure_repairs_missing_owner_membership(self, storage):
        """A Personal workspace META without its owner MEMBER row (partial
        prior write) is repaired on the next ensure call rather than left to
        break membership-dependent auth flows."""
        user = self._user(user_id="partial-user")
        storage.put_workspace(
            Workspace(
                workspace_id=f"personal-{user.user_id}",
                name="pw@example.com's Personal",
                owner_user_id=user.user_id,
                is_personal=True,
            )
        )
        assert storage.get_workspace_member(f"personal-{user.user_id}", user.user_id) is None

        workspace = storage.ensure_personal_workspace(user)
        assert workspace.workspace_id == f"personal-{user.user_id}"
        member = storage.get_workspace_member(workspace.workspace_id, user.user_id)
        assert member is not None
        assert member.role is WorkspaceRole.owner

    def test_ensure_repairs_non_owner_membership_role(self, storage):
        """Personal-workspace invariant: the owner's MEMBER row always carries
        role=owner — a drifted role is repaired (preserving joined_at) so the
        login and workspace-token paths stamp consistent claims."""
        user = self._user(user_id="drifted-role-user")
        workspace = storage.ensure_personal_workspace(user)
        storage.add_workspace_member(workspace.workspace_id, user.user_id, WorkspaceRole.member)

        storage.ensure_personal_workspace(user)
        member = storage.get_workspace_member(workspace.workspace_id, user.user_id)
        assert member.role is WorkspaceRole.owner

    def test_get_workspace_member_uses_consistent_read(self, storage):
        """Wire-level pin: membership reads gate auth decisions moments after
        the MEMBER write, so the lookup must be strongly consistent — a
        refactor must not silently drop the flag."""
        from unittest.mock import patch

        with patch.object(storage.table, "get_item", return_value={}) as get_item:
            assert storage.get_workspace_member("ws-x", "u-x") is None
        assert get_item.call_args.kwargs["ConsistentRead"] is True

    def test_get_finds_migration_era_random_id_workspace(self, storage):
        """Personal workspaces created by the #490 migration have random ids —
        they must be found via the WorkspaceMemberIndex fallback and never
        duplicated by ensure_personal_workspace."""
        user = self._user(user_id="migrated-user")
        legacy = Workspace(
            workspace_id="rand-legacy-id",
            name="pw@example.com's Personal",
            owner_user_id=user.user_id,
            is_personal=True,
        )
        storage.put_workspace(legacy)
        storage.add_workspace_member(legacy.workspace_id, user.user_id, WorkspaceRole.owner)

        assert storage.get_personal_workspace(user.user_id).workspace_id == "rand-legacy-id"
        assert storage.ensure_personal_workspace(user).workspace_id == "rand-legacy-id"

    def test_get_rejects_squatted_deterministic_id(self, storage):
        """An item squatting on the ``personal-{user_id}`` key that is not a
        Personal workspace owned by that user must never be returned — that
        would cross tenancy boundaries when auth flows bind to it."""
        user = self._user(user_id="squatted-user")
        storage.put_workspace(
            Workspace(
                workspace_id=f"personal-{user.user_id}",
                name="Not Actually Personal",
                owner_user_id="attacker",
                is_personal=False,
            )
        )
        assert storage.get_personal_workspace(user.user_id) is None

        # A legitimate migration-era Personal workspace is still found via the
        # GSI fallback even with the deterministic key squatted.
        legit = Workspace(
            workspace_id="legit-random-id",
            name="pw@example.com's Personal",
            owner_user_id=user.user_id,
            is_personal=True,
        )
        storage.put_workspace(legit)
        storage.add_workspace_member(legit.workspace_id, user.user_id, WorkspaceRole.owner)
        assert storage.get_personal_workspace(user.user_id).workspace_id == "legit-random-id"

    def test_get_skips_shared_workspaces_in_fallback(self, storage):
        """Membership in a shared (non-personal) workspace must not satisfy the
        Personal-workspace lookup."""
        user = self._user(user_id="shared-only-user")
        shared = Workspace(workspace_id="ws-shared", name="Team", owner_user_id="someone-else")
        storage.put_workspace(shared)
        storage.add_workspace_member(shared.workspace_id, user.user_id, WorkspaceRole.member)
        assert storage.get_personal_workspace(user.user_id) is None


class TestWorkspaceStampedTokens:
    def test_create_token_pair_stamps_workspace(self, storage):
        access, refresh = storage.create_token_pair(
            "client-1", "memories:read", workspace_id="ws-1", workspace_role="admin"
        )
        for token in (access, refresh):
            stored = storage.get_token(token.jti)
            assert stored.workspace_id == "ws-1"
            assert stored.workspace_role == "admin"

    def test_create_token_pair_defaults_claim_free(self, storage):
        access, _ = storage.create_token_pair("client-1", "memories:read")
        stored = storage.get_token(access.jti)
        assert stored.workspace_id is None
        assert stored.workspace_role is None

    def test_create_access_token_stamps_workspace(self, storage):
        access = storage.create_access_token(
            "client-1", "memories:read", workspace_id="ws-1", workspace_role="member"
        )
        stored = storage.get_token(access.jti)
        assert stored.workspace_id == "ws-1"
        assert stored.workspace_role == "member"
