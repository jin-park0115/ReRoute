from eval.chat_score import score

CASE = {"id": "edit", "text": "move", "kind": "edit", "card": "edit_item", "action": None,
            "expected": "confirm move", "contains": ["move", "later"], "citation": False,
            "fields": {"item_id": "A", "minutes": 10}}
OUT = {"reply": "move later?", "intent": dict(kind="edit", extra=True, **CASE["fields"]),
           "card": {"action": {"type": "edit_item", "item_id": "A"}}, "action": None}


def test_confirmation_and_immediate_action_are_distinct():
    assert score(CASE, OUT) == []
    swapped = dict(OUT, card=None, action=OUT["card"]["action"])
    assert score(CASE, swapped, mutated=True) == ["mutation", "card", "action"]
    wrong = dict(OUT, card={"action": {"type": "edit_item", "item_id": "B"}})
    assert score(CASE, wrong) == ["target"]
    assert score(CASE, dict(OUT, card={})) == ["card"]


def test_reply_and_intent():
    assert score(CASE, dict(OUT, reply=" ")) == ["missing_reply"]
    assert score(CASE, dict(OUT, reply="move", intent={})) == ["contains", "kind", "fields"]
    assert score(CASE, dict(OUT, intent=dict(OUT["intent"], minutes=5))) == ["fields"]


def test_answer_value_and_type():
    fields = {"field": "confirmed", "value": True}
    case = dict(CASE, kind="answer", card=None, action="user_answer", fields=fields, contains=[])
    out = {"reply": "ok", "intent": dict(kind="answer", **fields), "action": dict(type="user_answer", **fields)}
    assert score(case, out) == []
    out["action"]["value"] = 1
    assert score(case, out) == ["target"]


def test_citation_presence_and_structure():
    case = dict(CASE, citation=True)
    citation = {"source_record_id": "R", "quote": "text", "label": "source"}
    cited = dict(OUT, citations=[citation])
    assert score(case, cited) == []
    assert score(CASE, cited) == ["citation"]
    assert score(case, OUT) == ["citation"]
    assert score(case, dict(OUT, citations=[citation, dict(citation, quote=" ")])) == ["citation"]
