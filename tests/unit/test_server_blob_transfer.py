# Copyright (c) 2026 John Carter. All rights reserved.
"""
Unit tests for the direct blob-transfer MCP tools in server.py
(#718 blob_upload_url / blob_commit, #719 blob_download_url, #720 share_file)
and the shared blob-write helpers ``remember_blob`` was refactored onto.

Reuses the moto-backed ``server_env`` / ``workspace_env`` fixtures from
``test_server``. The client's presigned PUT is simulated by writing the
object straight to the reservation's ``object_key`` with boto3, and
``share_file``'s network fetch is replaced with an ``AsyncMock``.
"""

from __future__ import annotations

import base64
import hashlib
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit

import boto3
import pytest
from fastmcp.exceptions import ToolError

from tests.unit.test_server import (  # noqa: F401 — fixtures are discovered by name
    _body,
    _hive_meta,
    _make_ctx,
    server_env,
    workspace_env,
)

_BUCKET = "test-blob-transfer"

# A real 32×32 RGBA PNG so magic-byte sniffing (and real clients) accept it.
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAYAAABzenr0AAAALUlEQVR42u3OIQEAAAgD"
    "sOckMa0gxs3E/JLZqxIQEBAQEBAQEBAQEBAQEGgHHn/LhHlnLcV4AAAAAElFTkSuQmCC"
)
_PNG_SHA = hashlib.sha256(_PNG).hexdigest()
_PNG_SHA_B64 = base64.b64encode(hashlib.sha256(_PNG).digest()).decode()
# 1×1 transparent PNG — smaller than _PNG, used to exercise size growth.
_PNG_1PX_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9Q"
    "DwADhgGAWjR9awAAAABJRU5ErkJggg=="
)
_THIRTY_DAYS = timedelta(days=30)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


@pytest.fixture()
def bucket(monkeypatch):
    """moto S3 bucket wired up as the blob store (call inside a moto fixture)."""
    monkeypatch.setenv("HIVE_BLOBS_BUCKET", _BUCKET)
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.delenv("HIVE_BLOB_DEFAULT_TTL_SECONDS", raising=False)
    boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=_BUCKET)
    return _BUCKET


@pytest.fixture()
def blob_env(server_env, bucket):  # noqa: F811
    return server_env


@pytest.fixture()
def ws_blob_env(workspace_env, bucket):  # noqa: F811
    return workspace_env


@pytest.fixture()
def logged_events(monkeypatch):
    """Capture every ActivityEvent passed to server._log (still recorded)."""
    import hive.server as server

    events: list[Any] = []
    original = server._log

    def _capture(storage, event):
        events.append(event)
        original(storage, event)

    monkeypatch.setattr(server, "_log", _capture)
    return events


def _s3():
    return boto3.client("s3", region_name="us-east-1")


def _pending_keys() -> list[str]:
    resp = _s3().list_objects_v2(Bucket=_BUCKET, Prefix="pending/")
    return [o["Key"] for o in resp.get("Contents", [])]


def _simulate_put(storage, key: str, body: bytes) -> None:
    """Stand in for the client's presigned PUT."""
    upload = storage.get_blob_upload(key)
    assert upload is not None
    _s3().put_object(Bucket=_BUCKET, Key=upload.object_key, Body=body)


def _issue_jwt(
    storage,
    *,
    owner_user_id: str | None,
    workspace_id: str | None = None,
    delete_client: bool = False,
) -> tuple[str, str]:
    """Register a client + token; return ``(client_id, jwt)``."""
    from hive.auth.tokens import issue_jwt
    from hive.models import OAuthClient, Token

    client = OAuthClient(client_name="Blob Transfer Client", owner_user_id=owner_user_id)
    storage.put_client(client)
    now = datetime.now(timezone.utc)
    token = Token(
        client_id=client.client_id,
        scope="memories:read memories:write",
        issued_at=now,
        expires_at=now + timedelta(hours=1),
        workspace_id=workspace_id,
        workspace_role="owner" if workspace_id else None,
    )
    storage.put_token(token)
    jwt = issue_jwt(token)
    if delete_client:
        storage.delete_client(client.client_id)
    return client.client_id, jwt


def _foreign_upload(key: str, scope: str):
    """A live reservation for ``key`` held by another scope."""
    from hive.models import BlobUpload

    now = datetime.now(timezone.utc)
    return BlobUpload(
        key=key,
        scope=scope,
        owner_client_id="client-other",
        owner_user_id="user-other",
        content_type="image/png",
        size_bytes=len(_PNG),
        sha256=_PNG_SHA,
        object_key="pending/user-other/abc",
        upload_expires_at=now + timedelta(minutes=15),
        commit_deadline=now + timedelta(minutes=75),
    )


async def _reserve(jwt: str, key: str, data: bytes = _PNG, **kwargs: Any) -> dict:
    from hive.server import blob_upload_url

    params: dict[str, Any] = {
        "content_type": "image/png",
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    params.update(kwargs)
    return _body(await blob_upload_url(key, ctx=_make_ctx(jwt), **params))


def _assert_close(actual: datetime | str | None, expected: datetime, tol_s: int = 60) -> None:
    assert actual is not None
    if isinstance(actual, str):
        actual = datetime.fromisoformat(actual)
    assert abs((actual - expected).total_seconds()) < tol_s


def _legacy_blob(storage, client_id: str, key: str, *, upload: bool = True):
    """A binary memory stored before sha256 was recorded."""
    from hive.models import Memory

    m = Memory(
        key=key,
        value="",
        value_type="image",
        content_type="image/png",
        size_bytes=len(_PNG),
        owner_client_id=client_id,
        owner_user_id="test-user",
    )
    if upload:
        m.s3_uri = storage.blob_store.put(
            owner="test-user", memory_id=m.memory_id, body=_PNG, content_type="image/png"
        )
    else:
        m.s3_uri = f"s3://{_BUCKET}/test-user/{m.memory_id}"
    storage.put_memory(m)
    return m


# ---------------------------------------------------------------------------
# Pure helpers: _file_result, _describe_file_arg
# ---------------------------------------------------------------------------


class TestFileResult:
    def test_shape_with_expiry_and_extra(self):
        from hive.models import Memory
        from hive.server import _file_result

        expires = datetime(2027, 1, 1, tzinfo=timezone.utc)
        m = Memory(
            key="k",
            value="",
            owner_client_id="c",
            tags=["a"],
            value_type="image",
            content_type="image/png",
            size_bytes=10,
            sha256="ab" * 32,
            expires_at=expires,
        )
        result = _file_result(m, "Stored", extra_field=1)
        assert result == {
            "key": "k",
            "status": "stored",
            "content_type": "image/png",
            "size": 10,
            "sha256": "ab" * 32,
            "tags": ["a"],
            "expires_at": expires.isoformat(),
            "version": m.version,
            "extra_field": 1,
        }

    def test_no_expiry_is_none(self):
        from hive.models import Memory
        from hive.server import _file_result

        m = Memory(
            key="k", value="", owner_client_id="c", value_type="image", content_type="image/png"
        )
        result = _file_result(m, "Updated")
        assert result["status"] == "updated"
        assert result["expires_at"] is None


class TestDescribeFileArg:
    def test_non_url_string(self):
        from hive.server import _describe_file_arg

        assert _describe_file_arg("file-abc123") == {
            "shape": "string",
            "looks_like_url": False,
            "length": 11,
            "host": None,
        }

    def test_https_string_logs_host_only(self):
        from hive.server import _describe_file_arg

        url = "https://files.oaiusercontent.com/file-1?sig=secret"
        shape = _describe_file_arg(url)
        assert shape == {
            "shape": "string",
            "looks_like_url": True,
            "length": len(url),
            "host": "files.oaiusercontent.com",
        }
        assert "secret" not in repr(shape)

    def test_dict_with_download_url(self):
        from hive.server import _describe_file_arg

        shape = _describe_file_arg(
            {
                "download_url": "https://files.oaiusercontent.com/x?sig=secret",
                "file_id": "file-1",
                "mime_type": "image/png",
                "file_name": "cat.png",
            }
        )
        assert shape == {
            "shape": "object",
            "keys": ["download_url", "file_id", "file_name", "mime_type"],
            "host": "files.oaiusercontent.com",
            "mime_type": "image/png",
            "file_name": "cat.png",
            "file_id": "file-1",
        }
        assert "secret" not in repr(shape)

    def test_dict_without_string_download_url(self):
        from hive.server import _describe_file_arg

        shape = _describe_file_arg({"file_id": "file-1", "download_url": 42})
        assert shape["shape"] == "object"
        assert shape["host"] is None
        assert shape["keys"] == ["download_url", "file_id"]
        assert shape["mime_type"] is None
        assert shape["file_name"] is None


# ---------------------------------------------------------------------------
# Shared write helpers: _write_blob_memory, _finish_blob_write
# ---------------------------------------------------------------------------


class TestWriteBlobMemory:
    async def test_new_non_image_is_blob_value_type(self, blob_env):
        from hive.server import _write_blob_memory

        storage, client_id, _ = blob_env
        action, memory = await _write_blob_memory(
            storage,
            client_id,
            key="pdf",
            raw=b"%PDF-1.4",
            content_type="application/pdf",
            tags=["t"],
            sha256="ff" * 32,
            operation="test",
        )
        assert action == "Stored"
        assert memory.value_type == "blob"
        stored = storage.get_memory_by_key("pdf")
        assert stored.sha256 == "ff" * 32
        assert stored.owner_user_id == "test-user"
        assert stored.expires_at is None

    async def test_new_missing_client_raises(self, blob_env):
        from hive.server import _write_blob_memory

        storage, _, _ = blob_env
        with pytest.raises(ToolError, match="Unable to load client record"):
            await _write_blob_memory(
                storage,
                "no-such-client",
                key="ghost",
                raw=_PNG,
                content_type="image/png",
                tags=[],
                sha256=_PNG_SHA,
                operation="test",
            )
        assert storage.get_memory_by_key("ghost") is None

    @pytest.mark.parametrize("which", ["check_memory_quota", "check_storage_quota"])
    async def test_new_quota_exceeded_raises(self, blob_env, which):
        from hive.quota import QuotaExceeded
        from hive.server import _write_blob_memory

        storage, client_id, _ = blob_env
        with (
            patch(f"hive.server.{which}", side_effect=QuotaExceeded("over quota")),
            pytest.raises(ToolError, match="over quota"),
        ):
            await _write_blob_memory(
                storage,
                client_id,
                key="q",
                raw=_PNG,
                content_type="image/png",
                tags=[],
                sha256=_PNG_SHA,
                operation="test",
            )
        assert storage.get_memory_by_key("q") is None

    async def test_update_growth_quota_exceeded_raises(self, blob_env):
        from hive.quota import QuotaExceeded
        from hive.server import _write_blob_memory

        storage, client_id, _ = blob_env
        await _write_blob_memory(
            storage,
            client_id,
            key="grow",
            raw=b"\x89PNG small",
            content_type="image/png",
            tags=[],
            sha256="00" * 32,
            operation="test",
        )
        with (
            patch("hive.server.check_storage_quota", side_effect=QuotaExceeded("no room")) as check,
            pytest.raises(ToolError, match="no room"),
        ):
            await _write_blob_memory(
                storage,
                client_id,
                key="grow",
                raw=_PNG,
                content_type="image/png",
                tags=[],
                sha256=_PNG_SHA,
                operation="test",
            )
        assert check.call_args.args[:2] == ("test-user", len(_PNG) - len(b"\x89PNG small"))
        assert storage.get_memory_by_key("grow").sha256 == "00" * 32

    async def test_update_shrink_skips_quota(self, blob_env):
        from hive.server import _write_blob_memory

        storage, client_id, _ = blob_env
        kwargs: dict[str, Any] = {
            "key": "shrink",
            "content_type": "image/png",
            "tags": [],
            "operation": "test",
        }
        await _write_blob_memory(storage, client_id, raw=_PNG, sha256=_PNG_SHA, **kwargs)
        with patch("hive.server.check_storage_quota") as check:
            action, memory = await _write_blob_memory(
                storage, client_id, raw=b"\x89PNG", sha256="11" * 32, **kwargs
            )
        check.assert_not_called()
        assert action == "Updated"
        assert memory.size_bytes == 4
        assert memory.sha256 == "11" * 32

    @pytest.mark.parametrize("existing", [False, True])
    async def test_put_memory_value_error_becomes_tool_error(self, blob_env, existing):
        from hive.server import _write_blob_memory

        storage, client_id, _ = blob_env
        kwargs: dict[str, Any] = {
            "key": "boom",
            "raw": _PNG,
            "content_type": "image/png",
            "tags": [],
            "sha256": _PNG_SHA,
            "operation": "my_op",
        }
        if existing:
            await _write_blob_memory(storage, client_id, **kwargs)
        metric = AsyncMock()
        with (
            patch("hive.storage.HiveStorage.put_memory", side_effect=ValueError("ddb error")),
            patch("hive.server.emit_metric", metric),
            pytest.raises(ToolError, match="ddb error"),
        ):
            await _write_blob_memory(storage, client_id, **kwargs)
        metric.assert_awaited_once_with("ToolErrors", operation="my_op")

    async def test_update_expiry_true_overwrites_expiry(self, blob_env):
        from hive.server import _write_blob_memory

        storage, client_id, _ = blob_env
        first_expiry = datetime.now(timezone.utc) + timedelta(days=1)
        kwargs: dict[str, Any] = {
            "key": "exp",
            "raw": _PNG,
            "content_type": "image/png",
            "tags": [],
            "sha256": _PNG_SHA,
            "operation": "test",
        }
        await _write_blob_memory(storage, client_id, expires_at=first_expiry, **kwargs)
        _assert_close(storage.get_memory_by_key("exp").expires_at, first_expiry, 2)

        # update_expiry defaults to True — a pinned re-write clears the expiry.
        action, _ = await _write_blob_memory(storage, client_id, expires_at=None, **kwargs)
        assert action == "Updated"
        assert storage.get_memory_by_key("exp").expires_at is None

    async def test_update_expiry_false_keeps_expiry(self, blob_env):
        from hive.server import _write_blob_memory

        storage, client_id, _ = blob_env
        first_expiry = datetime.now(timezone.utc) + timedelta(days=1)
        kwargs: dict[str, Any] = {
            "key": "keep",
            "raw": _PNG,
            "content_type": "image/png",
            "tags": [],
            "sha256": _PNG_SHA,
            "operation": "test",
        }
        await _write_blob_memory(storage, client_id, expires_at=first_expiry, **kwargs)
        await _write_blob_memory(storage, client_id, expires_at=None, update_expiry=False, **kwargs)
        _assert_close(storage.get_memory_by_key("keep").expires_at, first_expiry, 2)

    async def test_remember_blob_keeps_expiry_and_records_sha(self, blob_env):
        """remember_blob (update_expiry=False) never touches an existing expiry."""
        from hive.server import blob_commit, remember_blob

        storage, _, jwt = blob_env
        await _reserve(jwt, "rb-keep")
        _simulate_put(storage, "rb-keep", _PNG)
        await blob_commit("rb-keep", ctx=_make_ctx(jwt))
        expiry = storage.get_memory_by_key("rb-keep").expires_at
        assert expiry is not None

        await remember_blob("rb-keep", _PNG_1PX_B64, "image/png", ctx=_make_ctx(jwt))
        updated = storage.get_memory_by_key("rb-keep")
        assert updated.expires_at == expiry
        assert updated.sha256 == hashlib.sha256(base64.b64decode(_PNG_1PX_B64)).hexdigest()


class TestFinishBlobWrite:
    @pytest.mark.parametrize(
        "action,event_name", [("Stored", "memory_created"), ("Updated", "memory_updated")]
    )
    async def test_logs_event_type_and_extra(self, blob_env, logged_events, action, event_name):
        import time

        from hive.models import EventType, Memory
        from hive.server import _finish_blob_write

        storage, client_id, _ = blob_env
        m = Memory(
            key="fin",
            value="",
            owner_client_id=client_id,
            tags=["x"],
            value_type="image",
            content_type="image/png",
        )
        metric = AsyncMock()
        with patch("hive.server.emit_metric", metric):
            await _finish_blob_write(
                storage,
                client_id,
                operation="op",
                action=action,
                memory=m,
                t0=time.monotonic(),
                extra_log={"via": "test"},
            )
        (event,) = logged_events
        assert event.event_type == EventType(event_name)
        assert event.client_id == client_id
        assert event.metadata == {
            "key": "fin",
            "tags": ["x"],
            "content_type": "image/png",
            "via": "test",
        }
        names = [c.args[0] for c in metric.await_args_list]
        assert names == ["ToolInvocations", "StorageLatencyMs"]

    async def test_without_extra_log(self, blob_env, logged_events):
        import time

        from hive.models import Memory
        from hive.server import _finish_blob_write

        storage, client_id, _ = blob_env
        m = Memory(
            key="fin2",
            value="",
            owner_client_id=client_id,
            value_type="image",
            content_type="image/png",
        )
        await _finish_blob_write(
            storage, client_id, operation="op", action="Stored", memory=m, t0=time.monotonic()
        )
        assert set(logged_events[0].metadata) == {"key", "tags", "content_type"}


# ---------------------------------------------------------------------------
# _upload_scope
# ---------------------------------------------------------------------------


class TestUploadScope:
    async def test_user_scope(self, server_env):  # noqa: F811
        from hive.server import _auth, _upload_scope

        _, client_id, jwt = server_env
        storage, cid = await _auth(_make_ctx(jwt))
        assert cid == client_id
        assert _upload_scope(storage, cid) == ("user:test-user", "test-user", None)

    async def test_workspace_scope(self, workspace_env):  # noqa: F811
        from hive.server import _auth, _upload_scope

        _, _, jwt = workspace_env
        storage, cid = await _auth(_make_ctx(jwt))
        assert _upload_scope(storage, cid) == ("workspace:ws-a", "user-a", "ws-a")

    async def test_bare_client_scope(self, server_env):  # noqa: F811
        from hive.server import _auth, _upload_scope

        storage, _, _ = server_env
        client_id, jwt = _issue_jwt(storage, owner_user_id=None)
        storage, cid = await _auth(_make_ctx(jwt))
        assert _upload_scope(storage, cid) == (f"client:{client_id}", None, None)

    def test_missing_client_raises(self, server_env):  # noqa: F811
        from hive.server import _upload_scope

        storage, _, _ = server_env
        with pytest.raises(ToolError, match="Unable to load client record"):
            _upload_scope(storage, "no-such-client")


# ---------------------------------------------------------------------------
# blob_upload_url (#718)
# ---------------------------------------------------------------------------


class TestBlobUploadUrl:
    @pytest.mark.parametrize(
        "overrides,message",
        [
            ({"key": "   "}, "key must not be empty"),
            ({"content_type": "application/pdf"}, "content_type 'application/pdf' is not"),
            ({"size": 0}, "size must be between 1 and 10485760 bytes (0 given)"),
            ({"size": 10 * 1024 * 1024 + 1}, "size must be between 1 and 10485760"),
            ({"sha256": "abc"}, "sha256 must be the 64-character hex"),
            ({"pin": True, "ttl_seconds": 60}, "pass either pin=true or ttl_seconds"),
            ({"ttl_seconds": 0}, "ttl_seconds must be a positive"),
        ],
    )
    async def test_validation_errors(self, blob_env, overrides, message):
        from hive.server import blob_upload_url

        storage, _, jwt = blob_env
        params: dict[str, Any] = {
            "key": "val-key",
            "content_type": "image/png",
            "size": len(_PNG),
            "sha256": _PNG_SHA,
        }
        params.update(overrides)
        metric = AsyncMock()
        with (
            patch("hive.server.emit_metric", metric),
            pytest.raises(ToolError, match=re.escape(message)),
        ):
            await blob_upload_url(ctx=_make_ctx(jwt), **params)
        metric.assert_awaited_once_with("ToolErrors", operation="blob_upload_url")
        assert storage.get_blob_upload(params["key"]) is None

    async def test_existing_key_in_other_workspace_is_in_use(self, ws_blob_env):
        storage, _, jwt = ws_blob_env
        with pytest.raises(ToolError, match="Key 'foreign-key' is already in use"):
            await _reserve(jwt, "foreign-key")
        assert storage.get_blob_upload("foreign-key") is None

    async def test_quota_exceeded_for_new_key(self, blob_env):
        from hive.quota import QuotaExceeded

        storage, _, jwt = blob_env
        with (
            patch("hive.server.check_memory_quota", side_effect=QuotaExceeded("memory full")),
            pytest.raises(ToolError, match="memory full"),
        ):
            await _reserve(jwt, "q-new")
        assert storage.get_blob_upload("q-new") is None

    async def test_storage_quota_checked_for_new_key(self, blob_env):
        storage, _, jwt = blob_env
        with patch("hive.server.check_storage_quota") as check:
            await _reserve(jwt, "q-new-2")
        assert check.call_args.args[:2] == ("test-user", len(_PNG))

    async def test_quota_exceeded_when_growing_existing(self, blob_env):
        from hive.quota import QuotaExceeded
        from hive.server import remember_blob

        storage, _, jwt = blob_env
        await remember_blob("q-grow", _PNG_1PX_B64, "image/png", ctx=_make_ctx(jwt))
        old_size = storage.get_memory_by_key("q-grow").size_bytes
        with (
            patch("hive.server.check_memory_quota") as mem_check,
            patch(
                "hive.server.check_storage_quota", side_effect=QuotaExceeded("storage full")
            ) as check,
            pytest.raises(ToolError, match="storage full"),
        ):
            await _reserve(jwt, "q-grow")
        mem_check.assert_not_called()
        assert check.call_args.args[:2] == ("test-user", len(_PNG) - old_size)
        assert storage.get_blob_upload("q-grow") is None

    async def test_existing_not_growing_skips_quota(self, blob_env):
        from hive.server import remember_blob

        storage, _, jwt = blob_env
        await remember_blob(
            "q-same", base64.b64encode(_PNG).decode(), "image/png", ctx=_make_ctx(jwt)
        )
        with (
            patch("hive.server.check_memory_quota") as mem_check,
            patch("hive.server.check_storage_quota") as check,
        ):
            await _reserve(jwt, "q-same")
        mem_check.assert_not_called()
        check.assert_not_called()
        assert storage.get_blob_upload("q-same") is not None

    async def test_live_reservation_in_other_scope_is_in_use(self, blob_env):
        storage, _, jwt = blob_env
        assert storage.put_blob_upload(_foreign_upload("held", "user:someone-else"))
        metric = AsyncMock()
        with (
            patch("hive.server.emit_metric", metric),
            pytest.raises(ToolError, match="Key 'held' is already in use"),
        ):
            await _reserve(jwt, "held")
        metric.assert_any_await("ToolErrors", operation="blob_upload_url")
        assert storage.get_blob_upload("held").scope == "user:someone-else"

    async def test_same_scope_rerequest_replaces_reservation(self, blob_env):
        storage, _, jwt = blob_env
        first = await _reserve(jwt, "again")
        second = await _reserve(jwt, "again", ttl_seconds=120)
        assert first["upload_id"] != second["upload_id"]
        assert storage.get_blob_upload("again").upload_id == second["upload_id"]

    async def test_success_result_shape(self, blob_env):
        from hive.server import blob_upload_url

        storage, _, jwt = blob_env
        now = datetime.now(timezone.utc)
        result = await blob_upload_url(
            "shape-key",
            "IMAGE/PNG; charset=binary",
            len(_PNG),
            _PNG_SHA.upper(),
            tags=["t1", "t2"],
            ctx=_make_ctx(jwt),
        )
        body = _body(result)
        upload = storage.get_blob_upload("shape-key")
        assert upload is not None

        host = f"{_BUCKET}.s3.us-east-1.amazonaws.com"
        url = body["url"]
        parts = urlsplit(url)
        assert parts.scheme == "https"
        assert parts.hostname == host
        assert parts.path == f"/{upload.object_key}"
        assert upload.object_key == f"pending/test-user/{upload.upload_id}"
        assert parse_qs(parts.query)["X-Amz-Expires"] == ["900"]

        assert body["key"] == "shape-key"
        assert body["upload_id"] == upload.upload_id
        assert body["method"] == "PUT"
        assert body["host"] == host
        assert body["headers"] == {
            "Content-Type": "image/png",
            "x-amz-checksum-sha256": _PNG_SHA_B64,
        }
        assert body["content_type"] == "image/png"
        assert body["size"] == len(_PNG)
        assert body["sha256"] == _PNG_SHA
        _assert_close(body["expires_at"], now + timedelta(minutes=15))
        _assert_close(body["memory_expires_at"], now + _THIRTY_DAYS)
        assert body["curl"] == (
            "curl --fail-with-body -sS --upload-file <path> "
            "-H 'Content-Type: image/png' "
            f"-H 'x-amz-checksum-sha256: {_PNG_SHA_B64}' '{url}'"
        )
        assert body["next_step"] == (
            f"PUT the file (exactly {len(_PNG)} bytes) with both headers, then call "
            "blob_commit(key='shape-key') to verify it and make the memory visible."
        )
        assert "memory_quota" in _hive_meta(result)

        # The reservation carries everything blob_commit re-checks.
        assert upload.scope == "user:test-user"
        assert upload.content_type == "image/png"
        assert upload.size_bytes == len(_PNG)
        assert upload.sha256 == _PNG_SHA
        assert upload.tags == ["t1", "t2"]
        _assert_close(upload.memory_expires_at, now + _THIRTY_DAYS)
        _assert_close(upload.commit_deadline, now + timedelta(minutes=75))

    async def test_pin_has_no_memory_expiry(self, blob_env):
        storage, _, jwt = blob_env
        body = await _reserve(jwt, "pinned", pin=True)
        assert body["memory_expires_at"] is None
        assert storage.get_blob_upload("pinned").memory_expires_at is None

    async def test_custom_ttl(self, blob_env):
        _, _, jwt = blob_env
        body = await _reserve(jwt, "ttl", ttl_seconds=3600)
        _assert_close(body["memory_expires_at"], datetime.now(timezone.utc) + timedelta(hours=1))

    async def test_bare_client_pending_key_uses_client_id(self, server_env, bucket):  # noqa: F811
        storage, _, _ = server_env
        client_id, jwt = _issue_jwt(storage, owner_user_id=None)
        await _reserve(jwt, "bare")
        upload = storage.get_blob_upload("bare")
        assert upload.scope == f"client:{client_id}"
        assert upload.owner_user_id is None
        assert upload.object_key.startswith(f"pending/{client_id}/")

    async def test_workspace_reservation_scope(self, ws_blob_env):
        storage, _, jwt = ws_blob_env
        await _reserve(jwt, "ws-upload")
        upload = storage.get_blob_upload("ws-upload")
        assert upload.scope == "workspace:ws-a"
        assert upload.workspace_id == "ws-a"
        assert upload.object_key.startswith("pending/user-a/")


# ---------------------------------------------------------------------------
# blob_commit (#718)
# ---------------------------------------------------------------------------


class TestBlobCommit:
    async def test_no_reservation(self, blob_env):
        from hive.server import blob_commit

        _, _, jwt = blob_env
        with pytest.raises(ToolError, match="No pending upload for key 'nothing'"):
            await blob_commit("nothing", ctx=_make_ctx(jwt))

    async def test_reservation_from_other_scope_is_missing(self, blob_env):
        from hive.server import blob_commit

        storage, _, jwt = blob_env
        assert storage.put_blob_upload(_foreign_upload("theirs", "user:someone-else"))
        with pytest.raises(ToolError, match="No pending upload for key 'theirs'"):
            await blob_commit("theirs", ctx=_make_ctx(jwt))
        # Their reservation is untouched.
        assert storage.get_blob_upload("theirs") is not None

    async def test_reservation_from_other_workspace_is_missing(self, ws_blob_env):
        from hive.server import blob_commit

        storage, _, jwt = ws_blob_env
        assert storage.put_blob_upload(_foreign_upload("ws-theirs", "workspace:ws-b"))
        with pytest.raises(ToolError, match="No pending upload"):
            await blob_commit("ws-theirs", ctx=_make_ctx(jwt))

    async def test_nothing_uploaded_keeps_reservation(self, blob_env):
        from hive.server import blob_commit

        storage, _, jwt = blob_env
        body = await _reserve(jwt, "not-yet")
        with pytest.raises(ToolError, match="Nothing has been uploaded for key 'not-yet' yet"):
            await blob_commit("not-yet", ctx=_make_ctx(jwt))
        assert storage.get_blob_upload("not-yet").upload_id == body["upload_id"]
        assert storage.get_memory_by_key("not-yet") is None

    async def test_oversize_object_is_discarded(self, blob_env, monkeypatch):
        import hive.server as server

        storage, _, jwt = blob_env
        await _reserve(jwt, "huge")
        _simulate_put(storage, "huge", _PNG)
        monkeypatch.setattr(server, "_BLOB_MAX_BYTES", 16)
        with pytest.raises(
            ToolError,
            match=re.escape(
                f"Upload rejected: object is {len(_PNG)} bytes; at most 16 allowed. "
                "Request a new upload URL."
            ),
        ):
            await server.blob_commit("huge", ctx=_make_ctx(jwt))
        assert _pending_keys() == []
        assert storage.get_blob_upload("huge") is None
        assert storage.get_memory_by_key("huge") is None

    @pytest.mark.parametrize(
        "reserve_kwargs,body,message",
        [
            ({}, _PNG + b"extra", "size mismatch"),
            ({"sha256": "ab" * 32}, _PNG, "sha256 mismatch"),
            ({"content_type": "image/jpeg"}, _PNG, "content type mismatch"),
        ],
    )
    async def test_mismatch_is_discarded(self, blob_env, reserve_kwargs, body, message):
        from hive.server import blob_commit

        storage, _, jwt = blob_env
        await _reserve(jwt, "mismatch", **reserve_kwargs)
        _simulate_put(storage, "mismatch", body)
        assert _pending_keys() != []
        with pytest.raises(ToolError, match=f"Upload rejected: {message}"):
            await blob_commit("mismatch", ctx=_make_ctx(jwt))
        assert _pending_keys() == []
        assert storage.get_blob_upload("mismatch") is None
        assert storage.get_memory_by_key("mismatch") is None

    async def test_success_creates_image_memory(self, blob_env, logged_events):
        from hive.server import blob_commit

        storage, _, jwt = blob_env
        reserved = await _reserve(jwt, "pic", tags=["pics"])
        _simulate_put(storage, "pic", _PNG)

        result = await blob_commit("pic", ctx=_make_ctx(jwt))
        body = _body(result)

        memory = storage.get_memory_by_key("pic")
        assert memory is not None
        assert memory.value_type == "image"
        assert memory.content_type == "image/png"
        assert memory.size_bytes == len(_PNG)
        assert memory.sha256 == _PNG_SHA
        assert memory.tags == ["pics"]
        assert memory.owner_user_id == "test-user"
        _assert_close(memory.expires_at, datetime.fromisoformat(reserved["memory_expires_at"]), 2)
        assert storage.fetch_blob_bytes(memory) == _PNG

        assert body == {
            "key": "pic",
            "status": "stored",
            "content_type": "image/png",
            "size": len(_PNG),
            "sha256": _PNG_SHA,
            "tags": ["pics"],
            "expires_at": memory.expires_at.isoformat(),
            "version": memory.version,
        }
        assert _hive_meta(result)["memory"] == {"key": "pic", "version": memory.version}

        # Pending object and reservation are both gone.
        assert _pending_keys() == []
        assert storage.get_blob_upload("pic") is None

        (event,) = logged_events
        assert event.event_type.value == "memory_created"
        assert event.metadata["via"] == "blob_upload_url"
        assert event.metadata["size_bytes"] == len(_PNG)

    async def test_success_on_existing_key_is_updated(self, blob_env, logged_events):
        from hive.server import blob_commit, remember_blob

        storage, _, jwt = blob_env
        await remember_blob("upd", _PNG_1PX_B64, "image/png", ctx=_make_ctx(jwt))
        original = storage.get_memory_by_key("upd")
        assert original.expires_at is None

        await _reserve(jwt, "upd", ttl_seconds=7200)
        _simulate_put(storage, "upd", _PNG)
        body = _body(await blob_commit("upd", ctx=_make_ctx(jwt)))

        assert body["status"] == "updated"
        updated = storage.get_memory_by_key("upd")
        assert updated.memory_id == original.memory_id
        assert updated.sha256 == _PNG_SHA
        assert updated.size_bytes == len(_PNG)
        _assert_close(updated.expires_at, datetime.now(timezone.utc) + timedelta(hours=2))
        assert storage.fetch_blob_bytes(updated) == _PNG
        assert logged_events[-1].event_type.value == "memory_updated"

    async def test_pinned_commit_has_no_expiry(self, blob_env):
        from hive.server import blob_commit

        storage, _, jwt = blob_env
        await _reserve(jwt, "pin-commit", pin=True)
        _simulate_put(storage, "pin-commit", _PNG)
        body = _body(await blob_commit("pin-commit", ctx=_make_ctx(jwt)))
        assert body["expires_at"] is None
        assert storage.get_memory_by_key("pin-commit").expires_at is None

    async def test_workspace_commit_stamps_workspace(self, ws_blob_env):
        from hive.server import blob_commit

        storage, _, jwt = ws_blob_env
        await _reserve(jwt, "ws-pic")
        _simulate_put(storage, "ws-pic", _PNG)
        await blob_commit("ws-pic", ctx=_make_ctx(jwt))
        assert storage.get_memory_by_key("ws-pic").workspace_id == "ws-a"

    async def test_pending_delete_failure_is_logged_and_swallowed(self, blob_env):
        import hive.server as server

        storage, _, jwt = blob_env
        await _reserve(jwt, "sticky")
        _simulate_put(storage, "sticky", _PNG)
        with (
            patch("hive.blob_store.BlobStore.delete_object", side_effect=RuntimeError("s3 down")),
            patch.object(server.logger, "warning") as warning,
        ):
            body = _body(await server.blob_commit("sticky", ctx=_make_ctx(jwt)))
        assert body["status"] == "stored"
        warning.assert_called_once()
        assert warning.call_args.args[0] == "pending_blob_delete_failed key='%s'"
        assert warning.call_args.args[1] == "sticky"
        # The reservation is still released even though the object stayed.
        assert storage.get_blob_upload("sticky") is None
        assert storage.get_memory_by_key("sticky") is not None

    async def test_quota_exceeded_at_commit(self, blob_env):
        """Quota is re-checked by the shared write path at commit time."""
        from hive.quota import QuotaExceeded
        from hive.server import blob_commit

        storage, _, jwt = blob_env
        await _reserve(jwt, "late-quota")
        _simulate_put(storage, "late-quota", _PNG)
        with (
            patch("hive.server.check_storage_quota", side_effect=QuotaExceeded("now full")),
            pytest.raises(ToolError, match="now full"),
        ):
            await blob_commit("late-quota", ctx=_make_ctx(jwt))
        assert storage.get_memory_by_key("late-quota") is None


# ---------------------------------------------------------------------------
# blob_download_url (#719)
# ---------------------------------------------------------------------------


class TestBlobDownloadUrl:
    @pytest.mark.parametrize("expires_in", [59, 3601, 0])
    async def test_expires_in_out_of_range(self, blob_env, expires_in):
        from hive.server import blob_download_url

        _, _, jwt = blob_env
        with pytest.raises(
            ToolError,
            match=re.escape(
                f"expires_in must be between 60 and 3600 seconds ({expires_in} given)."
            ),
        ):
            await blob_download_url("any", expires_in=expires_in, ctx=_make_ctx(jwt))

    async def test_missing_key(self, blob_env):
        from hive.server import blob_download_url

        _, _, jwt = blob_env
        with pytest.raises(ToolError, match="No memory found for key 'ghost'"):
            await blob_download_url("ghost", ctx=_make_ctx(jwt))

    async def test_other_workspace_is_not_found(self, ws_blob_env):
        from hive.server import blob_download_url

        _, _, jwt = ws_blob_env
        with pytest.raises(ToolError, match="No memory found for key 'foreign-key'"):
            await blob_download_url("foreign-key", ctx=_make_ctx(jwt))

    async def test_redacted(self, blob_env):
        from hive.models import Memory
        from hive.server import blob_download_url

        storage, client_id, jwt = blob_env
        storage.put_memory(
            Memory(
                key="gone",
                value="",
                value_type="image",
                content_type="image/png",
                s3_uri=f"s3://{_BUCKET}/x/y",
                owner_client_id=client_id,
                redacted_at=datetime.now(timezone.utc),
            )
        )
        with pytest.raises(ToolError, match="Memory 'gone' was redacted"):
            await blob_download_url("gone", ctx=_make_ctx(jwt))

    async def test_text_memory_is_not_a_file(self, blob_env):
        from hive.server import blob_download_url, remember

        _, _, jwt = blob_env
        await remember("note", "hello", ctx=_make_ctx(jwt))
        with pytest.raises(
            ToolError, match=re.escape("Memory 'note' is not a file (value_type=text); use recall.")
        ):
            await blob_download_url("note", ctx=_make_ctx(jwt))

    async def test_image_without_s3_uri_is_not_a_file(self, blob_env):
        from hive.models import Memory
        from hive.server import blob_download_url

        storage, client_id, jwt = blob_env
        storage.put_memory(
            Memory(key="hollow", value="", value_type="image", owner_client_id=client_id)
        )
        with pytest.raises(ToolError, match="is not a file"):
            await blob_download_url("hollow", ctx=_make_ctx(jwt))

    async def test_legacy_blob_computes_sha256(self, blob_env):
        from hive.server import blob_download_url

        storage, client_id, jwt = blob_env
        legacy = _legacy_blob(storage, client_id, "legacy")
        assert storage.get_memory_by_key("legacy").sha256 is None

        body = _body(await blob_download_url("legacy", ctx=_make_ctx(jwt)))
        assert body["sha256"] == _PNG_SHA
        assert urlsplit(body["url"]).path == f"/test-user/{legacy.memory_id}"

    async def test_legacy_blob_fetch_failure(self, blob_env):
        import hive.server as server

        storage, client_id, jwt = blob_env
        _legacy_blob(storage, client_id, "legacy-missing", upload=False)
        with (
            patch.object(server.logger, "warning") as warning,
            pytest.raises(ToolError, match="The file for key 'legacy-missing' is unavailable"),
        ):
            await server.blob_download_url("legacy-missing", ctx=_make_ctx(jwt))
        warning.assert_called_once()

    async def test_success_shape(self, blob_env, logged_events):
        from hive.server import blob_commit, blob_download_url

        storage, _, jwt = blob_env
        key = "albums/My Photo"
        await _reserve(jwt, key)
        _simulate_put(storage, key, _PNG)
        await blob_commit(key, ctx=_make_ctx(jwt))
        memory = storage.get_memory_by_key(key)
        logged_events.clear()

        now = datetime.now(timezone.utc)
        result = await blob_download_url(key, expires_in=600, ctx=_make_ctx(jwt))
        body = _body(result)

        host = f"{_BUCKET}.s3.us-east-1.amazonaws.com"
        url = body["url"]
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        assert parts.scheme == "https"
        assert parts.hostname == host
        assert parts.path == f"/test-user/{memory.memory_id}"
        assert query["response-content-disposition"] == ['attachment; filename="My_Photo.png"']
        assert query["response-content-type"] == ["image/png"]
        assert query["X-Amz-Expires"] == ["600"]

        assert body["key"] == key
        assert body["method"] == "GET"
        assert body["host"] == host
        assert body["expires_in"] == 600
        _assert_close(body["expires_at"], now + timedelta(seconds=600))
        assert body["content_type"] == "image/png"
        assert body["size"] == len(_PNG)
        assert body["sha256"] == _PNG_SHA
        assert body["filename"] == "My_Photo.png"
        assert body["curl"] == f"curl --fail -sS -o My_Photo.png '{url}'"
        assert body["verify"] == f"shasum -a 256 My_Photo.png  # expect {_PNG_SHA}"
        assert _hive_meta(result)["memory"]["key"] == key

        (event,) = logged_events
        assert event.event_type.value == "memory_recalled"
        assert event.metadata == {"key": key, "via": "blob_download_url", "expires_in": 600}

    async def test_default_expiry_and_octet_stream_fallback(self, blob_env):
        from hive.models import Memory
        from hive.server import blob_download_url

        storage, client_id, jwt = blob_env
        m = Memory(
            key="raw",
            value="",
            value_type="blob",
            size_bytes=3,
            sha256="cd" * 32,
            owner_client_id=client_id,
            owner_user_id="test-user",
            s3_uri=f"s3://{_BUCKET}/test-user/raw",
        )
        storage.put_memory(m)
        body = _body(await blob_download_url("raw", ctx=_make_ctx(jwt)))
        assert body["expires_in"] == 300
        assert body["content_type"] == "application/octet-stream"
        assert body["filename"] == "raw"
        assert body["sha256"] == "cd" * 32


# ---------------------------------------------------------------------------
# share_file (#720)
# ---------------------------------------------------------------------------


def _fetched(data: bytes = _PNG):
    from hive.file_fetch import FetchedFile

    return AsyncMock(
        return_value=FetchedFile(data=data, host="files.oaiusercontent.com", redirects=0)
    )


_FILE_URL = "https://files.oaiusercontent.com/file-xyz?sig=secret"
_FILE_OBJ = {
    "download_url": _FILE_URL,
    "file_id": "file-xyz",
    "mime_type": "image/jpeg",
    "file_name": "cat.jpg",
}


class TestShareFile:
    async def test_non_url_string_is_rejected(self, blob_env):
        from hive.server import share_file

        storage, _, jwt = blob_env
        fetch = _fetched()
        with (
            patch("hive.server.fetch_file", fetch),
            pytest.raises(ToolError, match="share_file needs the file object"),
        ):
            await share_file("s", "file-abc123", ctx=_make_ctx(jwt))
        fetch.assert_not_awaited()
        assert storage.get_memory_by_key("s") is None

    @pytest.mark.parametrize(
        "file_arg",
        [
            {"file_id": "file-1"},
            {"download_url": 123, "file_id": "file-1"},
            {"download_url": None},
        ],
    )
    async def test_object_without_usable_download_url_is_rejected(self, blob_env, file_arg):
        from hive.server import share_file

        _, _, jwt = blob_env
        fetch = _fetched()
        with (
            patch("hive.server.fetch_file", fetch),
            pytest.raises(ToolError, match="a bare file id or name can't be fetched"),
        ):
            await share_file("s", file_arg, ctx=_make_ctx(jwt))
        fetch.assert_not_awaited()

    async def test_pin_with_ttl_is_rejected(self, blob_env):
        from hive.server import share_file

        _, _, jwt = blob_env
        fetch = _fetched()
        with (
            patch("hive.server.fetch_file", fetch),
            pytest.raises(ToolError, match="pass either pin=true or ttl_seconds"),
        ):
            await share_file("s", _FILE_OBJ, ttl_seconds=60, pin=True, ctx=_make_ctx(jwt))
        fetch.assert_not_awaited()

    async def test_existing_key_in_other_workspace(self, ws_blob_env):
        from hive.server import share_file

        storage, _, jwt = ws_blob_env
        fetch = _fetched()
        with (
            patch("hive.server.fetch_file", fetch),
            pytest.raises(ToolError, match="Key 'foreign-key' is already in use"),
        ):
            await share_file("foreign-key", _FILE_OBJ, ctx=_make_ctx(jwt))
        fetch.assert_not_awaited()
        assert storage.get_memory_by_key("foreign-key").value == "foreign-secret"

    async def test_fetch_error(self, blob_env):
        from hive.file_fetch import FetchError
        from hive.server import share_file

        storage, _, jwt = blob_env
        fetch = AsyncMock(side_effect=FetchError("host is not allowed."))
        with (
            patch("hive.server.fetch_file", fetch),
            pytest.raises(ToolError, match="Could not fetch the file: host is not allowed."),
        ):
            await share_file("s", _FILE_OBJ, ctx=_make_ctx(jwt))
        assert fetch.await_args.args == (_FILE_URL,)
        assert fetch.await_args.kwargs == {"max_bytes": 10 * 1024 * 1024}
        assert storage.get_memory_by_key("s") is None

    async def test_non_image_bytes_rejected(self, blob_env):
        from hive.server import share_file

        storage, _, jwt = blob_env
        with (
            patch("hive.server.fetch_file", _fetched(b"%PDF-1.4 not an image")),
            pytest.raises(ToolError, match="File rejected: the file content is not a supported"),
        ):
            await share_file("s", _FILE_OBJ, ctx=_make_ctx(jwt))
        assert storage.get_memory_by_key("s") is None

    async def test_success_with_file_object(self, blob_env, logged_events):
        from hive.server import share_file

        storage, _, jwt = blob_env
        now = datetime.now(timezone.utc)
        with patch("hive.server.fetch_file", _fetched()):
            result = await share_file("shared", _FILE_OBJ, tags=["chatgpt"], ctx=_make_ctx(jwt))
        body = _body(result)

        memory = storage.get_memory_by_key("shared")
        # The sniffed type wins over the client's mime_type claim.
        assert memory.content_type == "image/png"
        assert memory.value_type == "image"
        assert memory.sha256 == _PNG_SHA
        assert memory.size_bytes == len(_PNG)
        assert memory.tags == ["chatgpt"]
        _assert_close(memory.expires_at, now + _THIRTY_DAYS)
        assert storage.fetch_blob_bytes(memory) == _PNG

        assert body["status"] == "stored"
        assert body["key"] == "shared"
        assert body["content_type"] == "image/png"
        assert body["sha256"] == _PNG_SHA
        assert body["expires_at"] == memory.expires_at.isoformat()
        assert _hive_meta(result)["memory"]["version"] == memory.version

        (event,) = logged_events
        assert event.event_type.value == "memory_created"
        assert event.metadata["via"] == "share_file"
        assert event.metadata["source_host"] == "files.oaiusercontent.com"
        assert event.metadata["file_id"] == "file-xyz"
        # The signed URL itself is never logged.
        assert "secret" not in repr(event.metadata)

    async def test_https_string_accepted_as_url(self, blob_env, logged_events):
        from hive.server import share_file

        storage, _, jwt = blob_env
        fetch = _fetched()
        with patch("hive.server.fetch_file", fetch):
            body = _body(await share_file("from-url", _FILE_URL, pin=True, ctx=_make_ctx(jwt)))
        assert fetch.await_args.args == (_FILE_URL,)
        assert body["status"] == "stored"
        assert body["expires_at"] is None
        assert storage.get_memory_by_key("from-url").expires_at is None
        assert logged_events[0].metadata["file_id"] is None

    async def test_non_string_file_id_is_not_logged(self, blob_env, logged_events):
        from hive.server import share_file

        _, _, jwt = blob_env
        with patch("hive.server.fetch_file", _fetched()):
            await share_file(
                "odd-id", {"download_url": _FILE_URL, "file_id": 7}, ctx=_make_ctx(jwt)
            )
        assert logged_events[0].metadata["file_id"] is None

    async def test_existing_key_is_updated(self, blob_env):
        from hive.server import remember_blob, share_file

        storage, _, jwt = blob_env
        await remember_blob("re-share", _PNG_1PX_B64, "image/png", ctx=_make_ctx(jwt))
        original = storage.get_memory_by_key("re-share")
        with patch("hive.server.fetch_file", _fetched()):
            body = _body(
                await share_file("re-share", _FILE_OBJ, ttl_seconds=600, ctx=_make_ctx(jwt))
            )
        assert body["status"] == "updated"
        updated = storage.get_memory_by_key("re-share")
        assert updated.memory_id == original.memory_id
        assert updated.sha256 == _PNG_SHA
        _assert_close(updated.expires_at, datetime.now(timezone.utc) + timedelta(minutes=10))

    async def test_workspace_share_stamps_workspace(self, ws_blob_env):
        from hive.server import share_file

        storage, _, jwt = ws_blob_env
        with patch("hive.server.fetch_file", _fetched()):
            await share_file("ws-shared", _FILE_OBJ, ctx=_make_ctx(jwt))
        assert storage.get_memory_by_key("ws-shared").workspace_id == "ws-a"

    async def test_missing_client_record(self, server_env, bucket):  # noqa: F811
        from hive.server import share_file

        storage, _, _ = server_env
        _, jwt = _issue_jwt(storage, owner_user_id="ghost", delete_client=True)
        with (
            patch("hive.server.fetch_file", _fetched()),
            pytest.raises(ToolError, match="Unable to load client record"),
        ):
            await share_file("ghost-share", _FILE_OBJ, ctx=_make_ctx(jwt))


# ---------------------------------------------------------------------------
# Tool registration / descriptors
# ---------------------------------------------------------------------------


class TestBlobTransferToolDescriptors:
    @pytest.mark.parametrize(
        "tool_name,title,read_only,destructive",
        [
            ("blob_upload_url", "Blob upload URL", False, False),
            ("blob_commit", "Blob commit", False, False),
            ("blob_download_url", "Blob download URL", True, None),
        ],
    )
    async def test_title_and_hints(self, tool_name, title, read_only, destructive):
        from hive.server import mcp

        tool = await mcp.get_tool(tool_name)
        assert tool.title == title
        assert tool.annotations.readOnlyHint is read_only
        assert tool.annotations.destructiveHint is destructive
        assert tool.annotations.openWorldHint is False

    async def test_share_file_descriptor(self):
        from hive.server import _OPENAI_FILE_SCHEMA, mcp

        tool = await mcp.get_tool("share_file")
        assert tool.title == "Share file"
        assert tool.meta is not None
        assert tool.meta["openai/fileParams"] == ["file"]
        assert tool.annotations.openWorldHint is True
        assert tool.annotations.readOnlyHint is False
        assert tool.annotations.destructiveHint is False
        assert tool.annotations.idempotentHint is False

        props = tool.parameters["properties"]
        file_prop = dict(props["file"])
        assert file_prop.pop("description") == (
            "The file to share (ChatGPT fills this with the file object)"
        )
        assert file_prop == _OPENAI_FILE_SCHEMA
        assert file_prop == {
            "type": "object",
            "properties": {
                "download_url": {"type": "string"},
                "file_id": {"type": "string"},
                "mime_type": {"type": "string"},
                "file_name": {"type": "string"},
            },
            "required": ["download_url", "file_id"],
            "additionalProperties": False,
        }
        assert set(tool.parameters["required"]) == {"key", "file"}
        assert {"tags", "ttl_seconds", "pin"} <= set(props)
        assert "ctx" not in props

    async def test_share_file_advertised_via_list_tools(self):
        from hive.server import mcp

        tools = {t.name: t for t in await mcp.list_tools()}
        mcp_tool = tools["share_file"].to_mcp_tool()
        assert mcp_tool.meta["openai/fileParams"] == ["file"]
        assert mcp_tool.annotations.openWorldHint is True
        file_schema = mcp_tool.inputSchema["properties"]["file"]
        assert file_schema["type"] == "object"
        assert file_schema["required"] == ["download_url", "file_id"]
        assert file_schema["additionalProperties"] is False
        assert set(file_schema["properties"]) == {
            "download_url",
            "file_id",
            "mime_type",
            "file_name",
        }

    async def test_bare_string_reaches_handler_through_mcp(self, blob_env):
        """The strict advertised schema must not block a bare string at
        argument validation — it reaches the handler and gets a clear answer."""
        from fastmcp import Client

        from hive.server import mcp

        _, _, jwt = blob_env
        async with Client(mcp) as client:
            result = await client.call_tool_mcp(
                "share_file",
                {"key": "via-mcp", "file": "file-abc123"},
                meta={"Authorization": f"Bearer {jwt}"},
            )
        assert result.isError is True
        assert "share_file needs the file object" in result.content[0].text

    async def test_file_object_through_mcp(self, blob_env):
        from fastmcp import Client

        from hive.server import mcp

        storage, _, jwt = blob_env
        with patch("hive.server.fetch_file", _fetched()):
            async with Client(mcp) as client:
                result = await client.call_tool_mcp(
                    "share_file",
                    {"key": "via-mcp-obj", "file": _FILE_OBJ},
                    meta={"Authorization": f"Bearer {jwt}"},
                )
        assert result.isError is False
        assert result.structuredContent["status"] == "stored"
        assert result.meta["hive"]["memory"]["key"] == "via-mcp-obj"
        assert storage.get_memory_by_key("via-mcp-obj").sha256 == _PNG_SHA


class TestBlobCommitClaim:
    """Copilot review on #722: one commit per reservation, no stale overwrite."""

    async def test_commit_refused_while_another_commit_holds_the_claim(self, blob_env):
        from hive.server import blob_commit

        storage, _, jwt = blob_env
        body = await _reserve(jwt, "racing")
        _simulate_put(storage, "racing", _PNG)
        assert storage.claim_blob_upload("racing", body["upload_id"]) is True
        with pytest.raises(ToolError, match="already in progress"):
            await blob_commit("racing", ctx=_make_ctx(jwt))
        assert storage.get_memory_by_key("racing") is None

    async def test_replacement_upload_blocked_during_commit(self, blob_env):
        storage, _, jwt = blob_env
        body = await _reserve(jwt, "swap")
        storage.claim_blob_upload("swap", body["upload_id"])
        with pytest.raises(ToolError, match="already in use"):
            await _reserve(jwt, "swap")

    async def test_nothing_uploaded_releases_the_claim(self, blob_env):
        from hive.server import blob_commit

        storage, _, jwt = blob_env
        body = await _reserve(jwt, "later")
        with pytest.raises(ToolError, match="Nothing has been uploaded"):
            await blob_commit("later", ctx=_make_ctx(jwt))
        # Claim released: the caller can upload and retry straight away.
        assert storage.claim_blob_upload("later", body["upload_id"]) is True

    async def test_write_failure_releases_claim_and_keeps_upload(self, blob_env, monkeypatch):
        import hive.server as server

        storage, _, jwt = blob_env
        body = await _reserve(jwt, "quota-later")
        _simulate_put(storage, "quota-later", _PNG)

        async def _boom(*args, **kwargs):
            raise ToolError("Storage quota exceeded")

        monkeypatch.setattr(server, "_write_blob_memory", _boom)
        with pytest.raises(ToolError, match="Storage quota exceeded"):
            await server.blob_commit("quota-later", ctx=_make_ctx(jwt))
        assert _pending_keys() != []
        assert storage.claim_blob_upload("quota-later", body["upload_id"]) is True


class TestElapsedExpiry:
    """Copilot review on #722: never store an already-expired file."""

    async def test_commit_refuses_expiry_that_passed_before_commit(self, blob_env):
        from hive.server import blob_commit

        storage, _, jwt = blob_env
        await _reserve(jwt, "short-ttl", ttl_seconds=60)
        _simulate_put(storage, "short-ttl", _PNG)
        upload = storage.get_blob_upload("short-ttl")
        upload.memory_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        storage.table.put_item(Item=upload.to_dynamo())
        with pytest.raises(ToolError, match="expiry passed before the file was stored"):
            await blob_commit("short-ttl", ctx=_make_ctx(jwt))
        assert storage.get_memory_by_key("short-ttl") is None
        # The claim is released so a retry with a new reservation is possible.
        assert storage.claim_blob_upload("short-ttl", upload.upload_id) is True

    async def test_share_file_refuses_ttl_that_elapsed_during_fetch(self, blob_env, monkeypatch):
        import hive.server as server
        from hive.file_fetch import FetchedFile

        storage, _, jwt = blob_env

        async def _slow_fetch(url, *, max_bytes):
            return FetchedFile(data=_PNG, host="files.oaiusercontent.com", redirects=0)

        monkeypatch.setattr(server, "fetch_file", _slow_fetch)
        monkeypatch.setattr(
            server,
            "resolve_expiry",
            lambda ttl, pin: datetime.now(timezone.utc) - timedelta(seconds=1),
        )
        with pytest.raises(ToolError, match="expiry passed"):
            await server.share_file(
                "elapsed",
                {"download_url": "https://files.oaiusercontent.com/x", "file_id": "file_1"},
                ttl_seconds=1,
                ctx=_make_ctx(jwt),
            )
        assert storage.get_memory_by_key("elapsed") is None

    async def test_remember_blob_ignores_expiry_guard(self, blob_env):
        """update_expiry=False paths (remember_blob) never trip the guard."""
        import base64

        from hive.server import remember_blob

        storage, _, jwt = blob_env
        await remember_blob(
            "rb-keep", base64.b64encode(_PNG).decode(), "image/png", ctx=_make_ctx(jwt)
        )
        assert storage.get_memory_by_key("rb-keep") is not None
