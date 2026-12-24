"""직접 추가하는 일정의 장소(#366): 이름·주소로 찾기, 일정에 붙이기, 저장했다가 다시 찾기. 지도 응답은 가짜로 바꿔 끼운다."""

import json
from datetime import datetime, timedelta

import httpx
import pytest
from test_place_search import maps  # noqa: F401
from test_place_storage import LABEL, restart, saved  # noqa: F401
from test_trip_memory import db, start, trip  # noqa: F401

from reroute import external, trip_history, trip_memory, weather_monitor
from reroute.agent import chat_undo
from reroute.pipeline import map_places

DAY = f"{datetime.now() + timedelta(days=30):%Y-%m-%d}"  # 직접 만든 여행은 지금보다 지난 일정을 막는다
ADDRESS = "제주 제주시 한림읍 협재리 2497-1"
BEACH = {"id": "7", "place_name": "협재해수욕장", "road_address_name": "", "address_name": ADDRESS, "x": "126.24", "y": "33.394"}
HOME = {"address_name": "서울 종로구 세종대로 175", "x": "126.976", "y": "37.572"}  # 주소 검색 결과에는 ID와 이름이 없다


@pytest.fixture
def kakao(maps, monkeypatch):  # noqa: F811
    """answers: (검색 종류, 찾은 말) → 카카오 결과, None이면 연결 실패. calls: 실제로 물어본 순서."""
    answers, calls = {}, []

    def get(url, *, params, **_):
        kind = url.rsplit("/", 1)[1].removesuffix(".json")
        calls.append((kind, params["query"]))
        rows = answers.get((kind, params["query"]), [])
        return httpx.Response(500 if rows is None else 200, json={"documents": rows or []}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)
    return answers, calls


@pytest.fixture
def jeju(db, kakao):  # noqa: F811
    c = start()
    c.headers["X-Trip-Id"] = c.post("/trips", json={"title": "제주 여행"}).json()["instance_id"]
    kakao[0]["keyword", "제주 협재"] = [BEACH]
    return c, db[0][c.headers["X-Trip-Id"]], *kakao


def find(c, query, **more):
    r = c.post("/places/search", json={"query": query, **more})
    assert r.status_code == 200, r.text
    return r.json()


def add(c, name, hour=10, **place):
    r = c.post("/items", json={"name": name, "at": f"{DAY}T{hour}:00", **place})
    assert r.status_code == 200, r.text
    return r.json()["trip"]["items"][-1]


def beach(c):
    found = find(c, "협재")
    return {"place_id": found["places"][0]["id"], "query": found["query"]}


def session(c):
    return next(s for s in trip_memory._active.values() if s["instance_id"] == c.headers["X-Trip-Id"])


def test_trip_region_first_then_the_whole_country(jeju):
    c, _, answers, calls = jeju
    assert find(c, " 협재 ") == {"places": [{"id": "KAKAO-7", "name": "협재해수욕장", "address": ADDRESS}],
                               "query": "제주 협재", "area": "제주"}
    answers["keyword", "성심당"] = [BEACH | {"id": "8", "place_name": "성심당 본점"}]
    assert (found := find(c, "성심당"))["area"] == "" and found["query"] == "성심당" and found["places"][0]["id"] == "KAKAO-8"
    assert calls == [("keyword", "제주 협재"), ("keyword", "제주 성심당"), ("keyword", "성심당")]
    answers["keyword", "제주 자매 국수"] = [BEACH | {"id": str(i), "place_name": f"자매예술국수 {i}호점"} for i in range(7)] + [
        BEACH | {"id": "99", "place_name": "자매국수"}]
    assert [p["id"] for p in find(c, "자매 국수")["places"]] == ["KAKAO-99", *(f"KAKAO-{i}" for i in range(4))]  # 이름이 같은 곳부터 5곳
    calls.clear()
    for query, more in (("협재", {"nationwide": True}), ("부산 해운대", {}), ("서울특별시 종로구", {}), ("제주", {})):
        assert find(c, query, **more) == {"places": [], "query": query, "area": ""}
    assert [q for _, q in calls] == ["협재", "부산 해운대", "서울특별시 종로구", "제주"]


def test_numbers_are_looked_up_as_an_address_first(jeju):
    c, _, answers, calls = jeju
    answers["address", "서울 세종대로 175"] = [HOME]
    place = find(c, "서울 세종대로 175")["places"][0]
    assert place["name"] == place["address"] == HOME["address_name"] and place["id"].startswith("KAKAO-ADDR-")
    answers["keyword", "제주 88올레 식당"] = [BEACH]
    assert find(c, "88올레 식당")["places"][0]["id"] == "KAKAO-7"
    assert [k for k, _ in calls] == ["address", "address", "keyword"]
    item = add(c, "할머니 댁", place_id=place["id"], query="서울 세종대로 175")
    restart()
    external._CACHE.clear()
    again = next(i for i in trip(c)["items"] if i["id"] == item["id"])
    assert again["location"] == HOME["address_name"] and again["place_coords"] == item["place_coords"]


def test_overseas_or_airport_city_trips_search_everywhere(jeju):
    c, _, _, calls = jeju
    for label in ("도쿄 여행", "김포 여행", "가족 여행"):
        session(c)["label"] = label
        external._CACHE.clear()
        find(c, "경복궁")
    assert calls == [("keyword", "경복궁")] * 3


def test_only_the_id_and_typed_words_are_stored_and_found_again(jeju):
    c, row, answers, calls = jeju
    item = add(c, "협재해변 산책", category="sea", **beach(c))
    assert (item["name"], item["location"], item["kakao"]["name"]) == ("협재해변 산책", ADDRESS, "협재해수욕장")
    assert weather_monitor.area_for(session(c)["state"].items[-1]) == "제주 애월"  # 이름에 지역이 없어도 날씨를 본다
    stored = row["itinerary"]["items"][-1]
    assert (stored["name"], stored["place_id"], stored["place_query"], stored["location"]) == ("협재해변 산책", "KAKAO-7", "제주 협재", None)
    assert not any(word in json.dumps(row, ensure_ascii=False) for word in ("협재해수욕장", "한림읍", "126.24", "33.394"))

    add(c, "점심", 13, place_id="KAKAO-7", query="제주 협재")  # 같은 곳을 두 번 가도 된다
    restart()
    external._CACHE.clear()
    calls.clear()
    answers["keyword", "제주 협재"] = [BEACH | {"id": "9", "place_name": "협재 식당"}, BEACH]  # 순서가 바뀌어도 ID로 맞춘다
    shown = trip(c)["items"][-2:]
    assert [(i["name"], i["location"], i["kakao"]["name"]) for i in shown] == [
        ("협재해변 산책", ADDRESS, "협재해수욕장"), ("점심", ADDRESS, "협재해수욕장")]
    assert shown[0]["place_coords"] == {"latitude": 33.394, "longitude": 126.24} and calls == [("keyword", "제주 협재")]
    assert [i.get("place_category") for i in shown] == ["sea", None]  # 고른 종류는 남는다


def test_reopening_asks_again_only_when_the_map_was_down(jeju):
    c, _, answers, calls = jeju
    add(c, "협재해변 산책", **beach(c))
    for down, asked in ((None, 2), ([], 1)):  # 연결 실패면 나중에 다시 묻고, 검색에 안 나오면 되풀이하지 않는다
        restart()
        external._CACHE.clear()
        calls.clear()
        answers["keyword", "제주 협재"] = down
        item = trip(c)["items"][-1]
        assert item["name"] == "협재해변 산책" and item["place_id"] == "KAKAO-7" and not item.get("place_coords")
        trip(c)
        assert len(calls) == 1
        if session(c)["places_relive_at"] < float("inf"):
            session(c)["places_relive_at"] = 0  # 10분 뒤
        answers["keyword", "제주 협재"] = [BEACH]
        assert bool(trip(c)["items"][-1].get("place_coords")) is (down is None)
        assert len(calls) == asked


def test_place_can_be_set_later(jeju):
    c, row, _, _ = jeju
    item = add(c, "맛집")
    assert not item.get("place_coords") and map_places.target(session(c), session(c)["state"].items[-1])
    r = c.post(f"/items/{item['id']}/place", json=beach(c))
    assert r.status_code == 200 and r.json()["message"] == "맛집의 장소를 정했어요."
    placed = r.json()["trip"]["items"][-1]
    assert (placed["name"], placed["location"], placed["at"]) == ("맛집", ADDRESS, item["at"]) and placed["place_coords"]
    assert row["itinerary"]["items"][-1]["place_query"] == "제주 협재"
    assert "없어요" in chat_undo.preview(session(c)["state"], datetime.now())["reply"]  # 되돌리기는 시각·추가만
    for path, body, why in ((item["id"], beach(c), "이미 장소가"), ("USR-99", beach(c), "여행에 없는"),
                            (item["id"], {"place_id": "KAKAO-1", "query": "제주 협재"}, "다시 찾아")):
        r = c.post(f"/items/{path}/place", json=body)
        assert r.status_code == 400 and why in r.json()["error"]


def test_real_bookings_keep_their_place(db, kakao):  # noqa: F811
    c = start()
    kakao[0]["keyword", "협재"] = [BEACH]
    hotel = next(i for i in trip(c)["items"] if i["type"] == "hotel")
    r = c.post(f"/items/{hotel['id']}/place", json={"place_id": "KAKAO-7", "query": "협재"})
    assert r.status_code == 400 and "실제 예약" in r.json()["error"]


def test_a_lost_recommendation_takes_the_typed_words_as_its_name(saved):  # noqa: F811
    c, row, maps_ = saved
    restart()
    maps_["docs"] = None
    external._CACHE.clear()
    item = next(i for i in trip(c)["items"] if i.get("place_id"))
    assert item["name"] == LABEL
    maps_["docs"] = {"부산 전시관": [BEACH]}
    r = c.post(f"/items/{item['id']}/place", json={"place_id": "KAKAO-7", "query": "부산 전시관"})
    assert r.status_code == 200, r.text
    assert row["itinerary"]["items"][-1]["name"] == "부산 전시관"  # 카카오 이름은 저장하지 않는다


def test_private_words_are_never_sent(jeju):
    c, _, _, calls = jeju
    for query in ("010-1234-5678", "우리집 01012345678", "me@test.com", "비밀번호 1234", "", " "):
        assert c.post("/places/search", json={"query": query}).status_code == 422
    assert c.post("/items", json={"name": "약속", "at": f"{DAY}T10:00", "place_id": "KAKAO-7", "query": "010-1234-5678"}).status_code == 422
    assert not calls
    for query in ("Guesthouse 올레", "이름 없는 카페", "선생님식당", "서울 강남구 테헤란로 123-45"):  # 가게 이름과 주소는 막지 않는다
        find(c, query)


def test_no_map_means_try_later_not_no_result(jeju, monkeypatch):
    c, _, answers, calls = jeju
    answers["keyword", "제주 협재"] = None
    assert c.post("/places/search", json={"query": "협재"}).status_code == 503
    monkeypatch.setenv("REROUTE_DAILY_MAP_CALLS", "1")
    assert c.post("/places/search", json={"query": "성산"}).status_code == 503 and len(calls) == 1
    monkeypatch.delenv("REROUTE_KAKAO_REST_KEY")
    assert c.post("/places/search", json={"query": "성산"}).status_code == 503


def test_logs_keep_the_users_words_but_not_kakaos(jeju):
    c, _, _, _ = jeju
    add(c, "점심", **beach(c))
    add(c, "협재해수욕장 산책", 13, **beach(c))
    items = session(c)["state"].items[-2:]
    said = [trip_history.message("assistant", f"협재해수욕장({ADDRESS})에서 만나요")]
    assert trip_history.transcript(said, items[:1])[0]["text"] == "카카오맵에서 고른 장소()에서 만나요"
    assert trip_history.transcript(said, items[1:])[0]["text"] == "협재해수욕장()에서 만나요"  # 사용자가 쓴 이름과 같은 말
