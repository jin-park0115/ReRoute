"""로컬 Gemma 2차 판정(선택). Ollama 없이 답만 바꿔 끼워 합치는 규칙을 본다."""

import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from test_schedule_table import _msg, _run, _state

from reroute.gates import channel_filter, local_slack
from reroute.gates.local_slack import Label
from reroute.tools.timeutil import parse_aware

NOW = datetime.fromisoformat("2027-05-24T14:00:00+09:00")
WARM = local_slack.warm  # _ollama가 바꿔 끼우기 전의 진짜 warm
STANCE = local_slack.stance  # conftest가 바꿔 끼우기 전의 진짜 stance


@pytest.fixture
def gemma(monkeypatch):
    monkeypatch.setenv("REROUTE_LOCAL_SLACK", "1")
    for key in ("CI", "REROUTE_PUBLIC", "RENDER_EXTERNAL_URL", "RENDER"):
        monkeypatch.delenv(key, raising=False)
    answer = {}
    monkeypatch.setattr(local_slack, "ask", lambda text, state, now, context=None: answer.get("label"))
    monkeypatch.setattr(local_slack, "_answers", {})  # 메시지 번호(T0…)가 테스트마다 같다: 앞 테스트의 답이 남지 않게
    monkeypatch.setattr(local_slack, "_asks", {})
    return answer


def test_off_by_default_and_in_ci(monkeypatch):
    monkeypatch.setattr(local_slack, "ask", lambda *a: pytest.fail("로컬 모델 호출 금지"))
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    assert _run("저녁 약속 8시로 바꿨어")[0].decision == "change_confirmed"
    monkeypatch.setenv("REROUTE_LOCAL_SLACK", "1")
    monkeypatch.setenv("CI", "true")
    assert _run("저녁 약속 8시로 바꿨어")[0].decision == "change_confirmed"


def test_agreement_keeps_rule_and_unavailable_model_keeps_rule(gemma):
    gemma["label"] = Label(decision="confirmed", item="APT-1", after="05-24 20:00", quote="8시로 바꿨어")
    assert _run("저녁 약속 8시로 바꿨어")[0].decision == "change_confirmed"
    gemma["label"] = None
    assert _run("저녁 약속 8시로 바꿨어")[0].decision == "change_confirmed"


@pytest.mark.parametrize(("gemma_says", "expected"), [("proposed", "change_proposed"), ("clue", "clue_only_unverified"),
                                                      ("none", "clue_only_unverified")])
def test_disagreement_never_raises_certainty(gemma, gemma_says, expected):
    gemma["label"] = Label(decision=gemma_says, item="APT-1", after=None, quote="8시로 바꿨어")
    d, _ = _run("저녁 약속 8시로 바꿨어")
    assert d.decision == expected
    assert d.schedule_change.after is not None  # 시각은 규칙이 읽은 값


def test_rule_missed_proposal_becomes_proposal_with_evening_time(gemma):
    text = "밥약 7시반으로 미뤄도 되나 애들한테 물어봄"
    gemma["label"] = Label(decision="proposed", item="APT-1", after="05-24 07:30", quote="7시반으로 미뤄도 되나")
    d, _ = _run(text)
    assert d.decision == "change_proposed"
    assert d.schedule_change.after.strftime("%H:%M") == "19:30"  # 지금(14시)보다 이른 오전 시각은 저녁으로


def test_model_alone_never_confirms(gemma):
    gemma["label"] = Label(decision="confirmed", item="APT-1", after="05-24 20:00", quote="8시 어떰")
    d, _ = _run("그건 그쪽이랑 얘기해봄 ㅋㅋ 8시 어떰")  # 묻는 말: 끝난 일이 아니다
    assert d.decision == "change_proposed"
    assert (d.schedule_change.item_id, f"{d.schedule_change.after:%H:%M}") == ("APT-1", "20:00")


@pytest.mark.parametrize(("text", "label", "expected"), [
    ("표 1시간 당겼어 사이트에서 바로 바뀌더라", Label(decision="confirmed", item="TKT-1", after="05-25 13:00", quote="1시간 당겼어", done="당겼어"),
     "05-25 13:00"),  # 이동량을 코드가 계산
    ("바른렌터카에서 내일 같은 시간으로 옮겨준대 처리됐음", Label(decision="confirmed", item="CAR-1", after="05-25 19:00",
                                                     quote="내일 같은 시간으로", done="처리됐음"), "05-25 19:00"),
    ("걔한테 말했더니 저녁 8시로 미루는 거 ㅇㅋ래", Label(decision="confirmed", item="APT-1", after="05-24 20:00", quote="8시로", done="ㅇㅋ래"),
     "05-24 20:00"),  # 원문에 적힌 시각
    ("숙소에서 체크인 자정까지 받아줬대", Label(decision="confirmed", item="HTL-1", after="05-25 00:00", quote="자정까지", done="받아줬대"),
     "05-25 00:00"),
    ("박물관 표 환불했어 다들 안 간다 해서", Label(decision="confirmed", item="TKT-1", after="취소", quote="환불했어", done="환불했어"), "취소"),
    ("차 픽업 30분 늦춰놨음 업체 확인 문자 옴", Label(decision="confirmed", item="CAR-1", after="05-24 19:30", quote="늦춰놨음", done="늦춰놨음"),
     "05-24 19:30"),
    ("렌카 픽업 1시간 당겨서 다시 예약함ㅋㅋ", Label(decision="confirmed", item="CAR-1", after="05-24 18:00", quote="다시 예약함", done="다시 예약함"),
     "05-24 18:00"),
    ("나 비행기 앞당겨진 거로 바꿨어 17시 도착임", Label(decision="confirmed", item="FLT-1", after="05-24 17:00", quote="바꿨어", done="바꿨어"),
     "05-24 17:00"),  # 본인이 다시 예약한 항공편
])
def test_finished_change_checked_by_code_is_confirmed(gemma, text, label, expected):
    gemma["label"] = label
    d, state = _run(text)
    sc = d.schedule_change
    assert d.decision == "change_confirmed" and sc.item_id == label.item
    assert ("취소" if sc.change == "cancelled" else f"{sc.after:%m-%d %H:%M}") == expected
    assert channel_filter.changes(state)[-1]["tier"] == "local"  # 로컬 모델이 읽은 확정으로 표시된다
    assert "로컬 모델" in d.reason  # "로컬 모델이 읽음" 또는 규칙이 단서로 둔 말이면 "규칙과 로컬 모델 판단 다름"


@pytest.mark.parametrize(("text", "label", "why"), [
    ("표 1시간 당겼어", Label(decision="confirmed", item="TKT-1", after="05-25 15:00", quote="당겼어"), "Gemma 시각이 코드와 다름"),
    ("밥약 8시로 하면 될 듯", Label(decision="confirmed", item="APT-1", after="05-24 20:00", quote="8시로"), "추측"),
    ("바른렌터카에서 픽업 9시로 해줬대", Label(decision="confirmed", item="CAR-1", after="05-24 20:00", quote="해줬대"),
     "원문 시각과 다름"),
    ("숙소에서 체크인 자정까지 받아줬대", Label(decision="confirmed", item="HTL-1", after="05-25 01:00", quote="자정까지"),
     "자정이 아님"),
    ("비행기 30분 딜레이 떴다", Label(decision="confirmed", item="FLT-1", after="05-24 18:30", quote="30분 딜레이"), "항공편"),
    ("밥약 하루 미룰까 했는데 그냥 안 되겠다", Label(decision="confirmed", item="APT-1", after="05-25 19:00", quote="하루"), "단념"),
    ("항공사 문자 왔는데 1시간 지연이래 바꿨대", Label(decision="confirmed", item="FLT-1", after="05-24 19:00", quote="지연"),
     "전해 들은 항공편 지연"),
    ("렌카 픽업 8시로 하면 업체도 좋대", Label(decision="confirmed", item="CAR-1", after="05-24 20:00", quote="8시로"), "조건"),
])
def test_unchecked_confirmation_stays_below_confirmed(gemma, text, label, why):
    gemma["label"] = label
    assert _run(text)[0].decision != "change_confirmed", why



@pytest.mark.parametrize("label", [
    Label(decision="confirmed", item="APT-1", after="05-24 19:00", quote="원래대로"),  # 원래 시각 그대로
    Label(decision="confirmed", item="APT-1", after="05-24 20:00", quote="8시로"),  # 단념한 제안
])
def test_retracted_or_unchanged_result_is_not_raised(gemma, label):
    gemma["label"] = label
    d, _ = _run("밥약 8시로 미루자 아 근데 걔가 그때 안된다 했지 그냥 원래대로")
    assert d.decision not in ("change_confirmed", "change_proposed")


@pytest.mark.parametrize(("text", "expected"), [
    ("약속 모레로 미루자 오늘 너무 빡셈", "05-26 19:00"),  # 오늘은 이유
    ("차 픽업 내일 같은 시간으로 바꾸는 거 어떰?", "05-25 19:00"), ("오늘 말고 내일 보자", "05-25 19:00"),
    ("렌카 내일까지 연장하자", None),
])
def test_day_move_reads_the_day_in_the_moving_phrase(text, expected):
    from zoneinfo import ZoneInfo
    item = next(i for i in _state().items if i.id == "APT-1")
    got = local_slack.day_moved(item, text, NOW, ZoneInfo("Asia/Seoul"))
    assert (got.strftime("%m-%d %H:%M") if got else None) == expected


def test_rule_proposal_stays_proposal_only_when_model_reads_the_same_change(gemma):
    gemma["label"] = Label(decision="confirmed", item="APT-1", after="05-24 18:00", quote="6시에 보자")
    assert _run("저녁 1시간 당겨서 6시에 보자")[0].decision == "change_proposed"
    gemma["label"] = Label(decision="confirmed", item="APT-1", after="05-24 21:00", quote="6시에 보자")
    d, _ = _run("저녁 1시간 당겨서 6시에 보자")  # Gemma의 시각이 코드 계산과 엇갈림: 시각은 코드, 확정은 안 함
    assert d.decision == "change_proposed" and f"{d.schedule_change.after:%H:%M}" == "18:00"


def test_clue_word_only_message_is_dropped_when_model_reads_it_unrelated(gemma):
    text = "ㅋㅋㅋㅋ 공항 와서 커피 쏟음"
    gemma["label"] = None
    assert _run(text)[0].decision == "clue_only_unverified"  # 모델 답이 없으면 지금처럼
    gemma["label"] = Label(decision="none", item=None, after=None, quote="")
    assert _run(text)[0].decision == "ignore_private"


@pytest.mark.parametrize(("label", "after"), [
    (Label(decision="proposed", item="APT-1", after=None, quote="8시 어떰"), None),  # 시각 모르는 제안도 제안(알림만)
    (Label(decision="proposed", item="FLT-1", after="05-24 20:00", quote="8시 어떰"), "20:00"),  # 대화로 바꾸자는 항공편도
])
def test_model_alone_raises_a_proposal_at_most(gemma, label, after):
    gemma["label"] = label
    d, _ = _run("그건 그쪽이랑 얘기해봄 ㅋㅋ 8시 어떰")
    assert d.decision == "change_proposed"
    assert (d.schedule_change.item_id, d.schedule_change.after and f"{d.schedule_change.after:%H:%M}") == (label.item, after)


def test_untimed_local_proposal_is_not_confirmed_by_one_ok(gemma):
    gemma["label"] = Label(decision="proposed", item="APT-1", after=None, quote="밥약 시간 좀 바꾸면 어때")
    d, state = _run("밥약 시간 좀 바꾸면 어때")
    assert d.decision == "change_proposed" and d.schedule_change.after is None
    gemma["label"] = None
    reply = channel_filter.handle(_msg("ㅇㅋ", 1).model_copy(update={"author": "동행자B"}), state)
    assert reply.decision != "change_confirmed"  # 시각 없는 확정을 만들지 않는다


@pytest.mark.parametrize(("text", "expected"), [
    ("체크인 30분만 늦춰달라고 하자", "05-24 19:30"), ("1시간 당기는 거 어때", "05-24 18:00"),
    ("하루 미루자", "05-25 19:00"), ("1시간 당겼어", "05-24 18:00"), ("30분 딜레이", "05-24 19:30"),
    ("렌카 하루 연장", None),  # 연장은 반납을 늘리는 말
    ("30분 늦출까?", "05-24 19:30"),
    ("8시로 하자", None),
])
def test_shift_is_computed_from_the_item_time(text, expected):
    from zoneinfo import ZoneInfo
    item = next(i for i in _state().items if i.id == "APT-1")
    got = local_slack.shifted(item, text, ZoneInfo("Asia/Seoul"))
    assert (got.strftime("%m-%d %H:%M") if got else None) == expected


def test_rental_return_shift_is_not_added_to_pickup():
    from zoneinfo import ZoneInfo
    car = next(i for i in _state().items if i.id == "CAR-1")
    assert local_slack.shifted(car, "렌터카 반납 한시간만 늦출수있는지 물어볼까", ZoneInfo("Asia/Seoul")) is None
    assert local_slack.shifted(car, "렌카 픽업 한시간 늦추자", ZoneInfo("Asia/Seoul")) is not None


def test_rule_confirmation_is_not_kept_when_code_times_disagree(gemma):
    # 규칙은 9시로 확정, Gemma가 옮긴 구절은 "8시로": 코드 계산끼리 엇갈리면 확정을 두지 않는다
    gemma["label"] = Label(decision="confirmed", item="APT-1", after="05-24 20:00", quote="9시로 바꿨어", when="8시로")
    d, _ = _run("밥약 8시로 하자던 거 9시로 바꿨어")
    assert d.decision != "change_confirmed"



def test_past_tense_move_is_read_by_rules_too(gemma):
    """"옮겼어"(과거형)도 규칙이 옮기는 말로 읽는다(12/21). 규칙과 Gemma가 같은 값을 읽으면 규칙 확정으로 남는다."""
    gemma["label"] = Label(decision="confirmed", item="APT-1", after="05-26 19:00", quote="모레로 옮겼어", done="옮겼어")
    d, state = _run("밥약 모레로 옮겼어 친구도 그게 낫대")
    assert d.decision == "change_confirmed" and d.schedule_change.item_id == "APT-1"
    assert f"{d.schedule_change.after:%m-%d %H:%M}" == "05-26 19:00"
    assert channel_filter.changes(state)[-1]["tier"] == "rule"

def test_day_and_part_of_day_before_the_time_phrase(gemma):
    # 구절은 "7시10분꺼"뿐이어도 바로 앞의 "내일 아침"을 읽는다(오늘 19:10으로 확정하지 않는다)
    gemma["label"] = Label(decision="confirmed", item="FLT-1", after="05-25 07:10", quote="항공권 내일 아침 첫비행기로 바꿈",
                           done="바꿈", when="7시10분꺼")
    d, _ = _run("항공권 내일 아침 첫비행기로 바꿈 7시10분꺼")
    assert d.schedule_change is None or d.schedule_change.after is None or \
        f"{d.schedule_change.after:%m-%d %H:%M}" == "05-25 07:10"


@pytest.mark.parametrize(("text", "label"), [
    ("박물관 3시로 바꿀까 말까 고민중", Label(decision="proposed", item="TKT-1", after="05-25 15:00", quote="3시로", when="3시로")),
    ("저녁약속이랑 숙소 체크인 둘 다 한시간씩 늦추자",
     Label(decision="proposed", item="APT-1", after="05-24 20:00", quote="한시간씩 늦추자", when="한시간씩 늦추자")),
    ("내일 날씨 보고 박물관 갈지말지 정하자", Label(decision="proposed", item="TKT-1", after=None, quote="갈지말지 정하자")),
])
def test_undecided_or_several_items_stay_clue(gemma, text, label):
    gemma["label"] = label
    assert _run(text)[0].decision == "clue_only_unverified"


def test_asking_the_group_is_still_a_proposal(gemma):
    gemma["label"] = Label(decision="proposed", item="CAR-1", after="05-24 19:30", quote="7시 반으로 바꿀까", when="7시 반으로")
    assert _run("렌카 픽업 7시 반으로 바꿀까 말까 니네 의견?")[0].decision == "change_proposed"


def L(decision, item, after=None, when=None, done=None, quote=None):
    return Label(decision=decision, item=item, after=after, when=when, done=done, quote=quote or when or done or "x")


# 검토에서 찾은 잘못된 확정·틀린 시각(12/21). 어느 것도 확정되면 안 된다(시각을 맞게 읽은 경우만 확정 허용)
@pytest.mark.parametrize(("text", "label", "ok_after"), [
    ("밥약 내일 1시로 옮겨놨어", L("confirmed", "APT-1", "05-25 13:00", "내일 1시로", "옮겨놨어"), "05-25 13:00"),
    ("점약은 내일 점심 1시로 해놨음", L("confirmed", "APT-1", "05-25 13:00", "점심 1시로", "해놨음"), "05-25 13:00"),
    ("밥약 내일 점심 12시로 해놨음", L("confirmed", "APT-1", "05-25 12:00", "점심 12시로", "해놨음"), "05-25 12:00"),
    ("밥약 낮 2시로 옮겨놨어", L("confirmed", "APT-1", "05-25 14:00", "낮 2시로", "옮겨놨어"), "05-25 14:00"),
    ("숙소 체크인 내일 밤 12시까지로 바꿔놨어", L("confirmed", "HTL-1", "05-26 00:00", "내일 밤 12시까지로", "바꿔놨어"), "05-26 00:00"),
    ("박물관 표 이틀 당겼어", L("confirmed", "TKT-1", None, "이틀 당겼어", "당겼어"), None),
    ("밥약 6시간 당겨놨어", L("confirmed", "APT-1", None, "6시간 당겨놨어", "당겨놨어"), None),
    ("밥약 13시로 바꿨어 걔도 좋대", L("confirmed", "APT-1", "05-24 13:00", "13시로", "바꿨어"), None),
    ("저녁 약속 8시로 바꾸긴 했는데 확정은 아직이래", L("confirmed", "APT-1", "05-24 20:00", "8시로", "바꾸긴 했는데"), None),
    ("저녁 약속 8시로 바꾸려고 했는데 걔가 안 된대", L("confirmed", "APT-1", "05-24 20:00", "8시로", "바꾸려고 했는데"), None),
    ("렌카 7시반으로 요청했는데 아직 확답 못 받음", L("confirmed", "CAR-1", "05-24 19:30", "7시반으로"), None),
    ("렌카 업체가 7시반으로 안 바꿔줬어", L("confirmed", "CAR-1", "05-24 19:30", "7시반으로"), None),
    ("걔는 저녁 8시가 좋대", L("confirmed", "APT-1", "05-24 20:00", "저녁 8시"), None),
    ("렌카 7시반으로", L("confirmed", "CAR-1", "05-24 19:30", "7시반으로", "7시반으로"), None),
    ("걔가 저녁 약속 8시로 미루자던데", L("confirmed", "APT-1", "05-24 20:00", "8시로", "미루자던데"), None),
    ("걔가 저녁 약속 8시로 바꾸재", L("confirmed", "APT-1", "05-24 20:00", "8시로", "바꾸재"), None),
    ("렌카 취소 수수료 없대서 그냥 유지하기로 함", L("confirmed", "CAR-1", None, None, "유지하기로 함"), None),
    ("표 환불 안 된대서 그냥 가기로 했어", L("confirmed", "TKT-1", None, None, "가기로 했어"), None),
    ("렌카 받고 나서 저녁 약속 8시로 바꿨어", L("confirmed", "CAR-1", "05-24 20:00", "8시로", "바꿨어", quote="렌카 받고"), None),
    ("숙소 체크아웃 12시로 늦췄어", L("confirmed", "HTL-1", "05-25 00:00", "12시로", "늦췄어"), None),
    ("렌카 반납 9시로 바꿔놨어", L("confirmed", "CAR-1", "05-24 21:00", "9시로", "바꿔놨어"), None),
    ("표 저녁 8시 회차로 바꿔놨어", L("confirmed", "TKT-1", "05-25 08:00", "오후 8시로", "바꿔놨어"), None),
    ("밥약 모레로 옮겼어 시간은 아직 미정", L("confirmed", "APT-1", "05-26 19:00", "모레로", "옮겼어"), None),
    ("KE1207 항공사 사정으로 한 시간 밀렸대 재예약은 안 해도 된대",
     L("confirmed", "FLT-1", "05-24 19:00", "한 시간 밀렸대", "밀렸대"), None),
])
def test_review_findings_never_confirm_wrongly(gemma, text, label, ok_after):
    gemma["label"] = label
    d, _ = _run(text)
    if d.decision == "change_confirmed":
        sc = d.schedule_change
        assert ok_after is not None and sc.item_id == label.item and f"{sc.after:%m-%d %H:%M}" == ok_after, (text, sc)


@pytest.mark.parametrize(("text", "done"), [
    ("저녁 약속 8시로 바꿀 수 있어", "바꿀 수 있어"),
    ("저녁 약속 8시로 바꾸겠습니다", "바꾸겠습니다"),
    ("저녁 약속 8시로 바꾸고 싶었어", "바꾸고 싶었어"),
    ("저녁 약속 8시로 바꾸려 했어", "바꾸려 했어"),
    ("저녁 약속 8시로 바꿀 예정임", "바꿀 예정임"),
    ("저녁 약속 8시로 바꿀 거임", "바꿀 거임"),
    ("저녁 약속 8시 가능함", "가능함"),
    ("저녁 약속 8시도 괜찮음", "괜찮음"),
    ("저녁 약속 8시로 바꿔야 함", "바꿔야 함"),
    ("저녁 약속 8시로 바꿔도 됨", "바꿔도 됨"),
    ("밥약 8시로 해도 되는지 걔한테 물어봤어", "물어봤어"),
    ("밥약 8시로 바꾸자고 말해놨어", "말해놨어"),
    ("밥약 지금 확인하니 8시로 가능", "지금 확인하니"),
    ("저녁 약속 8시로 바꿨었는데 원래대로 7시로 돌림", "바꿨었는데"),
    ("저녁 약속 아직 8시로 안 바꿨어", "안 바꿨어"),
])
def test_wishes_offers_and_reverts_are_not_finished(gemma, text, done):
    gemma["label"] = L("confirmed", "APT-1", "05-24 20:00", "8시로" if "8시로" in text else "8시", done)
    assert _run(text)[0].decision != "change_confirmed"


@pytest.mark.parametrize(("text", "when", "expected"), [
    ("오늘밤 비 온대서 표 1시로 바꿔놨어", "1시로", None),  # 오늘밤은 이유 절의 말: 날짜·때를 정할 수 없어 확정하지 않는다
    ("내일은 다들 바빠서 밥약 1시로 옮겨놨어", "1시로", None),
    ("점심 먹고 박물관 표 9시로 바꿔놨어", "9시로", "05-25 09:00"),  # 표(내일 14:00)의 9시: 점심 때문에 21:00로 읽지 않는다
])
def test_part_of_day_only_from_the_same_clause(gemma, text, when, expected):
    gemma["label"] = L("confirmed", "TKT-1", None, when, "바꿔놨어")
    d, _ = _run(text)
    if d.decision == "change_confirmed":
        assert f"{d.schedule_change.after:%m-%d %H:%M}" == expected


def test_checkout_noon_is_not_read_as_midnight(gemma):
    gemma["label"] = L("proposed", "HTL-1", None, "12시로", None)
    d, _ = _run("숙소 체크아웃 12시로 늦추자")
    assert d.schedule_change is None or d.schedule_change.after is None or d.schedule_change.after.hour == 12


def test_other_ride_is_not_our_flight(gemma):
    gemma["label"] = L("confirmed", "FLT-1", "05-24 19:50", "7시50분꺼", None)
    assert _run("공항철도 놓쳐서 다음꺼 탐 7시50분꺼")[0].decision != "change_confirmed"


def test_passive_past_is_finished(gemma):
    gemma["label"] = L("confirmed", "TKT-1", "05-25 14:30", "30분 늦춰졌어", None)
    d, _ = _run("박물관 30분 늦춰졌어 업체에서 그렇게 해줌")
    assert d.decision == "change_confirmed" and f"{d.schedule_change.after:%m-%d %H:%M}" == "05-25 14:30"


def test_only_asked_is_a_clue(gemma):
    gemma["label"] = L("proposed", "TKT-1")
    assert _run("박물관 다른 날로 바꿀수 있는지 문의만 해둠")[0].decision == "clue_only_unverified"


def test_maybe_unchanged_is_not_dropped(gemma):
    gemma["label"] = L("clue", "TKT-1")
    assert _run("박물관 2시 그대로 갈수도 있고 3시로 바뀔수도 있음")[0].decision == "clue_only_unverified"


def test_typo_name_counts_for_the_model_item(gemma):
    from reroute.gates import local_slack
    assert local_slack.named(next(i for i in _state().items if i.id == "FLT-1"), "비행긔 지연 문자 왔다")


def test_accepting_a_request_is_finished(gemma):
    gemma["label"] = L("confirmed", "TKT-1", "05-25 13:00", "1시로", "알겠다고 했어")
    d, _ = _run("박물관에서 1시로 땡겨달래서 알겠다고 했어")
    assert d.decision == "change_confirmed" and f"{d.schedule_change.after:%m-%d %H:%M}" == "05-25 13:00"


def test_checkout_is_after_checkin(gemma):
    gemma["label"] = L("proposed", "HTL-1", None, "12시로")
    d, _ = _run("숙소 체크아웃 12시로 늦춰달라고 하자")
    sc = d.schedule_change
    assert sc is None or sc.after is None or f"{sc.after:%m-%d %H:%M}" == "05-25 12:00"


# 3차 검토(12/21)
@pytest.mark.parametrize(("text", "label"), [
    ("밥약 8시로 바뀐 것 같음", L("confirmed", "APT-1", "05-24 20:00", "8시로", "바뀐 것 같음")),
    ("렌카 8시로 바꾸는 게 나음", L("confirmed", "CAR-1", "05-24 20:00", "8시로", "바꾸는 게 나음")),
    ("표 내일 아침 8시로", L("confirmed", "TKT-1", "05-25 08:00", "내일 아침 8시로", "내일 아침")),
    ("렌카는 취소했고 비행기 9시로 늦어짐", L("confirmed", "FLT-1", "05-24 21:00", "9시로", "늦어짐")),
    ("숙소 체크아웃 오늘 밤 10시로 당겨놨어", L("confirmed", "HTL-1", None, "오늘 밤 10시로", "당겨놨어")),
    ("렌카 픽업 7시반 변경 완료 안 됨", L("confirmed", "CAR-1", "05-24 19:30", "7시반", "완료 안 됨")),
    ("아침에 통화해서 표 8시꺼로 바꿔놨어", L("confirmed", "TKT-1", "05-25 08:00", "8시꺼로", "바꿔놨어")),
])
def test_third_review_never_confirms(gemma, text, label):
    gemma["label"] = label
    assert _run(text)[0].decision != "change_confirmed"


@pytest.mark.parametrize("label", [L("clue", "APT-1"), L("proposed", "APT-1", None, "8시로"),
                                   L("confirmed", "CAR-1", "05-24 20:00", "8시로", "미뤘어")])
def test_other_ride_keeps_the_model_downgrade(gemma, label):
    gemma["label"] = label
    assert _run("셔틀 놓쳐서 저녁 약속 8시로 미뤘어")[0].decision != "change_confirmed"


def test_from_to_is_not_a_range(gemma):
    gemma["label"] = L("confirmed", "APT-1", "05-24 20:00", "8시로", "바꿨어")
    d, _ = _run("밥약 7시에서 8시로 바꿨어")
    assert d.decision == "change_confirmed" and f"{d.schedule_change.after:%H:%M}" == "20:00"


def test_checkout_without_day_is_the_next_morning(gemma):
    gemma["label"] = L("proposed", "HTL-1", None, "10시로")
    d, _ = _run("숙소 체크아웃 10시로 당기자")
    sc = d.schedule_change
    assert sc is None or sc.after is None or f"{sc.after:%m-%d %H:%M}" == "05-25 10:00"


@pytest.mark.parametrize(("text", "label", "confirmed"), [
    ("걔가 밥약 미루재 자기는 8시가 좋대", L("confirmed", "APT-1", "05-24 20:00", "8시가", "좋대"), False),
    ("걔가 저녁 8시로 바꿔달래 자기가 ㅇㅋ래", L("confirmed", "APT-1", "05-24 20:00", "8시로", "ㅇㅋ래"), False),
    ("저녁 8시로 바꾸자고 말했더니 걔도 좋대", L("confirmed", "APT-1", "05-24 20:00", "8시로", "걔도 좋대"), True),
])
def test_someone_elses_agreement_vs_the_askers_own_wish(gemma, text, label, confirmed):
    gemma["label"] = label
    assert (_run(text)[0].decision == "change_confirmed") is confirmed


def test_moving_phrase_is_not_a_no_change_confirmation(gemma):
    # "렌카는 그대로야"가 있어도 밥약을 옮겼다는 말은 버리지 않는다
    gemma["label"] = L("confirmed", "APT-1", None, "한 시간 미뤄", "미뤄놨어")
    assert _run("렌카는 그대로야 밥약은 한 시간 미뤄놨어")[0].decision != "ignore_private"


def test_flight_news_stays_a_clue_even_if_model_says_unrelated(gemma):
    gemma["label"] = Label(decision="none", item=None, after=None, quote="비행기 1시간 지연이래")
    d, _ = _run("비행기 1시간 지연이래")
    assert d.decision == "clue_only_unverified" and d.schedule_change.item_id == "FLT-1"


@pytest.mark.parametrize("text", ["루티 렌카 예약 취소해줄 수 있어?", "렌카 취소해줌?"])
def test_asking_the_assistant_is_a_command(text):
    assert channel_filter.COMMAND.search(text)


def test_clock_wins_over_day_only_move(gemma):
    gemma["label"] = Label(decision="proposed", item="TKT-1", after="05-24 17:00", quote="오늘 5시로 가자", when="오늘 5시로")
    d, _ = _run("박물관 내일말고 오늘 5시로 가자 시간 남는데")
    assert d.decision == "change_proposed" and f"{d.schedule_change.after:%m-%d %H:%M}" == "05-24 17:00"


def test_relative_time_beats_the_model_time(gemma):
    gemma["label"] = Label(decision="proposed", item="APT-1", after="05-24 21:00", quote="30분만 늦추자")
    d, _ = _run("그건 그렇고 밥약 30분만 늦추자")
    assert d.decision == "change_proposed" and f"{d.schedule_change.after:%H:%M}" == "19:30"


@pytest.mark.parametrize(("item_id", "phrase", "expected"), [
    ("HTL-1", "새벽 1시까지", "05-25 01:00"), ("HTL-1", "열한시 반까지로", "05-24 23:30"), ("HTL-1", "자정까지", "05-25 00:00"),
    ("HTL-1", "1시까지", "05-25 01:00"), ("FLT-1", "아홉시 반", "05-24 21:30"), ("FLT-1", "18:40으로", "05-24 18:40"),
    ("FLT-1", "오후 네시", "05-24 16:00"), ("APT-1", "8시로", "05-24 20:00"), ("APT-1", "한 시간 뒤로", "05-24 20:00"),
    ("TKT-1", "오전 열한시로", "05-25 11:00"), ("TKT-1", "세시 타임으로", "05-25 15:00"), ("TKT-1", "모레 같은 시간", "05-26 14:00"),
    ("APT-1", "오전 8시", None),  # 지난 시각
    ("APT-1", "내일로 미룰까? 시간은 똑같이 일곱시로", "05-25 19:00"), ("HTL-1", "내일 열한시", "05-25 23:00"),
    ("APT-1", "빨리", None),
])
def test_time_phrase_is_computed_by_code(item_id, phrase, expected):
    from zoneinfo import ZoneInfo
    item = next(i for i in _state().items if i.id == item_id)
    got = local_slack.from_phrase(item, phrase, NOW, ZoneInfo("Asia/Seoul"))
    assert (got.strftime("%m-%d %H:%M") if got else None) == expected


def test_evening_time_for_a_midnight_deadline_is_the_day_before():
    from zoneinfo import ZoneInfo
    state = _state()
    hotel = next(i for i in state.items if i.id == "HTL-1")
    hotel.checkin_until = "2027-05-25T00:00:00+09:00"  # 자정 마감
    zone = ZoneInfo("Asia/Seoul")
    assert f"{local_slack.from_phrase(hotel, '밤 11시로', NOW, zone):%m-%d %H:%M}" == "05-24 23:00"
    assert f"{local_slack.from_phrase(hotel, '새벽 1시까지', NOW, zone):%m-%d %H:%M}" == "05-25 01:00"
    assert f"{local_slack.from_phrase(hotel, '내일 밤 11시로', NOW, zone):%m-%d %H:%M}" == "05-25 23:00"


def test_model_reads_the_phrase_and_code_computes_the_time(gemma):
    # Gemma가 날짜를 틀리게 계산해도(05-24 01:00) 옮긴 구절로 코드가 계산한다
    gemma["label"] = Label(decision="confirmed", item="HTL-1", after="05-24 01:00", quote="숙소 check-in 새벽 1시까지 OK래",
                           done="OK래", when="새벽 1시까지")
    d, _ = _run("숙소 check-in 새벽 1시까지 OK래 프런트에 메모 남겨둔대")
    assert d.decision == "change_confirmed" and f"{d.schedule_change.after:%m-%d %H:%M}" == "05-25 01:00"
    gemma["label"] = Label(decision="confirmed", item="HTL-1", after="05-24 01:00", quote="새벽 1시까지", when="새벽 3시까지")
    d, _ = _run("숙소 check-in 새벽 1시까지 OK래")  # 원문에 없는 구절은 쓰지 않는다
    assert d.decision != "change_confirmed"
    gemma["label"] = Label(decision="confirmed", item="APT-1", after="05-24 20:00", quote="8시로 하자", done="하자", when="8시로")
    d, _ = _run("밥약 8시로 하자 어때")  # 근거 구절이 권하는 말이면 끝난 일이 아니다
    assert d.decision == "change_proposed"


def test_model_reading_decides_clue_level_messages(gemma):
    gemma["label"] = Label(decision="clue", item=None, after=None, quote="뭘 미룰지 모르겠다")
    d, _ = _run("오늘 뭐 하나 미뤄야 될 거 같은데 뭘 미룰지 모르겠다")
    assert d.decision == "clue_only_unverified" and [c.quote for c in d.citations] == ["뭘 미룰지 모르겠다"]
    gemma["label"] = Label(decision="none", item=None, after=None, quote="엄마 비행기")
    assert _run("엄마 비행기 김포에서 여섯시 반 출발이래 무사히 가셨으면")[0].decision == "ignore_private"
    gemma["label"] = Label(decision="none", item=None, after=None, quote="저녁 9시로 바꿨어")
    assert _run("저녁 9시로 바꿨어")[0].decision == "clue_only_unverified"  # 규칙이 읽은 변화는 버리지 않고 사람 확인


def test_unchanged_confirmation_is_not_raised(gemma):
    gemma["label"] = Label(decision="clue", item="CAR-1", after=None, quote="렌카 시간 그대로야 변경 없음")
    assert _run("렌카 시간 그대로야 변경 없음")[0].decision == "ignore_private"
    gemma["label"] = Label(decision="clue", item="APT-1", after=None, quote="저녁 약속 안 바뀜")
    assert _run("저녁 약속 안 바뀜 다들 걱정 ㄴㄴ")[0].decision == "ignore_private"
    gemma["label"] = Label(decision="confirmed", item="HTL-1", after="05-24 23:00", quote="체크인 마감 11시 그대로래")
    assert _run("체크인 마감 11시 그대로래 호텔에 확인함")[0].decision == "ignore_private"
    gemma["label"] = Label(decision="clue", item="APT-1", after=None, quote="8시로 미룰까 했는데 그냥 원래대로")
    assert _run("밥약 8시로 미룰까 했는데 그냥 원래대로 그대로 가자")[0].decision == "clue_only_unverified"
    for text in ("박물관 2시 그대로 갈지 3시로 바꿀지 고민중", "숙소 그대로 가자 취소하지 말고", "박물관 시간 바꿀까 했는데 그냥 내일 2시 그대로 가자"):
        gemma["label"] = Label(decision="clue", item="TKT-1" if "박물관" in text else "HTL-1", after=None, quote=text[:6])
        assert _run(text)[0].decision == "clue_only_unverified", text  # 따져 본 끝에 그대로: 사람이 볼 단서


@pytest.mark.parametrize(("text", "label", "expected"), [
    ("박물관 2시나 3시로 옮길 수 있는지 물어보는 중", Label(decision="proposed", item="TKT-1", after="05-25 14:00",
                                                quote="2시나 3시로", when="2시나 3시로"), "clue_only_unverified"),
    ("숙소 체크인 자정까지로 연장해줬대", Label(decision="confirmed", item="HTL-1", after="05-24 24:00",
                                        quote="자정까지로 연장해줬대", done="연장해줬대"), "change_confirmed"),
])
def test_range_and_midnight_written_as_24(gemma, text, label, expected):
    gemma["label"] = label
    assert _run(text)[0].decision == expected


def test_korean_numeral_clock_reaches_the_model():
    assert local_slack.mentions_item("열두시로 당겼어 오후에 일있대서", _state())
    assert local_slack.mentions_item("오늘 일정 전체적으로 좀 밀릴 것 같은 느낌", _state())


def test_prompt_lists_chat_nicknames_for_items():
    prompt = local_slack.system(_state(), NOW)
    assert "밥약" in prompt and "렌카" in prompt and "비행기" in prompt


@pytest.mark.parametrize(("text", "mentioned"), [
    ("렌카 그냥 내일 돌려주면 안됨?", True), ("해솔 사장님 좋으시던데", True), ("박물관 굳이?", True),
    ("차는 내일 받으면 안돼? 오늘은 택시 타고", True), ("오늘 뭐 하나 미뤄야 될 거 같은데", True),
    ("배터리 10퍼 남음 충전기 누구 있어?", False), ("점심 뭐먹지", False), ("녹차 라떼 마실 사람", False),
    ("표 1시간 당겼어 사이트에서 바로 바뀌더라", True), ("밥 일곱시 반으로 확정", True), ("투표하자 저녁 메뉴", True),
    ("투표로 정하자", False),
])
def test_mentions_item_by_name_or_chat_nickname(text, mentioned):
    assert local_slack.mentions_item(text, _state()) is mentioned


def test_chatter_without_our_items_is_not_sent_to_the_model(monkeypatch, gemma):
    monkeypatch.setattr(local_slack, "ask", lambda *a: pytest.fail("우리 일정 이야기가 없는 잡담은 모델에 보내지 않음"))
    assert _run("배터리 10퍼 남음 충전기 누구 있어?")[0].decision == "ignore_private"


def test_chatter_about_our_items_still_gets_a_second_look(monkeypatch, gemma):
    text = "렌트카 반납 그냥 내일로 하면 안됨? 오늘 너무 빡세"  # 규칙은 잡담으로 버리는 말
    asked = []
    label = Label(decision="proposed", item="CAR-1", after=None, quote="반납 그냥 내일로 하면 안됨?")
    monkeypatch.setattr(local_slack, "ask", lambda t, s, n, context=None: (asked.append(t), label)[1])
    d, _ = _run(text)
    assert asked == [text] and d.decision == "change_proposed"


def test_quote_must_be_in_message_and_sensitive_is_never_sent(monkeypatch, gemma):
    monkeypatch.setattr(local_slack, "ask", lambda *a: pytest.fail("민감한 말은 모델에 보내지 않음"))
    assert _run("주민번호 900101-1234567 보내줘")[0].decision == "ignore_sensitive"


@pytest.mark.parametrize(("after", "expected"), [("05-24 07:30", "19:30"), ("05-24 20:00", "20:00"),
                                                  ("05-25 10:00", "10:00"), ("05-24 13:00", None), ("5월", None)])
def test_after_reads_evening_for_past_morning_clock(after, expected):
    got = local_slack.after(Label(decision="proposed", item="APT-1", after=after, quote="x"), _state(), NOW)
    assert (got.strftime("%H:%M") if got else None) == expected


def test_tier_is_recorded_and_disagreement_is_shown(gemma):
    text = "저녁 약속 8시로 바꿨어"
    gemma["label"] = None  # 모델이 답하지 않음 → 규칙 결과 그대로
    _, state = _run(text)
    assert channel_filter.changes(state)[-1]["tier"] == "rule"
    gemma["label"] = Label(decision="confirmed", item="APT-1", after="05-24 20:00", quote="8시로 바꿨어")
    d, state = _run(text)
    assert channel_filter.changes(state)[-1]["tier"] == "rule" and local_slack.DIFFERENT not in d.reason
    gemma["label"] = Label(decision="proposed", item="APT-1", after=None, quote="8시로 바꿨어")
    d, state = _run(text)
    record = channel_filter.changes(state)[-1]
    assert (record["tier"], record["rule_status"], record["status"]) == ("local", "confirmed", "proposed")
    assert local_slack.DIFFERENT in d.reason


def test_disagreement_keeps_the_rule_why(gemma):
    """why는 다른 단계가 정해 둔 말로 비교한다(아파서·반대 등). 로컬 모델이 상태만 낮추고 why는 규칙 것 그대로."""
    rule, state = _run("저녁 약속 8시로 바꿨어")
    sick = rule.schedule_change.model_copy(update={"why": "아파서"})
    gemma["label"] = Label(decision="clue", item="APT-1", after=None, quote="8시로 바꿨어")
    got = local_slack.review(_msg("저녁 약속 8시로 바꿨어", 1), state, sick)
    assert (got.status, got.why) == ("clue", "아파서")
    assert local_slack.tier(sick, got) == {"tier": "local", "rule_status": "confirmed"}
    assert local_slack.tier(sick, sick) == {"tier": "rule"}


def test_model_item_wins_only_when_its_name_is_in_the_text(gemma):
    rule, state = _run("저녁 약속 5시로 바꾸자")
    guessed = rule.schedule_change  # 규칙이 점심·저녁 약속으로 짐작한 제안(17:00)
    gemma["label"] = Label(decision="proposed", item="TKT-1", after="05-25 17:00", quote="박물관 표 5시로 바꾸자", when="5시로")
    got = local_slack.review(_msg("박물관 표 5시로 바꾸자", 1), state, guessed)
    assert (got.item_id, got.status, f"{got.after:%m-%d %H:%M}") == ("TKT-1", "proposed", "05-25 17:00")
    gemma["label"] = Label(decision="proposed", item="TKT-1", after="05-25 17:00", quote="5시로 바꾸자", when="5시로")
    got = local_slack.review(_msg("저녁 약속 5시로 바꾸자", 2), state, guessed)
    assert (got.item_id, got.status) == ("APT-1", "clue")  # 규칙이 고른 일정의 이름이 원문에 있으면 사람 확인


def test_personal_reasons_are_never_sent_to_the_model(monkeypatch, gemma):
    monkeypatch.setattr(local_slack, "ask", lambda *a: pytest.fail("병원·아픈 사정이 든 말은 모델에 보내지 않음"))
    assert _run("병원 가야 해서 저녁 약속 8시로 바꿨어")[0].decision == "change_confirmed"


def test_reading_the_rule_missed_is_marked_local_even_after_agreement(gemma, monkeypatch):
    text = "그건 그쪽이랑 얘기해봄 ㅋㅋ 8시 어떰"
    gemma["label"] = Label(decision="proposed", item="APT-1", after="05-24 20:00", quote="8시 어떰")
    d, state = _run(text)
    assert d.decision == "change_proposed" and local_slack.READ_BY_LOCAL in d.reason
    assert (channel_filter.changes(state)[-1]["tier"], channel_filter.changes(state)[-1]["rule_status"]) == ("local", None)
    gemma["label"] = None
    seen = []
    monkeypatch.setattr(local_slack, "stance", lambda text, who, proposal, context, now: seen.append(context) or ("agree", 1))
    reply = channel_filter.handle(_msg("ㅇㅋ", 1).model_copy(update={"author": "동행자B"}), state)
    assert reply.decision == "change_confirmed"  # 확정은 사람의 동의로, 항목·시각은 로컬 모델이 읽은 값
    assert channel_filter.changes(state)[-1]["tier"] == "local" and local_slack.READ_BY_LOCAL in reply.reason
    assert seen == [[f"[1] 동행자A ({parse_aware(_msg('', 0).occurred_at):%H:%M}): {text}"]]  # 앞 대화 원문을 번호와 함께 넘긴다


def _proposed(text="저녁 약속 9시로 미루자"):
    state = _state()
    channel_filter.handle(_msg(text, 0), state)
    return state


@pytest.mark.parametrize(("answer", "decision", "why"), [
    (("agree", 1), "change_confirmed", None),                      # 제안 줄([1])에 단 동의 → 확정
    (("agree", None), "clue_only_unverified", channel_filter.GEMMA_MISSING),  # 무엇에 대한 대답인지 못 짚음 → 확정하지 않음
    (("agree", 2), None, None),                                    # 다른 줄에 단 "좋아"("협재 해변?") → 이 제안과 무관
    (("unrelated", 1), None, None),                                # "그래 바다앞 가게 찾아보자"
    (("disagree", 1), "clue_only_unverified", local_slack.DIFFERENT),  # 낱말은 동의, Gemma는 반대 → 사람이 확인
    (None, "clue_only_unverified", channel_filter.GEMMA_MISSING),  # Gemma 답 없음 → 규칙만으로 확정하지 않음
])
def test_gemma_reads_what_a_reply_answers(gemma, monkeypatch, answer, decision, why):
    state = _proposed()
    channel_filter.handle(_msg("협재 해변?", 1).model_copy(update={"author": "동행자C"}), state)
    monkeypatch.setattr(local_slack, "stance", lambda *a: answer)
    d = channel_filter.handle(_msg("좋아", 2).model_copy(update={"author": "동행자B"}), state)
    if decision is None:
        assert d.schedule_change is None or d.schedule_change.status != "confirmed"
        assert d.decision != "change_confirmed"
    else:
        assert d.decision == decision
        assert why is None or d.schedule_change.why == why


def test_thread_reply_sees_the_root_proposal(gemma, monkeypatch):
    """스레드 답글("좋아")의 앞 대화에는 스레드 원글(제안)이 [1]로 들어간다. 원글은 대화방에, 답글은 스레드에 따로 쌓인다."""
    state = _proposed()
    channel_filter.handle(_msg("협재 해변?", 1).model_copy(update={"author": "동행자C"}), state)  # 대화방의 다른 글은 섞지 않는다
    seen = []
    monkeypatch.setattr(local_slack, "stance", lambda text, who, proposal, context, now: seen.append(context) or ("agree", 1))
    reply = _msg("좋아", 2).model_copy(update={"author": "동행자B", "thread": "C/0"})
    assert channel_filter.handle(reply, state).decision == "change_confirmed"
    assert len(seen[0]) == 1 and seen[0][0].startswith("[1] 동행자A") and "미루자" in seen[0][0]
    more = _msg("나도", 3).model_copy(update={"author": "동행자C", "thread": "C/0"})
    lines = channel_filter.recent(more, state)
    assert [line.split(" ", 2)[1] for line in lines] == ["동행자A", "동행자B"]  # 두 번째 답글부터는 원글 + 앞 답글


def test_reply_words_are_judged_by_rules_when_gemma_is_off(monkeypatch):
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    monkeypatch.setattr(local_slack, "stance", lambda *a: pytest.fail("꺼져 있으면 부르지 않는다"))
    state = _proposed()
    assert channel_filter.handle(_msg("ㅇㅋ", 1).model_copy(update={"author": "동행자B"}), state).decision == "change_confirmed"


def test_raw_lines_stay_in_memory_only(gemma, monkeypatch):
    state = _proposed("병원 가야 해서 저녁 약속 9시로 미루자")
    channel_filter.handle(_msg("ㅇㅋ", 1).model_copy(update={"author": "동행자B"}), state)
    stored = json.dumps(channel_filter.changes(state), ensure_ascii=False, default=str)
    assert "병원 가야 해서 저녁" not in stored and "미루자" not in stored  # 감지 기록(저장되는 것)에는 원문이 없다
    lines = channel_filter.recent(_msg("다음", 2), state)
    assert lines and not any("병원" in line for line in lines)  # 사정("병원 가야 해서")이 담긴 말은 앞 대화에도 넣지 않는다


def _ollama(monkeypatch, content=None, error=None):
    """Ollama 대신 답하는 가짜 연결. 받은 주소·https 여부·시간 제한·요청 본문과 warm 호출 수를 seen에 남긴다."""
    seen = {"warm": 0}

    class Connection:
        secure = False

        def __init__(self, host, port, timeout):
            seen.update(host=host, port=port, timeout=timeout, secure=self.secure)

        def request(self, method, path, body, headers):
            if error:
                raise error
            seen.update(path=path, payload=json.loads(body))

        def getresponse(self):
            return SimpleNamespace(status=200, read=lambda _n=None: json.dumps({"message": {"content": content}}).encode())

        def close(self):
            pass

    class SecureConnection(Connection):
        secure = True

    monkeypatch.setattr(local_slack, "HTTPConnection", Connection)
    monkeypatch.setattr(local_slack, "HTTPSConnection", SecureConnection)
    monkeypatch.setattr(local_slack, "warm", lambda: seen.update(warm=seen["warm"] + 1))
    return seen


def _answer(**values):
    return json.dumps({"decision": "proposed", "item": "APT-1", "after": "05-24 20:00", "quote": "8시로 미루자"} | values)


def test_ask_waits_briefly_and_keeps_the_model_loaded(monkeypatch):
    seen = _ollama(monkeypatch, _answer())
    label = local_slack.ask("저녁 약속 8시로 미루자", _state(), NOW)
    assert (label.decision, label.item, label.after) == ("proposed", "APT-1", "05-24 20:00")
    assert (seen["secure"], seen["host"], seen["port"], seen["path"]) == (False, "127.0.0.1", 11434, "/api/chat")
    assert seen["timeout"] == local_slack.TIMEOUT <= 10  # 메시지마다 기다려도 슬랙 처리가 크게 밀리지 않게
    assert seen["payload"]["model"] == local_slack.DEFAULT_MODEL
    assert seen["payload"]["keep_alive"] == -1 and seen["payload"]["think"] is False


@pytest.mark.parametrize("lines", [0, 1, 3])
def test_stance_can_only_point_at_lines_that_exist(monkeypatch, lines):
    """제안이 앞 대화의 유일한 줄이면 Gemma가 "[1] … (12:44)"를 1244로 답해 동의를 놓쳤다. 있는 번호만 고르게 한다."""
    seen = _ollama(monkeypatch, json.dumps({"answers": None, "stance": "agree"}))
    context = [f"[{n}] 동행자A (12:44): 저녁 7시로 미루자" for n in range(1, lines + 1)]
    assert STANCE("좋아", "동행자B", "제안", context, NOW) == ("agree", None)
    schema = seen["payload"]["format"]
    assert schema["properties"]["answers"] == {"enum": [*range(1, lines + 1), None]}
    assert schema["required"] == ["answers", "stance"]


@pytest.mark.parametrize(("url", "where"), [
    ("http://localhost:11434", (False, "127.0.0.1", 11434, "/api/chat")),  # IPv6로 먼저 잇느라 2초 늦지 않게
    ("http://100.101.102.103:11434", (False, "100.101.102.103", 11434, "/api/chat")),  # Tailscale
    ("http://192.168.0.7:11434/", (False, "192.168.0.7", 11434, "/api/chat")),  # 같은 사설망
    ("https://models.example.com/ollama", (True, "models.example.com", 443, "/ollama/api/chat")),  # https 프록시 뒤
])
def test_model_server_and_name_come_from_slack_only_settings(monkeypatch, url, where):
    monkeypatch.setenv("REROUTE_LOCAL_SLACK_URL", url)
    monkeypatch.setenv("REROUTE_LOCAL_SLACK_MODEL", "gemma4:12b")
    monkeypatch.setenv("LOCAL_MODEL", "gemma3:4b")  # 챗봇용 설정은 슬랙 판정과 상관없다
    monkeypatch.setenv("LOCAL_MODEL_URL", "http://127.0.0.1:9999/v1")
    seen = _ollama(monkeypatch, _answer())
    assert local_slack.ask("저녁 약속 8시로 미루자", _state(), NOW) is not None
    assert (seen["secure"], seen["host"], seen["port"], seen["path"]) == where
    assert seen["payload"]["model"] == "gemma4:12b"


@pytest.mark.parametrize("url", [
    "http://models.example.com:11434",  # 인터넷 주소를 http로: 원문이 평문으로 지나간다
    "http://8.8.8.8:11434", "http://[2001:4860::8888]:11434",
    "http://user:pw@10.0.0.1:11434",  # 계정을 주소에 넣지 않는다
    "ftp://10.0.0.1", "http://10.0.0.1:99999", "http://10.0.0.1:11434?x=1", "주소 아님",
])
def test_unsafe_model_server_turns_the_second_look_off(monkeypatch, gemma, url):
    monkeypatch.setenv("REROUTE_LOCAL_SLACK_URL", url)
    monkeypatch.setattr(local_slack, "ask", lambda *a: pytest.fail("받을 수 없는 주소로는 원문을 보내지 않음"))
    assert not local_slack.enabled()
    assert _run("저녁 약속 8시로 바꿨어")[0].decision == "change_confirmed"  # 규칙 결과 그대로


@pytest.mark.parametrize(("content", "error"), [
    (_answer(quote="9시로 미루자"), None),  # 원문에 없는 인용
    (_answer(item="APT-404"), None),  # 없는 항목
    ("JSON 아님", None),
    (None, TimeoutError("timed out")),  # 시간 제한을 넘김
    (None, ConnectionRefusedError()),  # Ollama가 꺼져 있음
])
def test_ask_gives_up_so_the_rule_result_stands(monkeypatch, content, error):
    seen = _ollama(monkeypatch, content, error)
    assert local_slack.ask("저녁 약속 8시로 미루자", _state(), NOW) is None
    assert seen["warm"] == (1 if isinstance(error, TimeoutError) else 0)  # 시간을 넘기면 뒤에서 모델을 올려 둔다


def test_warm_loads_the_model_in_the_background_one_at_a_time(monkeypatch):
    started = []

    class Thread:  # 뒤에서 돌리는 대신 바로 돌려 본다
        def __init__(self, target, name, daemon):
            assert daemon
            started.append(target)

        def start(self):
            started[-1]()

    seen = _ollama(monkeypatch)
    monkeypatch.setattr(local_slack.threading, "Thread", Thread)
    monkeypatch.setenv("REROUTE_LOCAL_SLACK_URL", "http://10.0.0.5:11434")  # 판정과 같은 서버·모델을 올린다
    monkeypatch.setenv("REROUTE_LOCAL_SLACK_MODEL", "gemma4:12b")
    WARM()
    assert (seen["host"], seen["path"]) == ("10.0.0.5", "/api/generate")
    assert seen["payload"] == {"model": "gemma4:12b", "keep_alive": -1}
    assert seen["timeout"] == local_slack.WARM_TIMEOUT > local_slack.TIMEOUT
    assert local_slack._warming.acquire(blocking=False)  # 끝나면 다음 warm을 받을 수 있다
    try:
        WARM()  # 이미 올리는 중이면 새로 시작하지 않는다
        assert len(started) == 1
    finally:
        local_slack._warming.release()


def test_tied_time_becomes_a_question(gemma):
    # 원래 시각에서 똑같이 떨어진 두 시각: 확정하지 않고 루티가 사용자에게 묻는다(끝난 일로 읽었으면 고른 뒤 확정 후보)
    gemma["label"] = L("confirmed", "TKT-1", "05-25 08:00", "8시꺼로", "바꿔놨어")
    state = _state()
    d, _ = _run("아침에 통화해서 표 8시꺼로 바꿔놨어", state)
    assert d.decision != "change_confirmed"
    record = channel_filter.changes(state)[-1]
    assert record["question"].endswith("중 언제인가요?") and len(record["options"]) == 2 and record["confirm"] is True


def test_flight_news_asks_for_the_airline_mail(gemma):
    gemma["label"] = L("none", None)
    state = _state()
    d, _ = _run("비행기 1시간 지연된대", state)
    assert d.decision == "clue_only_unverified"
    assert channel_filter.changes(state)[-1]["question"] == channel_filter.FLIGHT_QUESTION


# #288 리뷰: 민감한 문장은 로컬 모델(원격 서버일 수 있다)에 보내지 않고, 값은 결정·기록·메모리 어디에도 남지 않는다
SECRET_TEXTS = [
    "숙소 비번 TEST4321 저녁 약속 8시로 미루자",
    "TEST4321 저녁 약속 8시로 미루자 숙소 비번이야",
    "내 번호 010-1234-5678로 연락해 저녁 8시에 보자",
    "비행기 한시간 미뤘음 수수료 3만원 TEST4321",  # 규칙 낱말이 없어 예전엔 로컬 모델(_second_look)로 갔다
]


@pytest.mark.parametrize("text", SECRET_TEXTS)
def test_sensitive_text_never_reaches_the_model_or_the_records(gemma, monkeypatch, text):
    monkeypatch.setattr(local_slack, "ask", lambda *a: pytest.fail("민감한 문장을 모델에 보냄"))
    state = _state()
    d, _ = _run(text, state)
    secret = "TEST4321" if "TEST4321" in text else "5678"
    kept = json.dumps([d.model_dump(mode="json"), channel_filter.changes(state), state.model_dump(mode="json")],
                      ensure_ascii=False, default=str)
    assert secret not in kept and d.citations == []
    assert not local_slack._answers and not local_slack._asks


def test_sensitive_scenario_run_records_keep_no_number(gemma, monkeypatch, tmp_path):
    from reroute.pipeline.runner import replay

    def ask(text, state, now, context=None):  # 다른 메시지(시각 없는 미루기·결항 소문)는 모델이 봐도 된다
        assert "5678" not in text, "민감한 문장을 모델에 보냄"
        assert "5678" not in "\n".join(context or []), "앞 대화에 민감한 번호가 섞임"

    monkeypatch.setattr(local_slack, "ask", ask)
    out = replay("E38", runs_dir=tmp_path)
    assert {line["event_id"]: line["decision"] for line in out["log"]}["EVT-E38-2"] == "change_proposed"
    for path in (out["path"], out["path"].with_suffix(".state.json")):
        assert "1234-5678" not in path.read_text(encoding="utf-8"), path.name


@pytest.mark.parametrize("text,label,decision,after", [
    # 확정했다는 말을 부정함, 전해 들은 항공 소식, 말한 사람 혼자의 약속: 모델이 확정이라 읽어도 확정하지 않는다
    ("저녁 약속 8시로 확정된 거 아니야", L("confirmed", "APT-1", "05-24 20:00", "8시로 확정된", "확정된 거 아니야"), "change_proposed", None),
    ("비행기 9시로 바꿨대, 저녁 약속은 그대로", L("confirmed", "FLT-1", "05-24 21:00", "9시로", "바꿨대"), "change_proposed", None),
    ("나 저녁 약속 취소했어. 이제 너희랑 놀 수 있어", L("confirmed", "APT-1", "취소", "저녁 약속 취소했어", "취소했어"),
     "clue_only_unverified", None),
    # "10분 전"은 그 시각에서 뺀다. 70분은 없는 분이다
    ("약속 8시 15분 전으로 미루자", L("proposed", "APT-1", None, "8시 15분 전으로"), "change_proposed", "19:45"),
    ("저녁 약속 7시 10분 전으로 당기자", L("proposed", "APT-1", None, "7시 10분"), "change_proposed", "18:50"),
    ("저녁 약속 8시 70분 전으로 하자", L("proposed", "APT-1", None, "8시 70분 전으로"), "change_proposed", None),
])
def test_not_settled_and_minutes_before(gemma, text, label, decision, after):
    gemma["label"] = label
    d, _ = _run(text)
    assert d.decision == decision
    if after:
        assert f"{d.schedule_change.after:%H:%M}" == after
    if "70분" in text:
        assert d.schedule_change.after is None
