"""규칙이 못 읽은 확인된 항공사 메일을 모델로 읽는다 (#157). 읽기는 AI, 값 검사·시각 해석은 코드.

모델은 메일 종류와 편명·날짜·시각을 글자 그대로 옮기고, 값마다 원문 한 줄을 인용한다(#113 방식).
코드는 인용이 모델에 보여 준 글에 있고 값이 인용 안에 있을 때만 받는다. 받은 값은 규칙과 같은 변환
(`gmail.to_event`의 날짜 순서·출발 변경 보류, `flight_booking`의 시각 검사)을 거친다.

모델에는 편명·시각·운항 말이 있는 줄만 보내고 예약번호·전화·이메일은 가리며 예약자·연락처 줄은 뺀다.
편명도 시각도 없는 메일(광고 등)은 모델을 부르지 않고 '여행 소식 아님'으로 둔다.
"""

import argparse
import re
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field

from reroute.agent.booking_extract import Value
from reroute.gates.citations import verify_citations
from reroute.pipeline.gmail import Mail

PROMPT_VERSION = "mail-read-v1"
Kind = Literal["booking", "time_change", "cancelled", "rebooked", "booking_cancelled", "unrelated"]


class Notice(BaseModel):
    """항공사 메일 한 통에서 읽은 값. 메일에 없는 값은 비운다(null)."""
    kind: Kind = Field(description=(
        "booking 항공권 예약 확정·e티켓, time_change 출발·도착 시각 변경, cancelled 결항(이미 결정됨), "
        "rebooked 다른 편으로 변경, booking_cancelled 예약 취소·환불, unrelated 그 밖(광고·체크인 안내·영수증 등)"))
    flight: Value | None = Field(None, description="편명(예: KE1207)")
    date: Value | None = Field(None, description="운항 날짜(예: 5월 24일)")
    before: Value | None = Field(None, description="time_change: 변경 전 도착 시각")
    after: Value | None = Field(None, description="time_change: 변경 후 도착 시각")
    depart: Value | None = Field(None, description="booking: 출발 시각")
    arrive: Value | None = Field(None, description="booking: 도착 시각")
    origin: Value | None = Field(None, description="booking: 출발 공항(이름이나 코드)")
    destination: Value | None = Field(None, description="booking: 도착 공항(이름이나 코드)")


SYSTEM = (
    "너는 항공사 메일에서 값을 옮겨 적는다. 값은 메일 글자 그대로 적고 시각을 계산하거나 형식을 바꾸지 않는다. "
    "각 값의 quote에는 그 값이 들어 있는 원문 한 줄을 그대로 적는다. 메일에 없는 값은 비운다. "
    "시각 변경은 도착 시각만 before·after에 적고, 출발 시각만 바뀐 경우에는 before·after를 비운다. "
    "'결항 시', '결항 없이'처럼 일어나지 않은 결항은 cancelled가 아니다."
)

_FIELDS = ("flight", "date", "before", "after", "depart", "arrive", "origin", "destination")
_KEEP = re.compile(r"\d{1,2}:\d{2}|\b[A-Z0-9]{2}[ -]\d{3,4}\b|[A-Z0-9]{2}\d{3,4}|\d{1,2}월|\d{4}[-./]|결항|취소|변경|지연|도착|출발|운항|"
                   r"예약|e-?티켓|arriv|depart|cancel|delay|resched|flight|\b[A-Z][a-z]{2}\.? \d{1,2}\b", re.IGNORECASE)
_REF = re.compile(r"((?:예약|예매|발권)\s*번호|booking\s*(?:ref\w*|number|code)|PNR|confirmation\s*(?:no\.?|number|code)|"
                  r"e-?ticket\s*(?:no\.?|number)|항공권\s*번호)(\s*[:：#]?\s*)[A-Z0-9-]{4,}", re.IGNORECASE)
# 개인 정보: 예약자·연락처 줄은 통째로 빼고, 남은 줄의 전화번호·이메일은 가린다
_PERSON = re.compile(r"예약자|탑승자|승객\s*(?:이름|명)|성명|연락처|전화|휴대폰|passenger\s*name|contact|phone|mobile",
                     re.IGNORECASE)
_PHONE = re.compile(r"(?<!\d)(?:\+?82[- ]?)?0?1\d[- .]?\d{3,4}[- .]?\d{4}(?!\d)|(?<!\d)0\d{1,2}-\d{3,4}-\d{4}(?!\d)")
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# 편명이나 시각이 하나도 없으면 항공편 소식이 아니다(광고·안내): 모델을 부르지 않는다
_SIGNAL = re.compile(r"(?<![A-Z0-9])(?:[A-Z]{2}|[A-Z]\d|\d[A-Z])\d{3,4}(?!\d)|\d{1,2}:\d{2}|\d{1,2}\s*시")


def _mask(line: str) -> str:
    return _EMAIL.sub("***", _PHONE.sub("***", _REF.sub(r"\1\2***", line)))


def shown(mail: Mail) -> str:
    """모델이 보는 글: 제목 + 편명·시각·운항 말이 있는 줄만, 개인 정보는 빼거나 가림. 인용 대조도 이 글로 한다."""
    lines = [line.lstrip("> ").strip() for line in mail.text.splitlines()]
    kept = [_mask(line) for line in lines if line and _KEEP.search(line) and not _PERSON.search(line)]
    return _mask(f"제목: {mail.subject}") + "\n\n" + "\n".join(kept)


def checked(notice: Notice, mail: Mail) -> dict[str, Value]:
    """인용이 보여 준 글에 있고 값이 인용 안에 있을 때만 남긴다(지어낸 값·바꾼 값 차단)."""
    source = {mail.record_id: shown(mail)}
    kept = {}
    for name in _FIELDS:
        v = getattr(notice, name)
        if v is None:
            continue
        found = verify_citations({"citations": [{"source_record_id": mail.record_id, "quote": v.quote}]}, source)["ok"]
        if found and v.value.strip() and v.value.strip() in v.quote:
            kept[name] = v
    return kept


class Reader:
    """메일 한 통에 모델 한 번. 같은 메일은 기억한 결과를 쓴다(예약 모드가 두 번 물어도 한 번만 부른다)."""

    def __init__(self, model, *, observer: Callable[[Mail, Kind | None], None] | None = None):
        self.structured = model.with_structured_output(Notice, method="function_calling")
        self.observer = observer
        self.memo: dict[str, tuple[Notice, dict[str, Value]] | None] = {}

    def __call__(self, mail: Mail) -> tuple[Notice, dict[str, Value]] | None:
        """(모델이 읽은 것, 원문과 맞은 값). 녹화에 없거나 읽기에 실패하면 None(호출한 쪽이 보류)."""
        from reroute.agent.cache import CacheMiss

        if mail.record_id not in self.memo and not _SIGNAL.search(shown(mail)):
            self.memo[mail.record_id] = (Notice(kind="unrelated"), {})  # 편명·시각 없음: 모델 안 부름
        if mail.record_id not in self.memo:
            try:
                notice = Notice.model_validate(self.structured.invoke([SystemMessage(SYSTEM), HumanMessage(shown(mail))]))
                self.memo[mail.record_id] = (notice, checked(notice, mail))
            except (CacheMiss, ValueError):  # 녹화 없음(공개 서버는 키가 없다)·형식 오류
                self.memo[mail.record_id] = None
            if self.observer:
                reading = self.memo[mail.record_id]
                self.observer(mail, reading[0].kind if reading else None)
        return self.memo[mail.record_id]


def main(argv: list[str] | None = None) -> int:
    """예제 메일을 읽어 본다. --mode replay는 녹화가 없을 때만 유료 호출(녹화 남김)."""
    from dotenv import load_dotenv

    from reroute.agent import agent
    from reroute.pipeline import gmail
    from reroute.tools.loader import ROOT, load_trip_state

    p = argparse.ArgumentParser(description="규칙이 못 읽는 항공사 메일을 모델로 읽기")
    p.add_argument("files", nargs="+", type=Path, help=".eml 파일")
    p.add_argument("--mode", choices=["cached", "replay"], default="cached", help="cached: 녹화만(비용 0)")
    args = p.parse_args(argv)
    load_dotenv(ROOT / ".env")
    read, senders, state = Reader(agent.make_model(args.mode)), gmail.load_senders(), load_trip_state()
    for path in args.files:
        mail = gmail.parse_mail(path.read_bytes(), senders)
        event, why = gmail.to_event(mail, state, read=read)
        booking = gmail.flight_booking(mail, state.tz, read=read)
        print(f"{path.name}\t{why}\t{event.type if event else '-'}\t"
              f"{event.before.isoformat() if event and event.before else ''}→{event.after.isoformat() if event and event.after else ''}\t"
              f"{booking or ''}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
