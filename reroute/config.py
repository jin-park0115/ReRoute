"""실행 모드 결정 (#22). 실행기(#21)가 부르고, 결과를 실행 기록·화면에 남긴다."""

import os
from typing import Literal, NamedTuple, get_args

Mode = Literal["replay", "cached", "live"]


class ModeError(RuntimeError):
    """요청한 모드로 실행할 수 없을 때. 유료 호출로 넘어가지 않고 여기서 멈춘다."""


class ModeChoice(NamedTuple):
    requested: Mode  # 사용자가 요청한 모드
    mode: Mode  # 실제로 쓴 모드. 기록에는 이 값을 남긴다
    note: str  # 자동 전환 등 사용자에게 보여 줄 안내


def resolve_mode(requested: str | None = None) -> ModeChoice:
    """--mode > REROUTE_MODE > replay. 모델 키가 없으면 replay를 cached로 바꾼다."""
    req = requested or os.getenv("REROUTE_MODE") or "replay"
    if req not in get_args(Mode):
        raise ModeError(f"모르는 모드: {req} (replay·cached·live 중 하나)")
    if req == "live":
        raise ModeError("live는 아직 연결 전입니다(메일·슬랙 읽기 전용 연결 #35·#40). replay나 cached로 실행하세요.")
    if req == "replay" and not os.getenv("OPENAI_API_KEY"):
        return ModeChoice(req, "cached", "모델 키(OPENAI_API_KEY)가 없어 저장된 응답 재생(cached)으로 실행합니다. 유료 호출 없음.")
    note = "저장된 응답만 재생합니다. 기록이 없으면 유료 호출 없이 멈춥니다." if req == "cached" else "실제 모델을 호출합니다(비용 발생)."
    return ModeChoice(req, req, note)
