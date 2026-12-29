# SPDX-FileCopyrightText: 2026 Yiannis Papadopoulos <2738325+ipapadop@users.noreply.github.com>
# SPDX-License-Identifier: MIT

"""Tests for the rules that link agent cards to launched terminals."""

import copy
import json

import pytest

from vauxhall.dashboard.terminal_links import (
    EARLY_LIMIT,
    Card,
    LinkTable,
    Terminal,
)


def _terminal(handle: str = "h1", card: Card | None = None) -> Terminal:
    """Build a terminal of Claude Code."""
    return Terminal(handle, "Claude Code", "/work", card)


def _table(*terminals: Terminal) -> LinkTable:
    """Build a table."""
    table = LinkTable()
    table.replace(terminals or [_terminal()])
    return table


def _event(session: str = "s1", handle: str | None = "h1", **changes: object) -> dict:
    """Build telemetry."""
    details = {"status": "x"}
    if handle is not None:
        details["tunnel_session"] = handle
    if "end_reason" in changes:
        details["end_reason"] = str(changes.pop("end_reason"))
    return {
        "agent": "Claude Code",
        "session_id": session,
        "state": "Thinking",
        "details": details,
        **changes,
    }


def _cards(table: LinkTable) -> dict[str, Card | None]:
    """Return the card of each terminal."""
    return {entry["handle"]: entry["card"] for entry in table.snapshot()}


def test_the_first_matching_event_links_its_card() -> None:
    """A known handle and the right agent link once; later events change nothing."""
    table = _table()

    _, changed = table.observe(_event())
    _, again = table.observe(_event())

    assert changed == _terminal(card=("Claude Code", "s1"))
    assert again is None
    assert table.snapshot() == [
        {
            "handle": "h1",
            "name": "Claude Code",
            "workspace": "/work",
            "card": ("Claude Code", "s1"),
        }
    ]
    json.dumps(table.snapshot())


@pytest.mark.parametrize(
    "event",
    [
        _event(handle="other"),
        _event(handle=None),
        _event(agent="Codex"),
        _event(state="Idle", end_reason="clear"),
    ],
    ids=["unknown handle", "no handle", "another agent", "replaced session"],
)
def test_other_events_link_nothing(event: dict) -> None:
    """Only a live card of the launched agent is linked."""
    table = _table()

    assert table.observe(event)[1] is None
    assert _cards(table) == {"h1": None}


@pytest.mark.parametrize("handle", ["h1", "other", None])
def test_the_handle_never_leaves_the_backend(handle: str | None) -> None:
    """The handle is removed from a copy of the telemetry."""
    event = _event(handle=handle)
    original = copy.deepcopy(event)

    forwarded, _ = _table().observe(event)

    assert "tunnel_session" not in forwarded["details"]
    assert event == original


def test_telemetry_without_details_passes_through() -> None:
    """Details are optional."""
    event = {"agent": "Claude Code", "session_id": "s1", "state": "Idle"}

    assert _table().observe(event) == (event, None)


@pytest.mark.parametrize("card", [None, ("Claude Code", "s1")])
@pytest.mark.parametrize("env", [None, "remote", "local"])
def test_a_linked_card_is_local_unless_its_event_says_otherwise(
    card: Card | None, env: str | None
) -> None:
    """Vauxhall launches agents only on its own machine."""
    reported = {} if env is None else {"env": env}

    forwarded, _ = _table(_terminal(card=card)).observe(_event(**reported))

    assert forwarded["env"] == (env or "local")


@pytest.mark.parametrize(
    "event",
    [_event("s2", handle=None), _event("s2"), _event("s2", "h2", agent="Codex")],
    ids=["no handle", "linked elsewhere", "another agent"],
)
def test_an_unlinked_card_gets_no_environment(event: dict) -> None:
    """Without a terminal the page has only the workspace to guess from."""
    table = _table(_terminal(card=("Claude Code", "s1")), _terminal("h2"))

    assert "env" not in table.observe(event)[0]


def test_a_second_card_does_not_take_the_link() -> None:
    """An agent started by the launched agent inherits its handle."""
    table = _table(_terminal(card=("Claude Code", "s1")))

    assert table.observe(_event("s2"))[1] is None
    assert table.observe(_event("s2", state="Idle", end_reason="clear"))[1] is None
    assert _cards(table) == {"h1": ("Claude Code", "s1")}


def test_a_card_has_one_terminal() -> None:
    """A session resumed in a second terminal stays with the first."""
    table = _table(_terminal(card=("Claude Code", "s1")), _terminal("h2"))

    assert table.observe(_event(handle="h2"))[1] is None

    table.replace([_terminal("h2")])
    assert table.observe(_event(handle="h2"))[1] is not None


@pytest.mark.parametrize("reason", ["clear", "resume"])
@pytest.mark.parametrize("handle", ["h1", None])
def test_a_replaced_session_hands_over_its_terminal(
    reason: str, handle: str | None
) -> None:
    """The next matching event links after the linked card is removed."""
    table = _table(_terminal(card=("Claude Code", "s1")))

    _, released = table.observe(_event(handle=handle, state="Idle", end_reason=reason))
    assert released == _terminal()

    _, linked = table.observe(_event("s2"))
    assert linked == _terminal(card=("Claude Code", "s2"))


def test_a_late_event_does_not_take_the_terminal_back() -> None:
    """Hooks run at the same time, so an event can follow its session's last one."""
    table = _table()
    table.observe(_event())
    table.observe(_event(state="Idle", end_reason="clear"))

    assert table.observe(_event())[1] is None
    table.replace([_terminal(card=("Claude Code", "s1"))])
    assert table.observe(_event())[1] is None

    assert table.observe(_event("s2"))[1] == _terminal(card=("Claude Code", "s2"))


def test_a_resumed_session_takes_the_terminal_again() -> None:
    """Only the card that was released last is refused."""
    table = _table()
    for session in ("s1", "s2"):
        table.observe(_event(session))
        table.observe(_event(session, state="Idle", end_reason="resume"))

    assert table.observe(_event("s1"))[1] == _terminal(card=("Claude Code", "s1"))


@pytest.mark.parametrize(
    "changes", [{"state": "Idle", "end_reason": "exit"}, {"end_reason": "clear"}]
)
def test_other_ends_keep_the_link(changes: dict) -> None:
    """Only an idle event of a replaced session releases the terminal."""
    table = _table(_terminal(card=("Claude Code", "s1")))

    assert table.observe(_event(**changes))[1] is None
    assert _cards(table) == {"h1": ("Claude Code", "s1")}


def test_a_session_replaced_before_the_first_list_hands_over_its_terminal() -> None:
    """The dashboard gets telemetry before it has read the registry."""
    table = LinkTable()
    table.observe(_event("s1", state="Idle", end_reason="clear"))

    table.replace([_terminal(card=("Claude Code", "s1"))])
    assert _cards(table) == {"h1": None}
    table.observe(_event("s1"))
    assert _cards(table) == {"h1": None}
    table.observe(_event("s2"))

    assert _cards(table) == {"h1": ("Claude Code", "s2")}


def test_an_early_end_of_another_session_keeps_the_saved_card() -> None:
    """An agent started by the launched one reports the same handle."""
    table = LinkTable()
    table.observe(_event("other", state="Idle", end_reason="clear"))

    table.replace([_terminal(card=("Claude Code", "s1"))])

    assert _cards(table) == {"h1": ("Claude Code", "s1")}


def test_replace_keeps_changes_made_since_the_registry_was_read() -> None:
    """Neither a new link nor a released one is undone by an older reading."""
    linked, released = ("Claude Code", "s1"), ("Claude Code", "s2")
    table = _table(_terminal(), _terminal("h2", released))
    table.observe(_event())
    table.observe(_event("s2", handle="h2", state="Idle", end_reason="clear"))

    table.replace([_terminal(), _terminal("h2", released)])

    assert _cards(table) == {"h1": linked, "h2": None}


def test_replace_takes_saved_cards_and_drops_ended_terminals() -> None:
    """A terminal comes with its saved card, and goes when it is no longer listed."""
    table = LinkTable()
    saved = _terminal(card=("Claude Code", "s1"))

    table.replace([saved])
    assert _cards(table) == {"h1": ("Claude Code", "s1")}
    table.replace([])
    assert table.snapshot() == []


def test_a_session_resumed_as_itself_gets_its_terminal_back() -> None:
    """Only events that arrive soon after the end can be late ones."""
    now = 0.0
    table = LinkTable(clock=lambda: now)
    table.replace([_terminal()])
    table.observe(_event())
    table.observe(_event(state="Idle", end_reason="resume"))

    now = 9.0
    assert table.observe(_event())[1] is None
    now = 10.0
    assert table.observe(_event())[1] == _terminal(card=("Claude Code", "s1"))


def test_an_event_before_its_terminal_is_listed_links_it() -> None:
    """An agent can report, then wait for input, before the registry is read."""
    table = LinkTable()
    table.observe(_event("s1"))
    table.observe(_event("s2"))

    linked = _terminal(card=("Claude Code", "s1"))
    assert table.replace([_terminal(), _terminal("h2")]) == [linked]
    assert _cards(table) == {"h1": ("Claude Code", "s1"), "h2": None}
    assert table.replace([_terminal(), _terminal("h2")]) == []


@pytest.mark.parametrize(
    ("event", "listed"),
    [
        (_event(agent="Codex"), [_terminal()]),
        (_event(), [_terminal(card=("Claude Code", "s0"))]),
        (_event(), [_terminal("h2", ("Claude Code", "s1")), _terminal()]),
        (_event(), [_terminal(), _terminal("h2", ("Claude Code", "s1"))]),
    ],
    ids=["another agent", "saved card", "linked elsewhere", "linked elsewhere later"],
)
def test_an_early_event_follows_the_rules_for_links(
    event: dict, listed: list[Terminal]
) -> None:
    """It links only what the same event would link after the list."""
    table = LinkTable()
    table.observe(event)
    before = {terminal.handle: terminal.card for terminal in listed}

    assert table.replace(listed) == []
    assert _cards(table) == before


def test_an_early_session_that_was_replaced_is_not_linked() -> None:
    """The terminal belongs to the session that continues."""
    table = LinkTable()
    table.observe(_event("s1"))
    table.observe(_event("s1", state="Idle", end_reason="clear"))
    table.observe(_event("s2"))

    table.replace([_terminal()])

    assert _cards(table) == {"h1": ("Claude Code", "s2")}


def test_early_events_are_limited() -> None:
    """A publisher can invent handles, and the list may never come."""
    table = LinkTable()
    for number in range(EARLY_LIMIT + 1):
        table.observe(_event(f"s{number}", f"h{number}"))

    table.replace([_terminal("h0"), _terminal(f"h{EARLY_LIMIT}")])

    assert _cards(table) == {"h0": ("Claude Code", "s0"), f"h{EARLY_LIMIT}": None}


def test_early_replaced_sessions_are_limited() -> None:
    """Without terminals no list comes, so invented handles must not add up."""
    table = LinkTable()
    for number in range(EARLY_LIMIT + 1):
        table.observe(
            _event(f"s{number}", f"h{number}", state="Idle", end_reason="clear")
        )

    last = f"h{EARLY_LIMIT}", ("Claude Code", f"s{EARLY_LIMIT}")
    table.replace([_terminal("h0", ("Claude Code", "s0")), _terminal(*last)])

    assert _cards(table) == {"h0": None, last[0]: last[1]}
