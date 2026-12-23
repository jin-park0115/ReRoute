"""여행 기간이 없는 여행의 Slack 기획 기록(trip_plan). 일정은 바꾸지 않고 날짜·시각·무엇·누가 동의했는지만 남긴다."""

import json

import pytest

from reroute.gates import channel_filter, local_slack, trip_plan
from reroute.tools.loader import load_trip_state
from reroute.types import Event


def _trip(items=False):
    state = load_trip_state()
    if not items:
        state.items = []
    return state


def _say(state, text, minute=0, who="동행자A", thread=None):
    event = Event(event_id=f"P{minute}", source="slack", source_record_id=f"C/{minute}", trip_id=state.trip_id,
                  type="channel_message", occurred_at=f"2026-12-21T14:{minute:02}:00+09:00", text=text, author=who,
                  channel="C", **({"thread": thread} if thread else {}))
    return channel_filter.handle(event, state)


@pytest.fixture
def gemma_off(monkeypatch):
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    monkeypatch.setattr(local_slack, "stance", lambda *a: pytest.fail("꺼져 있으면 부르지 않는다"))


@pytest.mark.parametrize(("text", "summary"), [
    ("1월 15일에 제주 가자", "1월 15일"),                            # 지난 달이면 다음 해(2027-01-15)
    ("첫날 저녁 7시에 흑돼지 먹자", "1일차 19:00 · 저녁 · 흑돼지"),
    ("2일차 저녁은 야끼니쿠 ㄱㄱ?", "2일차 · 저녁 · 야끼니쿠"),           # "2일차"의 2일은 날짜가 아니다
    ("숙소는 신라호텔로 하자", "날짜 미정 · 신라호텔 · 숙소"),
    ("저녁 7시에 흑돼지 먹자", "날짜 미정 19:00 · 저녁 · 흑돼지"),  # 날짜를 안 말하면 보낸 날로 채우지 않는다
    ("내일 저녁 9시 30분에 제주도 신라 호텔 숙박", "12월 22일 21:30 · 신라호텔 · 숙박 · 저녁"),
    ("23일 오전 10시에 서핑 예정", "12월 23일 10:00 · 서핑"),
])
def test_planning_talk_is_recorded_without_changing_the_trip(gemma_off, text, summary):
    state = _trip()
    d = _say(state, text)
    assert d.decision == "silent_no_impact" and d.reason.startswith(trip_plan.LABEL)
    assert channel_filter.ignored(d)  # 원문은 실행 기록에 남기지 않는다
    plan, = trip_plan.plans(state)
    assert trip_plan.summary(plan) == summary
    assert state.items == [] and channel_filter.changes(state) == []  # 일정·변경 카드는 그대로


@pytest.mark.parametrize(("text", "summary"), [
    ("9시에 조식 먹자", "09:00 · 조식"), ("조식 8시 반에 먹자", "08:30 · 조식"), ("7:30에 조식 먹자", "07:30 · 조식"),
    ("조식 먹고 3시에 바다 가자", "15:00"), ("조식 말고 저녁 7시에 먹자", "19:00")])
def test_breakfast_is_in_the_morning(gemma_off, text, summary):
    state = _trip()
    _say(state, text)
    plan, = trip_plan.plans(state)
    assert summary in trip_plan.summary(plan)


def test_short_answers_attach_to_the_latest_plan_by_someone_else(gemma_off):
    state = _trip()
    _say(state, "1월 15일에 제주 가자", 0, "동행자A")
    _say(state, "좋아", 1, "동행자B")
    _say(state, "난 반대", 2, "동행자C")
    _say(state, "난 걷는거 싫어해", 3, "동행자D")  # 다른 내용이 붙은 말은 대답이 아니다
    _say(state, "ㅇㅋ", 4, "동행자A")            # 제안한 사람의 맞장구는 동의로 세지 않는다
    plan, = trip_plan.plans(state)
    assert (plan["who"], plan["agreed"], plan["objected"]) == ("동행자A", ["동행자B"], ["동행자C"])


def test_vote_order_uses_each_authors_message_time(gemma_off):
    state = _trip()
    _say(state, "첫날 서핑 예정")
    _say(state, "싫어", 4, "동행자B")
    _say(state, "좋아", 3, "동행자B")
    _say(state, "좋아", 1, "동행자C")
    plan, = trip_plan.plans(state)
    assert plan["agreed"] == ["동행자C"] and plan["objected"] == ["동행자B"]
    # UTC로 표시된 같은 시각의 답글도 저장된 입장을 바꾸지 않는다.
    replay = dict(plan, agreed=["동행자B"], objected=[], vote_at={"동행자B": "2026-12-21T05:04:00Z"})
    merged, = trip_plan.validated([plan, replay])
    assert merged.objected == ["동행자B"] and merged.agreed == ["동행자C"]


def test_vote_times_are_optional_for_legacy_rows_and_scoped_to_proposal(gemma_off):
    state = _trip()
    _say(state, "저녁 7시에 흑돼지 먹자")
    _say(state, "싫어", 2, "동행자B")
    plan, = trip_plan.plans(state)
    legacy = dict(plan, agreed=["동행자B", "동행자C"], objected=[])
    del legacy["vote_at"]
    for rows in ([legacy, plan], [plan, legacy]):
        merged, = trip_plan.validated(rows)
        assert merged.objected == ["동행자B"] and merged.agreed == ["동행자C"]
    changed, = trip_plan.validated([plan, dict(legacy, time="20:00")])
    assert not changed.objected and not changed.vote_at


def test_answer_outside_the_reply_window_is_not_attached(gemma_off):
    state = _trip()
    _say(state, "숙소는 신라호텔로 하자", 0)
    _say(state, "좋아", 45, "동행자B")
    assert trip_plan.plans(state)[0]["agreed"] == []


def test_thread_answer_attaches_to_its_root_plan(gemma_off):
    state = _trip()
    _say(state, "첫날 저녁 7시에 흑돼지 먹자", 0, "동행자A")
    _say(state, "숙소는 신라호텔로 하자", 1, "동행자B")
    _say(state, "좋아", 2, "동행자C", thread="C/0")
    first, second = trip_plan.plans(state)
    assert first["agreed"] == ["동행자C"] and second["agreed"] == []


@pytest.mark.parametrize(("answer", "agreed"), [
    (("agree", 1), ["동행자B"]),     # 1번 줄(그 제안)에 동의
    (("agree", 2), []),              # 다른 줄("협재 해변?")에 한 대답
    (("unrelated", 1), []),
    (None, []),                      # Gemma가 답하지 않으면 규칙으로 붙이지 않는다
])
def test_gemma_reads_which_plan_an_answer_is_for(monkeypatch, answer, agreed):
    monkeypatch.setenv("REROUTE_LOCAL_SLACK", "1")
    for key in ("CI", "REROUTE_PUBLIC", "RENDER_EXTERNAL_URL", "RENDER"):
        monkeypatch.delenv(key, raising=False)
    seen = []
    monkeypatch.setattr(local_slack, "stance", lambda text, who, proposal, context, now: seen.append((proposal, context)) or answer)
    state = _trip()
    _say(state, "숙소는 신라호텔로 하자", 0, "동행자A")
    _say(state, "협재 해변?", 1, "동행자C")
    _say(state, "좋아", 2, "동행자B")
    assert trip_plan.plans(state)[0]["agreed"] == agreed
    proposal, context = seen[-1]
    assert proposal == "동행자A가 제안: 날짜 미정 · 신라호텔 · 숙소" and context[0].startswith("[1] 동행자A")


def test_sensitive_and_reason_talk_stay_out_of_the_record(gemma_off):
    state = _trip()
    d = _say(state, "병원 가야 해서 저녁 7시로 미루자", 0)  # 아파서 바뀐 일정은 기존 판정(사람이 볼 단서·무시)이 맡는다
    assert not d.reason.startswith(trip_plan.LABEL) and trip_plan.plans(state) == []


def test_record_keeps_extracted_values_not_raw_text(gemma_off):
    state = _trip()
    _say(state, "다들 첫날 저녁 7시에 흑돼지 먹자 진짜 맛있대", 0)
    stored = json.dumps(trip_plan.plans(state), ensure_ascii=False)
    assert "맛있대" not in stored and "흑돼지" in stored


def test_trip_with_dates_uses_the_normal_judgment(gemma_off):
    state = _trip(items=True)
    d = _say(state, "저녁 약속 8시로 미루자", 0)
    assert d.schedule_change is not None and not d.reason.startswith(trip_plan.LABEL) and trip_plan.plans(state) == []


def test_reset_forgets_the_record(gemma_off):
    from reroute.tools import policy

    state = _trip()
    _say(state, "숙소는 신라호텔로 하자", 0)
    policy.clear_memory(state.trip_id, state=state)
    assert trip_plan.plans(state) == []


def test_watch_status_lists_the_record_without_raw_text(gemma_off):
    from reroute.pipeline import slack_watch

    state = _trip()
    _say(state, "첫날 저녁 7시에 흑돼지 먹자 진짜 맛있대", 0, "동행자A")
    _say(state, "좋아", 1, "동행자B")
    rows = slack_watch.Watch().status({"state": state})["plans"]
    assert rows == [{"summary": "1일차 19:00 · 저녁 · 흑돼지", "who": "동행자A", "at": "2026-12-21T14:00:00+09:00",
                     "agreed": ["동행자B"], "objected": [],
                     "guide": "동행자A님이 ‘1일차 19:00 · 저녁 · 흑돼지’ 계획을 제안했어요. 동행자B님이 동의했어요."}]


def test_dated_trip_keeps_new_plans_as_candidates(gemma_off):
    """여행 기간이 있는 여행에서도 앱 일정과 이어지지 않는 새 계획("협재 해변 가서 하자" → "좋아")은 기획 기록으로 남는다."""
    state = _trip(items=True)
    assert channel_filter.trip_span(state) is not None
    first = _say(state, "협재 해변 가서 서핑하자", 0)
    reply = _say(state, "좋아", 1, who="동행자B")
    # 판정은 지금과 같고(일정 판정 표가 그대로) 기획 기록에만 남는다
    assert first.decision.startswith("ignore") and reply.decision.startswith("ignore")
    assert trip_plan.has(state, "P0") and trip_plan.has(state, "P1")
    [plan] = trip_plan.plans(state)
    assert plan["agreed"] == ["동행자B"] and "협재해변" in trip_plan.summary(plan)
    assert plan["dated"]  # 저장 안내는 날짜 없는 여행만 다룬다: 감지 중에만 두고 저장하지 않는다
    assert channel_filter.changes(state) == []  # 일정 변경·카드는 없다


def test_unagreed_plans_are_kept_but_silent_until_someone_agrees(gemma_off):
    """동의 없는 기획은 기록만 하고 화면에 안 보인다. 나중에 같은 계획이 다시 나오면 앞 기록에 모여 그때 보인다."""
    from reroute.pipeline import slack_watch
    state = _trip()
    _say(state, "협재 해변 가서 서핑하자", 0)
    _say(state, "7시에", 1, who="동행자B")  # 할 일 없이 시각만: 계획 아님
    session = {"state": state}
    assert len(trip_plan.plans(state)) == 1
    assert slack_watch.Watch().status(session)["plans"] == []  # 침묵
    _say(state, "그럼 협재해변에서 서핑 어때", 50, who="동행자B")  # 30분 지나 다른 사람이 다시 꺼냄
    _say(state, "좋아", 51, who="동행자C")
    [plan] = trip_plan.plans(state)
    assert plan["agreed"] == ["동행자B", "동행자C"]
    assert [p["summary"] for p in slack_watch.Watch().status(session)["plans"]] == [trip_plan.summary(plan)]
