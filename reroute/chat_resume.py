"""#428. 마지막 질문에 필요한 값만 남기고, 복원할 때 현재 일정으로 후보와 카드를 다시 만든다."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from typing import Literal

from pydantic import BaseModel, Field

from reroute import trip_history
from reroute.agent import chat
from reroute.tools import clock

TTL = timedelta(minutes=30)
NEXT_NOTE = "다음 요청은 이 변경을 확인한 뒤 검토할게요."


class Half(BaseModel, extra="forbid"):
    # 원문을 복제하지 않고 저장된 사용자 메시지에서 오전·오후를 끼워 넣을 위치만 기억한다.
    message: str
    pos: int = Field(ge=0, le=600)
    filled: tuple[int, Literal["오전", "오후"]] | None = None
    times: tuple[str, str]
    intents: tuple[chat.Intent | None, chat.Intent | None]


class Turn(BaseModel, extra="forbid"):
    version: Literal[1]
    message: str
    basis: str
    result: str = ""
    day: str
    half: Half | None = None
    intent: chat.Intent | None = None
    following: chat.Intent | None = None
    picked: int | None = Field(default=None, ge=1, le=3)
    preview: tuple[str, int, bool, str] | dict[str, int | bool] | None = None


def _digest(data):
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _basis(s):
    state = s["state"]
    items = [i.model_dump(mode="json", include=trip_history.ITEM_FIELDS, exclude_none=True) for i in state.items]
    settings = state.model_dump(mode="json", include={"traveler", "tz", "plan"})
    return _digest([s["instance_id"], items, settings, s.get("shared_revision")])


def _result(turn, card, options, last):
    # 카드 번호와 실행 명령은 저장하지 않는다. 후보의 순서나 안내까지 달라지면 다시 선택해야 한다.
    recipe = turn.model_dump(mode="json", exclude_none=True, exclude={"result"})
    shown = {k: card[k] for k in ("text", "action", "buttons")} if card else None
    return _digest([recipe, shown, options, last["text"]])


def _base_text(s, half):
    original = next(m for m in s["chat"][-6:] if m["id"] == half.message and m["role"] == "user")
    text = clock.plain(original["text"]).strip()
    if half.filled:
        pos, label = half.filled
        text = text[:pos] + label + " " + text[pos:]
    return text


def _half(s, options, previous):
    am, pm = options
    first, second = am["said"], pm["said"]
    pos = next(i for i, (a, b) in enumerate(zip(first, second, strict=False)) if a != b) - 1
    original = s["chat"][-2]
    half = Half(message=original["id"], pos=pos, times=(am["at"], pm["at"]),
                intents=(am["intent"], pm["intent"]))
    if previous and previous.half:
        old = previous.half
        picked = chat.half_answer(original["text"], [{"said": "", "at": t} for t in old.times])
        if picked:
            half.message = old.message
            half.filled = (old.pos, "오전" if picked["at"] == old.times[0] else "오후")
    base = _base_text(s, half)
    if trip_history.clean(base) != base or any(
        base[:pos] + label + " " + base[pos:] != row["said"]
        for label, row in zip(("오전", "오후"), options, strict=True)
    ):
        raise ValueError("시각 질문을 원문 없이 복원할 수 없음")
    return half


def _intent(card, edit):
    if edit:
        return chat.Intent(kind="edit", item_id=edit[0], at=edit[1])
    action = card["action"]
    if action["type"] == "edit_item":
        return chat.Intent(kind="edit", item_id=action["item_id"], at=action["changes"]["at"])
    if action["type"] == "add_item":
        item = action["item"]
        return chat.Intent(kind="add", at=item["at"], title=item["name"])
    if action["type"] == "set_option":
        return chat.Intent(kind="option", name=action["name"], value=action["value"])
    raise ValueError("외부 확인이 필요하거나 복원하지 않는 카드")


def close_turn(s, now, edit=None, picked=None):
    """응답이 완성된 시점의 분기만 저장한다. 지원하지 않는 안내는 기존처럼 이력만 남긴다."""
    previous = s.pop("turn", None)
    s.pop("restored_turn", None)
    if "instance_id" not in s:
        return
    last = s["chat"][-1]
    if last.get("external") or last.get("citations") or last.get("booking_card"):
        return
    card = s["cards"].get((last.get("card") or {}).get("card_id"))
    options = s.get("chat_options", [])
    preview = s.get("preview_context")
    if not (card or options or (preview and preview[0] == last["id"])):
        return
    try:
        data = {}
        if options and "said" in options[0]:
            data["half"] = _half(s, options, previous)
        elif card or edit:
            if card and any(card.get(k) for k in ("_context", "_delay", "auto", "travel", "_paired")):
                return
            if picked and previous and previous.intent:
                data.update(intent=previous.intent, picked=picked)
            else:
                data["intent"] = _intent(card, edit)
            if card and card.get("_next"):
                data["following"] = card["_next"]
        elif preview and preview[0] == last["id"]:
            data["preview"] = preview[1]
        else:
            return
        turn = Turn(version=1, message=last["id"], basis=_basis(s), day=now.date().isoformat(), **data)
        # 일정 이름 등에 민감 정보가 있으면 복원용 사본도 만들지 않는다.
        if trip_history.clean(last["text"]) == last["text"] and _safe(turn, s["state"]):
            turn.result = _result(turn, card, options, last)
            s["turn"] = turn
    except (ValueError, KeyError, TypeError, StopIteration, IndexError):
        return


def _safe(turn, state):
    intents = [turn.intent, turn.following, *(turn.half.intents if turn.half else ())]
    for intent in filter(None, intents):
        if intent.query and (intent.kind != "status" or not any(i.id == intent.query for i in state.items)):
            return False
        if intent.at and not datetime.fromisoformat(intent.at).tzinfo:
            return False
        for value in intent.model_dump(exclude_none=True).values():
            for text in value if isinstance(value, list) else [value]:
                if isinstance(text, str) and trip_history.clean(text) != text:
                    return False
    return True


def _rebuild(s, turn, now):
    if turn.half:
        half = turn.half
        base = _base_text(s, half)
        # 번호로 고르는 도구도 같은 후보 형식(label, passed, reason 등)을 쓴다.
        times = [datetime.fromisoformat(f"{turn.day}T{t}") for t in half.times]
        options = chat.ask_half(base, "", times, pos=half.pos)["options"]
        for option, intent in zip(options, half.intents, strict=True):
            if intent and intent.kind not in ("add", "edit"):
                raise ValueError
            if intent:
                option["intent"] = intent.model_dump(exclude_none=True)
        return None, options
    if turn.preview:
        return None, []
    intent = turn.intent
    if not intent or intent.kind not in ("add", "edit", "option"):
        raise ValueError
    if intent.item_id and not any(i.id == intent.item_id and i.status != "cancelled" for i in s["state"].items):
        raise ValueError
    out = chat.respond(intent, s["state"], now, offer_options=not turn.following)
    if turn.picked:
        out = chat.pick_option(f"{turn.picked}번", out.get("options", []))
    card = out["card"]
    if turn.following:
        if not card or turn.following.kind not in ("add", "edit", "status"):
            raise ValueError
        card["text"] += "\n" + NEXT_NOTE
    return card, out.get("options", [])


def open_turn(s, now, save_card):
    """대화를 재실행하지 않는다. 이전 확인 번호는 폐기하고 유효한 최신 카드에만 새 번호를 준다."""
    restored = s.get("restored_turn")
    raw = s.get("turn") if restored else s.pop("saved_turn", None)
    if not raw or not s["chat"] or s.get("finished_at"):
        return
    last = s["chat"][-1]
    try:
        turn = Turn.model_validate(raw)
        age = datetime.now(UTC) - datetime.fromisoformat(last["at"])
        if (last["role"] != "assistant" or last["id"] != turn.message or not timedelta() <= age < TTL
                or now.date().isoformat() != turn.day or turn.basis != _basis(s) or not _safe(turn, s["state"])):
            raise ValueError
        card, options = _rebuild(s, turn, now)
        if _result(turn, card, options, last) != turn.result:
            raise ValueError
    except (ValueError, KeyError, TypeError, StopIteration, IndexError, OverflowError):
        if restored:
            s.pop("turn", None)
            s.pop("restored_turn", None)
            s.pop("preview_context", None)
            s["chat_options"] = []
            if s["cards"].pop(restored, None):
                for message in s["chat"]:
                    if (message.get("card") or {}).get("card_id") == restored:
                        message.pop("card")
                        message["historical_card"] = True
        return
    if restored:
        return
    if card:
        save_card(s, card, None)
        if turn.following:
            s["cards"][card["card_id"]]["_next"] = turn.following.model_dump()
        last.update(card=card, historical_card=False)
    if turn.preview:
        s["preview_context"] = (last["id"], turn.preview)
    s["chat_options"] = options
    s["turn"] = turn
    s["restored_turn"] = card["card_id"] if card else True
