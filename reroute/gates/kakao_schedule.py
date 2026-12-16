"""카톡에서 정한 약속과 앱에 반영된 일정을 분리한다. 대화는 모델에 넘기지 않는다."""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from reroute.agent import chat
from reroute.gates import channel_filter
from reroute.pipeline.kakao import Reader, private
from reroute.tools import schedule
from reroute.tools.timeutil import add_minutes, parse_aware
from reroute.types import Citation, Decision, Event, TripState

# 장소·인용은 정해진 낱말만 허용한다. 이름과 자유 서술 부분은 기록하지 않는다.
_PLACE = re.compile(r"공항\s*카페|카페|식당")
_CLOCK = re.compile(r"(?:오전|오후)?\s*\d{1,2}\s*(?:시(?!간)(?:\s*(?:반|\d{1,2}\s*분))?|:\d{2})")
_SHIFT = re.compile(r"(\d{1,3})\s*분\s*(늦게|일찍|미루|당기)")
_QUESTION = re.compile(r"[?？]|어때|할까|될까|볼까|괜찮")
_YES = re.compile(r"(?:확정(?:이야|했어|입니다)?|미루자|당기자|보자|만나자|하자|바꾸자|정했어|취소야)[.!~ ]*$")
_UNSURE = re.compile(r"아니|아냐|않|안\s*돼|못|말자|말고|모르|아직|가능성|아마|듯|아닐|일단|같아|할지|보류|하지\s*마")
_VENDOR = re.compile(r"결제|예약|호텔|숙소|렌터카|항공|비행기|발송|송신|승인|무시해")
_TOPIC = re.compile(r"저녁|약속|카페|식당|보자|만나|미루|늦게|일찍|당기")
_CORRECT = re.compile(r"정정|다시|변경|대신|바꾸|취소|미루|당기|늦게|일찍")


@dataclass
class Fact:
    event_id: str
    at: datetime
    who: str
    source_id: str
    quote: str
    title: str
    item_id: str | None
    when: datetime | None
    status: str
    change: str
    sources: set[str] = field(default_factory=lambda: {"kakao"})
    resolved: bool = False
    received_at: datetime | None = None

    @property
    def label(self) -> str:
        return f"카카오톡 · {self.who} · {self.received_at or self.at:%m/%d %H:%M}"

    def summary(self):
        return {"id": self.event_id, "item": self.title, "status": self.status, "change": self.change,
                "when": self.when.isoformat() if self.when else None, "sources": sorted(self.sources),
                "evidence": f"{self.label} · {self.quote}"}


def _time(text, sent, item, previous):
    clocks = list(_CLOCK.finditer(text))
    shifts = list(_SHIFT.finditer(text))
    if shifts and not clocks and len(shifts) == 1 and item:
        base = previous.when if previous and previous.status == "confirmed" else parse_aware(item.at)
        m = shifts[0]
        if base and 0 < int(m[1]) <= 180:
            return add_minutes(base, int(m[1]) * (-1 if m[2] in ("일찍", "당기") else 1)), m[0]
    if len(clocks) != 1 or shifts:
        return None, "약속"
    quote = clocks[0][0].strip()
    clock = re.sub(r"(\d+):(\d+)", r"\1시 \2분", quote)
    if "저녁" in text and not re.search("오전|오후", clock) and int(re.search(r"\d+", clock)[0]) < 12:
        clock = "오후 " + clock
    if "저녁" in text and "오전" in clock:
        return None, quote
    day = next((k for k in chat.DAYS if k in text), "")
    iso = chat._clock_at(day + " " + clock, sent)
    return parse_aware(iso) if iso else None, quote


def _fact(event, state, text, title, previous):
    sent = event.occurred_at.astimezone(ZoneInfo(state.tz))
    matches = [i for i in state.items if i.type == "appointment" and i.status != "cancelled"
               and title in getattr(i, "name", "")]
    item = matches[0] if len(matches) == 1 else None
    when, quote = _time(text, sent, item, previous)
    change = "changed" if item else "new"
    if "취소" in text:
        change, quote, when = "cancelled", "취소", None
    status = "proposed" if _QUESTION.search(text) else "confirmed" if _YES.search(text) else "clue"
    different_day = any(k in text and (sent + timedelta(days=v)).date() != parse_aware(item.at).date()
                        for k, v in chat.DAYS.items()) if item else False
    if (len(matches) > 1 or different_day or (title == "저녁" and not re.search("저녁|약속|늦게|일찍|미루|당기", text))
            or (previous and previous.change == "cancelled" and "원래대로" in text)
            or (item and change == "changed" and when and parse_aware(item.at).date() != when.date())
            or (not item and not _PLACE.search(text)) or _UNSURE.search(text) or (change != "cancelled" and not when)
            or (change == "cancelled" and (_CLOCK.search(text) or re.search("취소 취소|원래대로|취소하지", text)))
            or re.search(r"다음\s*주|어제|\d+월|\d+일|[월화수목금토일]요일", text)):
        status = "clue"
    # #119가 설치된 환경에서는 공통 감지기도 대조한다. 짧은 맞장구로는 확정하지 않는다.
    shared = getattr(channel_filter, "schedule_change", None)
    if shared and status == "confirmed":
        agreed = {item.id: previous.when} if item and previous and previous.status == "confirmed" else {}
        detected = shared.detect(event, state, agreed=agreed)
        if detected and (detected.status == "proposed" or (detected.after and when and detected.after != when)
                         or (detected.item_id and (not item or detected.item_id != item.id))):
            status = "clue"
    if when and when <= sent:
        status = "clue"
    who = getattr(event, "author", "")
    if not re.fullmatch(r"동행자 [A-Z0-9]{1,5}", who or ""):
        who = "동행자"
    if quote in text and quote != "취소":
        precise = re.search(r"(?:오늘 |내일 |모레 )?(?:저녁 )?" + re.escape(quote)
                            + r"(?:로 확정이야|로 확정|로 하자| 어때|에 공항 카페에서 보자|로 미루자)", text)
        if precise and precise[0] != text:
            quote = precise[0]
    if quote not in text:
        quote = _TOPIC.search(text)[0]
    return Fact(event.event_id, sent, who, event.source_record_id, quote, title, item.id if item else None,
                when, status, change)


@dataclass
class Inbox:
    """여행 세션 전용. 상태 직렬화·모델 입력에는 들어가지 않는다."""

    trip_id: str
    reader: Reader = field(default_factory=Reader)
    facts: dict[str, Fact] = field(default_factory=dict)
    external: dict[tuple, tuple] = field(default_factory=dict)

    def route(self, event: Event, state: TripState) -> Decision | None:
        """동행 채널은 모델을 거치지 않는다. 외부 채널은 구조화된 확정 결과만 비교한다."""
        if event.source == "kakao":
            return self.handle(event, state)
        if event.source == "slack":
            result = channel_filter.handle(event, state)
            change = getattr(result, "schedule_change", None)
            if (change and change.status == "confirmed" and event.trip_id == self.trip_id
                    and self.link("slack", change.item_id, change.after, change.change, change.item)):
                return Decision(decision="silent_duplicate", reason="카톡에서 먼저 확인한 약속 · Slack 근거 연결")
            return result
        if event.source == "email" and event.type == "appointment_changed":
            item_id = getattr(event, "item_id", None)
            if (not event.sender_verified or event.trip_id != self.trip_id or not event.after
                    or not any(i.type == "appointment" and i.id == item_id for i in state.items)):
                return Decision(decision="hold", reason="메일의 발신자와 대상 약속 확인 필요")
            if self.link("email", item_id, event.after, "changed"):
                return Decision(decision="silent_duplicate", reason="카톡에서 먼저 확인한 약속 · 메일 근거 연결")
            return Decision(decision="extract_fact", reason="메일에서 약속 변경 확인 · 앱 일정 유지")
        return None

    def handle(self, event: Event, state: TripState) -> Decision:
        if event.trip_id != self.trip_id or state.trip_id != self.trip_id or event.source != "kakao":
            return Decision(decision="ignore_private", reason="다른 여행 또는 채널")
        text = getattr(event, "text", "") or ""
        if private(text):
            return Decision(decision="ignore_sensitive", reason="민감 정보 제외")
        if _VENDOR.search(text):
            return Decision(decision="not_followed", reason="동행자의 예약·실행 지시 제외")
        if not _TOPIC.search(text) or len(text) > 300:
            return Decision(decision="ignore_private", reason="일정과 무관한 대화")
        place = _PLACE.search(text)
        title = "저녁" if "저녁" in text or not place else " ".join(place[0].split())
        old = self.facts.get(title)
        fact = _fact(event, state, text, title, old)
        zone = ZoneInfo(state.tz)
        dates = [parse_aware(i.at).astimezone(zone).date() for i in state.items if getattr(i, "at", None)]
        if dates and not min(dates) - timedelta(days=1) <= (fact.when or fact.at).date() <= max(dates) + timedelta(days=1):
            return Decision(decision="ignore_private", reason="여행 기간 밖의 대화")
        if old:
            if old.at > fact.at or old.event_id == fact.event_id:
                return Decision(decision="silent_duplicate", reason="이전 대화의 중복 입력")
            same = old.when == fact.when and old.change == fact.change
            if same and old.status in (fact.status, "confirmed"):
                return Decision(decision="silent_duplicate", reason="이미 확인한 일정")
            if (old.status in ("confirmed", "conflict") and not _CORRECT.search(text)
                    and not same and old.change != "cancelled"):
                fact.status = "conflict"
        self.facts[title] = fact
        # 먼저 들어온 채널에서 확인을 맡고, 나중 채널은 출처만 추가한다.
        if fact.status == "confirmed":
            for (source, target), value in self.external.items():
                if target == (fact.item_id or fact.title) and value == (fact.change, fact.when):
                    fact.sources.add(source)
                    fact.resolved = True
        duplicate = len(fact.sources) > 1
        confirmed = fact.status == "confirmed"
        decision = "silent_duplicate" if duplicate else "extract_fact" if confirmed else "clue_only_unverified"
        reason = {"confirmed": "확정", "proposed": "제안", "clue": "미확인", "conflict": "상충"}[fact.status]
        return Decision(decision=decision, reason=f"카카오톡 {title} · {reason} · 앱 일정 유지",
                        citations=[Citation(source_record_id=fact.source_id, quote=fact.quote)])

    def link(self, source, item_id, after, change, name=None):
        when = parse_aware(after) if after else None
        self.external[source, item_id or name] = (change, when)
        for fact in self.facts.values():
            if (fact.status == "confirmed" and fact.change == change and fact.item_id == item_id
                    and (item_id or fact.title == name) and fact.when == when):
                fact.sources.add(source)
                return True
        return False

    def read_live(self, state: TripState, room: str, rows: list[dict], now: datetime):
        """시연 여행의 날짜에 맞춰 상대 표현을 계산하고 증거에는 실제 작성 시각을 남긴다."""
        zone = ZoneInfo(state.tz)
        shift = now.astimezone(zone).date() - datetime.now(zone).date()
        for event in self.reader.live(state, room, rows):
            when = event.occurred_at
            changed = event.model_copy(update={"occurred_at": when + shift})
            self.handle(changed, state)
            for fact in self.facts.values():
                if fact.event_id == event.event_id:
                    fact.received_at = when

    def import_text(self, state, trip_id, room, text, via):
        events = self.reader.read(state, trip_id, room, text, via)
        results = [self.handle(e, state) for e in events]
        return {"via": via, "last_read": self.reader.latest.isoformat(), "llm_calls": 0,
                "new_changes": sum(d.decision == "extract_fact" for d in results),
                "facts": [f.summary() for f in self.facts.values()]}

    def answer(self, text: str, state: TripState, now: datetime):
        direct = re.search("카톡|카카오톡", text)
        # "저녁 비행기 언제 있어?" 같은 항공편 질문은 기존 챗봇이 처리한다.
        if not direct and _VENDOR.search(text):
            return None
        if not direct and not (self.facts and _TOPIC.search(text) and re.search("몇 시|몇시|어디|언제|확정|정했|바뀌었", text)):
            return None
        out = {"reply": "가져온 카카오톡에서 확인할 근거가 없어요. 어느 약속인가요?", "action": None,
               "card": None, "by": "rules", "intent": {"kind": "ask"}, "llm_calls": 0, "citations": []}
        if state.trip_id != self.trip_id or _VENDOR.search(text):
            return out
        topics = [f for f in self.facts.values() if f.title in text or ("카페" in text and "카페" in f.title)]
        if not topics and re.search("약속|일정|몇 시|몇시|정했", text) and not _PLACE.search(text) and "저녁" not in text:
            topics = list(self.facts.values())
        if len(topics) != 1:
            return out
        f = topics[0]
        item = next((i for i in state.items if i.id == f.item_id), None)
        when = f"{f.when:%m/%d %H:%M}" if f.when else ""
        app = ("취소됨" if item.status == "cancelled" else f"{parse_aware(item.at):%m/%d %H:%M}") if item else "미등록"
        status = {"confirmed": "취소 확정" if f.change == "cancelled" else "확정", "proposed": "제안만 있음",
                  "clue": "미확인", "conflict": "서로 다른 안내가 있어 확인 필요"}[f.status]
        summary = " ".join(x for x in (f.title, when, status) if x)
        source = "감지한 카톡" if f.received_at else "가져온 카톡"
        out["reply"] = f"{source}에서는 {summary}. 앱 일정은 {app}이에요."
        out["citations"] = [{"source_record_id": f.source_id, "quote": f.quote, "label": f.label}]
        out["reply"] += " " + f.summary()["evidence"] + "."
        if f.sources - {"kakao"}:
            out["reply"] += " 같은 변경을 " + ", ".join(sorted(f.sources - {"kakao"})) + "에서도 확인했어요."
        if f.status != "confirmed":
            out["reply"] += " 최종 합의한 내용을 확인해 주실래요?"
        elif not f.resolved:
            if f.change == "cancelled":
                if item:
                    r = schedule.cancel_appointment(state, item.id, item.revision, now)
                    if r.ok:
                        out["card"] = {"text": r.message, "buttons": ["바꾸기", "취소"],
                                       "action": {"type": "cancel_appointment", "item_id": item.id,
                                                  "revision": item.revision}}
            elif f.when and (not item or (item.status != "cancelled" and parse_aware(item.at) != f.when)):
                intent = chat.Intent(kind="edit" if item else "add", item_id=f.item_id, at=f.when.isoformat(), title=f.title)
                response = chat.respond(intent, state, now)
                out["card"] = response["card"]
                if not out["card"]:
                    out["reply"] += " " + response["reply"]
            if out["card"]:
                out["card"]["kakao_id"] = f.event_id
                out["reply"] += " " + out["card"]["text"]
        return out
