"""추천에서 고른 카카오 장소는 ID와 우리 검색 조건만 여행 기록에 남긴다(#303 리뷰)."""

import json

import pytest
from test_place_search import google, maps  # noqa: F401
from test_trip_memory import db, start, trip  # noqa: F401

from reroute import api, trip_history, trip_memory
from reroute.agent import chat_undo, place_taxi
from reroute.pipeline import booking_sync, map_places
from reroute.pipeline import place_search as ps
from reroute.tools import schedule
from reroute.tools.place_recommendations import unresolved
from reroute.tools.timeutil import parse_aware

AT = "2027-05-25T10:00"
LABEL = "카카오맵에서 고른 미술·전시"


@pytest.fixture
def saved(db, maps):  # noqa: F811
    maps["docs"]["미술관"][0]["address_name"] = "부산 중구 비밀로 7"
    maps["google"]["가 미술관"] = google("가 미술관")
    c = start(scenario="S1")
    pick = c.get("/places/recommendations", params={"at": AT, "category": "art", "near": "부산"}).json()["places"][0]
    r = c.post("/items", json={"name": "x", "at": AT, "place_id": pick["id"], "near": "부산"})
    assert r.status_code == 200, r.text
    assert r.json()["trip"]["items"][-1]["name"] == "가 미술관"  # 지금 화면에는 실시간 값을 보여 준다
    return c, db[0][c.headers["X-Trip-Id"]], maps


def leaked(row):
    text = json.dumps(row, ensure_ascii=False)
    return [w for w in ("가 미술관", "비밀로", "35.16", "129.06") if w in text]


def restart():
    trip_memory._active.clear()
    ps._FOUND.clear()


def test_only_id_and_our_search_terms_are_stored(saved):
    c, row, _ = saved
    item = row["itinerary"]["items"][-1]
    assert (item["place_id"], item["place_category"], item["place_near"], item["name"]) == ("KAKAO-1", "art", "부산", LABEL)
    assert not item.get("location") and not {"place_coords", "opens", "closes", "kakao"} & set(item) and not leaked(row)
    mine = c.post("/items", json={"name": "직접 쓴 가게", "at": "2027-05-26T10:00"})
    assert mine.status_code == 200 and row["itinerary"]["items"][-1]["name"] == "직접 쓴 가게"
    assert c.delete(f"/items/{item['id']}").status_code == 200
    assert not leaked(row)  # 지운 뒤에도 남지 않는다


def test_reopened_trip_looks_the_place_up_again(saved):
    c, row, maps_ = saved
    restart()
    item = next(i for i in trip(c)["items"] if i.get("place_id"))
    assert item["name"] == "가 미술관" and item["place_coords"] == {"latitude": 35.16, "longitude": 129.06}
    assert c.post("/items", json={"name": "산책", "at": "2027-05-26T10:00"}).status_code == 200
    assert not leaked(row)
    restart()
    maps_["docs"] = None  # 카카오가 안 되면 여행은 열리고 링크만 보인다
    ps.external._CACHE.clear()
    item = next(i for i in trip(c)["items"] if i.get("place_id"))
    assert item["name"] == LABEL and item["place_id"] == "KAKAO-1" and not item.get("place_coords")


def test_chat_and_undo_records_do_not_keep_kakao_text(saved):
    assert saved
    session = next(iter(trip_memory._active.values()))
    item = session["state"].items[-1]
    chat = [trip_history.message("assistant", "가 미술관(부산 중구 비밀로 7)을 추가했어요."), trip_history.message("user", "가 미술관 좋아")]
    said = [m["text"] for m in trip_history.transcript(chat, session["state"].items)]
    assert said == [f"{LABEL}()을 추가했어요.", "가 미술관 좋아"]  # 사용자가 직접 쓴 글자는 그대로 둔다

    now = parse_aware("2027-05-24T09:00:00+09:00")
    before = {"location": item.location, "outdoor": False, "weather_area": None, "coords": item.coords,
              "place_coords": item.place_coords, "picked": {"place_id": item.place_id, "opens": "09:00", "closes": "18:00"}}
    swapped = schedule.edit_item(session["state"], item.id, {"at": item.at}, now, item.revision).state
    target = swapped.items[-1]
    target.name = target.location = "다른 실내"
    target.coords = target.place_coords = None
    for key in ("place_id", "opens", "closes"):
        delattr(target, key)
    swapped.schedule_log[-1].update(before_name="가 미술관", after_name="다른 실내", before_place=before)
    session["state"] = swapped
    assert not leaked(trip_memory.snapshot(session))
    back = chat_undo.confirm(swapped, chat_undo._action(swapped), now)
    assert back.ok, back.message
    assert back.state.items[-1].place_id == "KAKAO-1"
    session["state"] = back.state
    assert not leaked(trip_memory.snapshot(session))


def test_unresolved_label_is_never_used_as_a_search_word(saved, monkeypatch):
    c, _, maps_ = saved
    restart()
    maps_["docs"] = None
    ps.external._CACHE.clear()
    trip(c)
    session = next(iter(trip_memory._active.values()))
    item = session["state"].items[-1]
    assert unresolved(item) and map_places.target(session, item) is None
    assert place_taxi._stop(item)["query"] == "장소 미정"


def move(c, item_id, place, minute=0):
    """예약 메일로 장소가 바뀌었다는 소식을 받고 카드를 승인한다."""
    session = next(iter(trip_memory._active.values()))
    notice = booking_sync.update_notice(f"장소가 '{place}'로 변경되었습니다", session["state"], session.setdefault("provenance", {}),
                                        parse_aware(f"2027-05-24T09:{minute:02}:00+09:00"), f"MOVE-{minute}", item_id)
    api._booking_sync(session, [notice])
    r = c.post("/chat/confirm", json={"card_id": next(reversed(session["cards"]))})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.parametrize("place", ["서울 종로", "가 미술관 별관"])
def test_relocated_place_stays_moved_after_reopen(saved, place):
    c, row, _ = saved
    item_id = row["itinerary"]["items"][-1]["id"]
    move(c, item_id, place)
    stored = next(i for i in row["itinerary"]["items"] if i["id"] == item_id)
    assert (stored["name"], stored["location"], stored["relocated"]) == ("미술·전시", place, True)
    assert not {"place_id", "place_near", "opens", "closes"} & set(stored) and not stored.get("place_coords")
    assert "비밀로" not in json.dumps(row, ensure_ascii=False) and "35.16" not in json.dumps(row)
    before = next(i for i in trip(c)["items"] if i["id"] == item_id)
    restart()
    after = next(i for i in trip(c)["items"] if i["id"] == item_id)
    for shown in (before, after):
        assert (shown["name"], shown["location"], shown.get("place_coords")) == ("미술·전시", place, None)


def test_old_chat_about_a_relocated_place_is_still_masked(saved):
    c, row, _ = saved
    session = next(iter(trip_memory._active.values()))
    session["chat"].append(trip_history.message("assistant", "가 미술관(부산 중구 비밀로 7)을 추가했어요."))
    move(c, row["itinerary"]["items"][-1]["id"], "서울 종로")
    assert not leaked(row)


def test_relocated_place_can_be_recommended_again(saved):
    c, row, _ = saved
    move(c, row["itinerary"]["items"][-1]["id"], "서울 종로")
    picks = c.get("/places/recommendations", params={"at": "2027-05-26T10:00", "category": "art", "near": "부산"}).json()["places"]
    assert "KAKAO-1" in [p["id"] for p in picks]


def test_trip_saved_before_the_fix_is_not_moved_back(saved):
    c, row, _ = saved
    stored = row["itinerary"]["items"][-1]
    stored.update(location="서울 종로", relocated=True)
    restart()
    assert next(i for i in trip(c)["items"] if i["id"] == stored["id"])["location"] == "서울 종로"


def test_handwritten_item_with_the_same_words_is_kept(saved):
    c, row, _ = saved
    for name, at in (("가 미술관 앞에서 만나기", "2027-05-26T10:00"), ("가 미술관", "2027-05-26T14:00")):
        assert c.post("/items", json={"name": name, "at": at}).status_code == 200
    names = ["가 미술관 앞에서 만나기", "가 미술관"]
    assert [i["name"] for i in row["itinerary"]["items"][-2:]] == names
    assert row["itinerary"]["items"][-3]["name"] == LABEL
    restart()
    assert [i["name"] for i in trip(c)["items"][-3:]] == ["가 미술관", *names]


@pytest.mark.parametrize("title", ["가 미술관 특별전 예매", "가 미술관"])  # 카카오 이름과 똑같아도 메일이 붙인 이름이다
def test_name_from_a_booking_mail_is_kept_with_the_place(saved, title):
    c, row, _ = saved
    session = next(iter(trip_memory._active.values()))
    item = session["state"].items[-1]
    api._booking_sync(session, [booking_sync.Notice(
        "booking", "ticket", title, parse_aware("2027-05-24T09:00:00+09:00"), "BOOK-1", parse_aware(item.at))])
    assert c.post("/chat/confirm", json={"card_id": next(reversed(session["cards"]))}).status_code == 200
    stored = row["itinerary"]["items"][-1]
    assert (stored["name"], stored["place_id"], stored.get("location")) == (title, "KAKAO-1", None)
    restart()
    shown = trip(c)["items"][-1]
    assert (shown["name"], shown["location"]) == (title, "부산 중구 비밀로 7") and shown["place_coords"]
    move(c, stored["id"], "서울 종로", 30)  # 그 뒤 장소가 바뀌어도 메일이 붙인 이름은 남는다
    restart()
    shown = trip(c)["items"][-1]
    assert (shown["name"], shown["location"], shown.get("place_id")) == (title, "서울 종로", None)


def test_change_log_masks_only_the_kakao_name(saved):
    assert saved
    session = next(iter(trip_memory._active.values()))
    item = session["state"].items[-1]
    for name, stored in (("가 미술관", LABEL), ("가 미술관 특별전 예매", "가 미술관 특별전 예매")):
        session["state"].schedule_log = [{"item_id": item.id, "before": item.at, "after": item.at,
                                          "before_name": name, "after_name": "다른 실내"}]
        assert trip_memory.snapshot(session)["itinerary"]["schedule_log"][-1]["before_name"] == stored
