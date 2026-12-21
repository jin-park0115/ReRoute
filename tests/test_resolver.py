"""#209 Conflict Resolver 1단계: 출처가 다른 소식의 채택 규칙(권한 → 확정 수준 → 최신성 → 동점 처리)."""

import itertools
from datetime import datetime, timedelta

import pytest
from test_dedupe import gate_all, raw

from reroute.gates import resolver
from reroute.gates.resolver import Claim

AT = datetime.fromisoformat("2027-05-24T14:05:00+09:00")
FLIGHT = ("flight", "KE1207@2027-05-24", "arrival")


def t(hhmm: str) -> datetime:
    return datetime.fromisoformat(f"2027-05-24T{hhmm}:00+09:00")


def claim(source, value, at=AT, level="confirmed", verified=False, eid=None, subject=FLIGHT):
    return Claim(subject, value, source, at, eid or f"{source}-{value}", level, verified)


def every_order(claims):
    rulings = [resolver.resolve(list(p)) for p in itertools.permutations(claims)]
    assert len({(r.outcome, r.chosen, r.rule) for r in rulings}) == 1, "넣는 순서에 따라 판정이 달라요"
    return rulings[0]


def test_same_time_mail_and_sms_do_not_depend_on_order():
    # 상재님 재현: 같은 시각에 온 항공사 메일 19:05와 문자 19:06 → 순서와 무관하게 메일(발신 확인)
    r = every_order([claim("email", t("19:05"), verified=True), claim("sms", t("19:06"))])
    assert (r.outcome, r.chosen.value, r.rule) == ("adopt", t("19:05"), "authority")
    assert "메일" in r.reason


def test_airport_api_beats_mail_and_mail_is_used_without_it():
    r = every_order([claim("kac", t("19:20")), claim("email", t("19:05"), verified=True), claim("sms", t("19:06"))])
    assert (r.chosen.source, r.rule) == ("kac", "authority")
    r = every_order([claim("email", t("19:05"), verified=True), claim("sms", t("19:06"))])
    assert r.chosen.source == "email"


def test_verified_mail_beats_unverified_mail():
    r = every_order([claim("email", t("19:05"), verified=True), claim("email", t("19:40"))])
    assert (r.chosen.value, r.rule) == (t("19:05"), "authority")


def test_later_correction_from_the_same_source_is_adopted():
    r = every_order([claim("email", t("20:30"), at=t("14:05")), claim("email", t("18:30"), at=t("14:40"))])
    assert (r.chosen.value, r.rule) == (t("18:30"), "recency")


def test_confirmed_beats_estimated_at_the_same_authority():
    r = every_order([claim("kac", t("19:30"), level="estimated", at=t("14:10")), claim("kac", t("19:10"))])
    assert (r.chosen.value, r.rule) == (t("19:10"), "level")


def test_small_tie_takes_the_later_time_and_big_tie_rechecks():
    r = every_order([claim("email", t("19:05"), eid="a"), claim("email", t("19:08"), eid="b")])
    assert (r.outcome, r.chosen.value, r.rule) == ("adopt", t("19:08"), "tie_conservative") and "차이 있음" in r.reason
    r = every_order([claim("email", t("19:05"), eid="a"), claim("email", t("20:30"), eid="b")])
    assert (r.outcome, r.chosen, r.rule) == ("recheck", None, "tie_recheck")


def test_chat_alone_never_sets_a_flight_time():
    r = every_order([claim("slack", t("21:00")), claim("user", t("20:00"))])
    assert (r.outcome, r.chosen, r.rule) == ("keep", None, "untrusted")
    r = every_order([claim("slack", t("21:00")), claim("email", t("20:30"))])
    assert r.chosen.source == "email"


def test_appointment_needs_a_confirmed_agreement_and_bookings_ask_when_tied():
    appt = ("appointment", "APT-1", "at")
    r = every_order([claim("slack_confirmed", t("20:00"), subject=appt), claim("user", t("19:00"), subject=appt)])
    assert r.chosen.source == "slack_confirmed"
    car = ("booking", "CAR-1", "pickup")
    r = every_order([claim("user", t("19:30"), subject=car, eid="a"), claim("user", t("20:00"), subject=car, eid="b")])
    assert (r.outcome, r.rule) == ("ask_user", "tie_ask")


def test_same_values_and_bad_input():
    r = every_order([claim("email", t("19:05")), claim("sms", t("19:05"))])
    assert (r.outcome, r.rule) == ("adopt", "same")
    with pytest.raises(ValueError):
        resolver.resolve([])
    with pytest.raises(ValueError):
        resolver.resolve([claim("email", t("19:05")), claim("email", t("19:05"), subject=("flight", "X@1", "arrival"))])


def test_record_is_one_line_with_rules_version():
    r = resolver.resolve([claim("sms", t("19:06")), claim("email", t("19:05"), verified=True)])
    row = r.record("TRIP-1", AT + timedelta(minutes=1))
    assert row["rules_version"] == resolver.RULES_VERSION and row["rule"] == "authority"
    assert [c["source"] for c in row["claims"]] == ["email_verified", "sms"] and row["chosen"].startswith("2027-05-24T19:05")


# ---- dedupe 연결: 같은 시각에 온 두 소식은 들어온 순서와 무관하게 같은 값을 채택한다 ----
def _same_time(after, source="sms", verified=False, eid="EVT-T"):
    return {**raw("EVT-201"), "event_id": eid, "source": source, "source_record_id": f"{eid}-rec",
            "after": after, "sender_verified": verified}


def _adopted(state):
    return state.notified[-1]["key"]["after"]


@pytest.mark.parametrize(("other", "want"), [
    (_same_time("2027-05-24T20:35:00+09:00", verified=True), "2027-05-24T11:30:00Z"),  # 문자 vs 메일 → 메일이 이긴다
    (_same_time("2027-05-24T20:33:00+09:00", "email", True), "2027-05-24T11:33:00Z"),  # 같은 권한, 3분 차이 → 늦은 시각
])
def test_dedupe_same_time_is_order_independent(other, want):
    mail = raw("EVT-201")
    first, a = gate_all(mail, other)
    second, b = gate_all(other, mail)
    assert _adopted(a) == _adopted(b) == want
    assert first[0] is None and second[0] is None
    assert sorted([first[1], second[1]], key=str) == [None, "silent_duplicate"]  # 진 쪽만 조용히 넘긴다


def test_dedupe_big_same_time_difference_is_held_for_recheck():
    out, state = gate_all(raw("EVT-201"), _same_time("2027-05-24T22:00:00+09:00", "email", True))
    assert out == [None, "hold"] and len(state.notified) == 1


# 2단계: 시각이 다른 정정도 Resolver가 정한다(dedupe는 중복만)
def test_airline_family_correction_is_adopted_but_a_late_estimate_does_not_cover_a_confirmation():
    r = every_order([claim("email", t("18:30"), at=t("14:40"), verified=True), claim("sms", t("20:30"), at=t("16:00"))])
    assert (r.outcome, r.chosen.source, r.rule) == ("adopt", "sms", "recency")  # 같은 항공사의 늦은 문자가 정정
    r = every_order([claim("kac", t("19:10"), at=t("14:05")), claim("kac", t("19:30"), at=t("14:20"), level="estimated")])
    assert (r.chosen.value, r.rule) == (t("19:10"), "level")


def test_airline_news_after_an_airport_reading_is_rechecked():
    r = every_order([claim("kac", t("19:05"), at=t("14:05")), claim("email", t("20:30"), at=t("14:30"), verified=True)])
    assert (r.outcome, r.chosen, r.rule) == ("recheck", None, "authority_stale")
    r = every_order([claim("kac", t("19:05"), at=t("14:30")), claim("email", t("20:30"), at=t("14:05"), verified=True)])
    assert (r.outcome, r.chosen.source, r.rule) == ("adopt", "kac", "authority")  # 공식 정보가 더 늦으면 그대로 채택
    car = ("booking", "CAR-1", "pickup")
    r = every_order([claim("vendor_reply", t("19:00"), at=t("10:00"), subject=car),
                     claim("user", t("21:00"), at=t("11:00"), subject=car)])
    assert (r.outcome, r.rule) == ("ask_user", "authority_stale")  # 업체 회신 뒤 사용자가 바꾼 시각: 사용자 확인


def _kac(after, at):
    return {**raw("EVT-401"), "event_id": f"EVT-KAC-{at[:2]}", "source": "kac", "source_record_id": f"kac-{at}",
            "after": f"2027-05-24T{after}:00+09:00", "occurred_at": f"2027-05-24T{at}:00+09:00"}


def _mail(after, at):
    return {**raw("EVT-401"), "event_id": f"EVT-ML-{at[:2]}", "source_record_id": f"mail-{at}",
            "after": f"2027-05-24T{after}:00+09:00", "occurred_at": f"2027-05-24T{at}:00+09:00"}


@pytest.mark.parametrize("airport_first", [True, False])
def test_dedupe_holds_airline_news_that_contradicts_a_newer_or_older_airport_reading(airport_first):
    airport, mail = _kac("19:05", "14:05"), _mail("20:30", "14:30")
    out, state = gate_all(*((airport, mail) if airport_first else (mail, airport)))
    # 공항 정보 뒤에 온 다른 항공사 메일도, 메일 뒤에 늦게 온 더 이른 공항 정보도 바로 믿지 않고 보류한다
    assert out[0] != "hold" and out[1] == "hold"
    first = (airport if airport_first else mail)["event_id"]
    assert [r["event_id"] for r in state.notified if r.get("key")] == [first]  # 보류한 값은 최신 값으로 남기지 않는다


def test_dedupe_keeps_ignoring_late_past_news_from_the_same_family():
    out, _ = gate_all(raw("EVT-401"), raw("EVT-402"), {**raw("EVT-401"), "event_id": "EVT-OLD",
                                                        "source_record_id": "old", "occurred_at": "2027-05-24T14:10:00+09:00"})
    assert out == [None, None, "silent_duplicate"]
