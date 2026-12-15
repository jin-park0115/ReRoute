"""보류 → 질문 → 재개의 판정 (#8). 시각 계산은 받은 calc에 맡기고, 여기서는 '묻는가'만 코드 규칙으로 정한다."""

from collections.abc import Callable

from reroute.types import Event, Impact, TripState

QUESTIONS = {"traveler.checked_bag": "위탁 수하물이 있으신가요?"}  # 값 → 질문 문구

# 렌터카 마감 시각은 참/거짓이 아니라 두 번 계산할 수 없다: 계산식이 '확인 필요'라고 적으면 묻는다(E04)
DEADLINE_FIELD, DEADLINE_TEXT = "rental.closes", "렌터카 지점은 몇 시까지 차량을 인수할 수 있나요?"

Calc = Callable[[TripState, Event], Impact]


def _get(state: TripState, field: str):
    group, key = field.split(".")
    return getattr(state, group).get(key)


def _with(state: TripState, field: str, value) -> TripState:
    group, key = field.split(".")
    copy = state.model_copy(deep=True)
    getattr(copy, group)[key] = value
    return copy


def needs_question(event: Event, state: TripState, calc: Calc) -> tuple[str, str] | None:
    """비어 있는 값을 True/False로 채워 두 번 계산해 at_risk가 갈리고 공통 위험이 없을 때만 (field, 질문)을 돌려준다.
    한 번에 하나: QUESTIONS 순서대로 첫 번째 것만."""
    for field, text in QUESTIONS.items():
        if _get(state, field) is not None:
            continue
        # 질문 이력: agent.run이 질문할 때 notified에 {"question": field, ...}를 남긴다
        if any(n.get("question") == field for n in state.notified):
            continue
        a = set(calc(_with(state, field, True), event).at_risk)
        b = set(calc(_with(state, field, False), event).at_risk)
        # 어느 쪽이든 위험인 일정이 있으면 이미 개입이 확실하니 묻지 않는다(S1 20:30)
        if a != b and not (a & b):
            return field, text
    return None


def needs_deadline(state: TripState, impact: Impact) -> tuple[str, str] | None:
    """마감 시각을 몰라 픽업 가능 여부를 못 정하면 (field, 질문). 이미 물었으면 None.
    shortcut: 답(user_answer)으로 마감 시각을 채워 재개하지는 않음(apply_answer 미지원), 평가 사례에 답 이벤트가 생기면 추가"""
    if any(n.get("question") == DEADLINE_FIELD for n in state.notified):
        return None
    if any("마감 시각 확인 필요" in s for s in impact.calc_steps):
        return DEADLINE_FIELD, DEADLINE_TEXT
    return None


def apply_answer(state: TripState, event: Event) -> TripState:
    """user_answer 이벤트로 상태 사본을 고친다(원본 불변). 모르는 field면 ValueError."""
    field = getattr(event, "field", None)
    if field not in QUESTIONS:
        raise ValueError(f"모르는 field: {field!r}")
    return _with(state, field, event.value)
