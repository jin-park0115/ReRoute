"""Offline checks against a labelled chat.reply result."""


_TARGETS = {
    "edit_item": ("item_id",),
    "vendor_request": ("item_id",),
    "user_answer": ("field", "value"),
    "set_option": ("name", "value"),
}


def _nonempty(value):
    return isinstance(value, str) and bool(value.strip())


def _matches(actual, expected):
    return all(key in actual and type(actual[key]) is type(value) and actual[key] == value
               for key, value in expected.items())


def score(case, out, mutated=False) -> list[str]:
    """Return each failed check once. The expected prose is for human review."""
    errors = ["mutation"] if mutated else []
    reply = out.get("reply")
    if not _nonempty(reply):
        errors.append("missing_reply")
    elif any(part not in reply for part in case["contains"]):
        errors.append("contains")

    intent = out.get("intent")
    if not isinstance(intent, dict):
        intent = {}
    if intent.get("kind") != case["kind"]:
        errors.append("kind")
    # chat.reply는 값이 None인 선택 필드를 생략한다.
    if not _matches({k: intent.get(k) for k in case["fields"]}, case["fields"]):
        errors.append("fields")

    for channel in ("card", "action"):
        payload = out.get(channel)
        expected = case[channel]
        if payload is None and expected is None:
            continue
        if channel == "card" and isinstance(payload, dict):
            payload = payload.get("action")
        if expected is None or not isinstance(payload, dict) or payload.get("type") != expected:
            errors.append(channel)
            continue
        targets = {key: case["fields"][key] for key in _TARGETS.get(expected, ()) if key in case["fields"]}
        if not _matches(payload, targets) and "target" not in errors:
            errors.append("target")

    citations = out.get("citations", [])
    if (not isinstance(citations, list) or bool(citations) != case["citation"]
            or any(not isinstance(c, dict) or not all(_nonempty(c.get(k)) for k in ("source_record_id", "quote", "label"))
                   for c in citations)):
        errors.append("citation")
    return errors
