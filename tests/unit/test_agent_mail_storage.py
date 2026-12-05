# Copyright (c) 2026 John Carter. All rights reserved.
"""
Unit tests for the agent-mail model and storage layer (#734).

Covers ``_first_tag_value``, the inbox index entries a ``for:``-tagged
memory produces (``Memory.to_dynamo_inbox_items``), ``AgentRecord``
round-tripping, and the ``HiveStorage`` agent-mail methods (inbox index
maintenance in ``put_memory`` / ``delete_memory``, ``query_inbox``, agent
profile / presence / read-state writes and client-agent bindings) against
a moto-mocked DynamoDB table.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from boto3.dynamodb.conditions import Attr
from botocore.exceptions import ClientError

from hive.models import (
    INBOX_ENTRY_DEFAULT_TTL_DAYS,
    NO_WORKSPACE,
    AgentRecord,
    Memory,
    _first_tag_value,
)
from hive.storage import AGENT_TTL_SECONDS, HiveStorage
from tests.unit.test_storage import storage  # noqa: F401 — fixture discovered by name

CREATED = datetime(2026, 12, 1, 9, 30, tzinfo=timezone.utc)


def _client_error(code: str, op: str = "UpdateItem") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, op)


class TestFirstTagValue:
    def test_returns_first_non_empty_value(self):
        assert _first_tag_value(["x", "from:", "from:alpha", "from:beta"], "from:") == "alpha"

    def test_none_when_absent(self):
        assert _first_tag_value(["thread:t1"], "from:") is None
        assert _first_tag_value([], "from:") is None

    def test_bare_prefix_only_is_none(self):
        assert _first_tag_value(["thread:"], "thread:") is None


# ---------------------------------------------------------------------------
# Memory.to_dynamo_inbox_items
# ---------------------------------------------------------------------------


def _memory(tags: list[str], **overrides: Any) -> Memory:
    fields: dict[str, Any] = {
        "key": "msg-1",
        "value": "hello",
        "tags": tags,
        "owner_client_id": "c1",
        "workspace_id": "ws-1",
        "created_at": CREATED,
    }
    fields.update(overrides)
    return Memory(**fields)


class TestToDynamoInboxItems:
    def test_no_for_tags_yields_nothing(self):
        assert _memory(["from:x", "thread:t", "notes"]).to_dynamo_inbox_items() == []

    def test_bare_for_tag_ignored(self):
        assert _memory(["for:"]).to_dynamo_inbox_items() == []

    def test_one_item_per_for_tag_sorted_and_deduped(self):
        m = _memory(["for:zed", "for:", "for:amy", "for:zed", "misc"])
        items = m.to_dynamo_inbox_items()
        assert [i["inbox"] for i in items] == ["for:amy", "for:zed"]

    def test_keys_and_core_fields(self):
        m = _memory(["for:amy"])
        (item,) = m.to_dynamo_inbox_items()
        assert item["PK"] == "INBOX#ws-1#for:amy"
        assert item["SK"] == f"{CREATED.isoformat()}#{m.memory_id}"
        assert item["memory_id"] == m.memory_id
        assert item["key"] == "msg-1"
        assert item["inbox"] == "for:amy"
        assert item["created_at"] == CREATED.isoformat()

    def test_unstamped_memory_uses_no_workspace_placeholder(self):
        (item,) = _memory(["for:amy"], workspace_id=None).to_dynamo_inbox_items()
        assert item["PK"] == f"INBOX#{NO_WORKSPACE}#for:amy"
        assert NO_WORKSPACE == "none"

    def test_ttl_defaults_to_created_plus_retention(self):
        (item,) = _memory(["for:amy"]).to_dynamo_inbox_items()
        expected = CREATED + timedelta(days=INBOX_ENTRY_DEFAULT_TTL_DAYS)
        assert item["ttl"] == int(expected.timestamp())

    def test_ttl_follows_memory_expiry(self):
        expires = CREATED + timedelta(days=2)
        (item,) = _memory(["for:amy"], expires_at=expires).to_dynamo_inbox_items()
        assert item["ttl"] == int(expires.timestamp())

    def test_routing_fields_copied_when_present(self):
        tags = ["for:amy", "for:bob", "from:carl", "thread:t-9", "type:question", "reply-to:k0"]
        items = _memory(tags).to_dynamo_inbox_items()
        assert len(items) == 2
        for item in items:
            assert item["from"] == "carl"
            assert item["thread"] == "t-9"
            assert item["type"] == "question"
            assert item["reply_to"] == "k0"

    def test_routing_fields_absent_when_missing(self):
        (item,) = _memory(["for:amy", "from:"]).to_dynamo_inbox_items()
        for name in ("from", "thread", "type", "reply_to"):
            assert name not in item


# ---------------------------------------------------------------------------
# AgentRecord
# ---------------------------------------------------------------------------


class TestAgentRecord:
    def test_from_dynamo_minimal_item_uses_defaults(self):
        before = datetime.now(timezone.utc)
        record = AgentRecord.from_dynamo({"workspace_id": "ws-1", "name": "amy"})
        after = datetime.now(timezone.utc)
        assert record.workspace_id == "ws-1"
        assert record.name == "amy"
        assert record.inboxes == []
        assert record.floors == {}
        assert record.delivered == []
        assert record.read_version == 0
        assert record.status is None
        assert record.listening == "none"
        assert record.presence_until is None
        assert record.last_seen is None
        assert before <= record.created_at <= after
        assert before <= record.updated_at <= after

    def test_from_dynamo_full_item(self):
        item = {
            "workspace_id": "ws-1",
            "name": "amy",
            "inboxes": ["for:amy", "for:team"],
            "floors": {"for:amy": "2026-12-01T09:00:00+00:00#m1"},
            "delivered": ["2026-12-01T09:05:00+00:00#m2"],
            "read_version": Decimal("3"),
            "status": "reviewing",
            "listening": "push",
            "presence_until": "2026-12-01T10:00:00+00:00",
            "last_seen": "2026-12-01T09:45:00+00:00",
            "created_at": "2026-11-30T08:00:00+00:00",
            "updated_at": "2026-12-01T09:45:00+00:00",
        }
        record = AgentRecord.from_dynamo(item)
        assert record.inboxes == ["for:amy", "for:team"]
        assert record.floors == {"for:amy": "2026-12-01T09:00:00+00:00#m1"}
        assert record.delivered == ["2026-12-01T09:05:00+00:00#m2"]
        assert record.read_version == 3
        assert isinstance(record.read_version, int)
        assert record.status == "reviewing"
        assert record.listening == "push"
        assert record.presence_until == datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
        assert record.last_seen == datetime(2026, 12, 1, 9, 45, tzinfo=timezone.utc)
        assert record.created_at == datetime(2026, 11, 30, 8, 0, tzinfo=timezone.utc)
        assert record.updated_at == datetime(2026, 12, 1, 9, 45, tzinfo=timezone.utc)

    def test_from_dynamo_null_read_version_and_floors(self):
        record = AgentRecord.from_dynamo(
            {"workspace_id": "ws", "name": "a", "read_version": None, "floors": None}
        )
        assert record.read_version == 0
        assert record.floors == {}

    def test_is_live(self):
        now = datetime.now(timezone.utc)
        assert AgentRecord(workspace_id="w", name="a", inboxes=[]).is_live is False
        future = AgentRecord(
            workspace_id="w", name="a", inboxes=[], presence_until=now + timedelta(minutes=5)
        )
        assert future.is_live is True
        past = AgentRecord(
            workspace_id="w", name="a", inboxes=[], presence_until=now - timedelta(seconds=1)
        )
        assert past.is_live is False


# ---------------------------------------------------------------------------
# HiveStorage — inbox index maintenance
# ---------------------------------------------------------------------------


def _inbox_items(storage: HiveStorage) -> list[dict[str, Any]]:  # noqa: F811
    resp = storage.table.scan(FilterExpression=Attr("PK").begins_with("INBOX#"))
    return sorted(resp["Items"], key=lambda i: (i["PK"], i["SK"]))


class TestInboxIndexMaintenance:
    def test_put_memory_writes_one_entry_per_for_tag(self, storage):  # noqa: F811
        m = _memory(["for:amy", "for:bob", "from:carl", "thread:t1"])
        storage.put_memory(m)
        items = _inbox_items(storage)
        assert [i["PK"] for i in items] == ["INBOX#ws-1#for:amy", "INBOX#ws-1#for:bob"]
        assert {i["SK"] for i in items} == {f"{CREATED.isoformat()}#{m.memory_id}"}
        assert all(i["from"] == "carl" and i["thread"] == "t1" for i in items)

    def test_put_memory_without_for_tags_writes_no_entries(self, storage):  # noqa: F811
        storage.put_memory(_memory(["notes"]))
        assert _inbox_items(storage) == []

    def test_update_drops_entries_for_removed_for_tags(self, storage):  # noqa: F811
        m = _memory(["for:amy", "for:bob"])
        storage.put_memory(m)
        updated = m.model_copy(update={"tags": ["for:amy", "notes"], "value": "edited"})
        storage.put_memory(updated)
        items = _inbox_items(storage)
        assert [i["PK"] for i in items] == ["INBOX#ws-1#for:amy"]
        # Same sort key as before — an edit never re-delivers.
        assert items[0]["SK"] == f"{CREATED.isoformat()}#{m.memory_id}"

    def test_update_removing_all_for_tags_clears_entries(self, storage):  # noqa: F811
        m = _memory(["for:amy"])
        storage.put_memory(m)
        storage.put_memory(m.model_copy(update={"tags": ["notes"]}))
        assert _inbox_items(storage) == []

    def test_update_keeping_tags_rewrites_same_entry(self, storage):  # noqa: F811
        m = _memory(["for:amy", "thread:t1"])
        storage.put_memory(m)
        storage.put_memory(m.model_copy(update={"tags": ["for:amy", "thread:t2"]}))
        items = _inbox_items(storage)
        assert len(items) == 1
        assert items[0]["thread"] == "t2"

    def test_delete_memory_removes_inbox_entries(self, storage):  # noqa: F811
        m = _memory(["for:amy", "for:bob"])
        keep = _memory(["for:amy"], key="other")
        storage.put_memory(m)
        storage.put_memory(keep)
        assert storage.delete_memory(m.memory_id) is True
        items = _inbox_items(storage)
        assert [i["memory_id"] for i in items] == [keep.memory_id]

    def test_delete_memories_by_tag_removes_inbox_entries(self, storage):  # noqa: F811
        doomed = [_memory(["for:amy", "batch"], key=f"k{i}") for i in range(3)]
        survivor = _memory(["for:amy"], key="survivor")
        for m in [*doomed, survivor]:
            storage.put_memory(m)
        assert storage.delete_memories_by_tag("batch") == 3
        assert [i["memory_id"] for i in _inbox_items(storage)] == [survivor.memory_id]

    def test_get_memory_by_id_consistent_read(self, storage):  # noqa: F811
        m = _memory(["for:amy"])
        storage.put_memory(m)
        with patch.object(storage.table, "get_item", wraps=storage.table.get_item) as spy:
            found = storage.get_memory_by_id(m.memory_id, consistent=True)
        assert found is not None and found.memory_id == m.memory_id
        assert spy.call_args.kwargs["ConsistentRead"] is True

    def test_get_memory_by_id_default_eventually_consistent(self, storage):  # noqa: F811
        m = _memory([])
        storage.put_memory(m)
        with patch.object(storage.table, "get_item", wraps=storage.table.get_item) as spy:
            assert storage.get_memory_by_id(m.memory_id) is not None
        assert spy.call_args.kwargs["ConsistentRead"] is False


# ---------------------------------------------------------------------------
# HiveStorage.query_inbox
# ---------------------------------------------------------------------------


def _put_entries(storage: HiveStorage, inbox: str, count: int, *, ws: str = "ws-1") -> list[str]:  # noqa: F811
    """Write ``count`` raw inbox entries one second apart; return their sort keys."""
    sks = []
    with storage.table.batch_writer() as batch:
        for i in range(count):
            created = (CREATED + timedelta(seconds=i)).isoformat()
            sk = f"{created}#m{i:04d}"
            sks.append(sk)
            batch.put_item(
                Item={
                    "PK": f"INBOX#{ws}#{inbox}",
                    "SK": sk,
                    "memory_id": f"m{i:04d}",
                    "inbox": inbox,
                    "created_at": created,
                }
            )
    return sks


class TestQueryInbox:
    def test_oldest_first_and_after_sk_exclusive(self, storage):  # noqa: F811
        sks = _put_entries(storage, "for:amy", 4)
        items, more = storage.query_inbox("ws-1", "for:amy", sks[1])
        assert [i["SK"] for i in items] == sks[2:]
        assert more is False

    def test_scoped_to_workspace_and_inbox(self, storage):  # noqa: F811
        sks = _put_entries(storage, "for:amy", 2)
        _put_entries(storage, "for:bob", 2)
        _put_entries(storage, "for:amy", 2, ws="ws-2")
        items, _ = storage.query_inbox("ws-1", "for:amy", "0")
        assert [i["SK"] for i in items] == sks

    def test_empty_inbox(self, storage):  # noqa: F811
        assert storage.query_inbox("ws-1", "for:nobody", "0") == ([], False)

    def test_small_max_items_truncates(self, storage):  # noqa: F811
        sks = _put_entries(storage, "for:amy", 5)
        items, more = storage.query_inbox("ws-1", "for:amy", "0", max_items=3)
        assert [i["SK"] for i in items] == sks[:3]
        assert more is True

    def test_paginates_past_one_page(self, storage):  # noqa: F811
        sks = _put_entries(storage, "for:amy", 150)
        items, more = storage.query_inbox("ws-1", "for:amy", "0", max_items=300)
        assert [i["SK"] for i in items] == sks
        assert more is False

    def test_paginates_then_truncates_at_max_items(self, storage):  # noqa: F811
        sks = _put_entries(storage, "for:amy", 210)
        items, more = storage.query_inbox("ws-1", "for:amy", "0", max_items=120)
        assert [i["SK"] for i in items] == sks[:120]
        assert more is True


# ---------------------------------------------------------------------------
# HiveStorage — agent records
# ---------------------------------------------------------------------------

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


def _upsert(storage: HiveStorage, name: str = "amy", **overrides: Any) -> AgentRecord:  # noqa: F811
    kwargs: dict[str, Any] = {
        "inboxes": None,
        "default_inboxes": [f"for:{name}"],
        "status": None,
        "listening": None,
        "presence_until": NOW + timedelta(minutes=15),
        "now": NOW,
    }
    kwargs.update(overrides)
    return storage.upsert_agent_profile("ws-1", name, **kwargs)


def _raw_agent(storage: HiveStorage, name: str = "amy", ws: str = "ws-1") -> dict | None:  # noqa: F811
    return storage.table.get_item(Key={"PK": f"AGENTS#{ws}", "SK": f"AGENT#{name}"}).get("Item")


class TestUpsertAgentProfile:
    def test_creates_with_defaults(self, storage):  # noqa: F811
        record = _upsert(storage)
        assert record.workspace_id == "ws-1"
        assert record.name == "amy"
        assert record.inboxes == ["for:amy"]
        assert record.listening == "polling"
        assert record.status is None
        assert record.read_version == 0
        assert record.floors == {}
        assert record.delivered == []
        assert record.presence_until == NOW + timedelta(minutes=15)
        assert record.last_seen == NOW
        assert record.created_at == NOW
        raw = _raw_agent(storage)
        assert raw is not None
        assert int(raw["ttl"]) == int(NOW.timestamp()) + AGENT_TTL_SECONDS
        assert storage.get_agent("ws-1", "amy") == record

    def test_create_with_explicit_values(self, storage):  # noqa: F811
        record = _upsert(storage, inboxes=["for:a", "for:b"], listening="push", status="busy")
        assert record.inboxes == ["for:a", "for:b"]
        assert record.listening == "push"
        assert record.status == "busy"

    def test_update_keeps_inboxes_listening_status_when_not_given(self, storage):  # noqa: F811
        _upsert(storage, inboxes=["for:a", "for:b"], listening="push", status="busy")
        later = NOW + timedelta(minutes=5)
        record = _upsert(storage, now=later, presence_until=later + timedelta(minutes=1))
        assert record.inboxes == ["for:a", "for:b"]
        assert record.listening == "push"
        assert record.status == "busy"
        assert record.created_at == NOW
        assert record.last_seen == later
        assert record.presence_until == later + timedelta(minutes=1)

    def test_update_replaces_inboxes_listening_status_when_given(self, storage):  # noqa: F811
        _upsert(storage, inboxes=["for:a", "for:b"], listening="push", status="busy")
        record = _upsert(storage, inboxes=["for:c"], listening="none", status="idle")
        assert record.inboxes == ["for:c"]
        assert record.listening == "none"
        assert record.status == "idle"

    def test_never_touches_read_state(self, storage):  # noqa: F811
        _upsert(storage)
        floors = {"for:amy": "2026-12-05T11:00:00+00:00#m1"}
        delivered = ["2026-12-05T11:30:00+00:00#m2"]
        assert storage.save_agent_read_state(
            "ws-1", "amy", floors=floors, delivered=delivered, expected_version=0
        )
        record = _upsert(storage, inboxes=["for:amy", "for:team"], status="back")
        assert record.floors == floors
        assert record.delivered == delivered
        assert record.read_version == 1


class TestEnsureAgentFloors:
    def test_sets_missing_floors_only_and_bumps_version(self, storage):  # noqa: F811
        _upsert(storage, inboxes=["for:amy", "for:team"])
        assert storage.save_agent_read_state(
            "ws-1", "amy", floors={"for:amy": "kept"}, delivered=["d1"], expected_version=0
        )
        storage.ensure_agent_floors("ws-1", "amy", ["for:amy", "for:team"], "init")
        record = storage.get_agent("ws-1", "amy")
        assert record is not None
        assert record.floors == {"for:amy": "kept", "for:team": "init"}
        assert record.delivered == ["d1"]
        assert record.read_version == 2

    def test_new_agent_gets_initial_floors(self, storage):  # noqa: F811
        _upsert(storage)
        storage.ensure_agent_floors("ws-1", "amy", ["for:amy"], "init")
        record = storage.get_agent("ws-1", "amy")
        assert record is not None
        assert record.floors == {"for:amy": "init"}
        assert record.read_version == 1

    def test_no_inboxes_is_noop(self, storage, monkeypatch):  # noqa: F811
        table = MagicMock()
        monkeypatch.setattr(storage, "table", table)
        storage.ensure_agent_floors("ws-1", "amy", [], "init")
        table.update_item.assert_not_called()


class TestGetAgent:
    def test_missing_agent_is_none(self, storage):  # noqa: F811
        assert storage.get_agent("ws-1", "nobody") is None

    def test_scoped_to_workspace(self, storage):  # noqa: F811
        _upsert(storage)
        assert storage.get_agent("ws-2", "amy") is None
        assert storage.get_agent("ws-1", "amy") is not None


class TestTouchAgentPresence:
    def test_updates_presence_and_listening(self, storage):  # noqa: F811
        _upsert(storage, listening="push")
        later = NOW + timedelta(minutes=3)
        storage.touch_agent_presence(
            "ws-1",
            "amy",
            listening="polling",
            presence_until=later + timedelta(minutes=2),
            now=later,
        )
        record = storage.get_agent("ws-1", "amy")
        assert record is not None
        assert record.listening == "polling"
        assert record.last_seen == later
        assert record.updated_at == later
        assert record.presence_until == later + timedelta(minutes=2)
        assert int(_raw_agent(storage)["ttl"]) == int(later.timestamp()) + AGENT_TTL_SECONDS

    def test_listening_none_keeps_mode(self, storage):  # noqa: F811
        _upsert(storage, listening="push")
        storage.touch_agent_presence(
            "ws-1", "amy", listening=None, presence_until=NOW + timedelta(hours=1), now=NOW
        )
        record = storage.get_agent("ws-1", "amy")
        assert record is not None
        assert record.listening == "push"
        assert record.presence_until == NOW + timedelta(hours=1)

    def test_missing_agent_is_silent_noop(self, storage):  # noqa: F811
        storage.touch_agent_presence(
            "ws-1", "ghost", listening="polling", presence_until=NOW, now=NOW
        )
        assert _raw_agent(storage, "ghost") is None

    def test_other_client_errors_reraised(self, storage, monkeypatch):  # noqa: F811
        table = MagicMock()
        table.update_item.side_effect = _client_error("ProvisionedThroughputExceededException")
        monkeypatch.setattr(storage, "table", table)
        with pytest.raises(ClientError):
            storage.touch_agent_presence("ws-1", "amy", listening=None, presence_until=NOW, now=NOW)


class TestSaveAgentReadState:
    def test_saves_at_matching_version_and_bumps(self, storage):  # noqa: F811
        _upsert(storage)
        floors = {"for:amy": "f1"}
        assert storage.save_agent_read_state(
            "ws-1", "amy", floors=floors, delivered=["d1"], expected_version=0
        )
        record = storage.get_agent("ws-1", "amy")
        assert record is not None
        assert (record.floors, record.delivered, record.read_version) == (floors, ["d1"], 1)
        assert storage.save_agent_read_state(
            "ws-1", "amy", floors={"for:amy": "f2"}, delivered=[], expected_version=1
        )
        assert storage.get_agent("ws-1", "amy").read_version == 2  # type: ignore[union-attr]

    def test_version_mismatch_returns_false_and_keeps_state(self, storage):  # noqa: F811
        _upsert(storage)
        assert storage.save_agent_read_state(
            "ws-1", "amy", floors={"for:amy": "f1"}, delivered=["d1"], expected_version=0
        )
        assert (
            storage.save_agent_read_state(
                "ws-1", "amy", floors={"for:amy": "stale"}, delivered=[], expected_version=0
            )
            is False
        )
        record = storage.get_agent("ws-1", "amy")
        assert record is not None
        assert record.floors == {"for:amy": "f1"}
        assert record.delivered == ["d1"]
        assert record.read_version == 1

    def test_other_client_errors_reraised(self, storage, monkeypatch):  # noqa: F811
        table = MagicMock()
        table.update_item.side_effect = _client_error("InternalServerError")
        monkeypatch.setattr(storage, "table", table)
        with pytest.raises(ClientError):
            storage.save_agent_read_state(
                "ws-1", "amy", floors={}, delivered=[], expected_version=0
            )


def _agent_item(name: str) -> dict[str, Any]:
    return {"PK": "AGENTS#ws-1", "SK": f"AGENT#{name}", "workspace_id": "ws-1", "name": name}


class TestListAgents:
    def test_lists_workspace_agents_only(self, storage):  # noqa: F811
        _upsert(storage, "amy")
        _upsert(storage, "bob")
        storage.upsert_agent_profile(
            "ws-2",
            "carl",
            inboxes=None,
            default_inboxes=["for:carl"],
            status=None,
            listening=None,
            presence_until=NOW,
            now=NOW,
        )
        assert sorted(a.name for a in storage.list_agents("ws-1")) == ["amy", "bob"]
        assert [a.name for a in storage.list_agents("ws-2")] == ["carl"]
        assert storage.list_agents("ws-empty") == []

    def test_follows_last_evaluated_key(self, storage, monkeypatch):  # noqa: F811
        table = MagicMock()
        table.query.side_effect = [
            {"Items": [_agent_item("a"), _agent_item("b")], "LastEvaluatedKey": {"k": 1}},
            {"Items": [_agent_item("c")]},
        ]
        monkeypatch.setattr(storage, "table", table)
        assert [a.name for a in storage.list_agents("ws-1")] == ["a", "b", "c"]
        assert table.query.call_count == 2
        assert "ExclusiveStartKey" not in table.query.call_args_list[0].kwargs
        assert table.query.call_args_list[1].kwargs["ExclusiveStartKey"] == {"k": 1}

    def test_caps_at_max_items(self, storage, monkeypatch):  # noqa: F811
        table = MagicMock()
        table.query.side_effect = [
            {"Items": [_agent_item("a"), _agent_item("b")], "LastEvaluatedKey": {"k": 1}},
            {"Items": [_agent_item("c"), _agent_item("d")], "LastEvaluatedKey": {"k": 2}},
            {"Items": [_agent_item("never")]},
        ]
        monkeypatch.setattr(storage, "table", table)
        assert [a.name for a in storage.list_agents("ws-1", max_items=3)] == ["a", "b", "c"]
        # Stops querying once max_items records are in hand.
        assert table.query.call_count == 2


class TestClientAgentBinding:
    def test_missing_binding_is_none(self, storage):  # noqa: F811
        assert storage.get_client_agents("client-x") is None

    def test_binding_without_agents_is_none(self, storage):  # noqa: F811
        storage.table.put_item(
            Item={"PK": "CLIENTAGENTS#client-x", "SK": "META", "workspace_id": "ws-1"}
        )
        assert storage.get_client_agents("client-x") is None

    def test_bind_accumulates_sorted_names(self, storage):  # noqa: F811
        storage.bind_client_agent("client-x", "ws-1", "zed")
        storage.bind_client_agent("client-x", "ws-1", "amy")
        storage.bind_client_agent("client-x", "ws-1", "zed")
        assert storage.get_client_agents("client-x") == ("ws-1", ["amy", "zed"])
        raw = storage.table.get_item(Key={"PK": "CLIENTAGENTS#client-x", "SK": "META"})["Item"]
        now = int(datetime.now(timezone.utc).timestamp())
        assert now + 30 * 86400 - 60 <= int(raw["ttl"]) <= now + 30 * 86400 + 60

    def test_bindings_are_per_client(self, storage):  # noqa: F811
        storage.bind_client_agent("client-x", "ws-1", "amy")
        storage.bind_client_agent("client-y", "ws-2", "bob")
        assert storage.get_client_agents("client-x") == ("ws-1", ["amy"])
        assert storage.get_client_agents("client-y") == ("ws-2", ["bob"])
