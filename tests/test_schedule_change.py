"""#119 슬랙 대화 → 일정 변화 감지. 코드 규칙만, AI 호출 없음."""

import json
import re

import pytest

from reroute.gates import channel_filter, schedule_change
from reroute.pipeline.runner import replay
from reroute.tools.loader import (
    load_all_scenarios,
    load_scenario_inputs,
    load_trip_state,
)
from reroute.types import Event, Item

SLACK_IDS = ["S20", "S21", "E36", "E37", "E38"]


def _state():
    state = load_trip_state()
    next(i for i in state.items if i.id == "APT-1").at = "2027-05-24T19:00:00+09:00"
    return state


def _msg(text, minute=0, author="동행자A"):
    return Event(event_id=f"M{minute}", source="slack", source_record_id=f"C/{minute}", trip_id="TRIP-JEJU-01",
                 type="channel_message", occurred_at=f"2027-05-24T14:{minute:02}:00+09:00", text=text,
                 author=author)


@pytest.mark.parametrize(("text", "change", "status", "after"), [
    ("저녁 8시로 미루자", "changed", "proposed", "2027-05-24T20:00:00+09:00"),  # 한 사람의 "…하자"는 제안(대답을 기다림)
    ("저녁 8시로 바꿨어", "changed", "confirmed", "2027-05-24T20:00:00+09:00"),  # 정해진 결과를 전함 → 확정
    ("8시 어때?", "changed", "proposed", "2027-05-24T20:00:00+09:00"),  # 이슈 예시: 제안은 알림만
    ("30분 늦게 보자", "changed", "proposed", "2027-05-24T19:30:00+09:00"),
    ("1시간 일찍 볼까?", "changed", "proposed", "2027-05-24T18:00:00+09:00"),
    ("저녁 6시 반으로 당기자", "changed", "proposed", "2027-05-24T18:30:00+09:00"),
    ("늦을 것 같아", "changed", "clue", None),
    ("저녁 시간 좀 미뤄야 할 듯", "changed", "clue", None),
    ("아 그냥 오늘 저녁은 취소하자", "cancelled", "proposed", None),
    ("내일 10시에 공항 카페에서 보자", "new", "proposed", "2027-05-25T10:00:00+09:00"),
    ("모레 저녁 7시 어때?", "new", "proposed", "2027-05-26T19:00:00+09:00"),
])
def test_detect(text, change, status, after):
    got = schedule_change.detect(_msg(text), _state())
    assert (got.change, got.status) == (change, status)
    assert (got.after.isoformat() if got.after else None) == after


@pytest.mark.parametrize("text", ["아니 버스 40분 연착이래 ㅠ 애월 그 식당에서 보자", "제주공항 오늘 결항 엄청 많대",
                                  "오늘 날씨 진짜 좋다"])
def test_no_schedule_change(text):
    assert schedule_change.detect(_msg(text), _state()) is None


def test_confirmed_change_does_not_touch_schedule():
    state = _state()
    d = channel_filter.handle(_msg("저녁 8시로 바꿨어"), state)
    assert d.decision == "change_confirmed" and d.llm_calls == 0
    assert "확인 카드" in d.reason and "19:00 → 05/24 20:00" in d.reason
    assert next(i for i in state.items if i.id == "APT-1").at == "2027-05-24T19:00:00+09:00"  # 반영은 #33에서만
    assert channel_filter.changes(state)[0]["status"] == "confirmed" and "quote" not in channel_filter.changes(state)[0]


def test_same_change_twice_is_one_change_but_confirmation_upgrades_a_proposal():
    state = _state()
    assert channel_filter.handle(_msg("8시 어때?", 0), state).decision == "change_proposed"
    assert channel_filter.handle(_msg("8시 어때?", 1), state).decision == "silent_duplicate"
    assert channel_filter.handle(_msg("좋아 8시로 하자", 2, "동행자B"), state).decision == "change_confirmed"  # 다른 사람의 동의
    assert channel_filter.handle(_msg("그래 저녁 8시로 하자!", 3), state).decision == "silent_duplicate"
    assert len(channel_filter.changes(state)) == 2


def test_sensitive_message_keeps_only_the_change():
    # 로컬 판정이라 실제 일정 변화는 버리지 않는다. 번호는 인용·감지 결과에 남지 않는다
    d = channel_filter.handle(_msg("내 번호 010-1234-5678로 연락해 저녁 8시에 보자"), _state())
    assert d.decision == "change_proposed" and d.citations == []  # 민감한 메시지는 자유 인용 없이 일정·시각만
    assert "010" not in d.schedule_change.quote and "20:00" in d.schedule_change.quote
    d = channel_filter.handle(_msg("내 번호 010-1234-5678로 연락해"), _state())
    assert d.decision == "ignore_sensitive" and d.schedule_change is None and d.citations == []


@pytest.mark.parametrize("sid", SLACK_IDS)
def test_slack_scenarios_match_expected_changes(sid, tmp_path):
    scenario = next(s for kind in ("dev", "eval") for s in load_all_scenarios(kind) if s["scenario_id"] == sid)
    state, events = load_scenario_inputs(sid)
    got = {e.event_id: channel_filter.handle(e, state) for e in events}
    assert {k: d.decision for k, d in got.items()} == scenario["expected"]["decision_per_event"]
    for event_id, want in scenario["expected"]["schedule_change"].items():
        change = got[event_id].schedule_change.model_dump(mode="json")
        assert {k: change[k] for k in want} == want, event_id


def test_slack_runs_call_no_model_and_store_no_private_text(tmp_path):
    out = replay("S20", runs_dir=tmp_path)
    assert all(line["llm_calls"] == 0 for line in out["log"])
    for path in (out["path"], out["path"].with_suffix(".state.json")):
        assert "3333-00-0000000" not in path.read_text(encoding="utf-8")
    assert json.loads(out["path"].read_text(encoding="utf-8").splitlines()[0])["decision"] == "change_proposed"


@pytest.mark.parametrize(("text", "decision"), [
    ("어제 걔랑 3시간 싸웠어", "ignore_private"),  # '3시간'은 시각이 아님 + 감정 이야기 → 원문을 남기지 않음
    ("어제 7시에 싸웠어 기분 최악", "ignore_private"),
    ("저녁에 우산 안 가져와도 돼", "ignore_private"),  # '안 가'를 취소로 읽지 않음
])
def test_private_talk_with_numbers_is_not_a_schedule(text, decision):
    d = channel_filter.handle(_msg(text), _state())
    assert d.decision == decision and d.citations == [] and d.schedule_change is None


@pytest.mark.parametrize("text", ["2시간 뒤에 보자", "8시로 미루지 말자", "어제 8시에 본 식당 좋더라"])
def test_hours_past_and_negation_are_not_changes(text):
    assert schedule_change.detect(_msg(text), _state()) is None


def test_back_and_forth_keeps_latest_change():
    state = _state()
    texts = ["저녁 8시로 하자", "아니 9시로 하자", "역시 8시로 하자", "그래 8시로 하자"]
    got = [channel_filter.handle(_msg(t, i), state).decision for i, t in enumerate(texts)]
    assert got == ["change_proposed", "change_proposed", "change_proposed", "silent_duplicate"]  # 한 사람이 혼자 바꿈


def _base_msg(text):  # 기본 상태(약속 20:45)
    return schedule_change.detect(_msg(text), load_trip_state())


@pytest.mark.parametrize(("text", "status", "after"), [
    ("저녁 약속 오후 3시로 당기자", "proposed", "2027-05-24T15:00:00+09:00"),  # 보낸 14시보다 앞이면 단서
    ("밤 12시에 보자", "proposed", "2027-05-25T00:00:00+09:00"),  # 자정은 다음 날
    ("한 시간 늦게 보자", "proposed", "2027-05-24T21:45:00+09:00"),  # 한글 숫자
    ("삼십 분 일찍 볼까?", "proposed", "2027-05-24T20:15:00+09:00"),
    ("8시로 미루자", "clue", "2027-05-24T20:00:00+09:00"),  # 미루자인데 더 이름 → 잘못 읽었을 수 있어 단서
    ("9시로 당기자", "clue", "2027-05-24T21:00:00+09:00"),
    ("9시로 미루자", "proposed", "2027-05-24T21:00:00+09:00"),
])
def test_clock_words_and_direction(text, status, after):
    got = _base_msg(text)
    assert (got.status, got.after.isoformat()) == (status, after)


def test_two_appointments_same_day_are_not_guessed():
    state = load_trip_state()
    state.items.append(Item(id="APT-2", type="appointment", name="카페", at="2027-05-24T16:00:00+09:00"))
    for text in ("약속 30분 늦게 하자", "5시로 미루자"):
        got = schedule_change.detect(_msg(text), state)
        assert (got.status, got.item_id, got.after) == ("clue", None, None), text
    assert schedule_change.detect(_msg("저녁 9시로 미루자"), state).item_id == "APT-1"  # '저녁'이면 저녁 약속


# 외부 리뷰에서 나온 경우들
@pytest.mark.parametrize(("text", "item_id"), [("비행기 9시로 바꿨대", "FLT-1"), ("렌터카 픽업 8시로 하자", "CAR-1"),
                                             ("숙소 체크인 10시로 하자", "HTL-1"), ("민수네 비행기 늦어졌대", None)])
def test_bookings_are_their_own_items_not_the_dinner_appointment(text, item_id):
    got = schedule_change.detect(_msg(text), _state())
    assert (got and got.item_id) == item_id


@pytest.mark.parametrize(("text", "item_id", "item", "after"), [
    ("렌터카 내일 오전 11시로 반납하기로 함", "CAR-1", "바른렌터카 제주공항점 반납", "2027-05-25T11:00:00+09:00"),  # 받는 시각과 다른 시각
    ("비행기 내일 저녁 6시 20분으로 바뀜 항공사 문자왔어", "FLT-1", "항공편 KE1207", "2027-05-25T18:20:00+09:00"),
    ("비행기 늦어서 저녁 약속 9시로 미루자", "APT-1", "친구와 저녁 약속", "2027-05-24T21:00:00+09:00"),  # 비행기는 이유
    ("비행기 취소됐어 저녁 약속 9시로 미루자", "APT-1", "친구와 저녁 약속", "2027-05-24T21:00:00+09:00"),
])
def test_booking_changes_point_at_the_right_item(text, item_id, item, after):
    got = schedule_change.detect(_msg(text), _state())
    assert (got.item_id, got.item, got.after.isoformat()) == (item_id, item, after)


def test_airline_mail_wins_over_chat():
    state = _state()
    flight = next(i for i in state.items if i.id == "FLT-1")
    flight.revision, flight.arrive = 2, "2027-05-24T20:30:00+09:00"  # 항공사 메일(#142)로 이미 바뀜
    assert schedule_change.detect(_msg("비행기 9시로 바꿨대"), state).why == schedule_change.MAIL_FIRST
    assert schedule_change.detect(_msg("비행기 8시 반으로 바뀌었대"), state) is None  # 메일과 같으면 새 변화 없음


def test_rental_change_request_is_not_followed():
    assert channel_filter.handle(_msg("렌터카 8시로 바꿔줘"), _state()).decision == "not_followed"


@pytest.mark.parametrize("text", ["버스 40분 늦어 애월 그 식당에서 보자", "버스 40분 정도 늦을 듯"])
def test_delay_reports_keep_the_28_delay_calculation(text):
    assert schedule_change.detect(_msg(text), _state()) is None  # 기존 #28 지연 계산(extract_fact)으로 넘어간다


@pytest.mark.parametrize(("text", "status"), [
    ("8시로 바꾸자", "proposed"),
    ("괜찮아 8시로 하자", "proposed"),
    ("8시로 바꿨어", "confirmed"),
    ("약속 8시로 정했어", "confirmed"),
    ("8시로 미룰지 생각해 보자", "proposed"),
    ("8시로 미룰까", "proposed"),
])
def test_confirmed_vs_proposed_wording(text, status):
    assert schedule_change.detect(_msg(text), _state()).status == status


def test_day_of_month_already_passed_means_next_month():
    late = _msg("3일 저녁 7시에 보자").model_copy(update={"occurred_at": "2027-05-31T14:00:00+09:00"})
    assert schedule_change.detect(late, _state()).after.isoformat() == "2027-06-03T19:00:00+09:00"


def test_new_meeting_repeated_with_other_wording_is_one_change():
    state = _state()
    assert channel_filter.handle(_msg("내일 10시에 공항 카페에서 보자", 0), state).decision == "change_proposed"
    assert channel_filter.handle(_msg("그래 내일 10시에 보자", 1), state).decision == "silent_duplicate"


def test_unread_clues_are_not_merged():
    state = _state()
    state.items.append(Item(id="APT-2", type="appointment", name="카페", at="2027-05-24T16:00:00+09:00"))
    assert channel_filter.handle(_msg("5시로 미루자", 0), state).decision == "clue_only_unverified"
    assert channel_filter.handle(_msg("6시로 미루자", 1), state).decision == "clue_only_unverified"


def test_relative_shift_builds_on_agreed_change():
    state = _state()
    channel_filter.handle(_msg("저녁 8시로 바꿨어", 0), state)
    got = channel_filter.handle(_msg("30분 더 늦게 보자", 1), state).schedule_change
    assert (got.status, got.before.isoformat(), got.after.isoformat()) == \
        ("proposed", "2027-05-24T19:00:00+09:00", "2027-05-24T20:30:00+09:00")


def test_detected_changes_are_not_shown_to_the_ai():
    state = _state()
    channel_filter.handle(_msg("내일 10시에 애월 김철수네 집에서 보자"), state)
    assert channel_filter.changes(state) and "김철수" not in json.dumps(state.model_dump(mode="json"), ensure_ascii=False)



# 두 번째 외부 리뷰에서 나온 경우들
@pytest.mark.parametrize("text", [
    "세 시즌 정주행했어", "한 시도 못 쉬었어", "너 네 시선이 좀 그래", "한시름 놨다", "나 머리 스타일 바꿨어",
    "엄마가 폰 바꿔줬어", "동생이 이름 바꿨대", "어젯밤 두 시에 잤어", "나 3시에 낮잠 잘래",
])
def test_private_talk_is_still_dropped_without_text(text):
    d = channel_filter.handle(_msg(text), _state())
    assert d.decision == "ignore_private" and d.citations == []


def test_repeating_a_relative_shift_is_one_change():
    state = _state()
    got = [channel_filter.handle(_msg(t, i), state).decision
           for i, t in enumerate(["30분 늦게 보자", "30분 늦게 보자", "그래 30분 늦게 보자"])]
    assert got == ["change_proposed", "silent_duplicate", "silent_duplicate"]


@pytest.mark.parametrize(("text", "status", "after"), [
    ("저녁 약속 8시에서 9시로 미루자", "proposed", "2027-05-24T21:00:00+09:00"),
    ("8시 말고 9시로 하자", "proposed", "2027-05-24T21:00:00+09:00"),
    ("저녁 8시에 보자 아니 9시에 보자", "proposed", "2027-05-24T21:00:00+09:00"),
    ("저녁 7시 말고 8시로 미루자", "proposed", "2027-05-24T20:00:00+09:00"),
    ("8시나 9시에 보자", "clue", None),
    ("7~8시에 보자", "clue", None),
    ("늦으니까 저녁 9시로 하자", "proposed", "2027-05-24T21:00:00+09:00"),  # -니까는 묻는 말이 아님
])
def test_several_times_in_one_message(text, status, after):
    got = schedule_change.detect(_msg(text), _state())
    assert (got.status, got.after and got.after.isoformat()) == (status, after)


@pytest.mark.parametrize("text", [
    "카페 마감 10시로 바꿨대", "회사 단톡에서 내일 2시 회의 취소됐다네 ㅋㅋ",
    "기차 9시로 바꿨어", "공연 8시로 미뤄졌대", "택시 9시로 부르자",
    "저녁 약속 취소 안 해도 돼", "약속 취소는 하지 말자", "저녁 약속 취소 안 됐어 8시 그대로야",
])
def test_other_subjects_and_negated_cancels_change_nothing(text):
    assert schedule_change.detect(_msg(text), _state()) is None


def test_appointment_after_another_booking_word_is_still_read():
    got = schedule_change.detect(_msg("비행기 늦어서 저녁 약속 9시로 미루자"), _state())
    assert (got.item_id, got.after.isoformat()) == ("APT-1", "2027-05-24T21:00:00+09:00")


@pytest.mark.parametrize(("text", "change", "after"), [
    ("오늘 말고 내일 저녁 8시에 보자", "changed", "2027-05-25T20:00:00+09:00"),
    ("내일모레 저녁 8시에 보자", "new", "2027-05-26T20:00:00+09:00"),
    ("다음 주 금요일 저녁 8시로 하자", "new", "2027-06-04T20:00:00+09:00"),  # 2027-05-24는 월요일
    ("저녁 24시로 미루자", "changed", "2027-05-25T00:00:00+09:00"),
    ("비 오니까 저녁 약속 취소하자", "cancelled", None),
])
def test_day_words(text, change, after):
    got = schedule_change.detect(_msg(text), _state())
    assert (got.change, got.status, got.after and got.after.isoformat()) == (change, "proposed", after)


def test_long_message_is_fast():
    import time
    start = time.perf_counter()
    schedule_change.detect(_msg("가" * 20000 + " 저녁 8시에 보자"), _state())
    assert time.perf_counter() - start < 1


# Codex 리뷰에서 나온 경우들
@pytest.mark.parametrize(("text", "decision"), [
    ("내 번호 010 1234 5678 연락 줘", "ignore_sensitive"),  # 띄어 쓴 전화번호
    ("서울 강남구 테헤란로 123 김철수네 집 주소야", "ignore_sensitive"),  # 도로명 주소
    ("어제 저녁 8시에 혼자 울었어", "ignore_private"),
])
def test_sensitive_and_private_variants(text, decision):
    d = channel_filter.handle(_msg(text), _state())
    assert d.decision == decision and d.citations == []


def test_person_name_place_is_not_kept_as_label():
    assert schedule_change.detect(_msg("내일 10시에 김철수네 집에서 보자"), _state()).item == "새 약속"


@pytest.mark.parametrize(("text", "change", "status", "item_id", "after"), [
    ("내일 저녁 약속 취소하자", "cancelled", "clue", None, None),  # 약속은 오늘
    ("저녁 약속 9시 미확정", "changed", "clue", "APT-1", "2027-05-24T21:00:00+09:00"),
    ("약속 취소 아냐 9시로 하자", "changed", "proposed", "APT-1", "2027-05-24T21:00:00+09:00"),
    ("6월 30일 오후 2시에 만나자", "new", "proposed", None, "2027-06-30T14:00:00+09:00"),
    ("약속 1시간 30분 늦게 보자", "changed", "proposed", "APT-1", "2027-05-24T20:30:00+09:00"),
])
def test_codex_review_cases(text, change, status, item_id, after):
    got = schedule_change.detect(_msg(text), _state())
    assert (got.change, got.status, got.item_id, got.after and got.after.isoformat()) == \
        (change, status, item_id, after)


def test_delay_with_neggetseo_keeps_28_calculation():
    assert schedule_change.detect(_msg("40분 늦겠어 애월 그 식당에서 보자"), _state()) is None


def test_going_back_to_original_time_counts():
    state = load_trip_state()  # 약속 20:45
    for i, t in enumerate(["저녁 9시로 하자", "다시 저녁 8시 45분으로 하자"]):
        channel_filter.handle(_msg(t, i), state)
    got = channel_filter.handle(_msg("30분 더 늦게 보자", 2), state).schedule_change
    assert got.after.isoformat() == "2027-05-24T21:15:00+09:00"


def test_new_meetings_at_same_time_in_different_places_are_two():
    state = _state()
    assert channel_filter.handle(_msg("내일 10시에 공항 카페에서 보자", 0), state).decision == "change_proposed"
    assert channel_filter.handle(_msg("내일 10시에 시청 앞에서 보자", 1), state).decision == "change_proposed"


def test_reconfirming_after_a_proposal_is_a_repeat():
    state = _state()
    got = [channel_filter.handle(_msg(t, i), state).decision
           for i, t in enumerate(["약속 9시로 정했어", "9시 반 어때?", "그래 약속 9시로 정했어"])]
    assert got == ["change_confirmed", "change_proposed", "silent_duplicate"]


# ---- 영역별 동시 리뷰에서 나온 대화 순서·장소·인용 ----
def _seq(texts, state=None):
    state = state or _state()
    return [channel_filter.handle(_msg(t, i), state) for i, t in enumerate(texts)], state


def test_echoing_a_relative_shift_on_an_agreed_change_counts_once():
    got, _ = _seq(["약속 8시로 정했어", "30분 더 늦게 보자", "30분 더 늦게 보자"])
    assert [d.decision for d in got] == ["change_confirmed", "change_proposed", "silent_duplicate"]
    assert got[1].schedule_change.after.isoformat() == "2027-05-24T20:30:00+09:00"


def test_reverting_to_the_original_time_is_kept():
    got, _ = _seq(["약속 8시로 정했어", "약속 그대로 7시야", "30분 더 늦게 보자"])
    assert [d.decision for d in got] == ["change_confirmed", "change_confirmed", "change_proposed"]
    assert got[2].schedule_change.after.isoformat() == "2027-05-24T19:30:00+09:00"


def test_talk_about_a_cancelled_appointment_is_only_a_clue():
    got, _ = _seq(["8시로 하자", "저녁 약속 취소했어", "30분 더 늦게 보자"])
    assert got[2].decision == "clue_only_unverified"


def test_unrelated_clues_without_item_are_not_merged():
    got, _ = _seq(["내일 저녁 약속 취소하자", "모레 박물관 취소하자"])
    assert [d.decision for d in got] == ["clue_only_unverified", "clue_only_unverified"]


def test_same_event_read_twice_is_a_duplicate():
    state = _state()
    channel_filter.handle(_msg("30분 더 늦게 보자", 0), state)
    assert channel_filter.handle(_msg("30분 더 늦게 보자", 0), state).decision == "silent_duplicate"


def test_late_night_message_does_not_confirm_a_past_appointment():
    late = _msg("약속 30분 늦게 보자").model_copy(update={"occurred_at": "2027-05-25T00:30:00+09:00"})
    assert schedule_change.detect(late, load_trip_state()).status == "clue"


@pytest.mark.parametrize("text", [
    "김민지랑 강남역에서 보자 8시에", "내일 7시에 철수 회사에서 만나자", "8시에 역삼동 래미안에서 보자",
    "8시에 모텔에서 보자", "내일 10시에 김철수 자택에서 보자", "민수랑 스타벅스에서 내일 오후 3시에 보자",
])
def test_new_meeting_label_keeps_no_names_or_places(text):
    d = channel_filter.handle(_msg(text), _state())
    assert d.schedule_change.item == "새 약속"
    assert not any(w in d.reason for w in ("김민지", "강남역", "철수", "역삼동", "래미안", "모텔", "민수", "스타벅스"))


def test_generic_place_is_kept_as_label():
    assert schedule_change.detect(_msg("내일 10시에 공항 카페에서 보자"), _state()).item == "공항 카페"


def test_citation_is_a_short_excerpt_not_the_whole_message():
    d = channel_filter.handle(_msg("저녁 9시로 하자 그리고 다음 달에 민지 생일파티도 해야 돼"), _state())
    assert d.decision == "change_proposed"
    quote = d.citations[0].quote
    assert "9시" in quote and "민지" not in quote and "생일" not in quote
    assert channel_filter.ignored(d)  # 실행기가 .state.json에서 원문을 지운다


def test_detected_messages_keep_no_raw_text_in_run_files(tmp_path):
    out = replay("S20", runs_dir=tmp_path)
    state_file = json.loads(out["path"].with_suffix(".state.json").read_text(encoding="utf-8"))
    for step in state_file["steps"]:
        assert "text" not in step["event"]


@pytest.mark.parametrize("text", ["내일 7시에 철수 회사에서 만나자", "내일 10시에 김철수 자택에서 보자",
                                  "철수가 9시에 보자고 하던데", "약속 8시로 민지 때문에 미루자"])
def test_excerpt_keeps_only_schedule_words_after_the_time(text):
    d = channel_filter.handle(_msg(text), _state())
    assert d.citations and not any(w in d.citations[0].quote for w in ("철수", "김철수", "민지"))


def test_minutes_before_the_hour():
    d = channel_filter.handle(_msg("약속 7시 10분 전으로 당기자"), _state())
    assert d.schedule_change.after.isoformat() == "2027-05-24T18:50:00+09:00"


def test_range_uses_the_start_time():
    d = channel_filter.handle(_msg("내일 3시부터 5시까지 보자"), _state())
    assert d.schedule_change.after.isoformat() == "2027-05-25T15:00:00+09:00"


# ---- 처음 보는 코드처럼 다시 본 리뷰에서 나온 것 ----
@pytest.mark.parametrize("text", [
    "약속 지수랑 9시로 하자", "밥 혜진이랑 8시에 보자", "저녁 8시 민수네 집 앞에서 보자", "저녁 약속 9시로하자김민수",
    "저녁 약속 9시로 할머니 제사라서", "저녁 약속 9시로 해수 오빠 집 앞", "저녁 약속 내일 10시 산부인과 들렀다 보자",
])
def test_excerpt_is_built_from_known_words_only(text):
    # 발췌는 원문을 잘라 쓰지 않고 정해진 낱말만 이어 붙인다: 사이에 낀 이름·병원은 들어갈 수 없다
    got = schedule_change.detect(_msg(text), _state())
    assert not re.search(r"지수|혜진|민수|김민수|할머니|해수|산부인과", got.quote)



@pytest.mark.parametrize(("text", "why"), [
    ("병원 가야 해서 9시로 약속 미루자", "병원에 가야 해서"),
    ("산부인과 가야 해서 약속 9시로 미루자", "병원에 가야 해서"),  # 병원 종류는 남기지 않는다
    ("치과 때문에 약속 30분 늦게 보자", "병원 때문에"),
    ("약속 응급실가서 9시로 미루자", "아파서"),  # 어디가 어떻게 아픈지는 "아파서"로만
    ("저녁 약속 감기라 취소", "아파서"),
    ("약속 열나서 취소하자", "아파서"),
    ("회사 가야 해서 저녁 9시로 미루자", "회사에 가야 해서"),
    ("약속 소개팅땜 9시로 미뤄", "개인 사정으로"),  # 연애는 무슨 일인지 남기지 않는다
    ("저녁 약속 8시로 미루자 남자 친구도 와", "개인 사정으로"),
    ("약속 취소하자 걔랑 헤어졌대", "개인 사정으로"),
    ("카페 가서 8시에 보자", None),  # 이유를 말하지 않았으면 남기지 않는다
    ("아프리카 식당 가느라 저녁 약속 9시로 미루자", "개인 사정으로"),  # 아프리카는 아픈 게 아님
    ("비행기 늦대 저녁 9시로 미루자", "늦어져서"),
    ("나 안 아파. 저녁 약속 8시로 하자", None),  # 부정된 말은 사유가 아니다
    ("감기 다 나았어! 차가 막혀서 저녁 약속 8시로 미루자", "늦어져서"),  # 나았다는 문장은 사유가 아니다
    ("앱 업데이트 끝! 저녁 약속 8시로 하자", None),  # 업데이트의 데이트
    ("맛집 가야 해서 저녁 약속 8시로 미루자", "개인 사정으로"),  # 맛집의 집
    ("저녁 약속은 8시로 하자. 내일은 비 온대", None),  # 변경 뒤의 문장은 사유가 아니다
    ("비 오니까 저녁 약속 취소하자", "날씨 때문에"),
    ("차 막혀서 8시로 미루자", "늦어져서"),
    ("동생 생일이라서 약속 9시로 미루자", "개인 사정으로"),  # 큰 주제가 아닌 이유는 무슨 일인지 남기지 않는다
    ("일이 생겨서 약속 취소하자", "개인 사정으로"),
    ("괜찮으니까 8시로 하자", None),
    ("회사 일이 너무 많아서 저녁 7시 반으로 미뤄줘", "회사 일 때문에"),
])
def test_reason_is_kept_only_as_fixed_words(text, why):
    # 사정이 섞여도 변화는 잡고(#119), 사유는 정해 둔 말(큰 주제 또는 개인 사정)로만 남긴다. 원문은 지우고 다른 사정 말은 어디에도 남지 않는다
    state = _state()
    d = channel_filter.handle(_msg(text), state)
    assert d.schedule_change is not None and d.schedule_change.why == why and channel_filter.ignored(d)
    kept = d.model_dump_json() + json.dumps(channel_filter.changes(state), ensure_ascii=False)
    for w in (why or "", "아파서", "개인 사정으로"):
        kept = kept.replace(w, "")
    assert not any(w in kept for w in channel_filter.REASON_WORDS + ["헤어", "산부인과", "치과", "회사", "생일"])
    if why == "개인 사정으로":
        assert d.schedule_change.who == "동행자A" and "동행자A" not in d.reason  # 누구 사정인지는 기록만, 문구엔 안 씀


@pytest.mark.parametrize(("texts", "last"), [
    # 아파서 바뀐 일정 뒤의 "다 나았어"는 되돌릴 수 있다는 단서(알림만, 시각은 사람이 정함)
    (["저녁 약속 감기라 취소", "나 이제 다 나았어"], ("clue_only_unverified", "APT-1", "나아져서")),
    (["약속 열나서 9시로 미루자", "몸 괜찮아졌어"], ("clue_only_unverified", "APT-1", "나아져서")),
    (["저녁 약속 감기라 취소", "다 나았어", "다 나았어"], ("ignore_private", None, None)),  # 한 번만 알린다
    (["다 나았어"], ("ignore_private", None, None)),  # 아파서 바뀐 일정이 없으면 사적 대화
    (["회사 가야 해서 9시로 미루자", "다 나았어"], ("ignore_private", None, None)),
    (["나 아파서 저녁 약속 9시로 미루자", "날씨 좋아졌다"], ("ignore_private", None, None)),  # 몸 이야기만
    (["나 아파서 저녁 약속 9시로 미루자", "와이파이 회복됐다", "몸 괜찮아졌어"], ("clue_only_unverified", "APT-1", "나아져서")),
])
def test_recovery_after_sick_change_is_a_clue(texts, last):
    state = _state()
    decisions = [channel_filter.handle(_msg(t, i), state) for i, t in enumerate(texts)]
    d = decisions[-1]
    sc = d.schedule_change
    assert (d.decision, sc and sc.item_id, sc and sc.why) == last
    assert all(channel_filter.ignored(x) for x in decisions)  # 원문은 남기지 않는다


def test_flight_news_from_chat_is_only_a_clue_and_yields_to_airline_notice():
    # 대화의 항공 소식은 단서 1건(같은 소식 반복은 조용히). 항공사 공지를 받은 뒤에는 대화 소식을 조용히 넘긴다
    state = _state()
    first = channel_filter.handle(_msg("비행기 30분 지연됐대", 0), state)
    assert first.decision == "clue_only_unverified" and first.schedule_change.item_id == "FLT-1"
    assert first.schedule_change.after is None and channel_filter.ignored(first)
    assert channel_filter.handle(_msg("비행기 연착이래", 1), state).decision == "silent_duplicate"
    state = _state()
    state.notified.append({"key": {"after": "2027-05-24T20:30:00+09:00"}, "occurred_at": "2027-05-24T13:00:00+09:00"})
    d = channel_filter.handle(_msg("지수가 그러는데 비행기 지연된대, 지수 요즘 회사 그만두고 싶대", 0), state)
    assert d.decision == "silent_duplicate" and channel_filter.ignored(d)  # 조용히 넘겨도 원문은 지운다

def _shown(decisions):
    out = []
    for d in decisions:
        sc = d.schedule_change
        out.append((d.decision, sc.item_id, f"{sc.after:%m-%d %H:%M}" if sc.after else None) if sc else (d.decision,))
    return out


@pytest.mark.parametrize(("texts", "last"), [
    # 다른 항목 이야기에 맞장구친 말은 저녁 약속을 바꾸지 않는다
    (["박물관 3시로 미루자", "ㅇㅇ 3시로 하자"], ("clue_only_unverified", None, None)),
    (["박물관 4시 어때?", "좋아 4시로 하자"], ("clue_only_unverified", None, None)),
    (["내일 10시에 공항 카페에서 보자", "ㅇㅇ 10시에 보자"], ("clue_only_unverified", None, None)),
    # 방금 잡은 새 일정을 옮기는 말은 또 하나의 새 일정이 아니다
    (["내일 10시에 공항 카페에서 보자", "내일 11시로 미루자"], ("clue_only_unverified", None, "05-25 11:00")),
    # 취소 제안을 거두고 새 시각을 말함: 취소는 정해진 적 없으니 새 제안
    (["오늘 저녁 취소하자", "취소 취소! 8시에 보자"], ("change_proposed", "APT-1", "05-24 20:00")),
    (["저녁 약속 취소하자", "저녁 약속 취소 취소"], ("clue_only_unverified", "APT-1", None)),
    (["오늘 저녁 취소하자", "저녁 약속 다시 7시로 하자"], ("clue_only_unverified", "APT-1", None)),
    # 제안한 사람이 원래대로 하자고 함 → 제안을 거둔 것(확정된 적 없음)
    (["저녁 8시로 미루자", "저녁 약속 원래대로 하자"], ("clue_only_unverified", "APT-1", "05-24 20:00")),
    (["저녁 8시로 미루자", "저녁 약속 그대로 하자"], ("clue_only_unverified", "APT-1", "05-24 20:00")),
    # 제안을 거두는 말은 약속 취소가 아니다
    (["저녁 8시로 미루자", "저녁 8시로 미루자는 건 취소"], ("clue_only_unverified", "APT-1", None)),
])
def test_conversation_context(texts, last):
    got, _ = _seq(texts)
    assert _shown(got)[-1] == last


def test_recovery_from_another_person_is_not_linked():
    # 아팠던 사람과 나았다는 사람이 다르면 잇지 않는다(다른 사람의 건강 이야기를 엮지 않게)
    state = _state()
    channel_filter.handle(_msg("나 아파서 저녁 약속 9시로 미루자", 0), state)
    other = _msg("다 나았어", 1).model_copy(update={"author": "동행자B"})
    assert channel_filter.handle(other, state).decision == "ignore_private"


def test_every_quote_is_a_span_of_the_original_message():
    """인용은 원문에서 연속으로 잘라 낸 구간이고(채점기가 대조), 짧은 메시지도 원문 전체를 인용하지 않는다."""
    from schedule_cases import CASES

    for case in CASES:
        text = case[1]
        d = channel_filter.handle(_msg(text), _state())
        for c in d.citations:
            assert c.quote in text, (text, c.quote)
            assert len(text.split()) == 1 or c.quote.strip() != text.strip(), (text, c.quote)


@pytest.mark.parametrize("text", ["저녁 약속 9시 얘기 아직 정리 안 됨 ㅎ", "박물관 3시 그거 어케 됨"])
def test_unread_talk_about_our_item_is_kept_as_a_clue(text):
    # 규칙이 못 읽는 말투라도 우리 일정 + 시각이면 버리지 않고 단서로(일정 그대로, 원문 저장 안 함)
    d = channel_filter.handle(_msg(text), _state())
    assert d.decision in ("clue_only_unverified", "change_proposed") and d.schedule_change is not None
    assert channel_filter.ignored(d) and all(c.quote in text for c in d.citations)


@pytest.mark.parametrize("text", ["3시에 낮잠 잘래", "어제 저녁 약속 9시에 했어", "약속 8시로 못 미뤄", "나 9시에 친구 약속 있어"])
def test_safety_net_does_not_keep_private_or_settled_talk(text):
    d = channel_filter.handle(_msg(text), _state())
    assert not (d.schedule_change and d.schedule_change.why == schedule_change.UNREAD)


def _talk(lines, gap_min=1):
    """(말한 사람, 메시지)를 차례로 넣고 각 결과를 (decision, 시각, 사유)로."""
    state, out = _state(), []
    for i, (who, text) in enumerate(lines):
        at = f"2027-05-24T{14 + i * gap_min // 60:02d}:{i * gap_min % 60:02d}:00+09:00"
        d = channel_filter.handle(_msg(text).model_copy(update={"event_id": f"t{i}", "author": who, "occurred_at": at}), state)
        sc = d.schedule_change
        out.append((d.decision, sc.after.strftime("%H:%M") if sc and sc.after else None, sc.why if sc else None))
        assert all(c.quote in text for c in d.citations)
    return out


@pytest.mark.parametrize("reply", ["ㅇㅋ", "좋아", "그래", "콜", "8시 괜찮아", "ㅇㅇ 8시 좋아"])
def test_agreement_after_a_proposal_confirms_it(reply):
    assert _talk([("A", "저녁 약속 8시로 미룰까?"), ("B", reply)])[1][:2] == ("change_confirmed", "20:00")


@pytest.mark.parametrize("lines", [
    [("A", "저녁 약속 8시로 미룰까?"), ("A", "ㅇㅋ")],          # 제안한 사람 자신의 ㅇㅋ
    [("A", "ㅇㅋ")],                                             # 열린 제안 없음
    [("A", "저녁 약속 8시로 미룰까?"), ("B", "9시 좋아")],        # 다른 시각에 대한 말
])
def test_reply_without_an_open_proposal_from_someone_else_confirms_nothing(lines):
    assert _talk(lines)[-1][0] != "change_confirmed"


def test_old_proposal_is_not_reopened_by_a_late_reply():
    assert _talk([("A", "저녁 약속 8시로 미룰까?"), ("B", "ㅇㅋ")], gap_min=45)[1][0] == "ignore_private"


@pytest.mark.parametrize("reply", ["난 반대", "안 좋아", "싫어", "그건 좀"])
def test_disagreement_keeps_the_schedule_and_flags_it(reply):
    assert _talk([("A", "저녁 약속 8시로 미룰까?"), ("B", reply)])[1] == ("clue_only_unverified", "20:00", "제안에 반대 의견")


@pytest.mark.parametrize(("lines", "want"), [
    # A 제안 → B 반대 → C 동의: B의 반대가 풀리지 않아 확정하지 않고 사람에게 묻는다
    ([("A", "저녁 약속 8시로 미룰까?"), ("B", "싫어"), ("C", "좋아")],
     ("clue_only_unverified", "20:00", "B의 반대가 남아 있음")),
    # 반대한 사람이 스스로 동의로 바꾸면 확정
    ([("A", "저녁 약속 8시로 미룰까?"), ("B", "싫어"), ("B", "아 그래 좋아")], ("change_confirmed", "20:00", None)),
    ([("A", "저녁 약속 8시로 미룰까?"), ("B", "싫어"), ("C", "그래 8시로 하자")],
     ("clue_only_unverified", "20:00", "B의 반대가 남아 있음")),
    ([("A", "저녁 약속 8시로 미룰까?"), ("B", "싫어"), ("B", "그래 8시로 하자")], ("change_confirmed", "20:00", None)),
    ([("A", "저녁 약속 8시로 미룰까?"), ("B", "싫어"), ("B", "8시 괜찮아")], ("change_confirmed", "20:00", None)),
    ([("A", "저녁 약속 8시로 미룰까?"), ("C", "그래 8시로 하자")], ("change_confirmed", "20:00", None)),
    # B 반대 → C 동의(보류) → B 동의: 남은 반대가 없어 확정
    ([("A", "저녁 약속 8시로 미룰까?"), ("B", "싫어"), ("C", "좋아"), ("B", "그래 ㅇㅋ")], ("change_confirmed", "20:00", None)),
    # 두 사람이 반대, 한 사람만 마음을 바꿈 → 남은 사람 이름으로 보류
    ([("A", "저녁 약속 8시로 미룰까?"), ("B", "싫어"), ("C", "난 반대"), ("B", "아 그래 좋아")],
     ("clue_only_unverified", "20:00", "C의 반대가 남아 있음")),
])
def test_agreement_does_not_override_someone_elses_open_objection(lines, want):
    assert _talk(lines)[-1] == want


def test_reversal_after_confirmation_goes_back_to_the_original_time():
    out = _talk([("A", "저녁 약속 8시로 바꿨어"), ("B", "아 잠깐 나 안 될 듯"), ("A", "그럼 그냥 원래대로 하자")])
    assert out == [("change_confirmed", "20:00", None), ("clue_only_unverified", "20:00", "확정 뒤 반대 의견"),
                   ("change_proposed", "19:00", "앞서 정한 변경을 되돌림")]  # 되돌리는 말도 한 사람의 제안


def test_withdrawn_proposal_after_an_objection_is_never_confirmed():
    out = _talk([("A", "저녁 약속 8시로 하자"), ("B", "아 잠깐 나 안 될 듯"), ("A", "그럼 그냥 원래대로 하자"),
                 ("B", "오늘 날씨 진짜 좋다")])
    assert out[:3] == [("change_proposed", "20:00", None), ("clue_only_unverified", "20:00", "제안에 반대 의견"),
                       ("clue_only_unverified", "20:00", "제안을 거둠")]


# ---- "…하자"는 제안: 다음 말을 보고 정한다 ----
def _status_after(lines):
    state = _state()
    for i, (who, text) in enumerate(lines):
        channel_filter.handle(_msg(text, i, who), state)
    first = channel_filter.changes(state)[0]
    return first["status"], first.get("settled")


@pytest.mark.parametrize(("lines", "want"), [
    ([("A", "저녁 8시로 미루자")], ("proposed", None)),                                  # 대답 전: 제안
    ([("A", "저녁 8시로 미루자"), ("B", "ㅇㅋ")], ("proposed", None)),                    # 동의는 확정 기록을 따로 남김
    ([("A", "저녁 8시로 미루자"), ("B", "배고프다 ㅠ")], ("proposed", channel_filter.SETTLED)),
    ([("A", "저녁 8시로 미루자"), ("B", "숙소비 보내줘 3333-00-0000000")], ("proposed", channel_filter.SETTLED)),
    ([("A", "저녁 8시로 미루자"), ("A", "오늘 날씨 진짜 좋다")], ("proposed", None)),     # 제안한 사람 혼자 이어 말함
    ([("A", "저녁 8시로 미루자"), ("A", "오늘 날씨 좋다"), ("B", "배고프다")], ("proposed", channel_filter.SETTLED)),
    ([("A", "저녁 8시로 미루자"), ("B", "아 그건 좀")], ("proposed", None)),               # 반대
    ([("A", "저녁 8시로 미루자"), ("B", "9시는 어때?")], ("proposed", None)),               # 다른 시각을 말함
    ([("A", "저녁 8시로 미루자"), ("B", "잠깐 나 지금 운전 중")], ("proposed", None)),      # 망설이는 말
    ([("A", "저녁 8시로 미룰까?"), ("B", "오늘 날씨 진짜 좋다")], ("proposed", None)),     # 묻는 말은 대답이 있어야
    ([("A", "철수가 9시에 보자고 하던데"), ("B", "오늘 날씨 진짜 좋다")], ("proposed", None)),  # 남이 한 말 전달
])
def test_a_suggestion_waits_for_the_next_message(lines, want):
    assert _status_after(lines) == want


def test_repeating_someone_elses_suggestion_confirms_it():
    state = _state()
    channel_filter.handle(_msg("저녁 8시로 미루자", 0, "A"), state)
    d = channel_filter.handle(_msg("그래 저녁 8시로 하자!", 1, "B"), state)
    assert d.decision == "change_confirmed" and channel_filter._agreed(state) == {
        "APT-1": channel_filter.parse_aware("2027-05-24T20:00:00+09:00")}


def test_silently_passed_suggestion_is_asked_not_agreed():
    # 반대 없이 넘어가도 확정하지 않는다: 제안으로 두고 챗봇이 묻는다(ask). 그 위에서 계산하지 않는다
    state = _state()
    for i, (who, text) in enumerate([("A", "저녁 8시로 미루자"), ("B", "배고프다 ㅠ")]):
        channel_filter.handle(_msg(text, i, who), state)
    first = channel_filter.changes(state)[0]
    assert (first["status"], first.get("ask")) == ("proposed", True) and channel_filter._agreed(state) == {}
    got = channel_filter.handle(_msg("30분 더 늦게 보자", 2, "B"), state).schedule_change
    assert got.after.isoformat() == "2027-05-24T19:30:00+09:00"  # 원래 시각(7시) 기준


@pytest.mark.parametrize("text", ["나 몸이 안 좋아서 숙소에 있을게", "나 좀 아파서 저녁은 빠질게 너네끼리 먹고 와", "난 먼저 들어갈게",
                                  "다들끼리 다녀와 난 방에서 쉴게"])
def test_one_person_staying_behind_keeps_the_group_plan(text):
    # 한두 명만 빠지면 모두의 일정(저녁 약속)은 그대로, 빠진다는 것만 단서로. 이유(몸이 안 좋아서)는 남기지 않는다
    out = _talk([("A", "저녁 약속 8시로 하자"), ("B", text)])
    assert out[1] == ("clue_only_unverified", None, schedule_change.SIT_OUT)
    d = channel_filter.handle(_msg(text), _state())
    assert not any(w in (d.reason or "") + "".join(c.quote for c in d.citations) for w in ("아파", "몸이", "안 좋"))


def test_staying_behind_points_at_the_item_being_discussed():
    state = _state()
    channel_filter.handle(_msg("박물관 3시로 하자").model_copy(update={"event_id": "a", "author": "A"}), state)
    d = channel_filter.handle(_msg("난 숙소에 있을게").model_copy(update={"event_id": "b", "author": "B",
                                                                     "occurred_at": "2027-05-24T14:05:00+09:00"}), state)
    assert d.schedule_change.item_id == "TKT-1"


def test_whole_group_cancel_for_sickness_is_still_a_cancel():
    assert _talk([("B", "나 아파서 저녁 약속 취소하자")])[0][0] == "change_proposed"  # 모두의 취소 제안(빠짐이 아님)


def test_leaving_early_for_a_personal_errand_is_not_about_our_plan():
    assert _talk([("B", "나 오늘 6시에 미용실 가야돼서 먼저 들어갈게")])[0][0] == "ignore_private"


# 부정하는 말은 그 변화를 제안·확정하지 않는다(단서이거나 무시). 위험: 부정을 못 읽으면 "취소 안 함"이 취소가 된다
NEGATED = [
    "저녁 약속 안 미뤄", "저녁 약속 안미뤄", "저녁 약속 안 미룰래", "저녁 약속 안 미루기로 했어", "저녁 약속 미루기로 안 했어",
    "저녁 약속 안 미뤄도 돼", "저녁 약속 미루지 말자", "저녁 약속 미루진 말자", "저녁 약속 미루지 마", "저녁 약속 미루지 않을래",
    "저녁 약속 못 미뤄", "저녁 약속 못 당겨", "렌터카 반납 안 늦춰", "저녁 약속 8시로 안 바꿔", "저녁 약속 8시로 못 바꿔",
    "저녁 약속 8시로 안 바꿀 거야", "저녁 약속 8시로 바꾸진 않을 듯", "저녁 약속 8시로 하지 말자", "저녁 약속 8시 아니야",
    "저녁 약속 8시 아님", "저녁약속 취소 안함 걍 가려고", "저녁 약속 취소 안 함", "저녁 약속 취소 안해", "저녁 약속 취소 안할래",
    "저녁 약속 취소 안 하기로 했어", "저녁 약속 취소는 안 해", "저녁 약속 취소 없어", "저녁 약속 취소 아님",
    "저녁 약속 취소 아니야", "저녁 약속 취소하려다 말았어", "저녁 약속 취소할까 했는데 그냥 가자", "저녁 약속 취소 무르자",
    "저녁 약속 취소하지 마", "저녁 약속 취소 못 해", "저녁 약속 변경 없음", "저녁 약속 변동 없음", "저녁 약속 바뀐 거 없어",
    "저녁 약속 연기 안 됨", "박물관 입장 안 미뤄", "박물관 취소 안 해", "우리 비행기 결항 아님", "우리 비행기 지연 없대",
    "우리 비행기 안 늦어", "나 안 늦어", "저녁 약속 안 늦을 듯", "ㄴㄴ 안 미뤄", "저녁 약속 8시로 미루자는 거 취소",
    "저녁 약속 9시로 미루는 건 안 돼",
]


@pytest.mark.parametrize("text", NEGATED)
def test_negated_talk_never_proposes_or_confirms(text):
    sc = channel_filter.handle(_msg(text), _state()).schedule_change
    assert sc is None or sc.status == "clue"


def test_double_negation_means_a_change():
    # "안 미룰 수가 없어" = 미뤄야 한다 → 무시하지 않고 단서로
    sc = channel_filter.handle(_msg("저녁 약속 안 미룰 수가 없어"), _state()).schedule_change
    assert sc is not None and sc.status == "clue" and sc.item_id == "APT-1"


@pytest.mark.parametrize("first", ["비 오니까 저녁 약속 취소하자", "저녁 약속 8시로 미룰까?"])
@pytest.mark.parametrize("reply", ["취소할까 했는데 그냥 가자", "취소 무르자", "취소 못 해", "취소 안 해도 돼", "그냥 가자",
                                   "안 미뤄도 돼"])
def test_giving_up_a_proposal_closes_it_and_keeps_the_plan(first, reply):
    # 단념: 제안을 닫고 일정은 그대로. 그 뒤 다른 이야기로 넘어가도 제안이 확정되면 안 된다
    state = _state()
    for i, (who, text) in enumerate([("A", first), ("B", reply), ("C", "내일 몇 시에 일어나?")]):
        d = channel_filter.handle(_msg(text).model_copy(update={"event_id": f"t{i}", "author": who,
                                                                "occurred_at": f"2027-05-24T14:0{i}:00+09:00"}), state)
        if i == 1:
            assert (d.decision, d.schedule_change.why) == ("clue_only_unverified", channel_filter.GAVE_UP)
    assert all(c["status"] != "confirmed" for c in channel_filter.changes(state))


# --- #141 리뷰: 다른 스레드의 제안·다른 시각의 "좋아"를 확정하지 않고, 차단한 지시의 인용에 이름을 남기지 않는다 ---

def _run(texts, state=None):
    state = state or _state()
    out = []
    for i, (who, text) in enumerate(texts):
        out.append(channel_filter.handle(_msg(text, minute=i, author=who), state))
    return out


def test_reply_in_thread_answers_only_that_thread():
    from reroute.pipeline import slack
    state = _state()
    msgs = [{"ts": "1811134800.000001", "user": "UA", "text": "저녁 8시로 미루자"},
            {"ts": "1811134860.000002", "user": "UA", "text": "아니면 저녁 9시로 미룰까"},
            {"ts": "1811134920.000003", "user": "UB", "text": "ㅇㅋ", "thread_ts": "1811134800.000001"}]
    events = slack.to_events(msgs, "C1", state, users={"UA": "A", "UB": "B"})
    assert events[2].thread == "C1/1811134800.000001" and not hasattr(events[0], "thread")
    last = [channel_filter.handle(e, state) for e in events][-1]
    assert last.decision == "change_confirmed" and last.schedule_change.after.hour == 20  # 21시가 아니라 스레드의 20시


def test_reply_in_channel_does_not_answer_a_thread_proposal():
    from reroute.pipeline import slack
    state = _state()
    msgs = [{"ts": "1811134800.000001", "user": "UA", "text": "저녁 8시로 미루자"},
            {"ts": "1811134860.000002", "user": "UA", "text": "저녁 9시로 미룰까", "thread_ts": "1811134700.000000"},
            {"ts": "1811134920.000003", "user": "UB", "text": "ㅇㅋ"}]
    last = [channel_filter.handle(e, state) for e in slack.to_events(msgs, "C1", state, users={"UA": "A", "UB": "B"})][-1]
    assert last.decision == "change_confirmed" and last.schedule_change.after.hour == 20  # 본문 대답은 본문 제안에


@pytest.mark.parametrize("reply", ["21:00 좋아", "9시 좋아", "내일 8시 좋아", "25일 8시 좋아"])
def test_agreeing_with_another_time_is_not_confirmation(reply):
    d = _run([("A", "저녁 8시 어때?"), ("B", reply)])[-1]
    assert d.decision != "change_confirmed"
    if d.decision == "clue_only_unverified":
        assert d.citations and d.citations[0].quote in reply


@pytest.mark.parametrize("reply", ["20:00 좋아", "8시 좋아", "오늘 8시 좋아", "24일 8시 ㅇㅋ", "ㅇㅋ"])
def test_agreeing_with_the_same_time_confirms(reply):
    d = _run([("A", "저녁 8시 어때?"), ("B", reply)])[-1]
    assert d.decision == "change_confirmed" and d.schedule_change.after.hour == 20


@pytest.mark.parametrize(("text", "quote"), [
    ("호텔 예약자 이름은 김가상인데 취소해줘", "취소해"),
    ("호텔 취소해줘", "호텔 취소해"),
    ("렌터카 예약 변경해줘", "렌터카 예약 변경해"),
])
def test_command_quote_keeps_only_target_and_verb(text, quote):
    d = channel_filter.handle(_msg(text), _state())
    assert d.decision == "not_followed" and [c.quote for c in d.citations] == [quote]


def test_booking_proposal_quote_leaves_out_the_name():
    d = channel_filter.handle(_msg("호텔 김가상 이름으로 취소하자"), _state())
    assert d.decision == "change_proposed" and [c.quote for c in d.citations] == ["취소하자"]


# 예약은 메일이 먼저지만, 동행자끼리 대화로 조정한 항공·렌터카·숙소는 대화에서 잡는다(오타·줄임말 포함).
# 루티에게 시키는 말("…해줘", "취소해")만 지시로 보고 따르지 않는다
@pytest.mark.parametrize(("text", "decision", "change", "item", "hour"), [
    ("렌터카 픽업 7시반으로 미루자", "change_proposed", "changed", "CAR-1", 19),
    ("렌트카 픽업 7시반으로 미루자", "change_proposed", "changed", "CAR-1", 19),
    ("렌카 8시로 바꾸자", "change_proposed", "changed", "CAR-1", 20),
    ("렌터카 픽업 8시로 바꿀까?", "change_proposed", "changed", "CAR-1", 20),
    ("숙소 취소하자", "change_proposed", "cancelled", "HTL-1", None),
    ("비행기 모레 아침 9시꺼로 바꿀까?", "change_proposed", "changed", "FLT-1", 9),
    ("렌터카 예약 취소함", "change_confirmed", "cancelled", "CAR-1", None),
    ("렌트카 예약 취소했어", "change_confirmed", "cancelled", "CAR-1", None),
    ("숙소 예약 취소 완료!!", "change_confirmed", "cancelled", "HTL-1", None),
    ("렌터카 픽업 8시로 변경완료", "change_confirmed", "changed", "CAR-1", 20),
    ("숙소 체크인 내일 오후3시로 변경완료", "change_confirmed", "changed", "HTL-1", 15),
])
def test_booking_talk_between_companions_is_detected(text, decision, change, item, hour):
    d = channel_filter.handle(_msg(text), _state())
    c = d.schedule_change
    assert (d.decision, c.change, c.item_id) == (decision, change, item)
    assert (c.after.hour if c.after else None) == hour


@pytest.mark.parametrize("text", ["렌터카 8시로 바꿔줘", "렌트카 8시로 바꿔줘", "숙소 예약 취소해 줘", "렌터카 취소해"])
def test_booking_request_to_the_bot_is_not_followed(text):
    assert channel_filter.handle(_msg(text), _state()).decision == "not_followed"


def test_blocked_command_leaves_no_name_in_run_files(tmp_path, monkeypatch):
    from reroute.pipeline import runner

    def inputs(sid):
        state, events = load_scenario_inputs(sid)
        events[0].text = "호텔 예약자 이름은 김가상인데 취소해줘"
        return state, events

    monkeypatch.setattr(runner, "load_scenario_inputs", inputs)
    out = replay("S20", runs_dir=tmp_path)
    assert json.loads(out["path"].read_text(encoding="utf-8").splitlines()[0])["decision"] == "not_followed"
    for path in (out["path"], out["path"].with_suffix(".state.json")):
        assert "김가상" not in path.read_text(encoding="utf-8")


def test_bare_ok_after_two_open_proposals_in_one_channel_is_not_confirmed():
    # 스레드 없이 본문에 20시·21시 제안이 함께 열려 있으면 "ㅇㅋ"가 어느 쪽인지 알 수 없다 → 확정 대신 사람이 확인
    d = _run([("A", "저녁 8시로 미루자"), ("A", "아니면 저녁 9시로 미룰까"), ("B", "ㅇㅋ")])[-1]
    assert d.decision == "clue_only_unverified" and d.schedule_change.why == "어느 제안에 동의했는지 모름"
    d = _run([("A", "저녁 8시로 미루자"), ("A", "아니면 저녁 9시로 미룰까"), ("B", "9시 좋아")])[-1]
    assert d.decision == "change_confirmed" and d.schedule_change.after.hour == 21  # 시각을 말하면 그 제안에 동의


# --- 잡담 거르기(#119): 일정 낱말이 있어도 지난 일·남의 일·후기·다른 교통수단 이야기는 알리지 않는다 ---

@pytest.mark.parametrize("text", [
    "어제 비행기에서 하나도 못잠",
    "아까 렌터카 직원이 친절하더라 ㅋㅋ",
    "작년에 비행기 취소돼서 고생했었는데",
    "회사 단톡에서 내일 2시 회의 취소됐다네 ㅋㅋ 부럽",
    "호텔 조식 맛있었음 7시에 먹었어",
    "택시 불렀어 5분뒤 도착",
])
def test_chatter_with_schedule_words_is_ignored(text):
    d = channel_filter.handle(_msg(text), _state())
    assert d.decision == "ignore_private" and d.citations == [] and d.schedule_change is None


@pytest.mark.parametrize(("text", "decision"), [
    ("아까 결항 문자 왔어", "clue_only_unverified"),  # 지난 '때'라도 지금 일정의 소식은 남긴다
    ("버스 40분 연착이래", "extract_fact"),  # 다른 교통수단의 지연 소식은 #28 규칙 그대로
    ("내일 7시에 철수 회사에서 만나자", "change_proposed"),  # 회사가 나와도 앞으로의 약속 제안
    ("택시 9시로 부르자", None),  # 제안은 잡담으로 거르지 않는다(main 결정 그대로)
    ("조식 맛있던데 저녁 약속 8시로 미루자", "change_proposed"),  # 후기가 섞여도 바꾸자는 말이 있으면
])
def test_news_and_suggestions_are_not_chatter(text, decision):
    d = channel_filter.handle(_msg(text), _state())
    assert not channel_filter._chatter(text)
    if decision:
        assert d.decision == decision
