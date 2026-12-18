import httpx
import pytest
from fastapi.testclient import TestClient

from reroute import api
from reroute.pipeline import indoor_search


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
        record["ADULT_CHRGE"] = "2000"
        assert confirm(client, card, ok=True).status_code == 409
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
                assert "올 때 7분" in card["text"]
        else:
            card = ask(client, "장소 1 편도 5분 비용 1000원")
    assert "도서관" in card["choices"][0]
    place["businessStatus"] = "CLOSED_TEMPORARILY"
    assert confirm(client, card, ok=True).status_code == 409
    assert len(calls) == (3 if missing else 2)


def test_changed_forecast(client):
    card = ask(client)
    api._S["state"].notified[-1]["travel_allowed"] = False
    assert confirm(client, card, ok=True).status_code == 409
    assert ask(client) is None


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
    assert not out["card"] and "[모의]" in out["reply"] and "보류" in out["reply"]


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
    assert len(api._S["chat"]) == count + 1
    card = ask(client)
    weather_monitor._clear_forecast(state, item.id)
    assert confirm(client, card, ok=True).status_code == 409
    assert ask(client) is None
