"""S1 이동 대안의 비용과 도착 시각을 일정 변경 없이 조회한다."""

import pytest
from fastapi.testclient import TestClient

from reroute import api


@pytest.fixture
def ask(monkeypatch):
    monkeypatch.setenv("REROUTE_MODE", "cached")
    client = TestClient(api.app)
    reset = client.post("/reset", json={"scenario_id": "S1"})
    assert reset.is_success
    before = reset.json()

    def question(text):
        response = client.post("/chat", json={"text": text})
        assert response.is_success
        data = response.json()
        assert data["action"] is data["card"] is None, data["reply"]
        for key in ("items", "proposals", "schedule_log", "vendor_requests"):
            assert data["trip"][key] == before[key]
        return data["reply"]

    return question


def test_taxi_extra_fare(ask):
    reply = ask("리무진 막차 놓치면 택시비 얼마나 더 나와?")
    assert "36,500원" in reply


def test_taxi_hotel_arrival(ask):
    reply = ask("택시로 바꾸면 호텔엔 몇 시쯤 도착해?")
    assert "택시" in reply and "21:40" in reply


def test_limousine_arrival_followup(ask):
    ask("택시로 바꾸면 호텔엔 몇 시쯤 도착해?")
    reply = ask("그럼 리무진은?")
    assert "리무진" in reply and "22:10" in reply


@pytest.mark.parametrize("text,end,gap", [
    ("친구랑 저녁 약속 30분 미루면 호텔 체크인 괜찮아?", "22:15", "45분"),
    ("저녁 약속 20분 당기면 숙소까지 갈 시간 될까?", "21:25", "95분"),
])
def test_hotel_preview_in_chat(ask, text, end, gap):
    reply = ask(text)
    assert end in reply and "23:00" in reply and gap in reply
    assert "이동 시간 제외" in reply and "확답하기 어려워요" in reply


def test_other_preview_does_not_add_hotel_estimate(ask):
    assert "체크인 마감" not in ask("친구와 약속 15분 늦추면 몇 시야?")


@pytest.mark.parametrize("minutes,expected", [
    (3, "20:48에는 갈 수 없어요"),
    (5, "약속까지 0분"),
    (40, "약속까지 35분"),
])
def test_airport_exit_is_not_appointment_arrival(ask, minutes, expected):
    reply = ask(f"친구랑 약속 {minutes}분 늦추면 만날 수 있을까?")
    assert expected in reply and "지각 위험이 사라져요" not in reply
    if minutes >= 5:
        assert "약속 장소" in reply and "확인이 필요해요" in reply


def test_preview_followup_recomputes_from_original(ask):
    ask("약속 40분 미루면 호텔까지 갈 수 있을까?")
    assert "20:55" in ask("그럼 10분만 미루면?")
    corrected = ask("아니 30분 말고 15분만 늦추면 괜찮아?")
    assert "21:00" in corrected and "체크인 마감" in corrected
    assert "시간표가 없어요" in ask("리무진 막차 몇 시야?")
    assert "20:55" not in ask("그럼 10분만 미루면?")


def test_baggage_pickup_separates_total_and_extra(ask):
    extra = ask("수하물 20분 더 걸리면 렌터카 찾을 수 있어?")
    assert all(x in extra for x in ("기존 20분 + 추가 20분", "21:10", "21:45", "20:00 마감", "당일 픽업 불가"))
    total = ask("짐 찾는데 총 20분 걸리면 렌터카 받을 수 있어?")
    assert "20:50" in total and "21:25" in total and "21:45" not in total
    assert "전체 시간인가요" in ask("캐리어 찾는데 15분 걸리면 렌트카 괜찮아?")


@pytest.mark.parametrize("answer,done", [("추가야", "21:40"), ("전체야", "21:20"), ("아니 총 30분이야", "21:35")])
def test_baggage_clarification(ask, answer, done):
    assert "전체 시간인가요" in ask("짐 15분 걸리면 렌트카 탈 수 있어?")
    assert done in ask(answer)
    assert "인수 완료 예상" not in ask("추가야")


def test_short_preview_keeps_direction(ask):
    ask("친구 약속 5분 당기면 괜찮아?")
    assert "20:35" in ask("그럼 10분만?")
    ask("저녁 약속 40분 미루면 숙소 갈 수 있을까?")
    assert "20:55" in ask("그럼 10분만?")


def test_elapsed_wait_replaces_prediction(ask):
    answer = ask("짐 이미 35분 기다렸는데 10분 더 걸리면 렌터카 인수 가능해?")
    assert "가정" in answer and "21:15" in answer and "21:50" in answer
    assert "기존 20분" not in answer
    assert "21:35" in ask("짐 찾는데 15분 말고 총 30분 걸리면 렌터카 가능해?")
    assert "예약은 변경하지 않았어요" in ask("짐 10분 더 기다리면 렌터카 취소하지 말고 어떻게 해?")


def test_wait_correction_does_not_stack_delays(ask):
    ask("짐 15분 걸리면 렌터카 괜찮아?")
    assert "도착 시각" in ask("지금부터 15분이야")
    assert "21:05" in ask("캐리어 30분째 기다리는데 5분 더 기다리면 렌트카 가능해?")
    reply = ask("아니 짐이 아니라 셔틀이 10분 더 걸린다고")
    assert "20:50" in reply and "셔틀 25분" in reply and "21:35" in reply
    assert "셔틀 25분" not in ask("리무진 막차 몇 시야?")


def test_shuttle_delay_is_not_persistent(ask):
    assert "셔틀 30분" in ask("셔틀이 15분 더 걸리면 렌터카 픽업 가능해?")
    assert "셔틀 15분" in ask("수하물 총 20분 걸리면 렌터카 인수 가능해?")


@pytest.mark.parametrize("question", [
    "택시 타고 친구 만났다 호텔 가면 몇 시야?",
    "리무진으로 약속 들렀다가 숙소 가면 언제 도착해?",
    "친구랑 저녁 먹고 택시로 호텔 가면 얼마나 나와?",
    "호텔에서 공항까지 택시로 얼마야?",
])
def test_inapplicable_route_does_not_quote_direct_estimate(ask, question):
    answer = ask(question)
    assert "공항에서 숙소" in answer
    assert not any(x in answer for x in ("42,000원", "5,500원", "21:40", "22:10"))


def test_direct_after_rejecting_stop(ask):
    answer = ask("박물관 들르지 말고 택시로 숙소 바로 가면 몇 시 도착이야?")
    assert "21:40" in answer and "공항에서 숙소" in answer


@pytest.mark.parametrize("question,expected", [
    ("친구랑 만난 다음에 택시 타면 호텔 도착 몇 시야?", "경유"),
    ("호텔에서 공항까지 택시로 얼마나 나와?", "반대 방향"),
])
def test_mode_followup_preserves_route_scope(ask, question, expected):
    assert expected in ask(question)
    answer = ask("그럼 리무진은?")
    assert expected in answer and "22:10" not in answer
    assert "21:40" in ask("그럼 택시로 공항에서 숙소로 바로 가면 몇 시 도착이야?")
    assert "22:10" in ask("그럼 리무진은?")


def test_compare_duration_and_cost_in_either_order(ask):
    for modes in ("택시랑 리무진", "리무진이랑 택시"):
        answer = ask(f"{modes} 중에 뭐가 몇 분 더 빨라?")
        assert "택시 약 50분" in answer and "리무진 약 80분" in answer
        assert "택시 이용 시 30분 더 빨라요" in answer and "36,500원" in answer
        assert "운행 여부" in answer


def test_travel_time_respects_unknown_departure_and_destination(ask):
    assert "시간표가 없어요" in ask("리무진 막차 타면 호텔 체크인 전에 도착할까?")
    assert "약속 장소" in ask("택시로 가면 친구랑 약속 안 늦어?")
    assert "약속 장소" in ask("그럼 리무진은?")
    assert "약 80분" in ask("호텔까지 리무진 타면 얼마나 걸려?")
    assert "약 50분" in ask("그럼 택시는?")


def test_wait_to_board_is_not_driving_duration(ask):
    answer = ask("택시 호출하면 몇 분 뒤에 와?")
    assert "대기 시간" in answer and "50분" not in answer


def test_short_comparison_and_mode_correction(ask):
    ask("리무진이랑 택시 비교하면 얼마나 차이나?")
    assert "30분 더 빨라요" in ask("그럼 몇 분 차이야?")
    corrected = ask("아니 택시 말고 리무진으로 가면 몇 분 걸려?")
    assert "80분" in corrected and "42,000원" not in corrected
    assert "30분 더 빨라요" not in ask("그럼 몇 분 차이야?")


def test_unrelated_destination_does_not_use_hotel_time(ask):
    reply = ask("택시 타고 친구 집 가면 몇 분이야?")
    assert "다른 목적지" in reply and "50분" not in reply
    assert "다른 목적지" in ask("그럼 리무진은?")

def test_hotel_checkin_slack_for_each_mode(ask):
    answer = ask("택시랑 리무진 중에 호텔 체크인까지 얼마나 여유 있어?")
    assert "80분 여유" in answer and "50분 여유" in answer and "23:00" in answer
    assert "80분 여유" in ask("택시 타면 체크인 늦을까?")
    assert "50분 여유" in ask("그럼 리무진은?")
    assert "50분 여유" in ask("그럼 체크인까지 몇 분 남아?")
    assert "여유" not in ask("리무진 막차 타면 체크인 가능해?")


def test_bag_change_refreshes_info_and_card(ask):
    assert "21:40" in ask("택시로 숙소에 몇 시 도착해?")
    api._S["state"].traveler["checked_bag"] = False
    updated = ask("택시로 호텔 체크인 가능해?")
    assert "21:30" in updated and "90분 여유" in updated and "21:40" not in updated
    client = TestClient(api.app)
    direct = client.post("/chat", json={"text": "택시로 해줘"}).json()["card"]
    assert "21:30" in direct["travel"]["arrive"]
    card = client.post("/chat", json={"text": "이동 대안 보여줘"}).json()["card"]
    assert "21:30" in card["travel"]["arrive"] and "_current_travel" not in card
    assert [r["arrive"][11:16] for r in card["travel_options"]] == ["21:30", "22:00"]


def test_checkin_margin_uses_full_date_and_handles_missing_deadline():
    from reroute.agent.travel_choices import _checkin_margin
    from reroute.tools.loader import load_scenario_inputs

    state, _ = load_scenario_inputs("S1")
    hotel = next(i for i in state.items if i.type == "hotel")
    hotel.checkin_until = "2027-05-25T00:10:00+09:00"
    assert "20분 여유" in _checkin_margin(state, "2027-05-24T23:50:00+09:00")
    assert "여유가 없어요" in _checkin_margin(state, hotel.checkin_until)
    assert "5분 늦어요" in _checkin_margin(state, "2027-05-25T00:15:00+09:00")
    hotel.checkin_until = None
    assert "확인해 주세요" in _checkin_margin(state, "2027-05-25T00:15:00+09:00")


def test_only_shared_delay_follows_mode_changes(ask):
    taxi = ask("짐이 20분 더 걸리면 택시로 호텔 체크인 가능해?")
    assert "22:00" in taxi and "60분 여유" in taxi and "가정" in taxi
    bus = ask("그럼 리무진은?")
    assert "22:30" in bus and "30분 여유" in bus
    late = ask("리무진이 55분 늦게 오면 체크인까지 몇 분 남아?")
    assert "23:05" in late and "5분 늦어요" in late
    assert "21:40" in ask("그럼 택시는?")
    assert "22:10" in ask("리무진으로 호텔 가면 몇 시 도착해?")


def test_total_bag_time_replaces_predicted_minutes(ask):
    reply = ask("짐 찾는데 총 30분 걸리면 택시로 호텔 체크인 가능해?")
    assert "추가 지연" in reply and "21:40" not in reply
    assert "21:50" in reply and "70분 여유" in reply


def test_bag_delay_correction_replaces_previous_hypothesis(ask):
    assert "22:00" in ask("짐이 20분 더 걸리면 택시로 호텔 체크인 가능해?")
    assert "21:50" in ask("아니 20분 말고 10분 더 걸려")
    assert "22:20" in ask("그럼 리무진은?")
    assert "22:00" in ask("아니 추가가 아니라 총 10분이야")
    assert "21:30" in ask("그럼 택시는?")
    assert "21:40" in ask("택시로 숙소까지 몇 시에 도착해?")


def test_changed_traveler_invalidates_prior_hypothesis(ask):
    ask("수하물 15분 더 걸리면 택시로 호텔 체크인 가능해?")
    api._S["state"].traveler["checked_bag"] = False
    answer = ask("그럼 리무진은?")
    assert "최신 일정" in answer and "22:15" not in answer


@pytest.mark.parametrize("withdraw", ["아니 더 걸리는 거 아니야", "아니 아까 20분은 잊어줘", "추가 지연 없어"])
def test_withdrawing_delay_does_not_reject_proposal(ask, withdraw):
    assert "22:30" in ask("수하물 20분 더 걸리면 리무진으로 호텔 체크인 가능해?")
    restored = ask(withdraw)
    assert "원래 예상" in restored and "22:10" in restored
    assert "21:40" in ask("그럼 택시는?")


def test_flight_and_baggage_are_separate(ask):
    first = ask("비행기가 15분 더 늦고 짐 찾는 데 10분 더 걸리면 택시로 체크인 가능해?")
    assert "22:05" in first and "55분 여유" in first
    assert "22:35" in ask("그럼 리무진은?")
    assert "22:15" in ask("아니 짐은 총 10분이야")
    assert "22:25" in ask("수하물 지연은 빼줘")


def test_flight_with_total_or_combined_delay(ask):
    answer = ask("비행기가 15분 더 늦고 수하물은 총 30분 걸리면 리무진으로 체크인 가능해?")
    assert "22:35" in answer and "25분 여유" in answer
    assert "어느 쪽" in ask("아니 10분 더 걸려")
    assert "22:30" in ask("비행기가 10분 더 늦어")
    assert "22:00" in ask("그럼 택시는?")
    assert "22:10" in ask("비행기랑 짐 합쳐서 30분 더 걸리면 택시로 체크인 가능해?")
    assert "총 시간인지" in ask("비행기 15분 지연에 짐 10분이면 택시로 호텔 몇 시 도착해?")


def test_old_card_cannot_apply_changed_travel_duration(ask):
    client = TestClient(api.app)
    card = client.post("/chat", json={"text": "이동 대안 보여줘"}).json()["card"]
    taxi = next(a for a in api._S["state"].alternatives if a["id"] == "ALT-TAXI")
    taxi["travel_min"] += 10
    response = client.post("/chat/confirm", json={"card_id": card["card_id"], "ok": True})
    assert response.status_code == 404
    assert "21:50" in ask("택시로 호텔에 몇 시 도착해?")
