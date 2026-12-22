"""여행 기간이 아직 없는 여행의 Slack 기획 대화 기록.

일정 항목(날짜)이 하나도 없으면 "여행 기간 밖" 판단도, 기존 일정 변경 판단도 할 수 없다. 그때 동행자가 나눈
"1월 15일에 제주 가자", "첫날 저녁 7시에 흑돼지 먹자" 같은 말을 버리지 않고 기획 기록으로 남긴다.
남기는 것: 날짜·시각·무엇(장소·활동 낱말)·제안한 사람·동의/반대한 사람. 원문은 남기지 않는다(#119).
일정은 바꾸지 않는다. 나중에 사용자가 여행 일정을 만들 때 이 기록을 보고 고른다.
답글 연결 정보는 감지 중에만 쓰고, 여행에는 표시용 기획 기록과 동행자별 마지막 의견 시각을 저장한다.
"""

import re
from copy import deepcopy
from datetime import date, datetime, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from pydantic import AwareDatetime, BaseModel, Field, ValidationError, computed_field

from reroute.gates import local_slack, schedule_change
from reroute.tools.timeutil import parse_aware
from reroute.types import Decision, Event, TripState

REPLY_WINDOW = timedelta(minutes=30)  # 제안 뒤 이 시간 안의 짧은 대답만 그 제안에 대한 말로 본다
REPLY_MAX_LEN = 30
MAX_PLANS = 100
LABEL = "여행 기획 기록"

# 기획하는 말: 함께 하자는 말·예정·질문형 제안
PLANNING = re.compile(r"(?:하|가|먹|보|타|자|만나|묵|들르|잡|미루|당기|바꾸|옮기|늦추|정하)자(?![가-힣])|예정|ㄱㄱ|고고|"
                      r"(?:할|갈|먹을|볼|탈|잘|묵을)까|어때|어떠|숙박|예약하|로\s*하자|걸로|"
                      r"(?:하|가|먹|보|타)고\s*싶")
# 무엇: 장소(이름 + 종류)와 활동·예약 낱말. 원문 대신 이 낱말만 남긴다
PLACE = re.compile(r"[가-힣A-Za-z]{1,12}\s?(?:호텔|리조트|펜션|게스트하우스|스테이|해변|해수욕장|박물관|미술관|뮤지엄|공항|시장|"
                   r"오름|폭포|카페|식당|맛집|공원|섬|항|역|터미널)")
# "7시에 조식"처럼 시각과 할 일만 짧게 말한 것도 계획이다(뒤이어 "ㄱㄱ", "먹자", "동의"가 붙는다)
SHORT_PLAN = re.compile(r"(?:(?:오전|오후|아침|저녁|밤)\s*)?\d{1,2}\s*시(?:\s*반)?(?:에|부터)?\s*[가-힣]{1,6}")
TOPICS = ("숙소", "숙박", "호텔", "렌터카", "렌트카", "비행기", "항공", "배", "페리", "조식", "아침", "점심", "저녁", "브런치", "야식",
          "흑돼지", "회", "고기국수", "해산물", "카페", "서핑", "수영", "스노클링", "낚시", "등산", "산책", "드라이브", "쇼핑",
          "전시", "공연", "투어", "체험", "캠핑", "수상스키", "빙수", "야끼니쿠", "출발", "도착", "체크인", "체크아웃", "약속")
DAY_LABEL = re.compile(r"(첫|첫째|둘째|셋째|넷째|마지막)\s*날|(\d{1,2})\s*일\s*차")
_ORDINAL = {"첫": 1, "첫째": 1, "둘째": 2, "셋째": 3, "넷째": 4}
PAST = re.compile(r"어제|그제|그저께|지난번|지난주|갔다\s*온|갔었|먹었|했었|리뷰")
AGREE = re.compile(r"ㅇㅋ|ㅇㅇ|오키|오케이|(?<![A-Za-z])ok(?![A-Za-z])|(?<![가-힣])콜(?![가-힣])|ㄱㄱ|고고|찬성|좋아|좋다|좋지|좋음|"
                   r"좋네|굿|그래|그러자|그렇게\s*(?:하자|해)|괜찮아|괜찮음|(?<![가-힣])동의|👍", re.IGNORECASE)
DISAGREE = re.compile(r"싫어|싫다|별로|반대|안\s*돼|안\s*될|노노|ㄴㄴ|최악|글쎄|지겨워")

Alias = Annotated[str, Field(pattern=r"^동행자(?:-[a-f0-9]{4}|[A-Z])?$")]


class SavedPlan(BaseModel):
    """영구 저장 허용 목록. root·thread·원문은 제외하고 요약은 구조화된 값으로만 만든다."""

    event_id: str = Field(max_length=100, pattern=r"^[a-zA-Z0-9_.-]+$")
    day: date | None
    day_label: str | None = Field(pattern=r"^(마지막 날|[0-9]{1,2}일차)$")
    time: str | None = Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    topic: str | None = Field(max_length=80, pattern=r"^[가-힣a-zA-Z]+( · [가-힣a-zA-Z]+){0,2}$")
    who: Alias | None
    at: AwareDatetime
    agreed: list[Alias]
    objected: list[Alias]
    vote_at: dict[Alias, AwareDatetime] = Field(default_factory=dict)

    @computed_field
    @property
    def summary(self) -> str:
        return summary({"day": self.day.isoformat() if self.day else None, "day_label": self.day_label,
                        "time": self.time, "topic": self.topic})

    def display(self) -> dict:
        return self.model_dump(mode="json", include={"summary", "who", "at", "agreed", "objected"})


def valid_rows(rows):
    """실시간 판정과 복원에서 잘못된 한 줄만 제외한다."""
    for row in rows if isinstance(rows, list) else []:
        try:
            yield row, SavedPlan.model_validate(row)
        except ValidationError:
            continue


def record_vote(row: dict, who: str, key: str, sent: datetime | None) -> None:
    """수신 순서와 무관하게 같은 동행자가 더 늦게 보낸 의견만 반영한다."""
    times = row.setdefault("vote_at", {})
    other = row["objected" if key == "agreed" else "agreed"]
    if who in times and (sent is None or sent <= parse_aware(times[who])):
        return
    if sent is None and who in other:
        return  # 시각이 없는 이전 형식으로는 입장을 뒤집지 않는다.
    if sent is not None:
        times[who] = sent.isoformat()  # 같은 의견을 반복해도 마지막 시각은 갱신한다.
    if who not in row[key]:
        row[key].append(who)
    if who in other:
        other.remove(who)


def validated(rows, *, reconnected_at: datetime | None = None) -> list[SavedPlan]:
    """원문과 임의의 요약을 버린다."""
    valid: dict[str, SavedPlan] = {}
    for _, plan in valid_rows(rows):
        old = valid.get(plan.event_id)
        when = {k: (getattr(old, k), getattr(plan, k)) for k in ("day", "day_label", "time")} if old else {}
        if old and (old.at, old.who, old.topic) == (plan.at, plan.who, plan.topic) and all(
                a == b or not (a and b) for a, b in when.values()):
            # 재연결 시 원글과 일부 답글만 읽어도 다른 사람의 의견은 유지한다.
            merged = old.model_dump(mode="json")
            merged.update({k: b or a for k, (a, b) in when.items()})
            for key, voters in (("agreed", plan.agreed), ("objected", plan.objected)):
                for who in voters:
                    sent = plan.vote_at.get(who)
                    # 구버전은 의견 시각이 없다. 과거 답글로는 최신 여부를 알 수 없다.
                    if (reconnected_at and who not in old.vote_at and (who in old.agreed or who in old.objected)
                            and (sent is None or sent <= reconnected_at)):
                        continue
                    record_vote(merged, who, key, sent)
            plan = SavedPlan.model_validate(merged)
        valid[plan.event_id] = plan
    return sorted(valid.values(), key=lambda p: p.at)[-MAX_PLANS:]


def bind(state: TripState, rows: list[dict]) -> None:
    """같은 시나리오 ID를 가진 여행도 따로 둔다. 비공개라 에이전트 입력에 포함되지 않는다."""
    state._slack_plans = rows


def plans(state: TripState) -> list[dict]:
    return deepcopy(getattr(state, "_slack_plans", []))


def note(event: Event, state: TripState, lines: list[tuple[str, str]] | None = None, *, dated: bool = False) -> Decision | None:
    """기획 대화면 기록하고 Decision을, 아니면 None(기존 판정으로 넘긴다).
    lines: Gemma에게 줄 앞 대화(번호 붙은 줄, event_id). 대답이 어느 제안에 대한 것인지 읽을 때 쓴다."""
    text = (getattr(event, "text", None) or "").strip()
    if event.source != "slack" or not text:
        return None
    try:
        sent = parse_aware(event.occurred_at).astimezone(ZoneInfo(state.tz))
    except (TypeError, ValueError):
        return None
    if _bare_answer(text):
        return _answer(event, state, text, sent, lines or [])
    if PAST.search(text) or not (PLANNING.search(text) or SHORT_PLAN.fullmatch(text.strip())):
        return None
    fields = _fields(text, sent)
    if not (fields["day"] or fields["day_label"] or fields["time"] or fields["topic"]):
        return None
    if not PLANNING.search(text) and not fields["topic"]:
        return None  # "7시에"처럼 할 일 없이 시각만 말한 짧은 말은 계획이 아니다
    record = {"event_id": event.event_id, "at": sent.isoformat(), "who": getattr(event, "author", None),
              "thread": getattr(event, "thread", None), "root": event.source_record_id,
              **fields, "agreed": [], "objected": []}
    rows = getattr(state, "_slack_plans", [])
    if any(r["event_id"] == event.event_id for r in rows):
        return Decision(decision="silent_duplicate", reason=f"{LABEL} · 이미 읽은 메시지")
    same = next((r for r in reversed(rows) if fields["topic"] and _same_plan(r, fields)), None)
    if same is not None:
        # 같은 계획을 나중에 다시 말하면 새로 만들지 않고 앞 기록을 이어 쓴다: 그 뒤의 동의도 같은 기록에 모인다.
        # 원글의 시각·root는 그대로 둔다: 저장된 기록과 맞춰 보고(validated), 원글을 지우면 기록도 지우는 기준이다.
        same.update({k: fields[k] for k in ("day", "day_label", "time") if fields[k]})
        same["again"] = {k: record[k] for k in ("event_id", "at", "thread", "root")}
        same["answers"] = [*same.get("answers", []), event.event_id][-20:]
        if record["who"] and record["who"] != same["who"]:
            record_vote(same, record["who"], "agreed", sent)  # 다른 사람이 같은 계획을 다시 꺼내면 그 사람도 찬성으로 본다
        return Decision(decision="silent_no_impact", reason=f"{LABEL} · {summary(same)} · 앞 기획을 다시 말함")
    if dated:
        record["dated"] = True  # 날짜가 정해진 여행의 후보는 감지 중에만 둔다(저장 안내 범위 밖, slack_watch._persist)
    rows.append(record)
    del rows[:-MAX_PLANS]
    bind(state, rows)
    tail = "새 계획 후보 · 일정은 그대로" if dated else "여행 기간이 없어 일정은 그대로"
    return Decision(decision="silent_no_impact", reason=f"{LABEL} · {summary(record)} · {tail}")


def _same_plan(row: dict, fields: dict) -> bool:
    """같은 계획: 무엇(첫 낱말)이 같고, 날짜·N일차·시각은 둘 다 말했을 때만 같아야 한다."""
    if (row.get("topic") or "").split(" · ")[0] != fields["topic"].split(" · ")[0]:
        return False
    return all(not row.get(k) or not fields[k] or row[k] == fields[k] for k in ("day", "day_label", "time"))


def has(state: TripState, event_id: str) -> bool:
    """이 메시지가 기획 기록(제안이나 대답)에 들어갔는지. 감지 화면이 "여행 기획 기록"으로 센다."""
    return any(r["event_id"] == event_id or event_id in r.get("answers", ()) for r in getattr(state, "_slack_plans", []))


def _open(row: dict, sent: datetime, thread: str | None) -> bool:
    """지금 온 대답이 이 기획(원글이나 마지막으로 다시 말한 글)에 대한 말일 수 있는지."""
    return any(timedelta(0) <= sent - parse_aware(at["at"]) <= REPLY_WINDOW
               and (thread in (at["thread"], at["root"]) if thread else at["thread"] is None)
               for at in (row, row.get("again")) if at)


def summary(record: dict) -> str:
    """사람이 읽는 한 줄: "1월 15일 19:00 · 흑돼지 · 저녁". 원문이 아니라 뽑은 값만 쓴다."""
    day = record.get("day")
    # 날짜를 말하지 않았으면 보낸 날로 채우지 않고 "날짜 미정"으로 둔다("저녁 7시에 흑돼지" → 날짜 미정 19:00)
    when = " ".join(x for x in (
        f"{int(day[5:7])}월 {int(day[8:10])}일" if day else record.get("day_label") or "날짜 미정", record.get("time")) if x)
    return " · ".join(x for x in (when, record.get("topic")) if x)


# "그래 먹자", "ㅇㅋ 가자": 대답 낱말 뒤의 짧은 권유 동사는 새 계획이 아니라 앞 계획에 대한 대답이다
_FILLER = re.compile(r"[\s~!?.,ㅋㅎㅠㅜ^]|나는|나도|난|나|저도|저는|좀|완전|진짜|너무|그럼|이다|해요|해|요|임|음|지|"
                     r"(?<![가-힣])(?:먹|가|하|타|보)자(?![가-힣])")


def _bare_answer(text: str) -> bool:
    """동의·반대 낱말만 있는 짧은 대답인지("좋아", "ㅇㅋ", "난 반대"). "난 걷는거 싫어해"처럼 다른 내용이 붙으면 아니다."""
    if len(text) > REPLY_MAX_LEN or not (AGREE.search(text) or DISAGREE.search(text)):
        return False
    rest = _FILLER.sub("", DISAGREE.sub("", AGREE.sub("", text)))
    return len(rest) <= 1


def _fields(text: str, sent: datetime) -> dict:
    label_text = DAY_LABEL.sub(" ", text)  # "2일차"의 "2일"을 날짜(2일)로 읽지 않게
    try:
        day = schedule_change._day_rules(label_text, sent)
    except (ValueError, OverflowError):
        day = None
    label = None
    if m := DAY_LABEL.search(text):
        n = _ORDINAL.get(m.group(1)) if m.group(1) else int(m.group(2))
        label = "마지막 날" if m.group(1) == "마지막" else f"{n}일차"
    time = None
    clock, part, unsure = schedule_change._pick_clock(text, text)
    if clock and not unsure:
        at = schedule_change._clock_rules(clock, (day or sent.date()), sent.tzinfo, None, part, sent)
        time = at.strftime("%H:%M") if at else None
    # "BMW 타고 해변가"의 "타고 해변"처럼 띄어 쓴 앞말이 동사·조사로 끝나면 장소 이름이 아니다
    found = [m.group(0).replace(" ", "") for m in PLACE.finditer(text)
             if not re.match(r"[가-힣A-Za-z]*(?:고|서|러|며|면|에|로|를|을|가|는|은|도)\s", m.group(0))]
    found += [w for w in TOPICS if w in text and not any(w in f for f in found)]
    topic = " · ".join(dict.fromkeys(found[:3])) or None
    return {"day": day.isoformat() if day else None, "day_label": label, "time": time, "topic": topic}


def _answer(event: Event, state: TripState, text: str, sent: datetime, lines: list[tuple[str, str]]) -> Decision | None:
    """짧은 동의·반대("좋아", "싫어")를 같은 대화의 최근 기획에 붙인다. Gemma가 켜져 있으면 어느 줄에 답했는지 읽는다."""
    who = getattr(event, "author", None)
    thread = getattr(event, "thread", None)
    rows = getattr(state, "_slack_plans", [])
    open_ = [r for r in rows if r["who"] != who and _open(r, sent, thread)]
    if not open_:
        return None
    target, stance = open_[-1], ("agree" if AGREE.search(text) and not DISAGREE.search(text) else "disagree")
    if local_slack.enabled():
        got = local_slack.stance(text, who or "누군가", f"{target['who'] or '누군가'}가 제안: {summary(target)}",
                                 [line for line, _ in lines], sent)
        if got is None:
            return None  # Gemma가 답하지 않으면 규칙으로 붙이지 않는다(누구 말에 답했는지 모름)
        stance, answers = got
        by_id = {at["event_id"]: r for r in open_ for at in (r, r.get("again")) if at}
        picked = lines[answers - 1][1] if answers and 0 < answers <= len(lines) else None
        if stance == "unrelated" or picked not in by_id:
            return None
        target = by_id[picked]
    key = "agreed" if stance == "agree" else "objected"
    target["answers"] = [*target.get("answers", []), event.event_id][-20:]  # 원문 없이 대답한 메시지 ID만(감지 화면이 센다)
    if who:
        record_vote(target, who, key, sent)
    verb = "동의" if key == "agreed" else "반대"
    return Decision(decision="silent_no_impact", reason=f"{LABEL} · {summary(target)}에 {verb} · 일정은 그대로")
