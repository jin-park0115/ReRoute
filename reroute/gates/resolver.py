"""Conflict Resolver 1단계 (#209): 출처가 다른 정보가 서로 다를 때 무엇을 채택할지 한 곳에서 같은 규칙으로 정한다.

LLM 없이 정해진 순서로만 비교한다(점수를 더하지 않는다).
  ① 같은 대상(subject)인지  ② 출처 권한(항목 종류별 표)  ③ 확정 수준  ④ 최신성(observed_at)
  ⑤ 그래도 못 가리면 들어온 순서로 정하지 않는다: 허용 범위 안이면 보수적인 값(더 늦은 시각),
     넘으면 기존 값 유지 + 공식 재조회(항공) 또는 사용자 확인.
상태는 바꾸지 않고 판정(Ruling)만 돌려준다. 설계: ReRoute-notes/conflict-resolver-design.md (1단계는 항공 운항 시각).
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Literal

RULES_VERSION = "cr-1"

# 항목 종류별 출처 권한(앞이 높다). 표에 없는 출처는 단서일 뿐 값으로 채택하지 않는다.
# email_verified: 발신이 확인된 메일(sender_verified). 같은 메일이라도 확인 안 된 것보다 높다
AUTHORITY: dict[str, tuple[str, ...]] = {
    "flight": ("kac", "email_verified", "email", "sms"),
    "booking": ("vendor_reply", "email_verified", "email", "user"),
    "appointment": ("slack_confirmed", "user"),
}
LEVEL = {"confirmed": 3, "estimated": 2, "proposed": 1, "clue": 0}
TOLERANCE = {"flight": timedelta(minutes=5)}  # 같은 권한·시각에서 이만큼 차이면 늦은(보수적인) 값을 쓴다
SOURCE_LABEL = {"kac": "공항 운항 정보", "email_verified": "항공사 메일(발신 확인)", "email": "메일", "sms": "문자",
                "vendor_reply": "업체 회신", "user": "사용자 입력", "slack_confirmed": "Slack 확정 합의"}

Outcome = Literal["adopt", "keep", "recheck", "ask_user"]
Rule = Literal["single", "same", "authority", "level", "recency", "tie_conservative", "tie_recheck", "tie_ask", "untrusted"]


@dataclass(frozen=True)
class Claim:
    """한 출처가 주장한 한 가지 사실. subject = (종류, 대상, 필드), 예: ("flight", "KE1207@2027-05-24", "arrival")."""
    subject: tuple[str, ...]
    value: Any  # datetime(시각) 또는 "cancelled" 같은 값
    source: str
    observed_at: datetime
    event_id: str
    level: str = "confirmed"
    verified: bool = False

    @property
    def authority(self) -> str:
        return "email_verified" if self.source == "email" and self.verified else self.source

    def record(self) -> dict:
        value = self.value.isoformat() if isinstance(self.value, datetime) else self.value
        return {"source": self.authority, "value": value, "level": self.level,
                "observed_at": self.observed_at.isoformat(), "event_id": self.event_id}


@dataclass(frozen=True)
class Ruling:
    outcome: Outcome
    chosen: Claim | None
    rule: Rule
    reason: str
    rivals: tuple[Claim, ...] = field(default=())

    def record(self, trip_id: str, decided_at: datetime) -> dict:
        """판정 한 건 = 한 줄(나중에 Supabase에 그대로 저장, 설계 6절)."""
        claims = sorted((c for c in (self.chosen, *self.rivals) if c is not None), key=_order)
        return {"trip_id": trip_id, "subject": list(claims[0].subject) if claims else [],
                "claims": [c.record() for c in claims], "outcome": self.outcome,
                "chosen": self.chosen.record()["value"] if self.chosen else None, "rule": self.rule,
                "reason": self.reason, "decided_at": decided_at.isoformat(), "rules_version": RULES_VERSION}


def _order(c: Claim) -> tuple:
    """같은 주장 묶음을 늘 같은 순서로 본다(들어온 순서와 무관하게)."""
    return (c.observed_at, c.authority, str(c.value), c.event_id)


def _rank(kind: str, c: Claim) -> int | None:
    table = AUTHORITY.get(kind, ())
    return table.index(c.authority) if c.authority in table else None


def _label(c: Claim) -> str:
    return SOURCE_LABEL.get(c.authority, c.authority)


def resolve(claims: list[Claim]) -> Ruling:
    """주장 묶음 → 판정. 넣는 순서를 바꿔도 결과가 같다."""
    if not claims:
        raise ValueError("주장이 없어요")
    if len({c.subject for c in claims}) != 1:
        raise ValueError("다른 대상의 주장은 충돌이 아니에요: 대상마다 따로 판정한다")
    kind = claims[0].subject[0]
    pool = sorted(claims, key=_order)
    trusted = [c for c in pool if _rank(kind, c) is not None]
    if not trusted:  # Slack·사용자 말만 있는 항공 시각: 단서로만 둔다
        return Ruling("keep", None, "untrusted", "공식 출처가 없는 소식이라 값으로 쓰지 않아요", tuple(pool))
    if len({c.value for c in trusted}) == 1:
        chosen = trusted[-1]
        return Ruling("adopt", chosen, "single" if len(pool) == 1 else "same", "모두 같은 값이에요",
                      tuple(c for c in pool if c is not chosen))

    def rest(chosen: Claim) -> tuple[Claim, ...]:
        return tuple(c for c in pool if c is not chosen)

    # ② 권한
    top = min(_rank(kind, c) for c in trusted)
    best = [c for c in trusted if _rank(kind, c) == top]
    if len({c.value for c in best}) == 1:
        chosen = best[-1]
        loser = next(c for c in trusted if c.value != chosen.value)
        return Ruling("adopt", chosen, "authority", f"{_label(chosen)}가 {_label(loser)}보다 우선해요", rest(chosen))
    # ③ 확정 수준
    high = max(LEVEL.get(c.level, 0) for c in best)
    best = [c for c in best if LEVEL.get(c.level, 0) == high]
    if len({c.value for c in best}) == 1:
        chosen = best[-1]
        return Ruling("adopt", chosen, "level", "확정 통지가 예상·안내보다 우선해요", rest(chosen))
    # ④ 최신성
    latest = max(c.observed_at for c in best)
    best = [c for c in best if c.observed_at == latest]
    if len({c.value for c in best}) == 1:
        chosen = best[-1]
        return Ruling("adopt", chosen, "recency", f"{_label(chosen)}의 더 늦은 소식이에요", rest(chosen))
    # ⑤ 같은 권한·수준·시각인데 값이 다르다: 들어온 순서로 정하지 않는다
    times = [c.value for c in best if isinstance(c.value, datetime)]
    tolerance = TOLERANCE.get(kind)
    if tolerance is not None and len(times) == len(best) and max(times) - min(times) <= tolerance:
        chosen = max(best, key=lambda c: (c.value, _order(c)))  # 늦은 도착 = 렌터카·체크인에 더 불리한 쪽
        return Ruling("adopt", chosen, "tie_conservative",
                      f"같은 시각에 받은 소식이 {int((max(times) - min(times)).total_seconds() // 60)}분 달라 늦은 시각으로 봐요 · 차이 있음",
                      rest(chosen))
    if kind == "flight":
        return Ruling("recheck", None, "tie_recheck", "같은 시각에 받은 소식이 서로 크게 달라요 · 공식 운항 정보로 다시 확인할게요",
                      tuple(pool))
    return Ruling("ask_user", None, "tie_ask", "같은 시각에 받은 소식이 서로 달라요 · 어느 쪽이 맞는지 확인해 주세요", tuple(pool))
