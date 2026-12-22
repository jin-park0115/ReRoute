from datetime import date, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from reroute import api
from reroute.pipeline import indoor_search, routes
from reroute.tools.timeutil import parse_aware


@pytest.fixture
def client():
    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": "S25"}).is_success
    return c


def ask(c, text="실내 대안 보여줘"):
    return c.post("/chat", json={"text": text}).json()["card"]


def confirm(c, card, **kwargs):
    return c.post("/chat/confirm", json={"card_id": card["card_id"], **kwargs})


@pytest.mark.parametrize(
    "choice", ["두 번째 걸로", "시간만 늦춰줘", "일정에서 제외해줘"]
)
def test_choice(client, choice):
    old = ask(client)
    assert "_context" not in old and len(old["choices"]) == 5
    selected = ask(client, choice)
    assert confirm(client, old, ok=True).status_code == 404
    assert confirm(client, selected).status_code == 422
    assert "애월 해안 산책" in client.get("/trip").text
    response = confirm(client, selected, ok=True)
    assert response.is_success, response.text[:160]
    item = next((i for i in api._S["state"].items if i.id == "APT-1"), None)
    if choice.startswith("두"):
        assert item.name == "[예제] 공예 체험관" and not item.outdoor
    elif choice.startswith("시간"):
        assert "12:00" in item.at
    else:
        assert item is None or item.status == "cancelled"
    assert confirm(client, selected, ok=True).status_code == 404


def test_decline(client):
    card = ask(client)
    assert ask(client, "보류") is None
    assert confirm(client, card, ok=True).status_code == 404
    assert confirm(client, ask(client), ok=False).is_success


@pytest.mark.parametrize("missing", [False, True, "transit", "taxi", "museum"])
def test_search_again(client, monkeypatch, missing):
    monkeypatch.setitem(api._S, "scenario_id", "custom")
    monkeypatch.setenv("REROUTE_GOOGLE_PLACES_KEY", "fake")
    monkeypatch.setattr(indoor_search, "enabled", lambda: True)
    monkeypatch.setattr(routes, "allowed", lambda: True)
    day = {"year": 2027, "month": 5, "day": 25}
    place = {
        "id": "g1",
        "primaryType": "library",
        "businessStatus": "OPERATIONAL",
        "priceLevel": "PRICE_LEVEL_FREE",
        "googleMapsUri": "https://maps.google.com/?cid=1",
        "displayName": {"text": "도서관"},
        "currentOpeningHours": {
            "periods": [
                {"open": {"date": day, "hour": 9}, "close": {"date": day, "hour": 18}}
            ]
        },
    }
    if missing:
        place.pop("priceLevel")
        mock_hazard("heavy_rain", True)
    routed = missing in ("transit", "taxi", "museum")
    if missing == "museum":
        from reroute.pipeline import indoor_fees

        monkeypatch.setitem(indoor_search.VISIT_MIN, "museum", 40)
        place.update(primaryType="museum", displayName={"text": "시립 박물관"})
        record = {
            "LATITUDE": "33.4",
            "LONGITUDE": "126.4",
            "REFERENCE_DATE": "2027-05-01",
            "ADULT_CHRGE": "1000",
        }
        monkeypatch.setattr(
            indoor_fees, "_catalog", lambda day: {"시립박물관": [record]}
        )
    monkeypatch.delenv("REROUTE_KAKAO_REST_KEY", raising=False)
    if routed:
        place["location"] = {"latitude": 33.4, "longitude": 126.4}
    if missing in ("taxi", "museum"):
        monkeypatch.setenv("REROUTE_KAKAO_REST_KEY", "fake")
    calls = []
    legs = []

    def get(url, **kwargs):
        assert kwargs["headers"]["Authorization"] == "KakaoAK fake"
        if "dapi.kakao.com" in url:  # 휴관 표시 확인
            return httpx.Response(200, request=httpx.Request("GET", url), json={"documents": []})
        legs.append(kwargs["params"])
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={
                "routes": [
                    {"summary": {"duration": 300, "fare": {"taxi": 1200, "toll": 100}}}
                ]
            },
        )

    monkeypatch.setattr(httpx, "get", get)

    def post(url, **kwargs):
        if "routes.googleapis.com" in url:
            legs.append(kwargs["json"])
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={
                    "routes": [
                        {
                            "duration": "300s" if len(legs) % 2 else "420s",
                            "travelAdvisory": {
                                "transitFare": {"currencyCode": "KRW", "units": "1100"}
                            },
                        }
                    ]
                },
            )
        calls.append(kwargs["json"])
        assert "애월 해안 산책" not in str(kwargs)
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "places": [place],
                "routingSummaries": [{}]
                if missing
                else [{"legs": [{"duration": "300s"}]}],
            },
        )

    monkeypatch.setattr(httpx, "post", post)
    card = ask(client)
    if missing == "museum":
        assert "3,600원" in card["choices"][0]
        assert "2027-05-01" in card["text"]
        record["ADULT_CHRGE"] = "2000"  # 같은 장소면 막지 않고 다시 조회한 비용을 넣고 알린다
        out = confirm(client, card, ok=True)
        assert out.status_code == 200 and "총 4,600원 · 운임 2,600원 · 입장료 2,000원" in out.json()["reply"]
        visit = next(i for i in api._S["state"].items if getattr(i, "indoor_visit", None)).indoor_visit
        assert (visit["price_krw"], visit["fare"], visit["admission"]) == (4600, 2600, 2000)
        return
    if missing:
        assert card is None
        assert "도서관" in api._S["chat"][-1]["text"]
        if routed:
            assert legs[0]["origin"] == legs[1]["destination"]
            card = ask(client, "장소 1 입장료 1000원")
            assert ("3,200원" if missing == "transit" else "3,600원") in card[
                "choices"
            ][0]
            if missing == "transit":
                assert "후보 → 지역 중심(추정) 7분" in card["text"]
        else:
            card = ask(client, "장소 1 편도 5분 비용 1000원")
    assert "도서관" in card["choices"][0]
    place["businessStatus"] = "CLOSED_TEMPORARILY"
    assert confirm(client, card, ok=True).status_code == 409
    assert len(calls) == 2  # 두 번째 질문은 10분 캐시, 승인 재확인만 새로 조회


def test_changed_forecast(client):
    card = ask(client)
    api._S["state"].notified[-1]["travel_allowed"] = False
    assert confirm(client, card, ok=True).status_code == 409
    assert safe_only(client.post("/chat", json={"text": "실내 대안 보여줘"}).json())


def test_no_search_without_key(monkeypatch):
    from datetime import date

    monkeypatch.delenv("REROUTE_GOOGLE_PLACES_KEY", raising=False)
    monkeypatch.setattr(
        httpx, "post", lambda *a, **kw: pytest.fail("unexpected network")
    )
    assert indoor_search.search(next(iter(indoor_search.AREAS)), date.today()) is None


def test_hazard_and_negative(client):
    assert ask(client, "태풍 오는데 실내 대안 보여줘") is None
    assert ask(client, "실내 추천하지 마") is None


def mock_hazard(kind, allowed):
    # #220 감지 단계 이후의 모의 입력. 실측값이나 공식 특보가 아니다.
    notice = api._S["state"].notified[-1]
    notice.update(hazard=kind, travel_allowed=allowed, simulated=True)
    return notice


def test_w2_heavy_rain_keeps_dinner(client):
    state = api._S["state"]
    dinner = next(i for i in state.items if i.id == "APT-1").model_copy(deep=True)
    dinner.id, dinner.at, dinner.name, dinner.outdoor = (
        "DINNER",
        "2027-05-25T19:00:00+09:00",
        "저녁",
        False,
    )
    state.items.append(dinner)
    mock_hazard("heavy_rain", True)
    card = ask(client)
    assert "시간 변경" not in card["text"]
    assert confirm(client, card, ok=True).is_success
    assert dinner in api._S["state"].items
    assert "해안 전시실" in client.get("/trip").text


def test_w3_wind_only_affected(client):
    state = api._S["state"]
    other = next(i for i in state.items if i.id == "APT-1").model_copy(deep=True)
    other.id, other.name, other.at = "OTHER", "오후 산책", "2027-05-25T17:00:00+09:00"
    state.items.append(other)
    mock_hazard("wind", True)
    card = ask(client)
    assert "애월 해안 산책" in card["text"] and "오후 산책" not in card["text"]
    assert ask(client, "오후 산책 실내 대안 보여줘") is None


@pytest.mark.parametrize(
    "kind,allowed", [("typhoon", False), ("wind", None), ("heavy_rain", False)]
)
def test_w4_hold_before_search(client, monkeypatch, kind, allowed):
    from reroute.agent import indoor_chat

    mock_hazard(kind, allowed)
    monkeypatch.setattr(
        indoor_chat, "_records", lambda *a: pytest.fail("unexpected search")
    )
    out = client.post("/chat", json={"text": "실내 대안 보여줘"}).json()
    assert safe_only(out) and "[모의]" in out["reply"]


def test_w5_delay(client):
    mock_hazard("heavy_rain", True)
    card = ask(client)
    state = api._S["state"]
    flight = next(i for i in state.items if i.type == "flight")
    state.notified.append(
        {
            "event_id": "DELAY",
            "revision": 2,
            "key": {
                "trip_id": state.trip_id,
                "flight": flight.flight,
                "flight_date": "2027-05-24",
                "after": "2027-05-25T11:00:00+09:00",
            },
        }
    )
    assert confirm(client, card, ok=True).status_code == 409
    assert ask(client) is None


def test_w6_corrected_forecast(client):
    from reroute.tools import weather

    card = ask(client)
    _, (event,) = api.load_scenario_inputs("S25")
    event.forecast["issued_at"] = "2027-05-25T09:01:00+09:00"
    event.forecast["hourly"]["precipitation_probability"] = [0] * 6
    event.body = weather.Forecast.parse(event.forecast).text(event.tz)
    assert api._process(api._S, event).decision == "silent_no_impact"
    assert confirm(client, card, ok=True).status_code == 409


def test_w7_failed_search(client, monkeypatch):
    from reroute.agent import indoor_chat

    mock_hazard("heavy_rain", True)
    monkeypatch.setattr(indoor_chat, "_records", lambda *a: None)
    out = client.post("/chat", json={"text": "실내 대안 보여줘"}).json()
    assert not out["card"] and "조회하지 못했어요" in out["reply"]


def test_w9_repeated_event(client):
    _, (event,) = api.load_scenario_inputs("S25")
    count = len(api._S["chat"])
    assert count and api._process(api._S, event).decision == "silent_duplicate"
    assert len(api._S["chat"]) == count


def _switch_place(client):
    ask(client)
    result = confirm(client, ask(client, "두 번째 걸로"), ok=True)
    assert result.is_success
    return result.json()["trip"]


def test_undo_place_is_explicit_and_restores_coordinates(client):
    item = next(i for i in api._S["state"].items if i.id == "APT-1")
    item.place_coords = {"latitude": 33.45, "longitude": 126.31}
    item.lat, item.lng = 33.45, 126.31
    item.place_id, item.opens, item.closes = "KAKAO-1", "08:00", "22:00"  # 추천에서 고른 장소(#297)
    changed = _switch_place(client)
    assert not {"place_id", "opens", "closes"} & set(next(i for i in changed["items"] if i["id"] == item.id))
    assert "before_place" not in changed["schedule_log"][-1]
    _, read_state, _ = api.tools_read.make_read_tools(api._S["state"])
    assert "before_place" not in read_state()["schedule_log"][-1]
    current = next(i for i in api._S["state"].items if i.id == item.id)
    assert routes.point(current) is None and not current.place_coords
    card = ask(client, "되돌려줘")
    assert "공예 체험관" in card["text"] and item.name in card["text"]
    assert confirm(client, card, ok=False).is_success
    assert client.get("/trip").json()["items"] == changed["items"]
    card = ask(client, "되돌려줘")
    done = confirm(client, card, ok=True)
    assert done.is_success
    restored = next(i for i in api._S["state"].items if i.id == item.id)
    assert (restored.name, restored.at, restored.location) == (item.name, item.at, item.location)
    assert (restored.place_id, restored.opens, restored.closes) == ("KAKAO-1", "08:00", "22:00")
    assert restored.outdoor and not hasattr(restored, "indoor_visit")
    assert routes.point(restored) == restored.place_coords == item.place_coords
    assert confirm(client, card, ok=True).status_code == 404
    assert ask(client, "되돌려줘") is None


@pytest.mark.parametrize("change", ["revision", "protected", "weather", "name"])
def test_undo_place_revalidates_before_commit(client, change):
    _switch_place(client)
    card = ask(client, "되돌려줘")
    state = api._S["state"]
    item = next(i for i in state.items if i.id == "APT-1")
    if change == "revision":
        item.revision += 1
    elif change == "protected":
        state.traveler["must_keep"] = [item.id]
    elif change == "weather":
        old = state.schedule_log[-1]["before_place"]
        state.weather_pending = {old["location"]: {"items": [item.id]}}
    else:
        item.name = "다른 장소"
    before = client.get("/trip").json()["items"]
    stale = confirm(client, card, ok=True)
    assert stale.status_code == 409
    assert stale.json()["trip"]["items"] == before


def test_changed_location_is_shared_by_map_and_next_route(client, monkeypatch):
    import json

    from reroute.agent import indoor_chat

    rows = json.loads(indoor_chat.SAMPLE.read_text(encoding="utf8"))
    coords = {"latitude": 33.413, "longitude": 126.389}
    for row in rows:
        row.update(coords=coords, example=False)
    monkeypatch.setattr(indoor_chat, "_records", lambda *args: rows)
    _switch_place(client)
    item = next(i for i in api._S["state"].items if i.id == "APT-1")
    assert item.place_coords == routes.point(item) == coords


def test_legacy_place_log_does_not_guess_location(client):
    _switch_place(client)
    api._S["state"].schedule_log[-1].pop("before_place")
    assert ask(client, "되돌려줘") is None


def test_w10_booking_revision(client):
    card = ask(client)
    next(i for i in api._S["state"].items if i.type == "ticket").revision += 1
    assert confirm(client, card, ok=True).status_code == 409


def test_live_missing_and_duplicate(client):
    from reroute import weather_monitor

    state = api._S["state"]
    item = next(i for i in state.items if i.id == "APT-1")
    item.weather_area = item.location
    _, (event,) = api.load_scenario_inputs("S25")
    event.weather_item = item.id
    count = len(api._S["chat"])
    api._process(api._S, event)
    api._process(api._S, event)
    assert len(api._S["chat"]) == count  # 추천 카드가 대신한다
    assert len(api._S["weather_log"]) == 1  # 같은 예보는 한 번만 기록한다
    card = ask(client)
    weather_monitor._clear_forecast(state, item.id)
    assert confirm(client, card, ok=True).status_code == 409
    assert safe_only(client.post("/chat", json={"text": "실내 대안 보여줘"}).json())


def safe_only(out):
    """이동 보류 중에는 외출·장소·시간 대신 '앱 일정에서 제외'만 제안한다."""
    return bool(out["card"]) and out["card"]["choices"] == ["앱 일정에서 제외"] and "보류" in out["reply"]


# #225 리뷰 회귀 테스트
@pytest.mark.parametrize("scenario", ["S28", "S31", "S32"])
def test_review_restricted_holds_before_search(monkeypatch, scenario):
    from reroute.agent import indoor_chat

    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": scenario}).is_success
    monkeypatch.setattr(indoor_chat, "_records", lambda *a: pytest.fail("검색하면 안 돼요"))
    out = c.post("/chat", json={"text": "애월 해안 산책 실내 대안 보여줘"}).json()
    assert safe_only(out)


def test_review_missing_forecast_rejects_open_card(client):
    from reroute.tools import weather

    card = ask(client)
    before = [i.model_dump() for i in api._S["state"].items]
    _, (event,) = api.load_scenario_inputs("S25")
    event.forecast["issued_at"] = "2027-05-25T09:04:00+09:00"
    event.forecast["hourly"]["precipitation_probability"][0] = None
    event.source_record_id += "-GAP"
    event.body = weather.Forecast.parse(event.forecast).text(event.tz)
    assert api._process(api._S, event).decision == "hold"
    assert confirm(client, card, ok=True).status_code == 409
    assert [i.model_dump() for i in api._S["state"].items] == before


def test_review_later_only_and_wind_basis():
    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": "S27"}).is_success
    card = ask(c, "애월 해안 산책 실내 대안 보여줘")
    assert "앞당기기" in card["text"] and "돌풍" in card["text"]
    out = c.post("/chat", json={"text": "시간만 늦춰줘"}).json()
    assert "더 늦은 시간 대안이 없어요" in out["reply"]
    walk = next(i for i in api._S["state"].items if i.id == "APT-1")
    assert walk.at.startswith("2027-05-25T12:00")
    # 안내한 카드가 다시 보여야 앞당기기를 직접 고를 수 있다(P2). 다시 고르기 전에는 승인 불가.
    again = out["card"]
    assert again and again["choices"] == card["choices"] and again["action"]["index"] is None
    assert confirm(c, again, ok=True).status_code == 409
    assert next(i for i in api._S["state"].items if i.id == "APT-1").at.startswith("2027-05-25T12:00")
    n = next(k for k, label in enumerate(again["choices"]) if "앞당기기" in label) + 1
    earlier = ask(c, f"{n}번")
    assert earlier and confirm(c, earlier, ok=True).is_success
    walk = next(i for i in api._S["state"].items if i.id == "APT-1")
    assert walk.at.startswith("2027-05-25T09:30")


@pytest.mark.parametrize("scenario, hint", [("S25", True), ("S28", False), ("S32", False)])
def test_review_indoor_hint_only_when_movable(scenario, hint):
    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": scenario}).is_success
    said = [m["text"] for m in api._S["chat"] if m["role"] == "assistant"]
    assert any("애월 해안 산책 실내 대안 보여줘’" in t for t in said) is hint


def test_review_refreshed_numbers_keep_time_option(client):
    from reroute.tools import weather

    assert any("늦추기" in c for c in ask(client)["choices"])
    _, (event,) = api.load_scenario_inputs("S25")
    pct = event.forecast["hourly"]["precipitation_probability"]
    pct[pct.index(max(pct))] += 1
    event.forecast["issued_at"] = "2027-05-25T09:04:00+09:00"
    event.source_record_id += "-NEW"
    event.body = weather.Forecast.parse(event.forecast).text(event.tz)
    assert api._process(api._S, event).decision == "silent_duplicate"
    assert any("늦추기" in c for c in ask(client)["choices"])


def test_review_cost_only_input_keeps_candidate(client, monkeypatch):
    monkeypatch.setitem(api._S, "scenario_id", "custom")
    monkeypatch.setattr(indoor_search, "enabled", lambda: True)
    monkeypatch.setenv("REROUTE_GOOGLE_PLACES_KEY", "fake")
    monkeypatch.delenv("REROUTE_KAKAO_REST_KEY", raising=False)
    day = {"year": 2027, "month": 5, "day": 25}
    place = {"id": "g1", "primaryType": "library", "businessStatus": "OPERATIONAL",
             "googleMapsUri": "https://maps.google.com/?cid=1", "displayName": {"text": "도서관"},
             "currentOpeningHours": {"periods": [{"open": {"date": day, "hour": 9},
                                                  "close": {"date": day, "hour": 18}}]}}
    monkeypatch.setattr(httpx, "post", lambda url, **kw: httpx.Response(
        200, request=httpx.Request("POST", url),
        json={"places": [place], "routingSummaries": [{"legs": [{"duration": "300s"}]}]}))
    first = ask(client)  # S25에는 시간 대안이 있어 카드와 함께 장소 입력 안내가 나온다
    assert "장소 1 · 도서관" in (first["text"] if first else api._S["chat"][-1]["text"])
    card = ask(client, "장소 1 비용 1000원")
    assert card and "도서관" in card["choices"][0]


def test_review_late_request_after_skip_needs_new_choice():
    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": "S27"}).is_success
    card = ask(c, "애월 해안 산책 실내 대안 보여줘")
    assert ask(c, "일정에서 제외해줘")
    again = ask(c, "시간만 늦춰줘")
    assert again["action"]["index"] is None and again["choices"] == card["choices"]
    assert confirm(c, again, ok=True).status_code == 409
    walk = next(i for i in api._S["state"].items if i.id == "APT-1")
    assert walk.status != "cancelled" and walk.at.startswith("2027-05-25T12:00")
    assert confirm(c, again, ok=False).is_success  # 보류는 계속 가능


def test_review_named_ineligible_item_does_not_open_other_card(client):
    ticket = next(i for i in api._S["state"].items if i.id == "TKT-1")
    ticket.name, ticket.outdoor = "애월 야외 정원 입장권", True
    walk = next(i for i in api._S["state"].items if i.id == "APT-1").model_dump()
    out = client.post("/chat", json={"text": "애월 야외 정원 입장권 실내 대안 보여줘"}).json()
    assert out["card"] is None and "애월 야외 정원 입장권" in out["reply"] and "바꿀 수 없어요" in out["reply"]
    assert next(i for i in api._S["state"].items if i.id == "APT-1").model_dump() == walk
    assert ask(client, "애월 해안 산책 실내 대안 보여줘")


# Codex 정적 리뷰(bfd5285) 재현 테스트
def _walk():
    return next(i for i in api._S["state"].items if i.id == "APT-1")


def test_codex_cancelled_name_does_not_open_other_card(client):
    state = api._S["state"]
    gone = _walk().model_copy(update={"id": "APT-2", "name": "해변 요가", "status": "cancelled"})
    state.items.append(gone)
    before = _walk().model_dump()
    out = client.post("/chat", json={"text": "해변 요가 실내 대안 보여줘"}).json()
    assert out["card"] is None and "취소된 일정" in out["reply"]
    assert _walk().model_dump() == before


def test_codex_longest_name_wins(client):
    _walk().name = "해안 산책"
    ticket = next(i for i in api._S["state"].items if i.id == "TKT-1")
    ticket.name, ticket.outdoor = "해안 산책 입장권", True
    out = client.post("/chat", json={"text": "해안 산책 입장권 실내 대안 보여줘"}).json()
    assert out["card"] is None and "해안 산책 입장권" in out["reply"]


def test_codex_yes_keeps_selection(client):
    ask(client)
    second = ask(client, "두 번째 걸로")
    out = client.post("/chat", json={"text": "네"}).json()
    assert out["card"] is None or out["card"]["action"]["index"] == second["action"]["index"]


def test_codex_first_request_with_later_only():
    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": "S27"}).is_success
    out = c.post("/chat", json={"text": "애월 해안 산책 실내 대안 보여줘, 시간만 늦춰줘"}).json()
    card = out["card"]
    assert card and card["action"]["index"] is None and "더 늦은 시간 대안이 없어요" in out["reply"]


def test_codex_bare_number_with_unpriced_places_does_not_cancel(client, monkeypatch):
    monkeypatch.setitem(api._S, "scenario_id", "custom")
    monkeypatch.setattr(indoor_search, "enabled", lambda: True)
    monkeypatch.setenv("REROUTE_GOOGLE_PLACES_KEY", "fake")
    monkeypatch.delenv("REROUTE_KAKAO_REST_KEY", raising=False)
    day = {"year": 2027, "month": 5, "day": 25}
    hours = {"periods": [{"open": {"date": day, "hour": 9}, "close": {"date": day, "hour": 18}}]}
    places = [{"id": f"g{n}", "primaryType": "library", "businessStatus": "OPERATIONAL",
               "googleMapsUri": f"https://maps.google.com/?cid={n}", "displayName": {"text": f"도서관{n}"},
               "currentOpeningHours": hours} for n in (1, 2)]
    monkeypatch.setattr(httpx, "post", lambda url, **kw: httpx.Response(
        200, request=httpx.Request("POST", url),
        json={"places": places, "routingSummaries": [{"legs": [{"duration": "300s"}]}] * 2}))
    first = ask(client)
    assert first and "장소 2 · 도서관2" in first["text"]
    out = client.post("/chat", json={"text": "2번"}).json()
    card = out["card"]
    assert card and card["action"]["index"] is None and "장소 2" in out["reply"]
    assert confirm(client, card, ok=True).status_code == 409
    assert ask(client, "장소 2 비용 1000원")  # 비용 보완 흐름은 그대로
    assert next(i for i in api._S["state"].items if i.id == "APT-1").status != "cancelled"


def test_review_button_pick_with_unpriced_places(client, monkeypatch):
    monkeypatch.setitem(api._S, "scenario_id", "custom")
    monkeypatch.setattr(indoor_search, "enabled", lambda: True)
    monkeypatch.setenv("REROUTE_GOOGLE_PLACES_KEY", "fake")
    monkeypatch.delenv("REROUTE_KAKAO_REST_KEY", raising=False)
    day = {"year": 2027, "month": 5, "day": 25}
    hours = {"periods": [{"open": {"date": day, "hour": 9}, "close": {"date": day, "hour": 18}}]}
    places = [{"id": f"g{n}", "primaryType": "library", "businessStatus": "OPERATIONAL",
               "googleMapsUri": f"https://maps.google.com/?cid={n}", "displayName": {"text": f"도서관{n}"},
               "currentOpeningHours": hours} for n in (1, 2)]
    monkeypatch.setattr(httpx, "post", lambda url, **kw: httpx.Response(
        200, request=httpx.Request("POST", url),
        json={"places": places, "routingSummaries": [{"legs": [{"duration": "300s"}]}] * 2}))
    first = ask(client)
    skip = first["choices"].index("앱 일정에서 제외")
    # 다른 카드 ID로 누른 버튼은 거부
    out = client.post("/chat", json={"text": f"{skip + 1}번", "card_id": "old", "choice": skip}).json()
    assert out["card"] is None
    first = ask(client)
    card = client.post("/chat", json={"text": f"{skip + 1}번", "card_id": first["card_id"],
                                      "choice": skip}).json()["card"]
    assert card["action"]["index"] == skip
    assert _walk().at.startswith("2027-05-25T10:30") and _walk().status != "cancelled"
    assert confirm(client, card, ok=True).is_success
    walk = next((i for i in api._S["state"].items if i.id == "APT-1"), None)
    assert walk is None or walk.status == "cancelled"


# 이동 보류 중 안전 쪽 행동(일정 정리·숙소 복귀)은 허용
@pytest.mark.parametrize("text", ["태풍 와서 애월 해안 산책 일정 빼줘", "태풍 오니까 숙소로 돌아갈래"])
def test_restricted_allows_removal_only(monkeypatch, text):
    from reroute.agent import indoor_chat

    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": "S28"}).is_success
    monkeypatch.setattr(indoor_chat, "_records", lambda *a: pytest.fail("검색하면 안 돼요"))
    out = c.post("/chat", json={"text": text}).json()
    assert safe_only(out) and "외부 예약은 취소하지 않아요" in out["reply"]
    walk = next(i for i in api._S["state"].items if i.id == "APT-1")
    assert walk.status != "cancelled"  # 승인 전에는 그대로
    assert c.post("/chat/confirm", json={"card_id": out["card"]["card_id"], "ok": True}).is_success
    assert next(i for i in api._S["state"].items if i.id == "APT-1").status == "cancelled"
    assert c.post("/chat/confirm", json={"card_id": out["card"]["card_id"], "ok": True}).status_code == 404


def test_restricted_ongoing_shows_outside_tip(monkeypatch):
    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": "S28"}).is_success
    walk = next(i for i in api._S["state"].items if i.id == "APT-1")
    monkeypatch.setattr(api, "_now", lambda s: parse_aware(walk.at) + timedelta(minutes=20))
    out = c.post("/chat", json={"text": "태풍 오니까 숙소로 돌아갈래"}).json()
    assert safe_only(out) and "가장 가까운 실내나 숙소" in out["reply"] and "경로는 추천하지 않아요" in out["reply"]
    assert c.post("/chat/confirm", json={"card_id": out["card"]["card_id"], "ok": True}).is_success


def test_safe_words_without_restriction_go_elsewhere(client):
    from reroute.agent import indoor_chat

    assert indoor_chat._safe_reply(api._S, "애월해안산책일정빼줘", api._now(api._S)) is None


def test_changed_schedule_rejects_safe_card(monkeypatch):
    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": "S28"}).is_success
    out = c.post("/chat", json={"text": "태풍 와서 애월 해안 산책 일정 빼줘"}).json()
    next(i for i in api._S["state"].items if i.id == "APT-1").at = "2027-05-25T11:00:00+09:00"
    assert c.post("/chat/confirm", json={"card_id": out["card"]["card_id"], "ok": True}).status_code == 409


@pytest.mark.parametrize("case", ["ok", "fail", "no_hotel_coords", "not_ongoing", "address", "blocked"])
def test_lodging_time_is_info_only(monkeypatch, case):
    from reroute.pipeline import routes

    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": "S28"}).is_success
    state = api._S["state"]
    walk = next(i for i in state.items if i.id == "APT-1")
    hotel = next(i for i in state.items if i.id == "HTL-1")
    if case not in ("no_hotel_coords", "address"):
        hotel.coords = {"latitude": 33.45, "longitude": 126.31}
    spot = {"latitude": 33.51, "longitude": 126.52}
    if case == "no_hotel_coords":
        hotel.location = None  # 좌표도 주소도 없는 숙소
    monkeypatch.setattr(routes, "geocode", lambda text: spot if text == "제주특별자치도 제주시 탑동로 15" else None)
    if case != "not_ongoing":
        monkeypatch.setattr(api, "_now", lambda s: parse_aware(walk.at) + timedelta(minutes=20))
    monkeypatch.setattr(routes, "allowed", lambda: case != "blocked")  # CI에서는 게이트가 닫혀 있어 직접 연다
    calls = []

    def leg(origin, destination, departure, now):
        calls.append(destination)
        return None if case == "fail" else {
            "mode": "택시", "minutes": 15, "fare": 9000, "basis": "현재 교통", "provider": "카카오내비"}

    monkeypatch.setattr(routes, "leg", leg)
    before = [i.model_dump() for i in state.items]
    text = c.post("/chat", json={"text": "태풍 오니까 숙소로 돌아갈래"}).json()["reply"]
    assert [i.model_dump() for i in api._S["state"].items] == before  # 정보만, 일정은 그대로
    if case == "address":
        assert "숙소(해솔 스테이) 택시 약 15분" in text and calls == [spot]
    elif case == "ok":
        assert "숙소(해솔 스테이) 택시 약 15분" in text and "기상 영향 미반영" in text and "제주 애월 중심(추정)" in text
        assert calls == [hotel.coords]
    elif case == "fail":
        assert "이동시간을 조회하지 못했어요" in text and "분 (" not in text
    elif case == "no_hotel_coords":
        assert "위치를 찾지 못해" in text and not calls
    elif case == "blocked":
        assert "이동시간 조회가 꺼져 있어요" in text and "찾지 못해" not in text and not calls
    else:
        assert "숙소(" not in text and not calls


def test_s28_hotel_has_mail_address():
    c = TestClient(api.app)
    assert c.post("/reset", json={"scenario_id": "S28"}).is_success
    hotel = next(i for i in api._S["state"].items if i.id == "HTL-1")
    assert hotel.location == "제주특별자치도 제주시 탑동로 15"  # 예약 메일(03-haesol-stay.eml)과 같은 주소


def test_far_date_uses_same_weekday_hours(monkeypatch):
    """Google 영업시간은 이번 주 날짜만 준다: 먼 날짜는 같은 요일 영업시간을 쓰고 추정이라 밝힌다."""
    monkeypatch.setattr(indoor_search, "enabled", lambda: True)
    monkeypatch.setenv("REROUTE_GOOGLE_PLACES_KEY", "fake")
    now = date(2026, 12, 19)  # 기준 날짜를 고정한다
    monkeypatch.setattr(indoor_search, "today", lambda: now)
    target = date(2027, 5, 25)  # 화요일
    week = [now + timedelta(days=n) for n in range(7)]
    same = next(d for d in week if d.weekday() == target.weekday())
    other = next(d for d in week if d.weekday() != target.weekday())

    def period(d, hour):
        v = {"year": d.year, "month": d.month, "day": d.day}
        return {"open": {"date": v, "hour": hour}, "close": {"date": v, "hour": hour + 8}}

    place = {"id": "g1", "primaryType": "library", "businessStatus": "OPERATIONAL", "location": {"latitude": 33.4, "longitude": 126.3},
             "googleMapsUri": "u", "displayName": {"text": "도서관"},
             "currentOpeningHours": {"periods": [period(same, 9), period(other, 13)]}}
    monkeypatch.setattr(httpx, "post", lambda url, **kw: httpx.Response(
        200, request=httpx.Request("POST", url), json={"places": [place], "routingSummaries": []}))
    rows = indoor_search.search("제주 애월", target)
    assert [r["hours"] for r in rows] == [{"2027-05-25": ["09:00", "17:00"]}]
    assert rows[0]["hours_note"] == "영업시간은 같은 요일 기준(추정)"


def test_transit_switch_on_weather_card(client, monkeypatch):
    """'1번 대중교통으로': 그 장소만 대중교통으로 다시 계산한 새 카드. 일정은 승인 전까지 그대로."""
    from reroute.agent import indoor_chat

    old = ask(client)
    assert "‘1번 대중교통으로’" in old["text"]
    assert "예제 데이터" in client.post("/chat", json={"text": "1번 대중교통으로"}).json()["reply"]  # S25 예제는 조회 안 함
    old = ask(client)
    real = indoor_chat._places
    seen = []

    def places(s, item, now, details=None, mode=None, place_id=None, allow_over=False):
        out = real(s, item, now, details)
        seen.append(mode)
        if mode == "transit":
            out["options"] = [{**p, "example": False, "reason": p["reason"] + " 대중교통 시간표 기준 추정이에요."}
                              for p in out["options"] if p["id"] == place_id]
        return out

    monkeypatch.setattr(indoor_chat, "_places", places)
    ctx = api._S["cards"][old["card_id"]]["_context"]
    for o in ctx["options"]:
        if o["kind"] == "place":
            o["place"]["example"] = False
    before = api._S["state"].model_dump()
    new = ask(client, "1번 대중교통으로")
    assert "대중교통" in new["choices"][0] and "시간표 기준 추정" in new["text"]
    assert api._S["state"].model_dump() == before and seen == ["transit"]
    assert confirm(client, old, ok=True).status_code == 404  # 새 카드가 나오면 이전 카드는 정리된다
    assert confirm(client, new, ok=True).is_success
    assert seen[-1] == "transit"  # 승인 직전에도 같은 수단으로 다시 확인


def test_same_visit_requires_times_and_mode():
    from reroute.agent.indoor_chat import cost_note, same_visit
    old = {"id": "p", "arrival": "10:00", "leave": "11:00", "mode": "택시", "price_krw": None, "fare": 1000, "admission": None}
    assert same_visit(old, {**old, "fare": 1100})
    assert not same_visit(old, {**old, "arrival": "10:30"}) and not same_visit(old, {**old, "mode": "대중교통"})
    assert "운임 1,100원" in cost_note(old, {**old, "fare": 1100}, 50000)  # 총액이 둘 다 미확인이어도 알린다
    assert "예산 50,000원 안인지 확인 필요" in cost_note(old, {**old, "fare": 1100}, 50000)
    assert cost_note(old, dict(old)) == ""
    assert "비용 정보가 달라졌어요" in cost_note(old, {**old, "fare": None})  # 알던 값이 미확인으로
    assert "비용 정보가 달라졌어요" in cost_note(old, {**old, "admission": 500})  # 미확인이던 값이 확인됨


@pytest.fixture
def pricey(client, monkeypatch):
    """S25 예제 장소 값을 올려 예산(3,000원) 안 후보가 없게 한다."""
    import json
    from pathlib import Path

    from reroute.agent import indoor_chat

    rows = json.loads((Path(__file__).parents[1] / "sample-data/indoor.json").read_text(encoding="utf8"))
    prices = {"demo-0": 5000, "demo-1": 8000, "demo-2": 6000}
    for row in rows:
        row["price_krw"] = prices.get(row["id"], row["price_krw"])
    monkeypatch.setattr(indoor_chat, "_records", lambda *a, **k: [dict(r) for r in rows])
    api._S["state"].traveler["max_extra_cost"] = 3000
    return client, rows


def test_over_budget_shown_as_reference_not_selected(pricey):
    c, _ = pricey
    card = ask(c)
    assert card["action"]["index"] is None and card["buttons"][0] == "앱 일정에 반영"  # 미리 고르지 않는다
    assert "예산(3,000원) 안에서 다녀올 수 있는 실내 장소는 없어요" in card["text"]
    assert "[예제] 해안 전시실 · 10:35~11:15 · 5,000원 · 예산 초과(2,000원 이상)" in card["text"]
    other = ask(c, "다른 대안")  # 자동으로 초과 장소를 고르지 않는다
    assert other is None or other["action"]["index"] not in (0, 1, 2)
    card = ask(c)
    assert confirm(c, card, ok=True).status_code == 409  # 고르지 않으면 반영할 수 없다
    assert "애월 해안 산책" in c.get("/trip").text
    ask(c)
    picked = ask(c, "1번")
    assert picked["buttons"][0] == "예산 넘어도 반영" and picked["action"]["over_budget"] is True
    skip = ask(c, "일정에서 제외해줘")
    assert skip["buttons"][0] == "앱 일정에 반영" and "over_budget" not in skip["action"]
    picked = ask(c, "1번")
    response = confirm(c, picked, ok=True)
    assert response.is_success, response.text[:200]
    item = next(i for i in api._S["state"].items if i.id == "APT-1")
    assert item.name == "[예제] 해안 전시실"


def test_within_budget_hides_over_budget(pricey):
    c, rows = pricey
    rows[1]["price_krw"] = 2000  # 공예 체험관만 예산 안
    card = ask(c)
    assert "공예 체험관" in card["text"] and "해안 전시실" not in card["text"] and "예산 초과" not in card["text"]
    assert card["action"]["index"] == 0 and card["buttons"][0] == "앱 일정에 반영"


def test_normal_option_turning_over_budget_is_blocked(pricey):
    c, rows = pricey
    rows[1]["price_krw"] = 2000
    card = ask(c)
    rows[1]["price_krw"] = 9000  # 승인 직전 다시 보니 예산 초과: 동의 없이 넣지 않는다
    assert confirm(c, card, ok=True).status_code == 409
    assert "애월 해안 산책" in c.get("/trip").text


def test_over_budget_option_cost_change_is_reported(pricey):
    c, rows = pricey
    ask(c)
    picked = ask(c, "1번")
    rows[0]["price_krw"] = 7000
    out = confirm(c, picked, ok=True)
    assert out.is_success and "총 7,000원" in out.json()["reply"] and "안인지 확인 필요" not in out.json()["reply"]


def test_user_entered_cost_over_budget_is_reference(client, monkeypatch):
    monkeypatch.setitem(api._S, "scenario_id", "custom")
    monkeypatch.setattr(indoor_search, "enabled", lambda: True)
    monkeypatch.setenv("REROUTE_GOOGLE_PLACES_KEY", "fake")
    monkeypatch.delenv("REROUTE_KAKAO_REST_KEY", raising=False)
    day = {"year": 2027, "month": 5, "day": 25}
    place = {"id": "g1", "primaryType": "library", "businessStatus": "OPERATIONAL",
             "googleMapsUri": "https://maps.google.com/?cid=1", "displayName": {"text": "도서관"},
             "currentOpeningHours": {"periods": [{"open": {"date": day, "hour": 9},
                                                  "close": {"date": day, "hour": 18}}]}}
    monkeypatch.setattr(httpx, "post", lambda url, **kw: httpx.Response(
        200, request=httpx.Request("POST", url),
        json={"places": [place], "routingSummaries": [{"legs": [{"duration": "300s"}]}]}))
    api._S["state"].traveler["max_extra_cost"] = 10000
    ask(client)
    card = ask(client, "장소 1 비용 15000원")  # 사용자가 확인한 비용이 예산을 넘으면 참고로만 보여 준다
    assert card["action"]["index"] is None and "예산 초과(5,000원 이상)" in card["text"]


@pytest.mark.parametrize("single", [False, True])
def test_transit_making_option_affordable_drops_reference_ones(pricey, monkeypatch, single):
    from reroute.agent import indoor_chat

    c, rows = pricey
    if single:  # 초과 장소가 하나뿐일 때도 머리말을 걷어 낸다
        for row in rows[1:]:
            row["area"] = "다른 지역"
    old = ask(c)
    assert "예산(3,000원) 안에서" in old["text"]
    real = indoor_chat._places

    def places(s, item, now, details=None, mode=None, place_id=None, allow_over=False):
        out = real(s, item, now, details, allow_over=allow_over)
        if mode == "transit":  # 대중교통으로 가니 예산 안: 초과 표시 없이 돌려준다
            out["options"] = [{**{k: v for k, v in p.items() if k not in ("over_budget", "known_cost")},
                               "example": False, "price_krw": 2000} for p in out["options"] if p["id"] == place_id]
        return out

    monkeypatch.setattr(indoor_chat, "_places", places)
    ctx = api._S["cards"][old["card_id"]]["_context"]
    for o in ctx["options"]:
        if o["kind"] == "place":
            o["place"]["example"] = False
    new = ask(c, "1번 대중교통으로")
    assert new["action"]["index"] == 0 and new["buttons"][0] == "앱 일정에 반영"
    assert "예산 초과" not in new["text"] and "예산(3,000원) 안에서" not in new["text"]
    assert len([x for x in new["choices"] if "예제" in x]) == 1  # 다른 참고(초과) 장소는 걷어 냈다


def test_known_cost_floor():
    from reroute.agent.indoor_chat import _known_cost
    assert _known_cost({"price_krw": None, "fare": None, "known_fare": 5000, "admission": None}) == 5000
    assert _known_cost({"price_krw": 7000, "fare": 3000, "admission": 4000}) == 7000
    assert _known_cost({"price_krw": None, "fare": 3000, "admission": 2000}) == 5000
