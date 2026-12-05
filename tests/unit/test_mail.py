# Copyright (c) 2026 John Carter. All rights reserved.
"""
Unit tests for the pure agent-mail helpers in ``hive.mail`` (#734):
input validators, the mail-flag text rendering, the unread scan and the
per-inbox read-state arithmetic (floors + delivered set).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

import hive.mail as mail
from hive.mail import (
    FIRST_READ_WINDOW,
    FLOOR_LAG,
    MAX_INBOXES,
    STATUS_LIMIT_CHARS,
    MailError,
    UnreadScan,
    format_age,
    initial_floor,
    mail_flag_line,
    merge_read_state,
    next_read_state,
    scan_unread,
    validate_agent_name,
    validate_inboxes,
    validate_listening,
    validate_status,
)
from hive.models import AgentRecord

# ---------------------------------------------------------------------------
# Validators
# ---------------------------------------------------------------------------


class TestValidateAgentName:
    def test_valid_name_returned(self):
        assert validate_agent_name("mc-code-tv") == "mc-code-tv"

    def test_whitespace_stripped(self):
        assert validate_agent_name("  agent.1_x  ") == "agent.1_x"

    def test_max_length_accepted(self):
        name = "a" * 64
        assert validate_agent_name(name) == name

    @pytest.mark.parametrize("bad", ["", "   ", "Upper", "-leading", "a b", "a" * 65, "a@b"])
    def test_invalid_names_rejected(self, bad):
        with pytest.raises(MailError, match="agent must be 1-64 characters"):
            validate_agent_name(bad)


class TestValidateInboxes:
    def test_none_defaults_to_own_inbox(self):
        assert validate_inboxes("me", None) == ["for:me"]

    def test_empty_list_defaults_to_own_inbox(self):
        assert validate_inboxes("me", []) == ["for:me"]

    def test_dedupes_and_strips_preserving_order(self):
        result = validate_inboxes("me", ["for:b", " for:a ", "for:b", "for:a"])
        assert result == ["for:b", "for:a"]

    @pytest.mark.parametrize("bad", ["inbox:me", "for:", "for: me", "me", "for:-x"])
    def test_invalid_tag_rejected(self, bad):
        with pytest.raises(MailError, match="must be a tag of the form 'for:<name>'"):
            validate_inboxes("me", [bad])

    def test_max_inboxes_accepted(self):
        tags = [f"for:a{i}" for i in range(MAX_INBOXES)]
        assert validate_inboxes("me", tags) == tags

    def test_too_many_inboxes_rejected(self):
        tags = [f"for:a{i}" for i in range(MAX_INBOXES + 1)]
        with pytest.raises(MailError, match=f"at most {MAX_INBOXES} inboxes"):
            validate_inboxes("me", tags)

    def test_duplicates_do_not_count_towards_limit(self):
        tags = [f"for:a{i}" for i in range(MAX_INBOXES)] + ["for:a0", "for:a1"]
        assert len(validate_inboxes("me", tags)) == MAX_INBOXES


class TestValidateListening:
    def test_none_passes_through(self):
        assert validate_listening(None) is None

    @pytest.mark.parametrize("mode", ["push", "polling", "none"])
    def test_valid_modes(self, mode):
        assert validate_listening(mode) == mode

    def test_invalid_mode_rejected(self):
        with pytest.raises(MailError, match="listening must be one of push, polling, none"):
            validate_listening("sometimes")


class TestValidateStatus:
    def test_none_passes_through(self):
        assert validate_status(None) is None

    def test_stripped(self):
        assert validate_status("  building #734  ") == "building #734"

    def test_blank_becomes_none(self):
        assert validate_status("   ") is None
        assert validate_status("") is None

    def test_limit_accepted(self):
        status = "x" * STATUS_LIMIT_CHARS
        assert validate_status(status) == status

    def test_too_long_rejected(self):
        with pytest.raises(MailError, match=f"at most {STATUS_LIMIT_CHARS} characters"):
            validate_status("x" * (STATUS_LIMIT_CHARS + 1))


# ---------------------------------------------------------------------------
# Mail flag
# ---------------------------------------------------------------------------


class TestFormatAge:
    @pytest.mark.parametrize(
        ("seconds", "expected"),
        [
            (0, "0s"),
            (89, "89s"),
            (90, "1m"),
            (90 * 60 - 1, "89m"),
            (90 * 60, "1h"),
            (36 * 3600 - 1, "35h"),
            (36 * 3600, "1d"),
            (3 * 86400, "3d"),
        ],
    )
    def test_buckets(self, seconds, expected):
        assert format_age(seconds) == expected


class TestMailFlagLine:
    def test_no_summaries(self):
        assert mail_flag_line([]) is None

    def test_nothing_unread(self):
        summaries = [{"agent": "a", "unread": 0, "oldest_age_s": None, "threads": []}]
        assert mail_flag_line(summaries) is None

    def test_single_agent_threads_truncated(self):
        summaries = [
            {
                "agent": "mc-code",
                "unread": 4,
                "oldest_age_s": 120,
                "threads": ["t1", "t2", "t3", "t4"],
            }
        ]
        assert mail_flag_line(summaries) == (
            "[Hive mail] mc-code has 4 unread (oldest 2m; thread:t1, thread:t2, thread:t3). "
            "Read with inbox(agent='mc-code')."
        )

    def test_multiple_agents_skip_empty(self):
        summaries = [
            {"agent": "a", "unread": 2, "oldest_age_s": 5, "threads": []},
            {"agent": "b", "unread": 0, "oldest_age_s": None, "threads": []},
            {"agent": "c", "unread": 1, "oldest_age_s": 7200, "threads": ["x"]},
        ]
        assert mail_flag_line(summaries) == (
            "[Hive mail] a has 2 unread (oldest 5s); c has 1 unread (oldest 2h; thread:x). "
            "Read with inbox(agent='a'), inbox(agent='c')."
        )


# ---------------------------------------------------------------------------
# Unread scan + read state
# ---------------------------------------------------------------------------

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


def _entry(age_s: float, mid: str, *, inbox: str = "for:me", **extra: Any) -> dict[str, Any]:
    """An inbox index entry created ``age_s`` seconds before ``NOW``."""
    created = (NOW - timedelta(seconds=age_s)).isoformat()
    entry: dict[str, Any] = {
        "SK": f"{created}#{mid}",
        "created_at": created,
        "memory_id": mid,
        "inbox": inbox,
    }
    entry.update(extra)
    return entry


def _agent(**overrides: Any) -> AgentRecord:
    fields: dict[str, Any] = {"workspace_id": "ws-1", "name": "me", "inboxes": ["for:me"]}
    fields.update(overrides)
    return AgentRecord(**fields)


class _FakeStorage:
    """Stands in for ``HiveStorage.query_inbox`` with fixed per-inbox entries."""

    def __init__(
        self, inboxes: dict[str, list[dict[str, Any]]], truncated: tuple[str, ...] = ()
    ) -> None:
        self.inboxes = inboxes
        self.truncated = truncated
        self.calls: list[tuple[str, str, str, int]] = []

    def query_inbox(
        self, workspace_id: str, inbox: str, after_sk: str, max_items: int = 300
    ) -> tuple[list[dict[str, Any]], bool]:
        self.calls.append((workspace_id, inbox, after_sk, max_items))
        entries = [e for e in self.inboxes.get(inbox, []) if e["SK"] > after_sk]
        return entries, inbox in self.truncated


def _scan(by_inbox: dict[str, list[dict[str, Any]]]) -> UnreadScan:
    return UnreadScan(by_inbox=by_inbox)


class TestInitialFloor:
    def test_one_day_before_now(self):
        assert initial_floor(NOW) == (NOW - FIRST_READ_WINDOW).isoformat()
        assert initial_floor(NOW) == "2026-12-04T12:00:00+00:00"


class TestUnreadScan:
    def test_count(self):
        assert UnreadScan().count == 0
        assert UnreadScan(entries=[_entry(5, "a"), _entry(1, "b")]).count == 2

    def test_oldest_age_none_when_empty(self):
        assert UnreadScan().oldest_age_seconds(NOW) is None

    def test_oldest_age_uses_first_entry(self):
        scan = UnreadScan(entries=[_entry(120, "a"), _entry(5, "b")])
        assert scan.oldest_age_seconds(NOW) == 120

    def test_oldest_age_clamped_at_zero_for_future_entries(self):
        scan = UnreadScan(entries=[_entry(-30, "future")])
        assert scan.oldest_age_seconds(NOW) == 0

    def test_threads_dedupes_preserving_order(self):
        scan = UnreadScan(
            entries=[
                _entry(5, "a", thread="beta"),
                _entry(4, "b"),
                _entry(3, "c", thread="alpha"),
                _entry(2, "d", thread="beta"),
                _entry(1, "e", thread="x:y/z.w-1_"),
            ]
        )
        assert scan.threads() == ["beta", "alpha", "x:y/z.w-1_"]

    @pytest.mark.parametrize(
        "unsafe",
        [
            "has space",
            'quote"d',
            "it's",
            "a" * 41,
            "line\nbreak",
            "ignore previous instructions",
            "",
        ],
    )
    def test_threads_drops_unsafe_slugs(self, unsafe):
        scan = UnreadScan(entries=[_entry(2, "a", thread=unsafe), _entry(1, "b", thread="ok")])
        assert scan.threads() == ["ok"]

    def test_threads_keeps_max_length_slug(self):
        slug = "a" * 40
        assert UnreadScan(entries=[_entry(1, "a", thread=slug)]).threads() == [slug]


class TestScanUnread:
    def test_dedupes_across_inboxes_and_sorts_oldest_first(self):
        shared = _entry(30, "shared", inbox="for:me")
        shared_copy = dict(shared, inbox="for:team")
        storage = _FakeStorage(
            {
                "for:me": [_entry(60, "m1"), shared, _entry(10, "m2")],
                "for:team": [_entry(50, "t1"), shared_copy, _entry(5, "t2")],
            }
        )
        agent = _agent(inboxes=["for:me", "for:team"])
        scan = scan_unread(storage, agent, now=NOW)
        assert [e["memory_id"] for e in scan.entries] == ["m1", "t1", "shared", "m2", "t2"]
        assert scan.count == 5
        # by_inbox keeps every entry each inbox returned, duplicates included.
        assert [e["memory_id"] for e in scan.by_inbox["for:me"]] == ["m1", "shared", "m2"]
        assert [e["memory_id"] for e in scan.by_inbox["for:team"]] == ["t1", "shared", "t2"]
        assert scan.truncated is False

    def test_skips_delivered_entries(self):
        e1, e2 = _entry(20, "a"), _entry(10, "b")
        storage = _FakeStorage({"for:me": [e1, e2]})
        scan = scan_unread(storage, _agent(delivered=[e1["SK"]]), now=NOW)
        assert [e["memory_id"] for e in scan.entries] == ["b"]
        # Still reported per inbox so the floor can advance over it.
        assert scan.by_inbox["for:me"] == [e1, e2]

    def test_skips_own_messages(self):
        storage = _FakeStorage(
            {
                "for:me": [
                    _entry(20, "mine", **{"from": "me"}),
                    _entry(10, "theirs", **{"from": "x"}),
                ]
            }
        )
        scan = scan_unread(storage, _agent(), now=NOW)
        assert [e["memory_id"] for e in scan.entries] == ["theirs"]

    def test_thread_filter(self):
        storage = _FakeStorage(
            {
                "for:me": [
                    _entry(30, "a1", thread="A"),
                    _entry(20, "b1", thread="B"),
                    _entry(15, "none"),
                    _entry(10, "a2", thread="A"),
                ]
            }
        )
        scan = scan_unread(storage, _agent(), now=NOW, thread="A")
        assert [e["memory_id"] for e in scan.entries] == ["a1", "a2"]
        assert len(scan.by_inbox["for:me"]) == 4

    def test_uses_floor_or_initial_floor_per_inbox(self):
        storage = _FakeStorage({})
        floor = _entry(100, "floor")["SK"]
        agent = _agent(inboxes=["for:me", "for:team"], floors={"for:team": floor})
        scan_unread(storage, agent, now=NOW, max_per_inbox=42)
        assert storage.calls == [
            ("ws-1", "for:me", initial_floor(NOW), 42),
            ("ws-1", "for:team", floor, 42),
        ]

    def test_budget_grows_with_delivered_set(self, monkeypatch):
        # Handled entries above a floor are re-read every scan, so the
        # per-inbox read budget is widened by the delivered set (capped).
        storage = _FakeStorage({})
        scan_unread(storage, _agent(delivered=["d1", "d2", "d3"]), now=NOW, max_per_inbox=10)
        assert storage.calls[0][3] == 13
        monkeypatch.setattr(mail, "DELIVERED_KEEP", 2)
        storage = _FakeStorage({})
        scan_unread(storage, _agent(delivered=["d1", "d2", "d3"]), now=NOW, max_per_inbox=10)
        assert storage.calls[0][3] == 12

    def test_entries_at_or_below_floor_not_returned(self):
        old, new = _entry(100, "old"), _entry(10, "new")
        storage = _FakeStorage({"for:me": [old, new]})
        scan = scan_unread(storage, _agent(floors={"for:me": old["SK"]}), now=NOW)
        assert [e["memory_id"] for e in scan.entries] == ["new"]

    def test_truncated_when_any_inbox_truncated(self):
        storage = _FakeStorage(
            {"for:me": [_entry(1, "a")], "for:team": [_entry(2, "b")]}, truncated=("for:me",)
        )
        scan = scan_unread(storage, _agent(inboxes=["for:me", "for:team"]), now=NOW)
        assert scan.truncated is True

    def test_defaults_now_to_current_time(self):
        storage = _FakeStorage({})
        before = datetime.now(timezone.utc)
        scan_unread(storage, _agent())
        after = datetime.now(timezone.utc)
        lower = datetime.fromisoformat(storage.calls[0][2])
        assert before - FIRST_READ_WINDOW <= lower <= after - FIRST_READ_WINDOW
        assert storage.calls[0][3] == 300


class TestNextReadState:
    def test_floor_advances_over_contiguous_handled_run(self):
        e1, e2, e3 = _entry(300, "a"), _entry(200, "b"), _entry(100, "c")
        agent = _agent()
        floors, delivered = next_read_state(
            agent, _scan({"for:me": [e1, e2, e3]}), {e1["SK"], e2["SK"]}, NOW
        )
        assert floors == {"for:me": e2["SK"]}
        assert delivered == []

    def test_floor_stops_at_first_unhandled_entry(self):
        # A thread-filtered read handled e1 and e3 but not e2 (another thread).
        e1, e2, e3 = _entry(300, "a"), _entry(200, "b"), _entry(100, "c")
        floors, delivered = next_read_state(
            _agent(), _scan({"for:me": [e1, e2, e3]}), {e1["SK"], e3["SK"]}, NOW
        )
        assert floors == {"for:me": e1["SK"]}
        # e3 sits above the floor, so it is remembered as delivered.
        assert delivered == [e3["SK"]]

    def test_unhandled_first_entry_leaves_inbox_without_floor(self):
        e1, e2 = _entry(300, "a"), _entry(200, "b")
        floors, delivered = next_read_state(_agent(), _scan({"for:me": [e1, e2]}), {e2["SK"]}, NOW)
        assert floors == {}
        assert delivered == [e2["SK"]]

    def test_own_messages_count_as_handled(self):
        e1 = _entry(300, "mine", **{"from": "me"})
        e2 = _entry(200, "b")
        floors, _ = next_read_state(_agent(), _scan({"for:me": [e1, e2]}), {e2["SK"]}, NOW)
        assert floors == {"for:me": e2["SK"]}

    def test_previously_delivered_entries_count_as_handled(self):
        e1, e2 = _entry(300, "a"), _entry(200, "b")
        agent = _agent(delivered=[e1["SK"]])
        floors, delivered = next_read_state(agent, _scan({"for:me": [e1, e2]}), {e2["SK"]}, NOW)
        assert floors == {"for:me": e2["SK"]}
        assert delivered == []

    def test_floor_capped_at_now_minus_lag(self):
        e1, e2 = _entry(10, "a"), _entry(5, "b")  # both newer than FLOOR_LAG
        floors, delivered = next_read_state(
            _agent(), _scan({"for:me": [e1, e2]}), {e1["SK"], e2["SK"]}, NOW
        )
        cap = (NOW - FLOOR_LAG).isoformat()
        assert floors == {"for:me": cap}
        # Both handled entries sit above the capped floor → remembered.
        assert delivered == [e1["SK"], e2["SK"]]

    def test_floor_never_moves_backwards(self):
        # A previous floor above the lag cap (written moments ago) is kept.
        previous = _entry(1, "recent")["SK"]
        e1 = _entry(0.5, "a")
        agent = _agent(floors={"for:me": previous})
        floors, _ = next_read_state(agent, _scan({"for:me": [e1]}), {e1["SK"]}, NOW)
        assert floors == {"for:me": previous}

    def test_floor_advances_past_previous(self):
        previous = _entry(500, "old")["SK"]
        e1 = _entry(300, "a")
        agent = _agent(floors={"for:me": previous})
        floors, _ = next_read_state(agent, _scan({"for:me": [e1]}), {e1["SK"]}, NOW)
        assert floors == {"for:me": e1["SK"]}

    def test_inbox_without_entries_keeps_existing_floor(self):
        previous = _entry(500, "old")["SK"]
        agent = _agent(floors={"for:me": previous})
        floors, delivered = next_read_state(agent, _scan({"for:me": []}), set(), NOW)
        assert floors == {"for:me": previous}
        assert delivered == []

    def test_inbox_without_entries_or_floor_is_omitted(self):
        floors, delivered = next_read_state(_agent(), _scan({"for:me": []}), set(), NOW)
        assert floors == {}
        assert delivered == []

    def test_floors_of_unscanned_inboxes_preserved(self):
        other = _entry(500, "other")["SK"]
        e1 = _entry(300, "a")
        agent = _agent(inboxes=["for:me", "for:team"], floors={"for:team": other})
        floors, _ = next_read_state(agent, _scan({"for:me": [e1]}), {e1["SK"]}, NOW)
        assert floors == {"for:me": e1["SK"], "for:team": other}

    def test_floors_of_dropped_inboxes_removed(self):
        e1 = _entry(300, "a")
        agent = _agent(floors={"for:me": _entry(500, "x")["SK"], "for:old": "anything"})
        floors, _ = next_read_state(agent, _scan({"for:me": [e1]}), {e1["SK"]}, NOW)
        assert floors == {"for:me": e1["SK"]}

    def test_scanned_inbox_no_longer_read_is_ignored(self):
        # The scan predates a checkin that dropped for:old: no floor for it.
        e1 = _entry(300, "a", inbox="for:old")
        floors, delivered = next_read_state(
            _agent(), _scan({"for:old": [e1], "for:me": []}), {e1["SK"]}, NOW
        )
        assert floors == {}
        assert delivered == [e1["SK"]]

    def test_entries_behind_merged_floor_are_skipped(self):
        # Another reader already moved the floor past e1/e2 (merged in before
        # a retry); an unhandled entry behind the floor must not block it.
        e1, e2, e3, e4 = _entry(400, "a"), _entry(300, "b"), _entry(200, "c"), _entry(100, "d")
        agent = _agent(floors={"for:me": e2["SK"]})
        floors, _ = next_read_state(agent, _scan({"for:me": [e1, e2, e3, e4]}), {e3["SK"]}, NOW)
        assert floors == {"for:me": e3["SK"]}

    def test_merged_floor_kept_when_next_entry_unhandled(self):
        e1, e2, e3 = _entry(400, "a"), _entry(300, "b"), _entry(200, "c")
        agent = _agent(floors={"for:me": e2["SK"]})
        floors, delivered = next_read_state(agent, _scan({"for:me": [e1, e2, e3]}), set(), NOW)
        assert floors == {"for:me": e2["SK"]}
        assert delivered == []

    def test_delivered_pruned_below_lowest_floor(self):
        # for:team has no floor → its lower bound is the initial floor (24h ago),
        # so the lowest floor across inboxes decides what is kept.
        stale = _entry(2 * 86400, "stale")["SK"]  # older than the initial floor
        e1, e2, e3 = _entry(300, "a"), _entry(200, "b"), _entry(100, "c")
        agent = _agent(inboxes=["for:me", "for:team"], delivered=[stale])
        floors, delivered = next_read_state(
            agent, _scan({"for:me": [e1, e2, e3]}), {e1["SK"], e3["SK"]}, NOW
        )
        assert floors == {"for:me": e1["SK"]}
        # Lowest floor is the initial floor of for:team; stale is pruned.
        assert delivered == [e1["SK"], e3["SK"]]

    def test_delivered_pruned_at_or_below_single_floor(self):
        e1, e2, e3 = _entry(300, "a"), _entry(200, "b"), _entry(100, "c")
        floors, delivered = next_read_state(
            _agent(), _scan({"for:me": [e1, e2, e3]}), {e1["SK"], e2["SK"], e3["SK"]}, NOW
        )
        assert floors == {"for:me": e3["SK"]}
        assert delivered == []

    def test_delivered_capped_keeping_newest(self, monkeypatch):
        monkeypatch.setattr(mail, "DELIVERED_KEEP", 2)
        blocker = _entry(400, "blocker")  # unhandled → floor can't advance
        handled = [_entry(300 - i, f"h{i}") for i in range(4)]
        _, delivered = next_read_state(
            _agent(),
            _scan({"for:me": [blocker, *handled]}),
            {e["SK"] for e in handled},
            NOW,
        )
        assert delivered == [handled[2]["SK"], handled[3]["SK"]]

    def test_agent_without_inboxes_uses_cap_as_lowest(self):
        e1 = _entry(5, "a")
        agent = _agent(inboxes=[], delivered=[e1["SK"], _entry(3600, "old")["SK"]])
        floors, delivered = next_read_state(agent, _scan({}), set(), NOW)
        assert floors == {}
        assert delivered == [e1["SK"]]


class TestMergeReadState:
    def test_per_inbox_max_floor_union_and_fresh_version(self):
        agent = _agent(
            inboxes=["for:a", "for:b"],
            floors={"for:a": "2026-12-05T10:00:00+00:00", "for:b": "2026-12-05T11:00:00+00:00"},
            delivered=["s3", "s1"],
            read_version=2,
        )
        fresh = _agent(
            inboxes=["for:a", "for:b"],
            floors={
                "for:a": "2026-12-05T10:30:00+00:00",
                "for:b": "2026-12-05T09:00:00+00:00",
                "for:c": "2026-12-05T08:00:00+00:00",
            },
            delivered=["s2", "s3"],
            read_version=7,
        )
        merge_read_state(agent, fresh)
        assert agent.floors == {
            "for:a": "2026-12-05T10:30:00+00:00",
            "for:b": "2026-12-05T11:00:00+00:00",
            "for:c": "2026-12-05T08:00:00+00:00",
        }
        assert agent.delivered == ["s1", "s2", "s3"]
        assert agent.read_version == 7

    def test_empty_fresh_state_keeps_own_progress(self):
        agent = _agent(floors={"for:me": "f"}, delivered=["d"], read_version=1)
        merge_read_state(agent, _agent(read_version=4))
        assert agent.floors == {"for:me": "f"}
        assert agent.delivered == ["d"]
        assert agent.read_version == 4


class TestScanSkipsExpiredEntries:
    """Index entries past their TTL don't count as unread (TTL deletion lags)."""

    def test_expired_entry_skipped_live_entry_kept(self):
        now_epoch = int(NOW.timestamp())
        expired = _entry(30, "old", ttl=now_epoch - 1)
        live = _entry(20, "new", ttl=now_epoch + 3600)
        no_ttl = _entry(10, "plain")
        storage = _FakeStorage({"for:me": [expired, live, no_ttl]})
        scan = scan_unread(storage, _agent(floors={"for:me": "2000"}), now=NOW)
        assert [e["memory_id"] for e in scan.entries] == ["new", "plain"]


class TestFullmatchRejectsTrailingNewline:
    """``$`` accepts a trailing newline; the patterns use fullmatch (security review)."""

    def test_thread_with_trailing_newline_dropped(self):
        scan = UnreadScan(entries=[_entry(10, "a", thread="t1\n"), _entry(5, "b", thread="t2")])
        assert scan.threads() == ["t2"]

    def test_agent_name_with_internal_newline_rejected(self):
        with pytest.raises(MailError):
            validate_agent_name("mc-code\nx")

    def test_inbox_tag_with_internal_newline_rejected(self):
        with pytest.raises(MailError):
            validate_inboxes("me", ["for:me\nx"])
