"""같은 항공편의 연속 지연·정정 공지에서 지금 유효한 도착 시각을 고른다 (#351). AI 호출 없음.

공지는 "변경 전 → 변경 후"라서 예약 시각부터 모두 한 줄로 이어지면 받은 순서와 상관없이 끝 시각이 정해진다.
이어지지 않으면 받은 순서로 정하되, 변경 전 시각을 모르는 공지가 끼어 있거나 두 판단이 다르면 확정하지 않는다."""

from collections import Counter
from datetime import datetime, timedelta

from reroute.types import Event


def _chain_end(booked: datetime, links) -> datetime | None:
    """모든 공지를 한 번씩 써서 예약 시각부터 이은 끝(한붓그리기). 어떤 순서로 이어도 끝은 하나다."""
    balance = Counter()
    for before, after in links:
        balance[before] += 1
        balance[after] -= 1
    ends = [t for t, n in balance.items() if n < 0]
    if any(n > 0 and (t, n) != (booked, 1) for t, n in balance.items()) or len(ends) > 1:
        return None
    reached, grew = {booked}, True
    while grew:
        more = {after for before, after in links if before in reached} - reached
        reached |= more
        grew = bool(more)
    if any(before not in reached for before, _ in links):
        return None
    return ends[0] if ends else booked


def latest(booked: datetime, notices: list[Event]) -> Event | None:
    """지금 유효한 공지. 판정할 수 없으면 None(사람 확인)."""
    order = sorted(notices, key=lambda n: n.occurred_at)
    links: dict[tuple, Event] = {}
    for n in order:
        links.setdefault((n.before, n.after), n)  # 재전송·영문 중복은 한 번만 센다
    received, known = None, {booked}
    for (before, after), n in links.items():
        if before not in known:
            received = None
            break
        known.add(after)
        received = n
    end = _chain_end(booked, links)
    if end is None and received is None or end and received and received.after != end:
        return None
    chosen = received or [n for n in links.values() if n.after == end][-1]
    if any(links[n.before, n.after] is not n and n.after != chosen.after and (end is None or n.before == end)
           for n in order[order.index(chosen) + 1:]):
        return None  # 정해진 시각 뒤에 온 같은 공지가 재전송인지, 다시 바뀐 것인지 알 수 없다. 무관한 중복이 더 와도 그대로다
    if received is None:
        # 앞 공지가 늦게 와서 이제 이어졌다. 판정이 가능해진 시각을 써야 관문이 과거 소식으로 거르지 않는다
        chosen = chosen.model_copy(update={"occurred_at": order[-1].occurred_at})
    return chosen


class Chains:
    """여행 하나의 항공편별 공지 묶음. 탭 조회와 백그라운드 감지가 같이 쓴다."""

    def __init__(self):
        self.notices: dict[str, dict[str, Event]] = {}
        self.adopted: dict[str, Event] = {}
        self.unclear: set[str] = set()

    def add(self, flight_id: str, booked: datetime, event: Event) -> Event | None:
        """공지를 더하고, 유효한 도착 시각이 새로 바뀌었으면 그 공지를 돌려준다."""
        rows = self.notices.setdefault(flight_id, {})
        rows[event.source_record_id] = event.model_copy(update={"type": "flight_arrival_changed"})
        chosen, old = latest(booked, list(rows.values())), self.adopted.get(flight_id)
        if chosen is None:
            self.unclear.add(flight_id)
            return None
        self.unclear.discard(flight_id)
        if old and old.after == chosen.after:
            return None
        if old and chosen.source_record_id != event.source_record_id and chosen.occurred_at <= old.occurred_at:
            chosen = chosen.model_copy(update={"occurred_at": old.occurred_at + timedelta(seconds=1)})
        self.adopted[flight_id] = chosen
        return chosen

    def undo(self, flight_id: str, event: Event, old: Event | None):
        """처리하지 못한 공지는 다음 조회에서 다시 판정한다."""
        self.notices[flight_id].pop(event.source_record_id, None)
        if old:
            self.adopted[flight_id] = old
        else:
            self.adopted.pop(flight_id, None)


def linkable(event: Event) -> bool:
    """확인된 항공사 메일이고 변경 전·후 도착 시각을 모두 읽은 공지."""
    return (event.source == "email" and event.sender_verified and bool(event.before and event.after)
            and event.before != event.after and event.type in ("flight_arrival_changed", "flight_change_unclear"))
