# Copyright (c) 2026 John Carter. All rights reserved.
"""
Unit tests for the agent-mail MCP tools and helpers in server.py (#734):
``checkin``, ``inbox``, ``agents``, the mail flag attached to every other
tool result, and the private helpers behind them.

Runs against moto with a real user + Personal workspace, because the mail
tools refuse callers whose workspace can't be resolved. Clients are OAuth
clients owned by that user, so their claim-free tokens resolve to the
Personal workspace through ``resolve_client_workspace``.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from unittest.mock import ANY, AsyncMock, MagicMock, patch

import pytest
from fastmcp.exceptions import ToolError
from moto import mock_aws

from hive.mail import (
    DEFAULT_PRESENCE_SECONDS,
    MAX_WAIT_SECONDS,
    POLLING_GRACE,
    TRUST_NOTE,
    VALUE_LIMIT_CHARS,
    UnreadScan,
    scan_unread,
)
from hive.models import AgentRecord, Memory
from hive.storage import AGENT_STALE_SECONDS, AGENT_TTL_SECONDS
from tests.unit.test_server import _body, _create_table, _make_ctx

_TABLE = "hive-unit-server"
_SENDER = "mc-chat"
_SAME_WORKSPACE = object()  # MailEnv.send default: stamp the env's workspace


# ---------------------------------------------------------------------------
# Fixtures + helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _fresh_mail_flag_cache():
    """The mail-flag cache is module-global; isolate every test from it."""
    import hive.server as server

    server._MAIL_FLAG_CACHE.clear()
    yield
    server._MAIL_FLAG_CACHE.clear()


@dataclass
class MailEnv:
    storage: Any
    workspace_id: str

    def connect(
        self,
        name: str = "client",
        *,
        owner: str = "u1",
        scope: str = "memories:read memories:write",
    ) -> tuple[str, MagicMock]:
        """Register an OAuth client + token; return ``(client_id, ctx)``."""
        from hive.auth.tokens import issue_jwt
        from hive.models import OAuthClient, Token

        client = OAuthClient(client_name=name, owner_user_id=owner)
        self.storage.put_client(client)
        now = datetime.now(timezone.utc)
        token = Token(
            client_id=client.client_id,
            scope=scope,
            issued_at=now,
            expires_at=now + timedelta(hours=1),
        )
        self.storage.put_token(token)
        return client.client_id, _make_ctx(issue_jwt(token))

    def send(
        self,
        key: str,
        to: str | list[str] = "me",
        *,
        sender: str | None = _SENDER,
        thread: str | None = None,
        tags: list[str] | None = None,
        age_s: float = 0,
        workspace_id: Any = _SAME_WORKSPACE,
        value: str | None = None,
    ) -> Memory:
        """Store a message memory addressed ``for:<to>`` (indexed by put_memory)."""
        recipients = [to] if isinstance(to, str) else to
        all_tags = [f"for:{r}" for r in recipients]
        if sender:
            all_tags.append(f"from:{sender}")
        if thread:
            all_tags.append(f"thread:{thread}")
        all_tags.extend(tags or [])
        memory = Memory(
            key=key,
            value=value if value is not None else f"msg {key}",
            tags=all_tags,
            owner_client_id="sender-client",
            owner_user_id="u1",
            workspace_id=self.workspace_id if workspace_id is _SAME_WORKSPACE else workspace_id,
            created_at=datetime.now(timezone.utc) - timedelta(seconds=age_s),
        )
        self.storage.put_memory(memory)
        return memory

    def raw_entry(
        self, memory_id: str, *, inbox: str = "for:me", age_s: float = 0, key: str = "k"
    ) -> str:
        """Write an index entry directly (stale / racing index); return its SK."""
        created = (datetime.now(timezone.utc) - timedelta(seconds=age_s)).isoformat()
        sk = f"{created}#{memory_id}"
        self.storage.table.put_item(
            Item={
                "PK": f"INBOX#{self.workspace_id}#{inbox}",
                "SK": sk,
                "memory_id": memory_id,
                "key": key,
                "inbox": inbox,
                "created_at": created,
            }
        )
        return sk

    def agent(self, name: str = "me") -> AgentRecord:
        record = self.storage.get_agent(self.workspace_id, name)
        assert record is not None
        return record

    def set_presence(self, name: str, *, until: datetime, last_seen: datetime | None = None):
        self.storage.touch_agent_presence(
            self.workspace_id,
            name,
            listening=None,
            presence_until=until,
            now=last_seen or datetime.now(timezone.utc),
        )


@pytest.fixture()
def env(monkeypatch):
    with mock_aws():
        _create_table()
        monkeypatch.setenv("HIVE_TABLE_NAME", _TABLE)
        from hive.models import User
        from hive.storage import HiveStorage

        storage = HiveStorage(table_name=_TABLE, region="us-east-1")
        user = User(user_id="u1", email="u1@example.com", display_name="U1")
        storage.put_user(user)
        workspace = storage.ensure_personal_workspace(user)
        yield MailEnv(storage, workspace.workspace_id)


@pytest.fixture()
def metric():
    with patch("hive.server.emit_metric", new=AsyncMock()) as mock_emit:
        yield mock_emit


@pytest.fixture()
def fast_poll(monkeypatch):
    monkeypatch.setattr("hive.server._MAIL_POLL_INTERVAL_S", 0.05)


@pytest.fixture()
def charge(monkeypatch):
    mock_charge = MagicMock()
    monkeypatch.setattr("hive.server.charge_daily", mock_charge)
    return mock_charge


async def _checkin(ctx, agent: str = "me", **kwargs) -> dict[str, Any]:
    from hive.server import checkin

    return _body(await checkin(agent, ctx=ctx, **kwargs))


async def _inbox(ctx, agent: str = "me", **kwargs) -> dict[str, Any]:
    from hive.server import inbox

    return _body(await inbox(agent, ctx=ctx, **kwargs))


async def _agents(ctx, **kwargs) -> dict[str, Any]:
    from hive.server import agents

    return _body(await agents(ctx=ctx, **kwargs))


async def _checkout(ctx, agent: str = "me") -> dict[str, Any]:
    from hive.server import checkout

    return _body(await checkout(agent, ctx=ctx))


def _raw_binding(env: MailEnv, client_id: str) -> dict[str, Any] | None:
    return env.storage.table.get_item(Key={"PK": f"CLIENTAGENTS#{client_id}", "SK": "META"}).get(
        "Item"
    )


def _raw_agent(env: MailEnv, name: str = "me") -> dict[str, Any]:
    item = env.storage.table.get_item(
        Key={"PK": f"AGENTS#{env.workspace_id}", "SK": f"AGENT#{name}"}
    ).get("Item")
    assert item is not None
    return item


def _keys(body: dict[str, Any]) -> list[str]:
    return [m["key"] for m in body["messages"]]


def _tool_errors(metric_mock: AsyncMock, operation: str) -> int:
    return sum(
        1
        for c in metric_mock.await_args_list
        if c.args and c.args[0] == "ToolErrors" and c.kwargs.get("operation") == operation
    )


# ---------------------------------------------------------------------------
# checkin
# ---------------------------------------------------------------------------


class TestCheckin:
    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"agent": "Bad Name"}, "agent must be 1-64 characters"),
            ({"inboxes": ["inbox:me"]}, "must be a tag of the form 'for:<name>'"),
            ({"listening": "sometimes"}, "listening must be one of"),
            ({"status": "x" * 201}, "status must be at most 200"),
            ({"presence_s": 59}, "presence_s must be between 60 and 86400"),
            ({"presence_s": 86401}, "presence_s must be between 60 and 86400"),
        ],
    )
    async def test_validation_errors(self, env, metric, kwargs, message):
        from hive.server import checkin

        _, ctx = env.connect()
        kwargs = {"agent": "me", **kwargs}
        with pytest.raises(ToolError, match=message):
            await checkin(ctx=ctx, **kwargs)
        assert _tool_errors(metric, "checkin") == 1
        assert env.storage.get_agent(env.workspace_id, "me") is None

    async def test_creates_agent_with_defaults(self, env, metric):
        client_id, ctx = env.connect()
        before = datetime.now(timezone.utc)
        body = await _checkin(ctx)
        after = datetime.now(timezone.utc)
        assert body["agent"] == "me"
        assert body["inboxes"] == ["for:me"]
        assert body["status"] is None
        assert body["listening"] == "polling"
        until = datetime.fromisoformat(body["presence_until"])
        presence = timedelta(seconds=DEFAULT_PRESENCE_SECONDS)
        assert before + presence <= until <= after + presence
        assert body["unread"] == 0
        assert body["more"] is False
        assert body["oldest_unread_age_s"] is None
        assert body["threads"] == []
        assert "inbox(agent='me')" in body["next"]
        assert str(MAX_WAIT_SECONDS) in body["next"]
        record = env.agent()
        assert record.inboxes == ["for:me"]
        assert record.listening == "polling"
        assert record.delivered == []
        # The starting floor bumps read_version once.
        assert record.read_version == 1
        floor = datetime.fromisoformat(record.floors["for:me"])
        assert before - timedelta(hours=24) <= floor <= after - timedelta(hours=24)
        metric.assert_any_await("ToolInvocations", operation="checkin")

    async def test_empty_inboxes_list_means_default(self, env):
        _, ctx = env.connect()
        body = await _checkin(ctx, inboxes=[])
        assert body["inboxes"] == ["for:me"]

    async def test_empty_inboxes_list_resets_to_own_inbox(self, env):
        _, ctx = env.connect()
        await _checkin(ctx, inboxes=["for:me", "for:team"])
        # Omitted: the current inboxes are kept.
        assert (await _checkin(ctx))["inboxes"] == ["for:me", "for:team"]
        # An explicit empty list: only the agent's own inbox.
        assert (await _checkin(ctx, inboxes=[]))["inboxes"] == ["for:me"]
        assert env.agent().inboxes == ["for:me"]

    async def test_checkin_after_checkout_starts_a_new_session(self, env):
        client_id, ctx = env.connect()
        await _checkin(ctx, inboxes=["for:me", "for:team"])
        await _checkout(ctx)
        assert env.agent().ended_at is not None
        before = int(datetime.now(timezone.utc).timestamp())
        body = await _checkin(ctx, inboxes=["for:me", "for:team"], listening="push")
        assert body["inboxes"] == ["for:me", "for:team"]
        assert body["listening"] == "push"
        record = env.agent()
        assert record.ended_at is None
        assert record.is_live
        assert int(_raw_agent(env)["ttl"]) >= before + AGENT_TTL_SECONDS
        assert env.storage.get_client_agents(client_id) == (env.workspace_id, ["me"])

    async def test_explicit_profile_fields(self, env):
        _, ctx = env.connect()
        body = await _checkin(
            ctx,
            inboxes=["for:me", "for:team"],
            status="  building  ",
            listening="push",
            presence_s=60,
        )
        assert body["inboxes"] == ["for:me", "for:team"]
        assert body["status"] == "building"
        assert body["listening"] == "push"

    async def test_every_inbox_gets_a_floor_and_recheckin_keeps_them(self, env):
        _, ctx = env.connect()
        await _checkin(ctx, inboxes=["for:me", "for:team"])
        first = env.agent()
        assert set(first.floors) == {"for:me", "for:team"}
        await _checkin(ctx, inboxes=["for:me", "for:team", "for:new"])
        second = env.agent()
        assert second.floors["for:me"] == first.floors["for:me"]
        assert second.floors["for:team"] == first.floors["for:team"]
        assert "for:new" in second.floors
        # A re-check-in with floors for every inbox doesn't touch read state.
        await _checkin(ctx, inboxes=["for:me", "for:team", "for:new"])
        assert env.agent().read_version == second.read_version

    async def test_second_checkin_keeps_read_state(self, env):
        _, ctx = env.connect()
        await _checkin(ctx)
        env.send("m1")
        assert _keys(await _inbox(ctx)) == ["m1"]
        read = env.agent()
        assert read.delivered
        body = await _checkin(ctx, inboxes=["for:me", "for:team"], status="reviewing")
        assert body["status"] == "reviewing"
        assert body["inboxes"] == ["for:me", "for:team"]
        assert body["unread"] == 0
        after = env.agent()
        assert after.delivered == read.delivered
        assert after.floors["for:me"] == read.floors["for:me"]
        assert (await _inbox(ctx))["count"] == 0

    async def test_binds_client_to_agent(self, env):
        client_id, ctx = env.connect()
        await _checkin(ctx, "me")
        assert env.storage.get_client_agents(client_id) == (env.workspace_id, ["me"])
        await _checkin(ctx, "zed")
        # Most recently checked in first.
        assert env.storage.get_client_agents(client_id) == (env.workspace_id, ["zed", "me"])
        await _checkin(ctx, "me")
        assert env.storage.get_client_agents(client_id) == (env.workspace_id, ["me", "zed"])

    async def test_reports_unread_summary(self, env):
        _, ctx = env.connect()
        env.send("old", thread="alpha", age_s=120)
        env.send("new", thread="beta")
        env.send("mine", sender="me")
        env.send("other", to="someone-else")
        body = await _checkin(ctx)
        assert body["unread"] == 2
        assert body["more"] is False
        assert 119 <= body["oldest_unread_age_s"] <= 125
        assert body["threads"] == ["alpha", "beta"]

    async def test_requires_workspace(self, env):
        _, ctx = env.connect(owner="ghost")
        with pytest.raises(ToolError, match="needs a workspace"):
            await _checkin(ctx)

    async def test_requires_write_scope(self, env):
        _, ctx = env.connect(scope="memories:read")
        with pytest.raises(ToolError, match="Insufficient scope"):
            await _checkin(ctx)

    async def test_binding_contention_asks_to_retry(self, env, metric):
        from hive.storage import BindingContention, HiveStorage

        client_id, ctx = env.connect()
        busy = MagicMock(side_effect=BindingContention("busy"))
        with (
            patch.object(HiveStorage, "bind_client_agent", busy),
            pytest.raises(
                ToolError, match=r"Too many simultaneous check-ins.*checkin\(agent='me'\)"
            ),
        ):
            await _checkin(ctx)
        assert _tool_errors(metric, "checkin") == 1
        # The profile was saved; a retry once the binding is free completes the check-in.
        assert env.agent().inboxes == ["for:me"]
        await _checkin(ctx)
        assert env.storage.get_client_agents(client_id) == (env.workspace_id, ["me"])


# ---------------------------------------------------------------------------
# inbox
# ---------------------------------------------------------------------------


class TestInboxValidation:
    @pytest.mark.parametrize(
        ("kwargs", "message"),
        [
            ({"wait_s": -1}, "wait_s must be between 0 and 20"),
            ({"wait_s": MAX_WAIT_SECONDS + 1}, "wait_s must be between 0 and 20"),
            ({"limit": 0}, "limit must be between 1 and 50"),
            ({"limit": 51}, "limit must be between 1 and 50"),
        ],
    )
    async def test_range_errors(self, env, kwargs, message):
        _, ctx = env.connect()
        with pytest.raises(ToolError, match=message):
            await _inbox(ctx, **kwargs)

    async def test_bad_agent_name(self, env, metric):
        _, ctx = env.connect()
        with pytest.raises(ToolError, match="agent must be 1-64 characters"):
            await _inbox(ctx, "Not Valid")
        assert _tool_errors(metric, "inbox") == 1

    async def test_unknown_agent(self, env, metric):
        _, ctx = env.connect()
        with pytest.raises(ToolError, match="hasn't checked in. Call checkin"):
            await _inbox(ctx, "nobody")
        assert _tool_errors(metric, "inbox") == 1

    async def test_requires_workspace(self, env):
        _, ctx = env.connect(owner="ghost")
        with pytest.raises(ToolError, match="needs a workspace"):
            await _inbox(ctx)

    async def test_read_only_token_can_only_peek(self, env):
        _, writer = env.connect("writer")
        await _checkin(writer)
        env.send("m1")
        _, reader = env.connect("reader", scope="memories:read")
        with pytest.raises(ToolError, match="Insufficient scope"):
            await _inbox(reader)
        assert _keys(await _inbox(reader, peek=True)) == ["m1"]
        # Still unread for the agent itself.
        assert _keys(await _inbox(writer)) == ["m1"]

    async def test_unbound_client_cannot_consume_but_can_peek(self, env, metric):
        _, owner = env.connect("owner")
        await _checkin(owner)
        env.send("m1")
        _, stranger = env.connect("stranger")
        with pytest.raises(ToolError, match="This connection hasn't checked in as 'me'"):
            await _inbox(stranger)
        assert _tool_errors(metric, "inbox") == 1
        before = env.agent()
        assert _keys(await _inbox(stranger, peek=True)) == ["m1"]
        after = env.agent()
        # Peeking neither marks read nor touches presence.
        assert after.read_version == before.read_version
        assert after.last_seen == before.last_seen
        assert after.presence_until == before.presence_until
        assert after.listening == before.listening

    async def test_client_bound_to_other_agent_cannot_consume(self, env):
        _, owner = env.connect("owner")
        await _checkin(owner, "me")
        _, other = env.connect("other")
        await _checkin(other, "you")
        with pytest.raises(ToolError, match="hasn't checked in as 'me'"):
            await _inbox(other, "me")

    async def test_ownership_check_reads_consistently(self, env):
        """inbox (non-peek) and checkout must see a check-in made just before."""
        from hive.storage import HiveStorage

        _, ctx = env.connect()
        await _checkin(ctx)
        real = HiveStorage.get_client_agents
        with patch.object(HiveStorage, "get_client_agents", autospec=True, side_effect=real) as spy:
            await _inbox(ctx)
            await _checkout(ctx)
        assert spy.call_count == 2
        assert all(c.kwargs.get("consistent") is True for c in spy.call_args_list)

    async def test_binding_in_other_workspace_cannot_consume(self, env):
        _, owner = env.connect("owner")
        await _checkin(owner)
        other_id, other = env.connect("other")
        env.storage.bind_client_agent(other_id, "some-other-workspace", "me")
        with pytest.raises(ToolError, match="hasn't checked in as 'me'"):
            await _inbox(other)


class TestInboxReading:
    async def test_returns_unread_oldest_first_and_marks_read(self, env, metric):
        _, ctx = env.connect()
        await _checkin(ctx)
        m1 = env.send("m1", thread="t", age_s=180, tags=["type:question", "reply-to:k0"])
        env.send("m2", age_s=120)
        m3 = env.send("m3")
        body = await _inbox(ctx)
        assert _keys(body) == ["m1", "m2", "m3"]
        assert body["agent"] == "me"
        assert body["count"] == 3
        assert body["more"] is False
        assert body["note"] == TRUST_NOTE
        assert body["waited_s"] >= 0
        first = body["messages"][0]
        assert first["from"] == _SENDER
        assert first["thread"] == "t"
        assert first["type"] == "question"
        assert first["reply_to"] == "k0"
        assert first["inbox"] == "for:me"
        assert first["value"] == "msg m1"
        assert first["truncated"] is False
        assert first["value_type"] == "text"
        assert first["created_at"] == m1.created_at.isoformat()
        metric.assert_any_await("ToolInvocations", operation="inbox")
        record = env.agent()
        # The floor advanced over the handled run (capped behind real time);
        # the newest message sits above it and is remembered as delivered.
        assert record.floors["for:me"] > m1.created_at.isoformat()
        assert f"{m3.created_at.isoformat()}#{m3.memory_id}" in record.delivered
        assert (await _inbox(ctx))["count"] == 0

    async def test_skips_own_messages(self, env):
        _, ctx = env.connect()
        await _checkin(ctx)
        env.send("mine", sender="me")
        env.send("theirs")
        assert _keys(await _inbox(ctx)) == ["theirs"]

    async def test_peek_leaves_messages_unread(self, env):
        _, ctx = env.connect()
        await _checkin(ctx)
        env.send("m1")
        version = env.agent().read_version
        assert _keys(await _inbox(ctx, peek=True)) == ["m1"]
        assert env.agent().read_version == version
        assert _keys(await _inbox(ctx)) == ["m1"]

    async def test_thread_filter_leaves_other_threads_unread(self, env):
        _, ctx = env.connect()
        await _checkin(ctx)
        env.send("a1", thread="A", age_s=3)
        env.send("b1", thread="B", age_s=2)
        env.send("a2", thread="A", age_s=1)
        assert _keys(await _inbox(ctx, thread="B")) == ["b1"]
        assert _keys(await _inbox(ctx, peek=True)) == ["a1", "a2"]
        assert _keys(await _inbox(ctx, thread="thread:A")) == ["a1", "a2"]
        assert (await _inbox(ctx))["count"] == 0

    async def test_limit_reports_more(self, env):
        _, ctx = env.connect()
        await _checkin(ctx)
        for i in range(3):
            env.send(f"m{i}", age_s=10 - i)
        body = await _inbox(ctx, limit=2)
        assert _keys(body) == ["m0", "m1"]
        assert body["more"] is True
        body = await _inbox(ctx)
        assert _keys(body) == ["m2"]
        assert body["more"] is False

    async def test_message_to_several_inboxes_delivered_once(self, env):
        _, ctx = env.connect()
        await _checkin(ctx, inboxes=["for:me", "for:team"])
        env.send("both", to=["me", "team"])
        env.send("team-only", to="team")
        body = await _inbox(ctx)
        assert sorted(_keys(body)) == ["both", "team-only"]
        assert (await _inbox(ctx))["count"] == 0


class TestInboxUndeliverable:
    def _stale_entries(self, env) -> list[str]:
        """Index entries whose memory is gone, retagged, or in another workspace."""
        missing = env.raw_entry("no-such-memory", key="gone")
        retagged = Memory(key="retagged", value="v", tags=["notes"], owner_client_id="c")
        retagged.workspace_id = env.workspace_id
        env.storage.put_memory(retagged)
        retagged_sk = env.raw_entry(retagged.memory_id, key="retagged")
        foreign = env.send("foreign", workspace_id="another-workspace")
        foreign_sk = env.raw_entry(foreign.memory_id, key="foreign")
        return [missing, retagged_sk, foreign_sk]

    async def test_young_entries_neither_delivered_nor_handled(self, env):
        _, ctx = env.connect()
        await _checkin(ctx)
        sks = self._stale_entries(env)
        before = env.agent()
        body = await _inbox(ctx)
        assert body["count"] == 0
        after = env.agent()
        # Nothing handled → read state not written; entries still pending.
        assert after.read_version == before.read_version
        assert not set(sks) & set(after.delivered)
        assert scan_unread(env.storage, after).count == 3

    async def test_old_entries_marked_handled(self, env, monkeypatch):
        monkeypatch.setattr("hive.server.GONE_AFTER", timedelta(0))
        _, ctx = env.connect()
        await _checkin(ctx)
        sks = self._stale_entries(env)
        env.send("real")
        body = await _inbox(ctx)
        assert _keys(body) == ["real"]
        record = env.agent()
        assert set(sks) <= set(record.delivered)
        assert scan_unread(env.storage, record).count == 0

    async def test_naturally_old_entry_marked_handled(self, env):
        _, ctx = env.connect()
        await _checkin(ctx)
        sk = env.raw_entry("long-gone", age_s=600)
        assert (await _inbox(ctx))["count"] == 0
        record = env.agent()
        assert record.floors["for:me"] >= sk or sk in record.delivered
        assert scan_unread(env.storage, record).count == 0


class TestInboxWait:
    async def test_returns_when_message_arrives(self, env, fast_poll, charge):
        client_id, ctx = env.connect()
        await _checkin(ctx)

        async def deliver_later():
            await asyncio.sleep(0.3)
            env.send("late")

        task = asyncio.create_task(deliver_later())
        body = await _inbox(ctx, wait_s=10)
        await task
        assert _keys(body) == ["late"]
        assert 0.2 <= body["waited_s"] < 5
        charge.assert_called_once_with(client_id, ANY)

    async def test_idle_wait_returns_empty_and_is_free(self, env, fast_poll, charge):
        _, ctx = env.connect()
        await _checkin(ctx)
        body = await _inbox(ctx, wait_s=1)
        assert body["count"] == 0
        assert body["messages"] == []
        assert body["waited_s"] >= 0.9
        charge.assert_not_called()

    async def test_undeliverable_entry_does_not_end_wait(self, env, fast_poll, charge):
        _, ctx = env.connect()
        await _checkin(ctx)
        env.raw_entry("not-visible-yet")
        body = await _inbox(ctx, wait_s=1)
        assert body["count"] == 0
        assert body["waited_s"] >= 0.9
        charge.assert_not_called()

    async def test_wait_with_mail_waiting_returns_at_once_and_is_charged(
        self, env, fast_poll, charge
    ):
        client_id, ctx = env.connect()
        await _checkin(ctx)
        env.send("ready")
        body = await _inbox(ctx, wait_s=5)
        assert _keys(body) == ["ready"]
        assert body["waited_s"] < 2
        charge.assert_called_once_with(client_id, ANY)

    async def test_no_wait_is_never_charged_separately(self, env, charge):
        _, ctx = env.connect()
        await _checkin(ctx)
        env.send("m1")
        assert (await _inbox(ctx))["count"] == 1
        charge.assert_not_called()

    async def test_waiting_call_skips_daily_window(self, env, fast_poll, charge):
        _, ctx = env.connect()
        await _checkin(ctx)
        env.send("m1")
        with patch("hive.server.check_rate_limit") as rate_limit:
            await _inbox(ctx, wait_s=2)
            assert rate_limit.call_args.kwargs["count_daily"] is False
            await _inbox(ctx)
            assert rate_limit.call_args.kwargs["count_daily"] is True


class TestInboxPresence:
    async def test_marks_agent_polling(self, env):
        _, ctx = env.connect()
        await _checkin(ctx, listening="none")
        await _inbox(ctx)
        assert env.agent().listening == "polling"

    async def test_push_kept_while_live(self, env):
        _, ctx = env.connect()
        await _checkin(ctx, listening="push")
        await _inbox(ctx)
        assert env.agent().listening == "push"

    async def test_push_dropped_once_presence_expired(self, env):
        _, ctx = env.connect()
        await _checkin(ctx, listening="push")
        env.set_presence("me", until=datetime.now(timezone.utc) - timedelta(minutes=1))
        await _inbox(ctx)
        assert env.agent().listening == "polling"

    async def test_long_checkin_presence_survives_inbox(self, env):
        _, ctx = env.connect()
        body = await _checkin(ctx, presence_s=86400)
        until = datetime.fromisoformat(body["presence_until"])
        await _inbox(ctx)
        record = env.agent()
        assert record.presence_until == until
        assert record.is_live

    async def test_expired_presence_extended_by_polling(self, env):
        _, ctx = env.connect()
        await _checkin(ctx)
        env.set_presence("me", until=datetime.now(timezone.utc) - timedelta(hours=1))
        assert not env.agent().is_live
        before = datetime.now(timezone.utc)
        await _inbox(ctx)
        after = datetime.now(timezone.utc)
        record = env.agent()
        assert record.is_live
        assert before + POLLING_GRACE <= record.presence_until <= after + POLLING_GRACE
        assert before <= record.last_seen <= after

    async def test_short_presence_extended_by_wait(self, env, fast_poll, charge):
        _, ctx = env.connect()
        await _checkin(ctx, presence_s=60)
        before = datetime.now(timezone.utc)
        await _inbox(ctx, wait_s=1)
        record = env.agent()
        # now (after the wait) + wait_s + grace — beyond the 60 s check-in.
        assert record.presence_until >= before + timedelta(seconds=1) + POLLING_GRACE


# ---------------------------------------------------------------------------
# agents
# ---------------------------------------------------------------------------


class TestAgents:
    async def _seed(self, env) -> None:
        _, ctx = env.connect("seeder")
        now = datetime.now(timezone.utc)
        for name in ("amy", "bob", "cat"):
            await _checkin(ctx, name, status=f"{name} status")
        env.set_presence(
            "amy", until=now + timedelta(minutes=5), last_seen=now - timedelta(minutes=1)
        )
        env.set_presence(
            "bob", until=now + timedelta(minutes=5), last_seen=now - timedelta(seconds=10)
        )
        env.set_presence(
            "cat", until=now - timedelta(minutes=1), last_seen=now - timedelta(minutes=5)
        )
        # A record that was never seen (no last_seen / presence) sorts last.
        env.storage.table.put_item(
            Item={
                "PK": f"AGENTS#{env.workspace_id}",
                "SK": "AGENT#dan",
                "workspace_id": env.workspace_id,
                "name": "dan",
                "inboxes": ["for:dan"],
            }
        )
        env.send("for-bob-1", to="bob")
        env.send("for-bob-2", to="bob")

    async def test_sorted_by_last_seen_with_presence(self, env, metric):
        await self._seed(env)
        _, ctx = env.connect("viewer", scope="memories:read")
        body = await _agents(ctx, include_gone=True)
        assert body["count"] == 4
        assert body["hidden"] == 0
        listed = body["agents"]
        assert [a["agent"] for a in listed] == ["bob", "amy", "cat", "dan"]
        bob, amy, cat, dan = listed
        assert bob["live"] is True
        assert bob["listening"] == "polling"
        assert bob["status"] == "bob status"
        assert bob["inboxes"] == ["for:bob"]
        assert bob["unread"] == 2
        assert amy["unread"] == 0
        assert datetime.fromisoformat(bob["last_seen"]) > datetime.fromisoformat(amy["last_seen"])
        assert bob["presence_until"] is not None
        # Not live → listening reported as 'none' whatever was stored.
        assert cat["live"] is False
        assert cat["listening"] == "none"
        assert dan["last_seen"] is None
        assert dan["presence_until"] is None
        assert dan["live"] is False
        assert [a["ended_at"] for a in listed] == [None, None, None, None]
        metric.assert_any_await("ToolInvocations", operation="agents")

    async def test_unread_counted_only_for_most_recent(self, env, monkeypatch):
        monkeypatch.setattr("hive.server.AGENTS_WITH_COUNTS", 1)
        await self._seed(env)
        _, ctx = env.connect("viewer")
        listed = (await _agents(ctx, include_gone=True))["agents"]
        assert listed[0]["agent"] == "bob"
        assert listed[0]["unread"] == 2
        assert [a["unread"] for a in listed[1:]] == [None, None, None]

    async def test_empty_workspace(self, env):
        _, ctx = env.connect()
        assert await _agents(ctx) == {"agents": [], "count": 0, "hidden": 0}

    async def test_hides_gone_agents_by_default(self, env):
        await self._seed(env)
        _, ctx = env.connect("seeder-2")
        now = datetime.now(timezone.utc)
        week = timedelta(days=7)
        # Not seen for over a week and not live: gone.
        await _checkin(ctx, "eve")
        env.set_presence("eve", until=now - week, last_seen=now - week - timedelta(minutes=1))
        # Just inside the cutoff: still listed.
        await _checkin(ctx, "gus")
        env.set_presence(
            "gus", until=now - timedelta(days=6), last_seen=now - week + timedelta(minutes=5)
        )
        # Live agents are always listed, however long ago they were seen.
        await _checkin(ctx, "fay")
        env.set_presence(
            "fay", until=now + timedelta(minutes=5), last_seen=now - week - timedelta(days=1)
        )
        # Checked out: gone at once.
        await _checkin(ctx, "hal")
        await _checkout(ctx, "hal")
        body = await _agents(ctx)
        assert [a["agent"] for a in body["agents"]] == ["bob", "amy", "cat", "gus", "fay"]
        # dan (never seen), eve (stale) and hal (checked out).
        assert body["hidden"] == 3
        assert body["count"] == 5
        everyone = await _agents(ctx, include_gone=True)
        assert everyone["hidden"] == 0
        assert {a["agent"] for a in everyone["agents"]} == {
            "amy",
            "bob",
            "cat",
            "dan",
            "eve",
            "fay",
            "gus",
            "hal",
        }
        hal = next(a for a in everyone["agents"] if a["agent"] == "hal")
        assert hal["ended_at"] is not None
        assert hal["live"] is False
        assert hal["listening"] == "none"
        assert hal["inboxes"] == ["for:hal"]

    async def test_hidden_agents_take_no_unread_count_slot(self, env, monkeypatch):
        monkeypatch.setattr("hive.server.AGENTS_WITH_COUNTS", 1)
        await self._seed(env)
        _, ctx = env.connect("seeder-2")
        # The most recently seen agent, but checked out.
        await _checkin(ctx, "hal")
        await _checkout(ctx, "hal")
        listed = (await _agents(ctx))["agents"]
        assert listed[0]["agent"] == "bob"
        assert listed[0]["unread"] == 2

    async def test_requires_workspace(self, env):
        _, ctx = env.connect(owner="ghost")
        with pytest.raises(ToolError, match="needs a workspace"):
            await _agents(ctx)


# ---------------------------------------------------------------------------
# checkout
# ---------------------------------------------------------------------------


class TestCheckout:
    async def test_ends_session_and_keeps_read_state(self, env, metric):
        client_id, ctx = env.connect()
        await _checkin(ctx, inboxes=["for:me", "for:team"], listening="push", status="busy")
        env.send("m1", to="team")
        assert _keys(await _inbox(ctx)) == ["m1"]
        env.send("m2", to="team")
        read = env.agent()
        before = datetime.now(timezone.utc)
        body = await _checkout(ctx)
        after = datetime.now(timezone.utc)
        assert set(body) == {"agent", "ended_at", "inboxes"}
        assert body["agent"] == "me"
        assert body["inboxes"] == ["for:me"]
        ended = datetime.fromisoformat(body["ended_at"])
        assert before <= ended <= after
        record = env.agent()
        assert record.ended_at == ended
        assert record.presence_until == ended
        assert record.last_seen == ended
        assert record.is_live is False
        # The stored listening mode is kept for the next check-in.
        assert record.listening == "push"
        assert record.inboxes == ["for:me"]
        assert record.status == "busy"
        # Read state untouched.
        assert record.floors == read.floors
        assert record.delivered == read.delivered
        assert record.read_version == read.read_version
        # The record now expires a week after the checkout, not 30 days.
        assert int(_raw_agent(env)["ttl"]) == int(ended.timestamp()) + AGENT_STALE_SECONDS
        # The connection is no longer bound to the name.
        assert env.storage.get_client_agents(client_id) is None
        metric.assert_any_await("ToolInvocations", operation="checkout")
        # Role mail no longer counts as unread for the ended session.
        _, viewer = env.connect("viewer")
        (listed,) = (await _agents(viewer, include_gone=True))["agents"]
        assert listed["unread"] == 0

    async def test_keeps_other_names_bound_and_flagged(self, env):
        from hive.server import ping

        client_id, ctx = env.connect()
        await _checkin(ctx, "chat-a", inboxes=["for:chat-a", "for:chat"])
        await _checkin(ctx, "chat-b", inboxes=["for:chat-b", "for:chat"])
        env.send("role-mail", to="chat")
        flagged = [s["agent"] for s in (await ping(ctx=ctx)).meta["hive"]["mail"]]
        assert flagged == ["chat-b", "chat-a"]
        await _checkout(ctx, "chat-a")
        assert env.storage.get_client_agents(client_id) == (env.workspace_id, ["chat-b"])
        # The checkout dropped the cached flag: the ended name is gone at once.
        (summary,) = (await ping(ctx=ctx)).meta["hive"]["mail"]
        assert summary["agent"] == "chat-b"
        assert summary["unread"] == 1

    @pytest.mark.parametrize("mode", ["push", "polling"])
    async def test_checkin_after_checkout_keeps_listening_mode(self, env, mode):
        _, ctx = env.connect()
        await _checkin(ctx, listening=mode)
        await _checkout(ctx)
        _, viewer = env.connect("viewer")
        (gone,) = (await _agents(viewer, include_gone=True))["agents"]
        # Ended: not live, so reported as not listening.
        assert gone["live"] is False
        assert gone["listening"] == "none"
        body = await _checkin(ctx)  # no listening given
        assert body["listening"] == mode
        record = env.agent()
        assert record.is_live
        assert record.listening == mode
        (back,) = (await _agents(viewer))["agents"]
        assert back["live"] is True
        assert back["listening"] == mode

    async def test_unbound_connection_cannot_check_out(self, env, metric):
        _, owner = env.connect("owner")
        await _checkin(owner)
        _, stranger = env.connect("stranger")
        with pytest.raises(ToolError, match="This connection isn't checked in as 'me'"):
            await _checkout(stranger)
        assert _tool_errors(metric, "checkout") == 1
        record = env.agent()
        assert record.ended_at is None
        assert record.is_live

    async def test_second_checkout_is_an_error_and_changes_nothing(self, env):
        _, ctx = env.connect()
        await _checkin(ctx)
        await _checkout(ctx)
        first = env.agent()
        with pytest.raises(ToolError, match="or it already checked out"):
            await _checkout(ctx)
        assert env.agent() == first

    async def test_binding_in_other_workspace_cannot_check_out(self, env):
        _, owner = env.connect("owner")
        await _checkin(owner)
        other_id, other = env.connect("other")
        env.storage.bind_client_agent(other_id, "some-other-workspace", "me")
        with pytest.raises(ToolError, match="isn't checked in as 'me'"):
            await _checkout(other)
        assert env.agent().ended_at is None

    async def test_bad_agent_name(self, env, metric):
        _, ctx = env.connect()
        with pytest.raises(ToolError, match="agent must be 1-64 characters"):
            await _checkout(ctx, "Bad Name")
        assert _tool_errors(metric, "checkout") == 1

    async def test_record_already_expired_still_unbinds(self, env):
        client_id, ctx = env.connect()
        await _checkin(ctx)
        env.storage.table.delete_item(Key={"PK": f"AGENTS#{env.workspace_id}", "SK": "AGENT#me"})
        body = await _checkout(ctx)
        assert body["inboxes"] == []
        assert env.storage.get_client_agents(client_id) is None
        # Checkout never creates a record.
        assert env.storage.get_agent(env.workspace_id, "me") is None

    async def test_inbox_after_checkout_needs_a_new_checkin(self, env):
        _, ctx = env.connect()
        await _checkin(ctx)
        env.send("m1")
        await _checkout(ctx)
        with pytest.raises(ToolError, match="hasn't checked in as 'me'"):
            await _inbox(ctx)
        # Unread mail is left as it is.
        assert _keys(await _inbox(ctx, peek=True)) == ["m1"]
        await _checkin(ctx)
        assert _keys(await _inbox(ctx)) == ["m1"]

    async def test_other_bound_connection_must_check_in_again(self, env, metric):
        """A checkout ends the name for every connection bound to it."""
        _, first = env.connect("first")
        await _checkin(first)
        second_id, second = env.connect("second")
        await _checkin(second)
        env.send("m1")
        await _checkout(first)
        # The second connection is still bound, but the session has ended.
        assert env.storage.get_client_agents(second_id) == (env.workspace_id, ["me"])
        ended = env.agent()
        with pytest.raises(ToolError, match="was checked out and hasn't checked in since") as err:
            await _inbox(second)
        # hive-channel re-checks in on errors that say "checked in".
        assert "checked in" in str(err.value)
        assert _tool_errors(metric, "inbox") == 1
        # Nothing was consumed or revived.
        assert env.agent() == ended
        assert _keys(await _inbox(second, peek=True)) == ["m1"]
        assert env.agent() == ended
        # A new check-in brings the session back and the mail is readable.
        await _checkin(second)
        assert env.agent().ended_at is None
        assert _keys(await _inbox(second)) == ["m1"]

    async def test_requires_workspace(self, env):
        _, ctx = env.connect(owner="ghost")
        with pytest.raises(ToolError, match="needs a workspace"):
            await _checkout(ctx)

    async def test_requires_write_scope(self, env):
        _, ctx = env.connect(scope="memories:read")
        with pytest.raises(ToolError, match="Insufficient scope"):
            await _checkout(ctx)

    async def test_binding_contention_asks_to_retry(self, env, metric):
        from hive.storage import BindingContention, HiveStorage

        client_id, ctx = env.connect()
        await _checkin(ctx)
        busy = MagicMock(side_effect=BindingContention("busy"))
        with (
            patch.object(HiveStorage, "unbind_client_agent", busy),
            pytest.raises(
                ToolError, match=r"Too many simultaneous check-ins.*checkout\(agent='me'\)"
            ),
        ):
            await _checkout(ctx)
        assert _tool_errors(metric, "checkout") == 1
        # Still bound, so the retry is allowed and finishes the checkout.
        assert env.storage.get_client_agents(client_id) == (env.workspace_id, ["me"])
        body = await _checkout(ctx)
        assert body["inboxes"] == ["for:me"]
        assert env.storage.get_client_agents(client_id) is None

    async def test_title_and_annotations(self):
        from hive.server import mcp

        tool = await mcp.get_tool("checkout")
        assert tool.title == "Check out"
        assert tool.annotations.readOnlyHint is False
        assert tool.annotations.destructiveHint is False
        assert tool.annotations.idempotentHint is True
        assert tool.annotations.openWorldHint is False


# ---------------------------------------------------------------------------
# Mail flag on other tools
# ---------------------------------------------------------------------------


class TestMailFlag:
    async def test_flag_on_dict_result(self, env):
        from hive.server import list_tags

        _, ctx = env.connect()
        await _checkin(ctx)
        env.send("hello", thread="t1", age_s=30)
        result = await list_tags(ctx=ctx)
        assert len(result.content) == 2
        assert json.loads(result.content[0].text) == result.structured_content
        assert result.content[1].text.startswith("[Hive mail] me has 1 unread (oldest ")
        assert "thread:t1" in result.content[1].text
        (summary,) = result.meta["hive"]["mail"]
        assert summary["agent"] == "me"
        assert summary["unread"] == 1
        assert summary["more"] is False
        assert summary["threads"] == ["t1"]
        assert 29 <= summary["oldest_age_s"] <= 35

    async def test_flag_on_string_result(self, env):
        from hive.server import ping

        _, ctx = env.connect()
        await _checkin(ctx)
        env.send("hello")
        result = await ping(ctx=ctx)
        assert [c.text for c in result.content][0] == "ok"
        assert result.content[1].text.startswith("[Hive mail] me has 1 unread")
        assert result.structured_content == {"result": "ok"}

    async def test_no_flag_for_unbound_client(self, env):
        from hive.server import list_tags, ping

        _, owner = env.connect("owner")
        await _checkin(owner)
        env.send("hello")
        _, other = env.connect("other")
        result = await ping(ctx=other)
        assert len(result.content) == 1
        assert "mail" not in result.meta["hive"]
        result = await list_tags(ctx=other)
        assert "mail" not in result.meta["hive"]

    async def test_no_flag_line_when_nothing_unread(self, env):
        from hive.server import ping

        _, ctx = env.connect()
        await _checkin(ctx)
        result = await ping(ctx=ctx)
        assert len(result.content) == 1
        assert result.meta["hive"]["mail"][0]["unread"] == 0

    async def test_binding_from_other_workspace_ignored(self, env):
        from hive.server import ping

        _, owner = env.connect("owner")
        await _checkin(owner)
        env.send("hello")
        other_id, other = env.connect("other")
        env.storage.bind_client_agent(other_id, "some-other-workspace", "me")
        result = await ping(ctx=other)
        assert "mail" not in result.meta["hive"]

    async def test_caller_without_workspace_gets_no_flag(self, env):
        from hive.server import ping

        _, owner = env.connect("owner")
        await _checkin(owner)
        env.send("hello")
        ghost_id, ghost = env.connect("ghost", owner="ghost")
        env.storage.bind_client_agent(ghost_id, env.workspace_id, "me")
        result = await ping(ctx=ghost)
        assert "mail" not in result.meta["hive"]

    async def test_reports_most_recent_four_existing_agents(self, env):
        from hive.server import ping

        client_id, ctx = env.connect()
        now = datetime.now(timezone.utc)
        for i in range(6):
            await _checkin(ctx, f"agent{i}")
            env.set_presence(
                f"agent{i}",
                until=now + timedelta(minutes=5),
                last_seen=now - timedelta(minutes=10 - i),
            )
        env.storage.bind_client_agent(client_id, env.workspace_id, "ghost-agent")
        env.send("hi", to="agent1")
        result = await ping(ctx=ctx)
        names = [s["agent"] for s in result.meta["hive"]["mail"]]
        assert names == ["agent5", "agent4", "agent3", "agent2"]
        # agent1's mail isn't among the reported (top-4) agents.
        assert len(result.content) == 1

    async def test_most_recently_checked_in_of_many_names(self, env):
        """#756 acceptance: 30 names whose alphabetical order differs from
        their check-in order; the newest is past the first 25 by name."""
        from hive.server import ping

        _, ctx = env.connect()
        order = [f"chat-{(i * 7 + 3) % 30:02d}" for i in range(30)]
        assert sorted(order) != order
        assert sorted(order).index(order[-1]) >= 25
        for name in order:
            await _checkin(ctx, name)
        env.send("hi", to=order[-1])
        result = await ping(ctx=ctx)
        names = [s["agent"] for s in result.meta["hive"]["mail"]]
        assert names == list(reversed(order[-4:]))
        assert result.content[1].text.startswith(f"[Hive mail] {order[-1]} has 1 unread")

    async def test_expired_names_never_take_a_slot(self, env):
        """The 25 alphabetically-first names are the newest check-ins and
        their records are gone; the flag still reports the older names."""
        from hive.server import ping

        _, ctx = env.connect()
        older = [f"a{n:02d}" for n in range(25, 30)]
        newer = [f"a{n:02d}" for n in range(25)]
        for name in older + newer:
            await _checkin(ctx, name)
        for name in newer:
            env.storage.table.delete_item(
                Key={"PK": f"AGENTS#{env.workspace_id}", "SK": f"AGENT#{name}"}
            )
        env.send("hi", to="a29")
        result = await ping(ctx=ctx)
        names = [s["agent"] for s in result.meta["hive"]["mail"]]
        assert names == ["a29", "a28", "a27", "a26"]
        assert "a29 has 1 unread" in result.content[1].text

    async def test_names_not_checked_in_for_a_week_are_dropped(self, env):
        from hive.server import ping

        client_id, ctx = env.connect()
        await _checkin(ctx, "old")
        await _checkin(ctx, "new")
        item = _raw_binding(env, client_id)
        assert item is not None
        stale = datetime.now(timezone.utc) - timedelta(seconds=AGENT_STALE_SECONDS + 60)
        item["checkins"]["old"] = stale.isoformat()
        env.storage.table.put_item(Item=item)
        env.send("hi", to="old")
        result = await ping(ctx=ctx)
        assert [s["agent"] for s in result.meta["hive"]["mail"]] == ["new"]
        with pytest.raises(ToolError, match="hasn't checked in as 'old'"):
            await _inbox(ctx, "old")

    async def test_legacy_binding_still_flags(self, env):
        """A binding written before #756 (a bare ``agents`` set) keeps working."""
        from hive.server import ping

        client_id, ctx = env.connect()
        await _checkin(ctx, "me")
        env.storage.table.put_item(
            Item={
                "PK": f"CLIENTAGENTS#{client_id}",
                "SK": "META",
                "workspace_id": env.workspace_id,
                "agents": {"me"},
                "updated_at": datetime.now(timezone.utc).isoformat(),
            }
        )
        env.send("hi")
        (summary,) = (await ping(ctx=ctx)).meta["hive"]["mail"]
        assert summary == {**summary, "agent": "me", "unread": 1}

    async def test_reads_binding_eventually_consistently(self, env):
        """The flag rides on every tool result; a moment-stale binding is fine."""
        from hive.server import ping
        from hive.storage import HiveStorage

        _, ctx = env.connect()
        await _checkin(ctx)
        real = HiveStorage.get_client_agents
        with patch.object(HiveStorage, "get_client_agents", autospec=True, side_effect=real) as spy:
            result = await ping(ctx=ctx)
        assert result.meta["hive"]["mail"][0]["agent"] == "me"
        assert spy.call_count == 1
        assert spy.call_args.kwargs.get("consistent", False) is False

    async def test_lookup_failure_never_fails_the_tool(self, env, monkeypatch):
        from hive.server import ping

        _, ctx = env.connect()
        monkeypatch.setattr("hive.server._mail_summaries", MagicMock(side_effect=RuntimeError))
        with patch("hive.server.logger") as log:
            result = await ping(ctx=ctx)
        assert [c.text for c in result.content] == ["ok"]
        assert "mail" not in result.meta["hive"]
        log.warning.assert_called_once_with("mail_flag_failed", exc_info=True)

    async def test_checkin_and_inbox_invalidate_cached_flag(self, env):
        from hive.server import ping

        _, ctx = env.connect()
        env.send("hello")
        # Not checked in yet: an empty answer gets cached for this client.
        assert "mail" not in (await ping(ctx=ctx)).meta["hive"]
        await _checkin(ctx)
        result = await ping(ctx=ctx)
        assert result.meta["hive"]["mail"][0]["unread"] == 1
        await _inbox(ctx)
        result = await ping(ctx=ctx)
        assert result.meta["hive"]["mail"][0]["unread"] == 0
        assert len(result.content) == 1

    async def test_mail_tools_carry_no_flag(self, env):
        from hive.server import agents, checkin, inbox

        _, ctx = env.connect()
        await _checkin(ctx)
        env.send("hello")
        for result in (
            await checkin("me", ctx=ctx),
            await inbox("me", peek=True, ctx=ctx),
            await agents(ctx=ctx),
        ):
            assert "mail" not in result.meta["hive"]


class TestMailSummariesCache:
    def test_reuses_answer_within_window(self, env, monkeypatch):
        import time

        import hive.server as server

        compute = MagicMock(return_value=[{"agent": "me", "unread": 1}])
        monkeypatch.setattr(server, "_compute_mail_summaries", compute)
        first = server._mail_summaries(env.storage, "c1")
        second = server._mail_summaries(env.storage, "c1")
        assert first == second == [{"agent": "me", "unread": 1}]
        assert compute.call_count == 1
        # Expired entry → recomputed.
        server._MAIL_FLAG_CACHE["c1"] = (time.monotonic() - server._MAIL_FLAG_CACHE_S - 1, None)
        assert server._mail_summaries(env.storage, "c1") == first
        assert compute.call_count == 2
        # Other clients have their own entry.
        server._mail_summaries(env.storage, "c2")
        assert compute.call_count == 3

    def test_caches_none(self, env, monkeypatch):
        import hive.server as server

        compute = MagicMock(return_value=None)
        monkeypatch.setattr(server, "_compute_mail_summaries", compute)
        assert server._mail_summaries(env.storage, "c1") is None
        assert server._mail_summaries(env.storage, "c1") is None
        assert compute.call_count == 1

    def test_cache_cleared_when_oversized(self, env, monkeypatch):
        import time

        import hive.server as server

        monkeypatch.setattr(server, "_compute_mail_summaries", MagicMock(return_value=None))
        for i in range(1001):
            server._MAIL_FLAG_CACHE[f"filler-{i}"] = (time.monotonic(), None)
        server._mail_summaries(env.storage, "fresh")
        assert list(server._MAIL_FLAG_CACHE) == ["fresh"]

    def test_compute_without_binding_is_none(self, env):
        import hive.server as server

        assert server._compute_mail_summaries(env.storage, "never-bound") is None


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------


def _entry(**overrides: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "SK": "2026-12-05T12:00:00+00:00#m1",
        "created_at": "2026-12-05T12:00:00+00:00",
        "memory_id": "m1",
        "inbox": "for:me",
        "from": "mc-chat",
        "thread": "t1",
    }
    entry.update(overrides)
    return entry


def _msg(**overrides: Any) -> Memory:
    fields: dict[str, Any] = {
        "key": "k1",
        "value": "hello",
        "tags": ["for:me", "from:mc-chat"],
        "owner_client_id": "c1",
    }
    fields.update(overrides)
    return Memory(**fields)


class TestMessageView:
    def test_text_message(self):
        from hive.server import _message_view

        memory = _msg()
        view = _message_view(MagicMock(), memory, _entry())
        assert view == {
            "key": "k1",
            "created_at": "2026-12-05T12:00:00+00:00",
            "from": "mc-chat",
            "thread": "t1",
            "type": None,
            "reply_to": None,
            "inbox": "for:me",
            "tags": ["for:me", "from:mc-chat"],
            "value": "hello",
            "truncated": False,
            "value_type": "text",
            "version": memory.version,
        }

    def test_empty_text_value(self):
        from hive.server import _message_view

        assert _message_view(MagicMock(), _msg(value=None), _entry())["value"] == ""

    def test_text_large_fetched_from_blob(self):
        from hive.server import _message_view

        storage = MagicMock()
        storage.fetch_blob_value.return_value = "large body"
        view = _message_view(storage, _msg(value="", value_type="text-large"), _entry())
        assert view["value"] == "large body"
        assert view["value_type"] == "text-large"
        assert "content_type" not in view

    def test_text_large_fetch_failure_yields_no_value(self):
        from hive.server import _message_view

        storage = MagicMock()
        storage.fetch_blob_value.side_effect = RuntimeError("s3 down")
        with patch("hive.server.logger") as log:
            view = _message_view(storage, _msg(value="", value_type="text-large"), _entry())
        assert view["value"] is None
        assert view["truncated"] is False
        log.warning.assert_called_once()

    @pytest.mark.parametrize("value_type", ["image", "blob"])
    def test_binary_reports_type_and_size(self, value_type):
        from hive.server import _message_view

        storage = MagicMock()
        memory = _msg(value="", value_type=value_type, content_type="image/png", size_bytes=42)
        view = _message_view(storage, memory, _entry())
        assert view["value"] is None
        assert view["content_type"] == "image/png"
        assert view["size"] == 42
        storage.fetch_blob_value.assert_not_called()

    def test_redacted_message(self):
        from hive.server import _message_view

        memory = _msg(value="", redacted_at=datetime.now(timezone.utc))
        view = _message_view(MagicMock(), memory, _entry())
        assert view["value"] is None
        assert view["redacted"] is True
        assert view["truncated"] is False

    def test_truncated_at_limit(self):
        from hive.server import _message_view

        long = _message_view(MagicMock(), _msg(value="x" * (VALUE_LIMIT_CHARS + 5)), _entry())
        assert long["truncated"] is True
        assert len(long["value"]) == VALUE_LIMIT_CHARS
        exact = _message_view(MagicMock(), _msg(value="x" * VALUE_LIMIT_CHARS), _entry())
        assert exact["truncated"] is False
        assert len(exact["value"]) == VALUE_LIMIT_CHARS


class TestDeliverable:
    def test_missing_memory(self, env):
        from hive.server import _deliverable

        assert _deliverable(env.storage, _entry(memory_id="nope"), env.workspace_id) is None

    def test_foreign_workspace(self, env):
        from hive.server import _deliverable

        memory = env.send("foreign", workspace_id="another-workspace")
        entry = _entry(memory_id=memory.memory_id)
        assert _deliverable(env.storage, entry, env.workspace_id) is None

    def test_inbox_tag_removed(self, env):
        from hive.server import _deliverable

        memory = env.send("retagged")
        env.storage.put_memory(memory.model_copy(update={"tags": ["notes"]}))
        entry = _entry(memory_id=memory.memory_id)
        assert _deliverable(env.storage, entry, env.workspace_id) is None

    def test_deliverable(self, env):
        from hive.server import _deliverable

        memory = env.send("ok")
        found = _deliverable(env.storage, _entry(memory_id=memory.memory_id), env.workspace_id)
        assert found is not None and found.key == "ok"

    def test_unstamped_memory_deliverable(self, env):
        from hive.server import _deliverable

        memory = env.send("legacy", workspace_id=None)
        found = _deliverable(env.storage, _entry(memory_id=memory.memory_id), env.workspace_id)
        assert found is not None and found.key == "legacy"


def _record(**overrides: Any) -> AgentRecord:
    fields: dict[str, Any] = {"workspace_id": "ws-1", "name": "me", "inboxes": ["for:me"]}
    fields.update(overrides)
    return AgentRecord(**fields)


_NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)
_OLD_SK = f"{(_NOW - timedelta(minutes=10)).isoformat()}#m1"


def _scan_one() -> UnreadScan:
    return UnreadScan(by_inbox={"for:me": [{"SK": _OLD_SK, "created_at": "x"}]})


class TestCommitReadState:
    def test_saves_on_first_try(self):
        from hive.server import _commit_read_state

        storage = MagicMock()
        storage.save_agent_read_state.return_value = True
        _commit_read_state(storage, _record(read_version=4), _scan_one(), {_OLD_SK}, _NOW)
        storage.save_agent_read_state.assert_called_once_with(
            "ws-1", "me", floors={"for:me": _OLD_SK}, delivered=[], expected_version=4
        )
        storage.get_agent.assert_not_called()

    def test_conflict_merges_and_retries(self):
        from hive.server import _commit_read_state

        storage = MagicMock()
        storage.save_agent_read_state.side_effect = [False, True]
        storage.get_agent.return_value = _record(
            read_version=9, delivered=["2026-12-05T11:59:50+00:00#other"]
        )
        record = _record(read_version=4)
        _commit_read_state(storage, record, _scan_one(), {_OLD_SK}, _NOW)
        assert storage.save_agent_read_state.call_count == 2
        retry = storage.save_agent_read_state.call_args_list[1].kwargs
        assert retry["expected_version"] == 9
        assert retry["delivered"] == ["2026-12-05T11:59:50+00:00#other"]
        assert record.read_version == 9

    def test_agent_vanished_gives_up_quietly(self):
        from hive.server import _commit_read_state

        storage = MagicMock()
        storage.save_agent_read_state.return_value = False
        storage.get_agent.return_value = None
        with patch("hive.server.logger") as log:
            _commit_read_state(storage, _record(), _scan_one(), {_OLD_SK}, _NOW)
        assert storage.save_agent_read_state.call_count == 1
        log.warning.assert_not_called()

    def test_exhausted_retries_logged(self):
        import hive.server as server

        storage = MagicMock()
        storage.save_agent_read_state.return_value = False
        storage.get_agent.side_effect = lambda *_: _record(read_version=7)
        with patch("hive.server.logger") as log:
            server._commit_read_state(storage, _record(), _scan_one(), {_OLD_SK}, _NOW)
        assert storage.save_agent_read_state.call_count == server._READ_STATE_RETRIES
        log.warning.assert_called_once()
        assert "not saved after retries" in log.warning.call_args.args[0]

    async def test_real_conflict_keeps_both_readers_progress(self, env):
        """Two sessions read different threads from the same stale record."""
        from hive.server import _commit_read_state

        _, ctx = env.connect()
        await _checkin(ctx)
        env.send("a1", thread="A", age_s=2)
        env.send("b1", thread="B", age_s=1)
        stale = env.agent()
        now = datetime.now(timezone.utc)
        scan_a = scan_unread(env.storage, stale, now=now, thread="A")
        scan_b = scan_unread(env.storage, stale, now=now, thread="B")
        handled_a = {e["SK"] for e in scan_a.entries}
        handled_b = {e["SK"] for e in scan_b.entries}
        _commit_read_state(env.storage, env.agent(), scan_a, handled_a, now)
        _commit_read_state(env.storage, stale, scan_b, handled_b, now)
        record = env.agent()
        assert handled_a | handled_b <= set(record.delivered)
        assert scan_unread(env.storage, record).count == 0


class TestMailWorkspace:
    def test_unresolved_workspace_raises(self, env):
        import hive.server as server

        with pytest.raises(ToolError, match="needs a workspace"):
            server._mail_workspace(env.storage)  # no token in context → (None, None)


class TestOwnMailAdvancesFloor:
    """A run of the agent's own messages still commits read state (floor moves)."""

    async def test_commit_when_only_own_mail_seen(self, env, metric, monkeypatch):
        import hive.server as server

        _, ctx = env.connect()
        await _checkin(ctx)
        env.send("mine", sender="me", age_s=120)
        calls: list[Any] = []
        real = server._commit_read_state

        def _spy(*args: Any, **kwargs: Any) -> None:
            calls.append(args)
            real(*args, **kwargs)

        monkeypatch.setattr(server, "_commit_read_state", _spy)
        body = await _inbox(ctx)
        assert body["count"] == 0
        assert len(calls) == 1
        agent = env.storage.get_agent(env.workspace_id, "me")
        assert (
            agent.floors["for:me"] > (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
        )

    async def test_no_commit_when_nothing_seen(self, env, metric, monkeypatch):
        import hive.server as server

        _, ctx = env.connect()
        await _checkin(ctx)
        calls: list[Any] = []
        monkeypatch.setattr(server, "_commit_read_state", lambda *a, **k: calls.append(a))
        await _inbox(ctx)
        assert calls == []
