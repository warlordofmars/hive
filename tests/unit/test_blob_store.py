# Copyright (c) 2026 John Carter. All rights reserved.
"""Unit tests for the S3-backed BlobStore (#497)."""

from __future__ import annotations

import base64
import hashlib
import os
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import boto3
import pytest
from botocore.exceptions import ClientError

os.environ.setdefault("HIVE_BLOBS_BUCKET", "hive-blobs-test")
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_ACCESS_KEY_ID", "test")
os.environ.setdefault("AWS_SECRET_ACCESS_KEY", "test")

from moto import mock_aws

from hive.blob_store import (
    INLINE_TEXT_THRESHOLD_BYTES,
    MAX_BLOB_SIZE_BYTES,
    PENDING_PREFIX,
    BlobStore,
)


@pytest.fixture()
def blob_store():
    """BlobStore backed by a fresh moto-mocked S3 bucket."""
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="hive-blobs-test")
        yield BlobStore(bucket_name="hive-blobs-test")


class TestBlobStore:
    def test_thresholds_are_sensible_defaults(self):
        # 100 KB inline threshold sits well under DynamoDB's 400 KB
        # item cap so the rest of the META item (tags, timestamps,
        # GSI keys) can never tip the total over.
        assert INLINE_TEXT_THRESHOLD_BYTES == 100 * 1024
        # 10 MB cap matches Lambda's binary-invoke payload ceiling
        # with headroom for MCP framing.
        assert MAX_BLOB_SIZE_BYTES == 10 * 1024 * 1024

    def test_put_uploads_and_returns_s3_uri(self, blob_store):
        uri = blob_store.put(owner="user-1", memory_id="mem-1", body=b"hello world")
        assert uri == "s3://hive-blobs-test/user-1/mem-1"

    def test_get_returns_body_written_by_put(self, blob_store):
        blob_store.put(owner="user-1", memory_id="mem-1", body=b"hello world")
        assert blob_store.get("user-1", "mem-1") == b"hello world"

    def test_put_stores_content_type_for_binary(self, blob_store):
        blob_store.put(
            owner="user-1",
            memory_id="mem-png",
            body=b"\x89PNG\r\n\x1a\n",
            content_type="image/png",
        )
        # moto reports the stored content-type via HeadObject — we
        # only check PUT succeeded (no raise) and bytes round-trip.
        assert blob_store.get("user-1", "mem-png") == b"\x89PNG\r\n\x1a\n"

    def test_delete_removes_the_object(self, blob_store):
        from botocore.exceptions import ClientError

        blob_store.put(owner="user-1", memory_id="mem-1", body=b"x")
        blob_store.delete(owner="user-1", memory_id="mem-1")
        # botocore raises ClientError (NoSuchKey) on GET of a
        # missing object — the BlobStore doesn't swallow that.
        with pytest.raises(ClientError):
            blob_store.get("user-1", "mem-1")

    def test_owner_prefix_keeps_tenants_isolated_by_key(self, blob_store):
        # Same memory_id under two owners must land at different
        # S3 keys so the IAM policy (which happens to be unscoped
        # in this moto harness) can't cross-leak in production.
        blob_store.put(owner="user-a", memory_id="same-id", body=b"A")
        blob_store.put(owner="user-b", memory_id="same-id", body=b"B")
        assert blob_store.get("user-a", "same-id") == b"A"
        assert blob_store.get("user-b", "same-id") == b"B"

    def test_bucket_property_exposes_configured_bucket(self, blob_store):
        assert blob_store.bucket == "hive-blobs-test"

    def test_default_bucket_comes_from_env(self, monkeypatch):
        # Env-var override path — covers the `or os.environ.get`
        # fallback in __init__.
        monkeypatch.setenv("HIVE_BLOBS_BUCKET", "env-bucket")
        store = BlobStore()
        assert store.bucket == "env-bucket"

    def test_missing_bucket_raises_value_error(self, monkeypatch):
        monkeypatch.delenv("HIVE_BLOBS_BUCKET", raising=False)
        with pytest.raises(ValueError, match="HIVE_BLOBS_BUCKET"):
            BlobStore()


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "GetObject")


def _query(url: str) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}


@pytest.fixture()
def us_east_store(blob_store):
    """Like ``blob_store`` but with the region pinned, independent of ``AWS_REGION``."""
    return BlobStore(bucket_name="hive-blobs-test", region="us-east-1")


class TestDirectTransfer:
    """Presigned URLs + pending-upload helpers for direct transfer (#718 / #719)."""

    def test_presign_client_is_separate_and_pinned_to_regional_endpoint(self, us_east_store):
        presign = us_east_store._presign_s3
        assert presign is not us_east_store._s3
        assert presign.meta.endpoint_url == "https://s3.us-east-1.amazonaws.com"
        assert presign.meta.region_name == "us-east-1"
        assert presign.meta.config.signature_version == "s3v4"
        assert presign.meta.config.s3 == {"addressing_style": "virtual"}

    def test_injected_client_is_used_for_presigning_too(self):
        client = MagicMock()
        store = BlobStore(bucket_name="b", _s3_client=client)
        assert store._s3 is client
        assert store._presign_s3 is client

    def test_presign_host_is_regional_virtual_hosted(self, us_east_store):
        assert us_east_store.presign_host == "hive-blobs-test.s3.us-east-1.amazonaws.com"
        url = us_east_store.presign_get(
            "o", "m", content_type="image/png", filename="a.png", expires_in=60
        )
        assert urlsplit(url).hostname == "hive-blobs-test.s3.us-east-1.amazonaws.com"

    def test_presign_host_follows_region(self):
        store = BlobStore(bucket_name="b", region="eu-west-2", _s3_client=MagicMock())
        assert store.presign_host == "b.s3.eu-west-2.amazonaws.com"

    def test_region_defaults_to_aws_region_env(self, monkeypatch):
        monkeypatch.setenv("AWS_REGION", "ap-southeast-2")
        store = BlobStore(bucket_name="b", _s3_client=MagicMock())
        assert store.presign_host == "b.s3.ap-southeast-2.amazonaws.com"

    def test_pending_key_lives_under_the_pending_prefix(self, blob_store):
        assert PENDING_PREFIX == "pending/"
        assert blob_store.pending_key("ws-1", "up-1") == "pending/ws-1/up-1"

    def test_presign_put_signs_size_type_and_checksum(self, blob_store):
        sha_b64 = base64.b64encode(hashlib.sha256(b"png").digest()).decode()
        url = blob_store.presign_put(
            "pending/ws-1/up-1",
            content_type="image/png",
            size=3,
            sha256_b64=sha_b64,
            expires_in=600,
        )
        parts = urlsplit(url)
        assert parts.scheme == "https"
        assert parts.hostname == blob_store.presign_host
        assert parts.path == "/pending/ws-1/up-1"
        query = _query(url)
        assert query["X-Amz-Expires"] == "600"
        signed = query["X-Amz-SignedHeaders"].split(";")
        for header in ("content-length", "content-type", "host", "x-amz-checksum-sha256"):
            assert header in signed

    def test_presign_put_passes_declared_upload_to_boto(self):
        client = MagicMock()
        client.generate_presigned_url.return_value = "https://signed"
        store = BlobStore(bucket_name="b", _s3_client=client)
        url = store.presign_put(
            "pending/o/u", content_type="image/gif", size=42, sha256_b64="c2hh", expires_in=900
        )
        assert url == "https://signed"
        client.generate_presigned_url.assert_called_once_with(
            "put_object",
            Params={
                "Bucket": "b",
                "Key": "pending/o/u",
                "ContentType": "image/gif",
                "ContentLength": 42,
                "ChecksumSHA256": "c2hh",
            },
            ExpiresIn=900,
        )

    def test_presign_get_serves_an_attachment(self, blob_store):
        url = blob_store.presign_get(
            "ws-1",
            "mem-1",
            content_type="image/svg+xml",
            filename="logo.svg",
            expires_in=60,
        )
        parts = urlsplit(url)
        assert parts.hostname == blob_store.presign_host
        assert parts.path == "/ws-1/mem-1"
        query = _query(url)
        assert query["response-content-type"] == "image/svg+xml"
        assert query["response-content-disposition"] == 'attachment; filename="logo.svg"'
        assert query["X-Amz-Expires"] == "60"

    def test_read_object_returns_the_bytes(self, blob_store):
        blob_store._s3.put_object(Bucket="hive-blobs-test", Key="pending/o/u", Body=b"abc")
        assert blob_store.read_object("pending/o/u", max_bytes=3) == b"abc"

    def test_read_object_missing_returns_none(self, blob_store):
        assert blob_store.read_object("pending/o/nothing", max_bytes=10) is None

    def test_read_object_404_code_returns_none(self):
        client = MagicMock()
        client.get_object.side_effect = _client_error("404")
        store = BlobStore(bucket_name="b", _s3_client=client)
        assert store.read_object("k", max_bytes=10) is None

    def test_read_object_other_client_error_is_raised(self):
        client = MagicMock()
        client.get_object.side_effect = _client_error("AccessDenied")
        store = BlobStore(bucket_name="b", _s3_client=client)
        with pytest.raises(ClientError, match="AccessDenied"):
            store.read_object("k", max_bytes=10)

    def test_read_object_oversize_raises_without_reading(self):
        body = MagicMock()
        client = MagicMock()
        client.get_object.return_value = {"ContentLength": 11, "Body": body}
        store = BlobStore(bucket_name="b", _s3_client=client)
        with pytest.raises(ValueError, match="object is 11 bytes; at most 10 allowed"):
            store.read_object("k", max_bytes=10)
        body.close.assert_called_once_with()
        body.read.assert_not_called()

    def test_read_object_oversize_against_s3(self, blob_store):
        blob_store._s3.put_object(Bucket="hive-blobs-test", Key="pending/o/big", Body=b"x" * 11)
        with pytest.raises(ValueError, match="at most 10 allowed"):
            blob_store.read_object("pending/o/big", max_bytes=10)

    def test_read_object_without_content_length_reads_body(self):
        body = MagicMock()
        body.read.return_value = b"data"
        client = MagicMock()
        client.get_object.return_value = {"Body": body}
        store = BlobStore(bucket_name="b", _s3_client=client)
        assert store.read_object("k", max_bytes=10) == b"data"

    def test_delete_object_removes_the_key(self, blob_store):
        blob_store._s3.put_object(Bucket="hive-blobs-test", Key="pending/o/u", Body=b"abc")
        blob_store.delete_object("pending/o/u")
        assert blob_store.read_object("pending/o/u", max_bytes=10) is None

    def test_delete_object_is_idempotent(self, blob_store):
        blob_store.delete_object("pending/o/never-existed")
