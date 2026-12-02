# Copyright (c) 2026 John Carter. All rights reserved.
"""Unit tests for direct-upload reservations (#718).

Covers the ``BlobUpload`` model, the ``Memory.sha256`` field and the
``HiveStorage`` reservation methods (moto-mocked DynamoDB).
"""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import patch

import boto3
import pytest
from botocore.exceptions import ClientError

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")

from moto import mock_aws

from hive.models import BlobUpload, Memory
from hive.storage import HiveStorage

TABLE = "hive-blob-upload-test"
SHA = "ab" * 32


def _upload(**overrides: Any) -> BlobUpload:
    now = datetime.now(timezone.utc)
    fields: dict[str, Any] = {
        "key": "images/logo.png",
        "scope": "ws-1",
        "owner_client_id": "client-1",
        "content_type": "image/png",
        "size_bytes": 1234,
        "sha256": SHA,
        "object_key": "pending/ws-1/up-1",
        "upload_expires_at": now + timedelta(minutes=15),
        "commit_deadline": now + timedelta(minutes=30),
    }
    fields.update(overrides)
    return BlobUpload(**fields)


def _full_upload(**overrides: Any) -> BlobUpload:
    now = datetime.now(timezone.utc)
    fields: dict[str, Any] = {
        "upload_id": "up-1",
        "owner_user_id": "user-1",
        "workspace_id": "ws-1",
        "tags": ["design", "logo"],
        "memory_expires_at": now + timedelta(days=30),
        "created_at": now,
    }
    fields.update(overrides)
    return _upload(**fields)


def _throttled(operation: str) -> ClientError:
    return ClientError(
        {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "slow"}},
        operation,
    )


# ---------------------------------------------------------------------------
# BlobUpload model
# ---------------------------------------------------------------------------


class TestBlobUploadModel:
    def test_defaults(self):
        a, b = _upload(), _upload()
        assert a.upload_id and a.upload_id != b.upload_id
        assert a.tags == []
        assert a.owner_user_id is None
        assert a.workspace_id is None
        assert a.memory_expires_at is None
        assert a.created_at.tzinfo is not None

    def test_to_dynamo_full(self):
        upload = _full_upload()
        item = upload.to_dynamo()
        deadline_epoch = int(upload.commit_deadline.timestamp())
        assert item == {
            "PK": "BLOBUPLOAD#images/logo.png",
            "SK": "META",
            "key": "images/logo.png",
            "upload_id": "up-1",
            "scope": "ws-1",
            "owner_client_id": "client-1",
            "owner_user_id": "user-1",
            "workspace_id": "ws-1",
            "content_type": "image/png",
            "size_bytes": 1234,
            "sha256": SHA,
            "tags": ["design", "logo"],
            "memory_expires_at": upload.memory_expires_at.isoformat(),
            "object_key": "pending/ws-1/up-1",
            "created_at": upload.created_at.isoformat(),
            "upload_expires_at": upload.upload_expires_at.isoformat(),
            "commit_deadline": upload.commit_deadline.isoformat(),
            "commit_deadline_epoch": deadline_epoch,
            # DynamoDB TTL cleans the item up a day after the deadline.
            "ttl": deadline_epoch + 24 * 3600,
        }

    def test_to_dynamo_omits_unset_optional_fields(self):
        item = _upload().to_dynamo()
        for absent in ("owner_user_id", "workspace_id", "memory_expires_at"):
            assert absent not in item
        assert item["tags"] == []

    def test_round_trip_full(self):
        upload = _full_upload()
        assert BlobUpload.from_dynamo(upload.to_dynamo()) == upload

    def test_round_trip_minimal(self):
        upload = _upload()
        assert BlobUpload.from_dynamo(upload.to_dynamo()) == upload

    def test_from_dynamo_tolerates_missing_tags(self):
        item = _upload().to_dynamo()
        del item["tags"]
        assert BlobUpload.from_dynamo(item).tags == []

    def test_from_dynamo_coerces_decimal_size(self):
        from decimal import Decimal

        item = _upload().to_dynamo()
        item["size_bytes"] = Decimal("1234")
        restored = BlobUpload.from_dynamo(item)
        assert restored.size_bytes == 1234
        assert isinstance(restored.size_bytes, int)

    def test_is_expired_before_deadline(self):
        assert _upload().is_expired is False

    def test_is_expired_after_deadline(self):
        past = datetime.now(timezone.utc) - timedelta(seconds=1)
        assert _upload(commit_deadline=past).is_expired is True

    def test_is_expired_at_exactly_the_deadline(self):
        deadline = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
        upload = _upload(commit_deadline=deadline)
        with patch("hive.models._now_utc", return_value=deadline):
            assert upload.is_expired is True
        with patch("hive.models._now_utc", return_value=deadline - timedelta(microseconds=1)):
            assert upload.is_expired is False


# ---------------------------------------------------------------------------
# Memory.sha256
# ---------------------------------------------------------------------------


class TestMemorySha256:
    def test_round_trip_with_sha256(self):
        m = Memory(
            key="img",
            value="",
            owner_client_id="c1",
            value_type="image",
            s3_uri="s3://b/o/m",
            content_type="image/png",
            size_bytes=10,
            sha256=SHA,
        )
        item = m.to_dynamo_meta()
        assert item["sha256"] == SHA
        assert Memory.from_dynamo(item).sha256 == SHA

    def test_absent_by_default(self):
        m = Memory(key="k", value="v", owner_client_id="c1")
        assert m.sha256 is None
        item = m.to_dynamo_meta()
        assert "sha256" not in item
        assert Memory.from_dynamo(item).sha256 is None


# ---------------------------------------------------------------------------
# HiveStorage reservation methods
# ---------------------------------------------------------------------------


@pytest.fixture()
def storage():
    """HiveStorage backed by a fresh moto-mocked table (main key only)."""
    with mock_aws():
        ddb = boto3.client("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE,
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
        yield HiveStorage(table_name=TABLE, region="us-east-1")


def _raw_item(storage: HiveStorage, key: str) -> dict[str, Any] | None:
    return storage.table.get_item(Key={"PK": f"BLOBUPLOAD#{key}", "SK": "META"}).get("Item")


class TestPutBlobUpload:
    def test_fresh_write(self, storage):
        upload = _full_upload()
        assert storage.put_blob_upload(upload) is True
        assert storage.get_blob_upload(upload.key) == upload

    def test_same_scope_replaces_live_reservation(self, storage):
        first = _upload(upload_id="up-1")
        second = _upload(upload_id="up-2", size_bytes=99)
        assert storage.put_blob_upload(first) is True
        assert storage.put_blob_upload(second) is True
        stored = storage.get_blob_upload(first.key)
        assert stored is not None
        assert stored.upload_id == "up-2"
        assert stored.size_bytes == 99

    def test_other_scope_blocked_by_live_reservation(self, storage):
        first = _upload(upload_id="up-1", scope="ws-1")
        intruder = _upload(upload_id="up-2", scope="ws-2")
        assert storage.put_blob_upload(first) is True
        assert storage.put_blob_upload(intruder) is False
        stored = storage.get_blob_upload(first.key)
        assert stored is not None
        assert stored.upload_id == "up-1"
        assert stored.scope == "ws-1"

    def test_other_scope_takes_over_after_commit_deadline(self, storage):
        past = datetime.now(timezone.utc) - timedelta(minutes=1)
        stale = _upload(
            upload_id="up-1",
            scope="ws-1",
            upload_expires_at=past - timedelta(minutes=15),
            commit_deadline=past,
        )
        fresh = _upload(upload_id="up-2", scope="ws-2")
        assert storage.put_blob_upload(stale) is True
        assert storage.put_blob_upload(fresh) is True
        stored = storage.get_blob_upload(fresh.key)
        assert stored is not None
        assert stored.upload_id == "up-2"
        assert stored.scope == "ws-2"

    def test_reservations_are_per_key(self, storage):
        assert storage.put_blob_upload(_upload(key="a.png", scope="ws-1")) is True
        assert storage.put_blob_upload(_upload(key="b.png", scope="ws-2")) is True

    def test_non_conditional_client_error_is_raised(self, storage):
        with (
            patch.object(storage.table, "put_item", side_effect=_throttled("PutItem")),
            pytest.raises(ClientError, match="ProvisionedThroughputExceeded"),
        ):
            storage.put_blob_upload(_upload())


class TestGetBlobUpload:
    def test_missing_returns_none(self, storage):
        assert storage.get_blob_upload("never-reserved.png") is None

    def test_expired_returns_none(self, storage):
        past = datetime.now(timezone.utc) - timedelta(seconds=5)
        upload = _upload(commit_deadline=past, upload_expires_at=past)
        assert storage.put_blob_upload(upload) is True
        # The item is still there until TTL cleanup, but it is dead.
        assert _raw_item(storage, upload.key) is not None
        assert storage.get_blob_upload(upload.key) is None

    def test_live_returns_model(self, storage):
        upload = _full_upload()
        storage.put_blob_upload(upload)
        stored = storage.get_blob_upload(upload.key)
        assert isinstance(stored, BlobUpload)
        assert stored == upload
        assert isinstance(stored.size_bytes, int)


class TestDeleteBlobUpload:
    def test_deletes_when_upload_id_matches(self, storage):
        upload = _upload(upload_id="up-1")
        storage.put_blob_upload(upload)
        storage.delete_blob_upload(upload.key, "up-1")
        assert _raw_item(storage, upload.key) is None

    def test_mismatched_upload_id_is_a_silent_no_op(self, storage):
        upload = _upload(upload_id="up-2")
        storage.put_blob_upload(upload)
        # A stale committer (or a replaced reservation) must not delete the
        # reservation that superseded it.
        storage.delete_blob_upload(upload.key, "up-1")
        item = _raw_item(storage, upload.key)
        assert item is not None
        assert item["upload_id"] == "up-2"

    def test_missing_reservation_is_a_silent_no_op(self, storage):
        storage.delete_blob_upload("never-reserved.png", "up-1")
        assert _raw_item(storage, "never-reserved.png") is None

    def test_other_client_error_is_raised(self, storage):
        with (
            patch.object(storage.table, "delete_item", side_effect=_throttled("DeleteItem")),
            pytest.raises(ClientError, match="ProvisionedThroughputExceeded"),
        ):
            storage.delete_blob_upload("k", "up-1")


class TestBlobUploadClaim:
    def test_claim_succeeds_once_then_blocks_a_second_committer(self, storage):
        storage.put_blob_upload(_upload(upload_id="up-1"))
        assert storage.claim_blob_upload("images/logo.png", "up-1") is True
        assert storage.claim_blob_upload("images/logo.png", "up-1") is False
        assert int(_raw_item(storage, "images/logo.png")["claimed_until"]) > 0

    def test_claim_fails_for_replaced_or_missing_reservation(self, storage):
        storage.put_blob_upload(_upload(upload_id="up-2"))
        assert storage.claim_blob_upload("images/logo.png", "up-1") is False
        assert storage.claim_blob_upload("never-reserved.png", "up-1") is False

    def test_expired_claim_can_be_reclaimed(self, storage):
        storage.put_blob_upload(_upload(upload_id="up-1"))
        assert storage.claim_blob_upload("images/logo.png", "up-1", lease_seconds=-5) is True
        assert storage.claim_blob_upload("images/logo.png", "up-1") is True

    def test_release_allows_a_retry(self, storage):
        storage.put_blob_upload(_upload(upload_id="up-1"))
        assert storage.claim_blob_upload("images/logo.png", "up-1") is True
        storage.release_blob_upload_claim("images/logo.png", "up-1")
        assert "claimed_until" not in _raw_item(storage, "images/logo.png")
        assert storage.claim_blob_upload("images/logo.png", "up-1") is True

    def test_release_for_other_upload_is_a_silent_no_op(self, storage):
        storage.put_blob_upload(_upload(upload_id="up-2"))
        storage.claim_blob_upload("images/logo.png", "up-2")
        storage.release_blob_upload_claim("images/logo.png", "up-1")
        assert "claimed_until" in _raw_item(storage, "images/logo.png")

    def test_same_scope_cannot_replace_while_claimed(self, storage):
        storage.put_blob_upload(_upload(upload_id="up-1"))
        storage.claim_blob_upload("images/logo.png", "up-1")
        assert storage.put_blob_upload(_upload(upload_id="up-2")) is False
        assert storage.get_blob_upload("images/logo.png").upload_id == "up-1"

    def test_same_scope_can_replace_after_claim_expires(self, storage):
        storage.put_blob_upload(_upload(upload_id="up-1"))
        storage.claim_blob_upload("images/logo.png", "up-1", lease_seconds=-5)
        assert storage.put_blob_upload(_upload(upload_id="up-2")) is True

    def test_claim_non_conditional_error_is_raised(self, storage):
        with (
            patch.object(storage.table, "update_item", side_effect=_throttled("UpdateItem")),
            pytest.raises(ClientError, match="ProvisionedThroughputExceeded"),
        ):
            storage.claim_blob_upload("images/logo.png", "up-1")

    def test_release_non_conditional_error_is_raised(self, storage):
        with (
            patch.object(storage.table, "update_item", side_effect=_throttled("UpdateItem")),
            pytest.raises(ClientError, match="ProvisionedThroughputExceeded"),
        ):
            storage.release_blob_upload_claim("images/logo.png", "up-1")

    def test_deadline_takeover_still_blocked_while_claimed(self, storage):
        past = datetime.now(timezone.utc) - timedelta(seconds=5)
        stale = _upload(
            upload_id="up-1",
            scope="ws-1",
            upload_expires_at=past - timedelta(minutes=15),
            commit_deadline=past,
        )
        storage.put_blob_upload(stale)
        # A commit claimed just before the deadline is still publishing.
        assert storage.claim_blob_upload(stale.key, "up-1") is True
        assert storage.put_blob_upload(_upload(upload_id="up-2", scope="ws-2")) is False
        assert _raw_item(storage, stale.key)["upload_id"] == "up-1"
