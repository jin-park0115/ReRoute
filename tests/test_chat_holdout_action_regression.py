"""Negative and hypothetical schedule additions must never produce a change card."""
from datetime import datetime

import pytest

from reroute.agent import chat
from reroute.tools.loader import load_trip_state

NOW = datetime.fromisoformat("2027-05-24T17:00:00+09:00")


@pytest.mark.parametrize("text", [
    "내일 독서 추가할 생각은 아직 없어",
    "내일 오전 10시 독서 추가하지 마",
    "내일 오전 10시 독서 추가하면 좋을까?",
    "내일 오전 10시 독서 추가할까 고민 중이야",
    "내일 오전 10시 독서 추가할 계획이 없어",
])
def test_unconfirmed_add_never_creates_card(text):
    state = load_trip_state("S1")
    ruled = chat.by_rules(text, state, NOW)
    assert ruled.kind == "unclear"
    # A model can mistakenly propose an add even when the user has withheld consent.
    guarded = chat._guard(
        chat.Intent(kind="add", title="독서", at="2027-05-25T10:00:00+09:00"),
        text, state, NOW,
    )
    assert guarded.kind == "unclear"
    assert chat.respond(guarded, state, NOW)["card"] is None


def test_explicit_add_remains_available():
    state = load_trip_state("S1")
    text = "내일 오전 10시 독서 추가해줘"
    intent = chat.by_rules(text, state, NOW)
    assert intent.kind == "add"
    assert chat.respond(chat._guard(intent, text, state, NOW), state, NOW)["card"]["action"]["type"] == "add_item"
