"""보류 → 질문 → 재개의 판정 (#8). 시각 계산은 받은 calc에 맡기고, 여기서는 '묻는가'만 코드 규칙으로 정한다."""

from collections.abc import Callable

from reroute.types import Event, Impact, TripState

QUESTIONS = {"traveler.checked_bag": "위탁 수하물이 있으신가요?"}  # 값 → 질문 문구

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
        # shortcut: 질문 이력은 notified의 {"question": field}로 본다. 기록 쓰기는 에이전트 연결(#8 후속)에서.
        if any(n.get("question") == field for n in state.notified):
            continue
        a = set(calc(_with(state, field, True), event).at_risk)
        b = set(calc(_with(state, field, False), event).at_risk)
        # 어느 쪽이든 위험인 일정이 있으면 이미 개입이 확실하니 묻지 않는다(S1 20:30)
        if a != b and not (a & b):
            return field, text
    return None


def apply_answer(state: TripState, event: Event) -> TripState:
    """user_answer 이벤트로 상태 사본을 고친다(원본 불변). 모르는 field면 ValueError."""
    field = getattr(event, "field", None)
    if field not in QUESTIONS:
        raise ValueError(f"모르는 field: {field!r}")
    return _with(state, field, event.value)
