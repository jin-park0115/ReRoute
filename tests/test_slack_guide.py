"""루티 안내(slack_guide): 판정을 사람 말로 옮기기만 한다. Gemma 문장은 판정에 없는 시각·사람·반영했다는 말이 있으면 버린다."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from reroute.gates import local_slack
from reroute.pipeline import slack_guide

ZONE = ZoneInfo("Asia/Seoul")
AT = datetime(2027, 1, 15, 21, 0, tzinfo=ZONE)
ROW = {"event_id": "e1", "item_id": "APT-1", "change": "changed", "after": AT.isoformat(), "status": "proposed"}


class Item:
    def __init__(self, type_="appointment", status="active"):
        self.type, self.status, self.id = type_, status, "APT-1"


def notice(phase):
    return {"title": "동문 흑돼지집", "phase": phase, "label": phase}


@pytest.fixture(autouse=True)
def clean():
    slack_guide.forget()
    yield
    slack_guide.forget()


def test_template_reads_naturally_without_gemma(monkeypatch):
    monkeypatch.delenv("REROUTE_LOCAL_SLACK", raising=False)
    said = slack_guide.template(notice("conflict"), ROW, "동행자-50ed", "동행자-1a2b", AT)
    assert said == "동행자-50ed님이 동문 흑돼지집 일정을 21:00로 바꾸자고 했고, 동행자-1a2b님이 반대했어요. 어떻게 할까요?"
    quiet = slack_guide.template(notice("clue"), {**ROW, "after": None, "trip_check": "x"}, "동행자-50ed", None, None, asks=False)
    assert quiet == "동행자-50ed님이 동문 흑돼지집 이야기를 했는데, 이 여행 이야기인지 확실하지 않아요."  # 고를 것이 없으면 묻지 않는다
    assert slack_guide.text(("k",), "facts", said, "e1") == said


@pytest.mark.parametrize(("said", "ok"), [
    ("동행자-50ed님이 저녁 약속을 오후 9시로 미루자고 했는데 동행자-1a2b님이 반대했어요. 그대로 둘까요?", True),
    ("저녁 약속을 8시로 미루자는 이야기가 있었어요.", False),           # 판정에 없는 시각
    ("동행자-50ed님 제안대로 21:00로 바꿨어요.", False),                # 반영했다는 말
    ("동행자-9999님이 반대했어요.", False),                             # 없는 사람
    ("동행자-50ed님이 제안하셨어요. 아직 앱 일정에는 반영되지 않았답니다.", False),  # 군더더기
    ("동행자-50ed님이 제안했어요. 추가로 드릴 말씀은 없어요.", False),
    ("바꿀까요? 아니면 그대로 둘까요?", False),                          # 두 번 묻기
    (None, False),
])
def test_gemma_sentence_is_checked(said, ok):
    told = slack_guide.facts(notice("conflict"), ROW, "동행자-50ed", "동행자-1a2b", "19:00", AT)
    assert slack_guide.checked(said, told, ["[1] 동행자-50ed (10:00): 저녁 약속 9시로 미루자"]) is ok


def test_no_question_when_there_is_nothing_to_choose():
    told = slack_guide.plan_facts({"event_id": "p", "who": "동행자-d4f0", "agreed": ["동행자-a1c3"], "objected": [],
                                   "day": None, "day_label": None, "time": None, "topic": "협재해변 · 서핑"})
    assert slack_guide.checked("동행자-d4f0님이 협재해변 서핑을 제안했고, 동행자-a1c3님이 동의했어요.", told, [], asks=False)
    assert not slack_guide.checked("동행자-d4f0님이 협재해변 서핑을 제안했어요. 일정에 넣을까요?", told, [], asks=False)
    assert not slack_guide.checked("동행자-d4f0님이 협재해변 서핑을 제안했어요. 고를 것: 없음", told, [], asks=False)
    assert not slack_guide.checked("동행자-d4f0님이 저녁 약속을 협재해변에서 하자고 했어요.", told, [], asks=False)


def test_gemma_sentence_is_written_once_and_reused(monkeypatch):
    monkeypatch.setattr(local_slack, "enabled", lambda: True)  # CI에서는 Gemma가 꺼져 있다(CI 변수)
    calls = []

    def guide(facts, context):
        calls.append(context)
        return "동행자-50ed님이 동문 흑돼지집 일정을 오후 9시로 미루자고 했어요. 바꿀까요?"
    monkeypatch.setattr(local_slack, "guide", guide)
    told = slack_guide.facts(notice("proposed"), ROW, "동행자-50ed", None, "19:00", AT)
    first = slack_guide.text(("e1",), told, "틀 문장", "e1")
    slack_guide._pool.submit(lambda: None).result()  # 뒤에서 쓰는 문장을 기다린다
    assert first == "틀 문장"
    assert slack_guide.text(("e1",), told, "틀 문장", "e1").startswith("동행자-50ed님이 동문 흑돼지집 일정을")
    assert len(calls) == 1


def test_choices_only_for_undecided_appointments():
    after = AT
    assert [o["label"] for o in slack_guide.options(ROW, Item(), after)] == ["21:00로 바꾸기", "그대로 두기"]
    assert [o["label"] for o in slack_guide.options({**ROW, "change": "cancelled"}, Item(), None)] == ["약속 취소하기", "그대로 두기"]
    assert [o["value"] for o in slack_guide.options(ROW, Item("hotel"), after)] == ["keep"]  # 업체 예약은 Slack으로 못 바꾼다
    assert slack_guide.options({**ROW, "kept": True}, Item(), after) == []


class _Said:
    def __init__(self, text):
        self.text = text

    def with_structured_output(self, _schema):
        return self

    def invoke(self, messages):
        self.sent = messages
        return slack_guide.Ask(text=self.text)


def _wait(key, facts, fallback, factory):
    import time
    for _ in range(100):
        got = slack_guide.ask_text(key, facts, fallback, factory)
        if got is not None:
            return got
        time.sleep(0.02)
    raise AssertionError("문장이 준비되지 않음")


ASK_FACTS = "일정: 동문 흑돼지집 (지금 앱 시각 19:00(오후 7시))\n정해진 것 같은 내용: 21:00(오후 9시)로 바꾸기"
ASK_FALLBACK = "대화를 보니 동문 흑돼지집 일정을 21:00로 바꾸기로 한 것 같아요. 앱 일정도 이렇게 바꿀까요?"


def test_routie_asks_with_gpt_using_only_the_outcome():
    model = _Said("대화를 보니 동문 흑돼지집 저녁을 21:00로 미루기로 한 것 같아요. 앱 일정도 바꿀까요?")
    said = _wait("SLK-ask-1", ASK_FACTS, ASK_FALLBACK, lambda: model)
    assert said.startswith("대화를 보니 동문 흑돼지집")
    sent = model.sent[1][1]  # 보내는 판정 값(규칙 다음)
    assert sent == ASK_FACTS and "동행자" not in sent  # 사람·원문은 GPT에 가지 않는다


@pytest.mark.parametrize("said", [
    "동행자-50ed님이 동의해서 동문 흑돼지집을 21:00로 바꿀까요?",  # 누가 동의했는지 늘어놓지 않는다
    "동문 흑돼지집 일정을 22:00로 바꿀까요?",  # 없는 시각
    "동문 흑돼지집 일정을 21:00로 바꿨어요.",
])
def test_bad_gpt_question_falls_back_to_the_template(said):
    assert _wait("SLK-ask-" + said, ASK_FACTS, ASK_FALLBACK, lambda: _Said(said)) == ASK_FALLBACK


def test_no_gpt_uses_the_template():
    assert _wait("SLK-ask-none", ASK_FACTS, ASK_FALLBACK, lambda: None) == ASK_FALLBACK
