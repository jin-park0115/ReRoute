"""여행 중에 오는 예약 소식과 앱 일정 맞추기 (docs/schedule-sources-scenarios.md, #209 위).

메일·업체 회신이 말한 예약 소식(Notice)을 앱 일정과 비교해 무엇을 할지(Suggestion) 정한다. LLM 없이 코드 규칙만.
  - 같은 건인지 먼저 맞춘다: 종류·날짜·이름·시각이 모두 같을 때만 자동으로 합친다(값이 같으니 출처만 남긴다).
    하나라도 다르면 "같은 예약인가요?"라고 묻는다. 맞는 건이 없으면 "추가할까요?"라고 묻는다.
  - 값이 다르면 Conflict Resolver(#209)가 출처 권한·말한 시각으로 정한다. 사용자가 넣은 값과 메일 값이 다르면
    메일 값을 제안하고 사용자 확인을 받는다. 늦게 도착한 옛 소식은 최신 값을 덮지 못한다.
  - 사용자가 취소한 것은 되살리지 않는다. 지난 일정은 바꾸지 않는다.
앱 일정은 여기서 바꾸지 않는다: apply()는 사용자가 카드를 승인했을 때만 부른다.

값의 출처(provenance)는 세션에 따로 둔다: {item_id: {"source", "observed_at", "event_id", "ref"?, "status_by"?}}.
여행 상태(TripState)에 넣으면 모델이 보는 일정과 녹화 입력이 달라진다. 개인 여행은 trip_history.BookingMemory로 저장한다.
"""

import hashlib
import json
import re
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from zoneinfo import ZoneInfo

from reroute.gates import resolver
from reroute.tools import clock, knock_on
from reroute.tools.place_recommendations import CATEGORY_LABELS, kakao_named
from reroute.tools.timeutil import parse_aware
from reroute.types import Item, TripState

Kind = Literal["booking", "time_change", "cancelled", "cancel_withdrawn", "rebooked", "offer", "place_change"]
# 종류별 대표 시각 필드: 항공은 도착, 렌터카는 픽업, 숙소는 체크인 마감, 나머지는 시작
FIELD = {"flight": "arrive", "rental": "pickup_at", "hotel": "checkin_until"}
LABEL = {"flight": "항공편", "rental": "렌터카", "hotel": "숙소", "ticket": "입장권", "event": "예약", "appointment": "일정"}
NEAR = timedelta(hours=2)  # 이름이 달라도 같은 날 이 안의 시각이면 같은 예약인지 묻는다
OLD = datetime(2000, 1, 1, tzinfo=UTC)  # 언제 정했는지 모르는 값(예제 일정 등)


@dataclass(frozen=True)
class Notice:
    """한 출처가 예약 하나에 대해 말한 것."""
    kind: Kind
    item_type: str  # flight·rental·hotel·ticket·event
    title: str
    observed_at: datetime  # 출처가 말한 시각(메일 발송·업체 회신 시각). 받은 순서가 아니다
    event_id: str
    at: datetime | None = None  # 대표 시각(변경이면 바뀐 값, 재예약이면 새 편 도착)
    source: str = "email"  # email·vendor_reply
    reservation_id: str | None = None
    flight: str | None = None  # 항공편: 원래 편명
    new_flight: str | None = None  # 재예약: 새 편명
    location: str | None = None
    item_id: str | None = None  # 대상이 이미 정해진 소식(등록 업체 회신·예약번호·이름으로 찾은 예약)
    verified: bool = True  # False: 등록 안 된 발신자. 카드에 적고, 사용자가 승인할 때만 쓴다
    note: str | None = None  # 카드에 덧붙일 안내(예: 메일 한 통에 예약이 여러 건, H13)


@dataclass
class Suggestion:
    action: Literal["merge", "add", "same_item", "update", "cancel", "restore", "rebook", "offer", "relocate",
                    "bulk", "notify", "none"]
    reason: str
    item_id: str | None = None
    revision: int | None = None  # 카드를 만들 때의 일정 버전: 승인 때 달라졌으면 적용하지 않는다
    text: str = ""  # 카드 문구(질문)
    value: str | None = None  # 바꿀 시각(ISO)
    notice: Notice | None = None
    rule: str | None = None  # Resolver가 갈린 단계
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def needs_card(self) -> bool:
        """notify는 카드 없이 안내만 한다(바꿀 것이 없다)."""
        return self.action not in ("merge", "none", "notify")


def field_of(item: Item) -> str:
    return FIELD.get(item.type, "at")


def _value(item: Item) -> datetime | None:
    raw = getattr(item, field_of(item), None)
    return parse_aware(raw) if raw else None


def ref_id(ref: str) -> str:
    """저장용 예약번호: 원문 대신 해시. 이미 해시면 그대로(다시 저장해도 같은 값)."""
    return ref if ref.startswith("ref:") else "ref:" + hashlib.sha256(ref.encode()).hexdigest()[:24]


def _same_ref(kept: str | None, ref: str | None) -> bool:
    """기억한 예약번호(서버를 다시 켠 뒤에는 해시)와 메일의 예약번호가 같은지."""
    return bool(kept and ref) and ref_id(kept) == ref_id(ref)


def _norm(text: str | None) -> str:
    return re.sub(r"[\W_]+", "", (text or "").lower())


def _name(item: Item) -> str:
    return item.display_name if item.type == "flight" else (getattr(item, "name", None) or item.id)


def _hm(value: datetime, tz: str, day: bool = False) -> str:
    local = value.astimezone(ZoneInfo(tz))
    return f"{local:%m/%d %H:%M}" if day else f"{local:%H:%M}"


def _kind_fits(item: Item, notice: Notice) -> bool:
    """같은 종류이거나, 사용자가 직접 넣은 일정(약속)이 예약일 수 있을 때."""
    if item.type == notice.item_type or (notice.item_type == "event" and item.type == "appointment"):
        return True
    return item.type == "appointment" and notice.item_type != "flight"


def _same_kind(item: Item, notice: Notice) -> bool:
    return item.type == notice.item_type or (notice.item_type == "event" and item.type == "appointment")


def matches(notice: Notice, state: TripState, provenance: dict) -> list[tuple[Item, str]]:
    """앱 일정 중 이 소식의 예약일 수 있는 것과 맞는 정도: exact(모두 같음)·ref(대상이 정해짐: 예약번호·담당 업체)·
    strong(같은 종류·이름)·weak(물어볼 후보). 항공편은 편명으로만 맞춘다."""
    tz = ZoneInfo(state.tz)
    out = []
    for item in state.items:
        ref = provenance.get(item.id, {}).get("ref")
        if notice.item_id == item.id or _same_ref(ref, notice.reservation_id):
            out.append((item, "exact" if notice.at and _value(item) == notice.at else "ref"))
            continue
        if notice.item_id:
            continue
        if notice.item_type == "flight":
            if item.type == "flight" and notice.flight and getattr(item, "flight", None) == notice.flight:
                value = _value(item)
                same_day = not notice.at or not value or value.astimezone(tz).date() == notice.at.astimezone(tz).date()
                if same_day or notice.kind != "booking":
                    out.append((item, "exact" if notice.at and value == notice.at else "strong"))
            continue
        if not _kind_fits(item, notice):
            continue
        value = _value(item)
        if notice.at is None or value is None or value.astimezone(tz).date() != notice.at.astimezone(tz).date():
            continue
        named = _norm(_name(item)) == _norm(notice.title)
        close = named or (_norm(_name(item)) and (_norm(_name(item)) in _norm(notice.title)
                                                  or _norm(notice.title) in _norm(_name(item))))
        if _same_kind(item, notice) and named and value == notice.at:
            out.append((item, "exact"))
        elif _same_kind(item, notice) and close:
            out.append((item, "strong"))
        elif close or abs(value - notice.at) <= NEAR:
            out.append((item, "weak"))
    order = {"exact": 0, "ref": 1, "strong": 2, "weak": 3}
    return sorted(out, key=lambda m: (order[m[1]], abs((_value(m[0]) or OLD) - (notice.at or OLD))))


def _claim(item: Item, provenance: dict, subject: tuple) -> resolver.Claim:
    """앱에 있는 값을 주장 하나로: 누가 언제 정했는지(모르면 아주 예전 값)."""
    row = provenance.get(item.id, {})
    source = row.get("source") or ("user" if item.type == "appointment" else "email")
    authority = {"email": "email", "vendor_reply": "vendor_reply", "user": "user", "kac": "kac"}.get(source, "user")
    at = parse_aware(row["observed_at"]) if row.get("observed_at") else OLD
    kind = subject[0]
    if kind == "flight" and authority == "user":
        authority = "email"  # 항공편은 사용자가 직접 넣을 수 없다: 예약 메일에서 온 값
    return resolver.Claim(subject, _value(item) or "unknown", authority, at, row.get("event_id") or f"app:{item.id}",
                          verified=True)


def _rule(item: Item, notice: Notice, provenance: dict) -> resolver.Ruling:
    kind = "flight" if notice.item_type == "flight" else "booking"
    subject = (kind, item.id, field_of(item))
    news = resolver.Claim(subject, notice.at, "vendor_reply" if notice.source == "vendor_reply" else "email",
                          notice.observed_at, notice.event_id, verified=True)
    return resolver.resolve([_claim(item, provenance, subject), news])


def plan(notice: Notice, state: TripState, provenance: dict, now: datetime) -> Suggestion:
    """소식 하나 → 할 일. 앱 일정은 바꾸지 않는다."""
    tz = state.tz
    label = LABEL.get(notice.item_type, "예약")
    if notice.at and notice.kind in ("booking", "time_change", "offer") and notice.at <= now:
        return Suggestion("none", "이미 지난 일정이라 바꾸지 않아요", notice=notice)
    found = matches(notice, state, provenance)
    live = [(i, level) for i, level in found if i.status != "cancelled"]

    if notice.kind == "booking":
        gone = [i for i, level in found if i.status == "cancelled" and level != "weak"]
        if (gone and provenance.get(gone[0].id, {}).get("status_by", "user") != "user"
                and (not live or live[0][1] == "weak")):
            if _before_cancel(gone[0], notice, provenance):
                return Suggestion("none", "취소되기 전에 보낸 예약 메일이라 그대로 둬요", gone[0].id, notice=notice)
            return _replace(gone[0], notice, tz)  # 업체가 취소한 예약의 재확인·대체 예약(H2). 시각만 가까운 후보보다 먼저
        if not live:
            # 맞는 게 없거나, 사용자가 취소한 예약과 이름이 같다: 다시 예약한 것일 수 있어 새 예약으로 묻는다
            return _add(notice, tz, label)
        item, level = live[0]
        if level == "exact":
            return Suggestion("merge", "앱 일정과 모두 같은 예약이라 출처만 남겨요", item.id, item.revision, notice=notice)
        if level == "ref":
            return _changed(item, notice, provenance, tz, label)
        same = [i for i, lv in live if lv == "strong" and _same_kind(i, notice)]
        if level == "strong" and _same_kind(item, notice) and len(same) == 1:
            return _changed(item, notice, provenance, tz, label)
        # 애매하다(종류·이름이 다르거나 같은 날 같은 종류가 여럿, H3): 가까운 후보부터 하나씩 묻는다. 자동으로 고르지 않는다
        candidates = same if len(same) > 1 else [i for i, lv in live if lv in ("strong", "weak")]
        return _ask_same(candidates[0], notice, tz, label, [i.id for i in candidates[1:]])

    if notice.kind == "place_change":
        if not live:
            return Suggestion("none", "맞는 예약이 없어 보류해요", notice=notice)
        item = live[0][0]
        if _norm(getattr(item, "location", None)) == _norm(notice.location):
            return Suggestion("merge", "같은 장소라 출처만 남겨요", item.id, item.revision, notice=notice)
        text = (f"{_name(item)}의 장소가 '{notice.location}'(으)로 바뀌었다는 소식이 왔어요"
                f"{f'(지금: {item.location})' if getattr(item, 'location', None) else ''}. 일정의 장소를 바꿀까요?")
        return Suggestion("relocate", "장소 변경", item.id, item.revision, text, notice=notice,
                          extra={"location": notice.location})

    if notice.kind in ("time_change", "offer"):
        if not live:
            return Suggestion("none", "맞는 예약이 없어 보류해요", notice=notice)
        item = live[0][0]
        if notice.kind == "offer":
            text = (f"업체가 {_name(item)}을(를) {_hm(notice.at, tz)}에는 할 수 있다고 해요. "
                    f"{_hm(notice.at, tz)}로 다시 요청할까요? 예약은 업체가 확정할 때까지 그대로예요.")
            text = _with_note(text, notice)
            return Suggestion("offer", "업체가 다른 시각을 제안", item.id, item.revision, text, notice.at.isoformat(), notice)
        return _changed(item, notice, provenance, tz, label)

    if notice.kind == "cancelled":
        if not live:
            return Suggestion("none", "이미 취소했거나 맞는 예약이 없어요", notice=notice)
        item = live[0][0]
        row = provenance.get(item.id, {})
        if any(_same_ref(old, notice.reservation_id) for old in row.get("old_refs", [])):
            return Suggestion("none", "새 예약번호로 바뀐 예전 예약의 취소라 그대로 둬요", item.id, notice=notice)
        if row.get("status") == "booked" and row.get("status_at") and parse_aware(row["status_at"]) > notice.observed_at:
            return Suggestion("none", "취소보다 늦게 보낸 '예약 유지' 소식이 이미 와서 그대로 둬요", item.id, notice=notice)
        asked = any(r.get("item_id") == item.id and r.get("cancel") for r in getattr(state, "vendor_requests", []))
        lead = "요청한 취소가 확인됐어요" if asked else f"{label} 예약이 취소됐다는 메일이 왔어요"
        return Suggestion("cancel", "업체 취소 소식", item.id, item.revision,
                          f"{lead}: {_name(item)}. 앱 일정에서도 취소할까요?", notice=notice)

    if notice.kind == "cancel_withdrawn":
        return _cancelled_again(notice, found, provenance, tz)

    if notice.kind == "rebooked":
        flights = [i for i, _ in live if i.type == "flight"]
        if not flights:
            return Suggestion("none", "맞는 항공편이 없어 보류해요", notice=notice)
        item = flights[0]
        if not (notice.new_flight and notice.at):
            return Suggestion("none", "새 편의 편명·도착 시각을 확인해야 해서 보류해요", item.id, notice=notice)
        text = (f"항공편이 {_name(item)}에서 {notice.new_flight}(도착 {_hm(notice.at, tz, day=True)})로 바뀌었다는 메일이 왔어요. "
                "일정의 항공편을 바꿀까요?")
        return Suggestion("rebook", "다른 편으로 재예약", item.id, item.revision, text, notice.at.isoformat(), notice)
    return Suggestion("none", "처리하지 않는 소식", notice=notice)


def _changed(item: Item, notice: Notice, provenance: dict, tz: str, label: str) -> Suggestion:
    """같은 예약의 값이 다르다: Resolver로 정하고, 바꿀 때는 확인 카드."""
    old = _value(item)
    if notice.at is None:
        return Suggestion("none", "바뀐 시각을 읽지 못해 보류해요", item.id, notice=notice)
    if old == notice.at:
        return Suggestion("merge", "같은 값이라 출처만 남겨요", item.id, item.revision, notice=notice)
    row = provenance.get(item.id, {})
    if (row.get("source") in ("email", "vendor_reply") and row.get("observed_at")
            and parse_aware(row["observed_at"]) == notice.observed_at and row.get("event_id") != notice.event_id):
        # 같은 출처가 같은 시각에 서로 다른 값을 말했다(H6): 받은 순서로 정하지 않는다
        return Suggestion("notify", "같은 시각 소식끼리 다름", item.id, text=(
            f"{_name(item)}에 대해 같은 시각에 보낸 소식이 서로 달라요({_hm(old, tz) if old else '미상'} / {_hm(notice.at, tz)}). "
            "업체에 확인해 주세요. 일정은 그대로 둬요."), notice=notice)
    ruling = _rule(item, notice, provenance)
    if ruling.chosen is not None and ruling.chosen.event_id != notice.event_id:
        return Suggestion("none", f"{ruling.reason} · 늦게 온 옛 소식이라 지금 일정을 유지해요", item.id, notice=notice,
                          rule=ruling.rule)
    zone = ZoneInfo(tz)
    day = old is None or old.astimezone(zone).date() != notice.at.astimezone(zone).date()  # 날짜가 바뀌면 날짜도 보인다(H4)
    new_hm, old_hm = _hm(notice.at, tz, day), (_hm(old, tz, day) if old else "미상")
    by_user = (row.get("source") or ("user" if item.type == "appointment" else "")) == "user"
    claimed = (row.get("claimed") or {}).get("value") == notice.at.isoformat()
    if claimed:  # 사용자가 "바꿨어"라고 말한 값이 업체 소식으로 확인됨(H5)
        lead = f"말씀하신 {new_hm} 변경이 업체 소식으로 확인됐어요."
    elif by_user:
        lead = f"앱에서 직접 정한 {old_hm}과 메일의 {new_hm}가 달라요."
    else:
        lead = f"{label} 메일에 {new_hm}로 바뀌었다고 와 있어요."
    text = _with_note(f"{lead} {_name(item)}을(를) {old_hm} → {new_hm}로 바꿀까요?", notice)
    return Suggestion("update", ruling.reason, item.id, item.revision, text, notice.at.isoformat(), notice, ruling.rule)


def _with_note(text: str, notice: Notice) -> str:
    return f"{text} {notice.note}" if notice.note else text


def _add(notice: Notice, tz: str, label: str, lead: str | None = None) -> Suggestion:
    when = _hm(notice.at, tz, day=True) if notice.at else "시각 미상"
    text = lead or f"새 {label} 예약을 찾았어요: {notice.title} {when}."
    return Suggestion("add", "맞는 일정이 없는 새 예약", text=_with_note(f"{text} 일정에 추가할까요?", notice),
                      value=notice.at.isoformat() if notice.at else None, notice=notice)


def _ask_same(item: Item, notice: Notice, tz: str, label: str, others: list[str]) -> Suggestion:
    old = _value(item)
    lead = f"비슷한 일정이 {len(others) + 1}개예요. " if others else ""
    text = (f"{lead}{label} 예약 메일 '{notice.title} {_hm(notice.at, tz)}'이(가) 앱 일정 '{_name(item)}'"
            f"({_hm(old, tz) if old else '시각 미상'})과 같은 예약인가요? 같으면 메일의 예약 정보로 바꿔요.")
    return Suggestion("same_item", "같은 예약인지 확인 필요", item.id, item.revision, _with_note(text, notice),
                      notice.at.isoformat() if notice.at else None, notice, extra={"others": others})


def _before_cancel(item: Item, notice: Notice, provenance: dict) -> bool:
    """취소보다 먼저 보낸, 취소된 바로 그 예약의 메일인지. 예약번호가 다르면 대체 예약(H2)이라 아니다.
    번호를 비교할 수 없으면 시각까지 같을 때만 그 예약으로 본다."""
    row = provenance.get(item.id, {})
    if not row.get("status_at") or parse_aware(row["status_at"]) < notice.observed_at:
        return False
    if row.get("ref") and notice.reservation_id:
        return _same_ref(row["ref"], notice.reservation_id)
    return _value(item) == notice.at


def _replace(item: Item, notice: Notice, tz: str) -> Suggestion:
    """업체가 취소한 예약과 같은 예약 메일: 같은 값이면 되살리기, 다르면 새 값으로 되살리기(H2)."""
    old = _value(item)
    if old == notice.at:
        text = f"취소됐던 {_name(item)} 예약이 다시 확인됐어요. 앱 일정을 되살릴까요?"
    else:
        text = (f"취소된 {_name(item)} 대신 새 예약({notice.title} {_hm(notice.at, tz, day=True)})이 왔어요. "
                "일정을 되살려 새 예약 정보로 바꿀까요?")
    return Suggestion("restore", "취소된 예약의 대체 예약", item.id, item.revision, _with_note(text, notice),
                      notice.at.isoformat() if notice.at else None, notice)


def _cancelled_again(notice: Notice, found: list, provenance: dict, tz: str) -> Suggestion:
    """취소된 예약을 되살리는 소식(취소 철회·같은 예약 재확인). 사용자가 취소한 것은 되살리지 않는다."""
    gone = [i for i, level in found if i.status == "cancelled" and level != "weak"]
    if not gone:
        kept = [i for i, level in found if level in ("exact", "ref")]
        if notice.kind == "cancel_withdrawn" and kept:  # 아직 취소 전: 이 소식을 기억해 그보다 먼저 보낸 취소 메일을 막는다
            return Suggestion("merge", "예약 유지 소식", kept[0].id, kept[0].revision, notice=notice,
                              extra={"status": "booked"})
        return Suggestion("none", "맞는 예약이 없어요", notice=notice)
    item = gone[0]
    row = provenance.get(item.id, {})
    if row.get("status_by", "user") == "user":
        return Suggestion("none", "사용자가 취소한 일정이라 되살리지 않아요", item.id, notice=notice)
    if row.get("status_at") and parse_aware(row["status_at"]) >= notice.observed_at:
        return Suggestion("none", "취소 뒤에 온 소식이 아니라 그대로 둬요", item.id, notice=notice)
    return Suggestion("restore", "취소 철회", item.id, item.revision,
                      f"{_name(item)} 예약이 다시 유지된다는 메일이 왔어요. 앱 일정을 되살릴까요?", notice=notice)


def remember(provenance: dict, item_id: str, source: str, observed_at: datetime, event_id: str,
             ref: str | None = None, status_by: str | None = None, status: str | None = None) -> None:
    """값의 출처를 남긴다(원문은 남기지 않는다). status: 누가 언제 취소·유지라고 했는지."""
    row = provenance.setdefault(item_id, {})
    if status is None or "source" not in row:
        row.update(source=source, observed_at=observed_at.isoformat(), event_id=event_id)
    if ref:
        row["ref"] = ref
    if status_by:
        row.update(status_by=status_by, status_at=observed_at.isoformat(), status=status or row.get("status"))


def settle(provenance: dict, s: Suggestion) -> None:
    """카드 없이 끝나는 판정(merge)의 출처만 남긴다."""
    if s.action == "merge" and s.notice and s.item_id:
        n = s.notice
        status = s.extra.get("status")
        remember(provenance, s.item_id, n.source, n.observed_at, n.event_id, n.reservation_id,
                 status_by=n.source if status else None, status=status)


def as_new(s: Suggestion, state: TripState) -> Suggestion:
    """"같은 예약인가요?"에 아니라고 답하면 다음 후보를 묻고(H3), 후보가 없으면 새 예약으로 추가할지 묻는다."""
    n, label = s.notice, LABEL.get(s.notice.item_type, "예약")
    items = {i.id: i for i in state.items if i.status != "cancelled"}
    others = [i for i in s.extra.get("others", []) if i in items]
    if others:
        return _ask_same(items[others[0]], n, state.tz, label, others[1:])
    when = _hm(n.at, state.tz, day=True) if n.at else "시각 미상"
    return _add(n, state.tz, label, f"그럼 새 {label}으로 볼게요: {n.title} {when}.")


def key(s: Suggestion) -> str:
    """거절한 카드와 같은 내용인지 보는 열쇠(H9): 다른 메일이 같은 값을 다시 말해도 또 묻지 않는다.
    여행과 함께 저장하므로 이름·장소가 드러나지 않게 해시로 둔다."""
    target = s.item_id or (s.notice.item_type, _norm(s.notice.title)) if s.notice else s.item_id
    unverified = ["unverified"] if s.notice and not s.notice.verified else []  # 거절해도 등록 업체의 같은 소식은 다시 묻는다
    content = json.dumps([s.action, target, s.value, s.extra.get("location"), *unverified], ensure_ascii=False)
    return hashlib.sha256(content.encode()).hexdigest()[:24]


def declined_keys(s: Suggestion) -> list[str]:
    """거절한 카드의 열쇠. 묶음(H12)은 부분마다 남긴다: 같은 내용의 메일이 예약별로 다시 와도 묻지 않게."""
    return [key(p) for p in s.extra["parts"]] if s.action == "bulk" else [key(s)]


def pair(old: Suggestion, new: Suggestion, tz: str) -> tuple[str, Suggestion]:
    """같은 예약에 떠 있는 카드(old)와 새 판정(new)을 합친다.
    - 같은 시각에 보낸 소식끼리 값이 다르면 둘 다 거두고 안내만(H6)
    - 새 예약번호 확정 + 예전 예약번호 취소는 한 번의 변경으로(H2)
    - 그 밖에는 새 판정이 이전 카드를 대신한다(H1)"""
    o, n = old.notice, new.notice
    if (old.action == new.action == "update" and o and n and o.observed_at == n.observed_at
            and old.value != new.value):
        values = " / ".join(_hm(parse_aware(v), tz) for v in (old.value, new.value))
        return "conflict", Suggestion("notify", "같은 시각 소식끼리 다름", new.item_id, notice=n, text=(
            f"{n.title}에 대해 같은 시각에 보낸 소식이 서로 달라요({values}). 업체에 확인해 주세요. 일정은 그대로 둬요."))
    replaced = ("update", "same_item", "restore")
    if old.action in replaced and o and o.kind == "booking" and new.action == "cancel" and n.reservation_id != o.reservation_id:
        old.extra["old_ref"] = n.reservation_id
        old.text += f" 예전 예약번호({n.reservation_id or '이전 예약'})의 취소 메일도 왔어요. 바꾸면 예전 예약은 정리돼요."
        return "keep", old
    if old.action == "cancel" and new.action in replaced and n and n.kind == "booking" and n.reservation_id != o.reservation_id:
        new.extra["old_ref"] = o.reservation_id
        new.text += f" 예전 예약번호({o.reservation_id or '이전 예약'})는 취소됐다고 와 있어요. 바꾸면 예전 예약은 정리돼요."
    return "replace", new


def shift_days(s: Suggestion, state: TripState) -> int | None:
    """시각은 그대로이고 날짜만 하루 단위로 옮긴 변경이면 그 날 수(H12)."""
    item = next((i for i in state.items if i.id == s.item_id), None)
    if s.notice and not s.notice.verified:
        return None  # 등록 안 된 발신자의 소식은 묶지 않고 따로 묻는다
    if s.action != "update" or item is None or not s.value or (old := _value(item)) is None:
        return None
    delta = parse_aware(s.value) - old
    return delta.days if delta and delta.seconds == 0 and not delta.microseconds else None


def bulk(parts: list[Suggestion], days: int, state: TripState) -> Suggestion:
    """여러 예약이 모두 같은 날 수만큼 옮겨졌다: 예약마다 묻지 않고 한 번에(H12)."""
    names = ", ".join(_name(next(i for i in state.items if i.id == p.item_id)) for p in parts)
    move = f"{days}일 미뤄졌어요" if days > 0 else f"{-days}일 당겨졌어요"
    return Suggestion("bulk", "여행 날짜 변경", text=f"예약 {len(parts)}건이 모두 {move}: {names}. "
                      "여행 날짜가 바뀐 것 같아요. 모두 바꿀까요?", extra={"parts": parts, "days": days})


# 사용자가 이미 업체와 바꿨다고 말함(H5): 예약 값은 업체 소식이 올 때까지 그대로, 말한 값만 적어 둔다
_SAID = re.compile(r"바꿨|변경했|옮겼|미뤘|당겼|연장했|조정했|바꿔\s*놨|바꿔\s*뒀")


def user_claim(text: str, state: TripState, provenance: dict, now: datetime) -> str | None:
    said = clock.plain(text)
    if not _SAID.search(said) or not re.search(clock.CLOCK, said):
        return None
    items = [i for i in state.items if i.type in ("rental", "hotel", "ticket") and i.status != "cancelled"]
    hit = [i for i in items if (_norm(_name(i)) and _norm(_name(i)) in _norm(text))
           or ((hint := _HINT.get(i.type)) is not None and hint.search(text))]
    if len(hit) != 1 or (base := _value(hit[0])) is None:
        return None
    item = hit[0]
    if (m := clock.target(said)) is None:
        return f"{_name(item)}을(를) 몇 시로 바꾸셨는지 다시 알려 주세요. 예: '렌터카 오후 8시로 바꿨어'"
    if (read := clock.hour24(m)) is None:
        return None
    zone = ZoneInfo(state.tz)
    days = next((n for word, n in (("내일", 1), ("모레", 2)) if word in said), 0)  # "오늘 바꿨어"의 오늘은 바꾼 날이다
    day = now.astimezone(zone).replace(hour=12) + timedelta(days=days) if days else base.astimezone(zone)
    # 오전·오후를 말하지 않았으면 여기서 고르지 않는다: 부르는 쪽(api._booking_said)이 chat.settle_half로 정하거나 묻는다
    value = clock.on(day, read, named=bool(days))
    either = [value] + [value + timedelta(hours=12)] * (not m[1] and m[2][0] != "0" and 1 <= int(m[2]) <= 11)
    if value != base and all(clock.against(said, x, base) for x in either):  # "20시로 미뤘어"인데 예약이 21시다
        return (f"{_name(item)} 예약은 지금 {_hm(base, state.tz, bool(days))}인데 {_hm(value, state.tz, bool(days))}은 말씀하신 방향과 반대예요. "
                "몇 시로 바꾸셨는지 다시 알려 주세요.")
    if value == base:
        return f"{_name(item)}은(는) 이미 {_hm(base, state.tz)}로 되어 있어요."
    provenance.setdefault(item.id, {})["claimed"] = {"value": value.isoformat(), "at": now.isoformat()}
    return (f"알겠어요. {_name(item)}을(를) {_hm(value, state.tz, bool(days))}로 바꾸셨다고 적어 둘게요. 예약 정보는 업체 확인 메일이 "
            f"올 때까지 {_hm(base, state.tz, bool(days))}로 둬요. 메일이 오면 맞춰 보고 알려 드릴게요.")


# 사용자가 붙인 이름의 종류 힌트(G2: "렌터카 픽업"은 이름이 달라도 같은 날 렌터카 예약과 같은 일정일 수 있다)
_HINT = {"rental": re.compile(r"렌터카|렌트카|렌트|렌카|차\s*(?:픽업|인수|반납)"),
         "hotel": re.compile(r"숙소|호텔|펜션|게스트\s*하우스|체크인|스테이|리조트"),
         "flight": re.compile(r"비행기|항공|탑승|공항\s*도착")}


def duplicate(name: str, at: datetime, state: TripState) -> tuple[str, Item] | None:
    """사용자가 추가하려는 일정이 이미 있는 일정과 같은 건인지(G1~G3): ("same", 항목)이면 막고, ("similar", 항목)이면 묻는다."""
    tz = ZoneInfo(state.tz)
    mine = _norm(name)
    similar = None
    for item in state.items:
        value = _value(item)
        if item.status == "cancelled" or value is None or value.astimezone(tz).date() != at.astimezone(tz).date():
            continue
        theirs = _norm(_name(item))
        close = bool(mine and theirs) and (mine == theirs or mine in theirs or theirs in mine)
        if close and value == at:
            return "same", item
        hinted = (hint := _HINT.get(item.type)) is not None and hint.search(name)
        if similar is None and (close or hinted):
            similar = item
    return ("similar", similar) if similar else None


def duplicate_note(item: Item, tz: str) -> str:
    value = _value(item)
    return f" 이미 있는 {_name(item)}({_hm(value, tz) if value else '시각 미상'})과 같은 일정인지 확인해 주세요."


def _log(copy: TripState, item: Item, before: str | None) -> None:
    """일정 변경 기록 한 줄(대표 시각). 화면의 변경 기록과 연쇄 재계산이 마지막 변경 항목을 읽는다."""
    after = getattr(item, field_of(item), None) if item.status != "cancelled" else None
    copy.schedule_log = [*getattr(copy, "schedule_log", []), {"item_id": item.id, "before": before, "after": after}]


def _new_item(notice: Notice, state: TripState) -> Item:
    """새 예약 → 일정 항목. 이동 계산 정보가 없는 항공권·렌터카는 시각만 있는 일정으로 둔다(booking_trip과 같은 원칙)."""
    n = 1 + sum(1 for i in state.items if i.id.startswith("MAIL-"))
    at = notice.at.isoformat() if notice.at else None
    if notice.item_type == "hotel":
        return Item(id=f"MAIL-{n}", type="hotel", name=notice.title, checkin_until=at, location=notice.location)
    if notice.item_type == "ticket":
        return Item(id=f"MAIL-{n}", type="ticket", name=notice.title, at=at, location=notice.location)
    name = f"{notice.title} 픽업" if notice.item_type == "rental" else notice.title
    return Item(id=f"MAIL-{n}", type="appointment", name=name, at=at, location=notice.location, added_by="booking_mail")


def apply(state: TripState, provenance: dict, s: Suggestion, now: datetime) -> tuple[TripState | None, str]:
    """승인한 카드를 적용하고, 이어지는 일정에 생긴 문제를 함께 알린다. 그새 일정이 바뀌었으면 적용하지 않는다(None, 사유)."""
    new, message = _apply(state, provenance, s, now)
    return new, message + (_knock_on(state, new) if new is not None else "")


def preview(state: TripState, provenance: dict, s: Suggestion, now: datetime) -> str:
    """승인하면 이어지는 일정에 생길 문제. 사본에만 적용해 본다."""
    new, _ = _apply(state, deepcopy(provenance), s, now)
    return _knock_on(state, new) if new is not None else ""


def _knock_on(before: TripState, after: TripState) -> str:
    revisions = {i.id: i.revision for i in before.items}
    return knock_on.text(before, after, {i.id for i in after.items if revisions.get(i.id) != i.revision})


def _apply(state: TripState, provenance: dict, s: Suggestion, now: datetime) -> tuple[TripState | None, str]:
    if s.action == "bulk":
        revisions = {i.id: i.revision for i in state.items}
        if any(revisions.get(p.item_id) != p.revision for p in s.extra["parts"]):
            return None, "그새 일정이 바뀌었어요. 최신 알림을 확인해 주세요."
        current, sources = state, deepcopy(provenance)  # 하나라도 적용하지 못하면 일정도 출처도 그대로 둔다
        for part in s.extra["parts"]:
            current, message = _apply(current, sources, part, now)
            if current is None:
                return None, message
        provenance.update(sources)
        return current, f"예약 {len(s.extra['parts'])}건을 모두 {abs(s.extra['days'])}일 옮겼어요."
    n = s.notice
    copy = state.model_copy(deep=True)
    item = next((i for i in copy.items if i.id == s.item_id), None) if s.item_id else None
    if s.item_id and (item is None or item.revision != s.revision):
        return None, "그새 일정이 바뀌었어요. 최신 알림을 확인해 주세요."
    if s.value and parse_aware(s.value) <= now and s.action in ("add", "update", "same_item", "rebook", "offer"):
        return None, "이미 지난 시각이라 바꾸지 않았어요."
    if s.action == "add":
        new = _new_item(n, copy)
        copy.items.append(new)
        _log(copy, new, None)
        remember(provenance, new.id, n.source, n.observed_at, n.event_id, n.reservation_id)
        return copy, f"{_name(new)}을(를) 일정에 추가했어요."
    if s.action == "offer":
        copy.vendor_requests = [*getattr(copy, "vendor_requests", []), {
            "item_id": item.id, "at": now.isoformat(), "requested": s.value, "simulated": True}]
        return copy, "업체에 다시 요청하는 것을 시연용 모의 발송으로 기록했어요. 예약은 업체가 확정할 때까지 그대로예요."
    before = getattr(item, field_of(item), None) if item else None
    if item is not None and n is not None:
        row = provenance.setdefault(item.id, {})
        row.pop("claimed", None)
        old_ref = s.extra.get("old_ref") or (row.get("ref") if n.reservation_id and not _same_ref(row.get("ref"), n.reservation_id) else None)
        if old_ref and s.action in ("update", "same_item", "restore"):
            row["old_refs"] = [*row.get("old_refs", []), old_ref][-5:]
    if s.action == "relocate":
        item.location, item.revision = s.extra["location"], item.revision + 1
        item.relocated = True  # 날씨 지역을 예전 이름에서 찾지 않게
        for name in ("coords", "place_coords", "lat", "lng", "weather_area"):  # 예전 장소로 경로·날씨를 보지 않게
            if getattr(item, name, None) is not None:
                setattr(item, name, None)
        for leg in copy.legs:  # 예전 장소로 잰 이동 시간도 쓰지 않는다
            if item.id in (leg.get("from"), leg.get("to")):
                leg["travel_min"] = None
        named = _name(item)
        if getattr(item, "place_id", None):  # 더는 추천에서 고른 그 장소가 아니다. item.kakao는 지난 대화를 저장할 때 가리려고 남긴다
            if kakao_named(item):  # 카카오가 준 이름은 옮긴 곳에 맞지 않고 저장할 수도 없다
                item.name = CATEGORY_LABELS.get(getattr(item, "place_category", None), "장소")
            for name in ("place_id", "place_near", "place_query", "opens", "closes"):
                if hasattr(item, name):
                    delattr(item, name)
        _log(copy, item, before)
        remember(provenance, item.id, n.source, n.observed_at, n.event_id, n.reservation_id)
        return copy, f"{named}의 장소를 '{item.location}'(으)로 바꿨어요."
    if s.action in ("update", "same_item"):
        if s.action == "same_item" and item.type == "appointment" and n.item_type in ("hotel", "ticket"):
            item.type = n.item_type
        if s.action == "same_item":
            item.name = n.title if n.item_type != "rental" else f"{n.title} 픽업"
            item.added_by = "booking_mail"
        setattr(item, field_of(item), s.value)
        item.revision += 1
        _log(copy, item, before)
        remember(provenance, item.id, n.source, n.observed_at, n.event_id, n.reservation_id)
        return copy, f"{_name(item)}을(를) {_hm(parse_aware(s.value), copy.tz, day=True)}로 바꿨어요."
    if s.action == "cancel":
        item.status, item.revision = "cancelled", item.revision + 1
        _log(copy, item, before)
        remember(provenance, item.id, n.source, n.observed_at, n.event_id, status_by=n.source, status="cancelled")
        return copy, f"{_name(item)}을(를) 취소로 바꿨어요."
    if s.action == "restore":
        item.status, item.revision = "booked", item.revision + 1
        if s.value and s.value != before:
            setattr(item, field_of(item), s.value)
        _log(copy, item, None)
        if s.value:  # 새 예약 메일이 시각을 말했다: 그보다 먼저 보낸 변경 메일이 늦게 와도 덮지 못하게 출처도 바꾼다
            remember(provenance, item.id, n.source, n.observed_at, n.event_id)
        remember(provenance, item.id, n.source, n.observed_at, n.event_id, n.reservation_id, status_by=n.source,
                 status="booked")
        return copy, f"{_name(item)}을(를) 다시 살렸어요."
    if s.action == "rebook":
        item.flight, item.arrive, item.revision = n.new_flight, s.value, item.revision + 1
        _log(copy, item, before)
        for name in ("depart", "departure_airport"):  # 예전 편의 출발 정보는 새 편과 다를 수 있다
            if getattr(item, name, None) is not None:
                setattr(item, name, None)
        remember(provenance, item.id, n.source, n.observed_at, n.event_id)
        return copy, f"항공편을 {n.new_flight}(도착 {_hm(parse_aware(s.value), copy.tz, day=True)})로 바꿨어요."
    return None, "적용할 내용이 없어요."


# 업체 회신·예약 변경 메일 문장 → 소식 (규칙만)
_TIME = r"(\d{1,2})(?::(\d{2})|\s*시(?!간)(?:\s*(\d{1,2})\s*분|\s*반)?)"  # clock.hhmm을 거친 글에서 찾는다
_DONE = re.compile(_TIME + r"\s*(?:으로|로)\s*(?:변경|연장|조정|확정)\s*(?:완료|됐|되었|해\s*드렸|처리|합니다|드립니다)?")
# "14:30으로 변경" 뒤에 이런 말이 오면 끝난 변경이 아니다: 변경 가능, 변경했는지 확인 중, 변경 완료 전, 변경됐다는 안내는 오류
_NOT_DONE = re.compile(
    r"[^\s.!?]* *(?:가능|원하|희망|문의|요청(?!하신)|신청|하려면|하시려면|할까요|드릴까요|완료 *전|전입니다|안 |못|(?:해 *)?(?:드릴|할) *수 *있)"
    r"|[^\s.!?]*(?:는지|다[는고]|습니다만|(?:면|다가|을 *때|지만)(?=[ ,]))")
_NO = re.compile(r"불가|어렵|안\s*되|안됩|곤란")
_CAN = re.compile(_TIME + r"\s*(?:은|는|에는|이면|으로는|로는)?\s*(?:가능|됩니다|돼요|괜찮)")
_WITHDRAWN = re.compile(r"취소\s*(?:가|를|요청(?:이|을)?)?\s*(?:철회|취소\s*(?:되었|됐|처리))|예약\s*(?:이|은)?\s*(?:다시\s*)?(?:정상\s*)?유지")
_CANCELLED = re.compile(r"예약\s*(?:이|은|을)?\s*취소\s*(?:되었|됐|완료|처리)|취소\s*(?:가|를)?\s*(?:완료|처리\s*(?:되었|됐|했))")
_REF = re.compile(r"(?:예약|예매)\s*번호\s*[:：#]?\s*([A-Z0-9-]{4,})", re.IGNORECASE)
_DATE_DONE = re.compile(r"(?:(\d{1,2})\s*월\s*)?(\d{1,2})\s*일\s*(?:" + _TIME + r")?\s*(?:으로|로)\s*(?:변경|연기|조정|옮)")
_PLACE = re.compile(r"(?:장소|지점|위치|영업소|센터)\s*(?:가|이|를|은|는)?\s*['\"“「]?([^'\"”」\n]{2,30}?)['\"”」]?\s*(?:으로|로)\s*"
                    r"(?:변경|바뀌|바꾸|이전|옮)")
_MULTI = re.compile(r"가는\s*편.*오는\s*편|왕복|객실\s*[2-9]\s*(?:개|실)|예약\s*[2-9]\s*건", re.DOTALL)


def multi_note(text: str) -> str | None:
    """메일 한 통에 예약이 여러 건(H13): 예약 읽기는 메일당 한 건이라 나머지를 확인해 달라고 덧붙인다."""
    refs = {m[1] for m in _REF.finditer(text)}
    if len(refs) > 1 or _MULTI.search(text):
        return "이 메일에는 예약이 여러 건 있어 보여요. 한 건만 읽었으니 나머지는 메일에서 확인해 주세요."
    return None


def _clock(m: re.Match) -> tuple[int, int]:
    return int(m[1]), int(m[2] or m[3] or (30 if "반" in m[0] else 0))


def _half(text: str, m: re.Match) -> bool:
    """오전인지 오후인지 모르는 시각인지: "8시"·"8:30". 같은 줄에 "14:30"·"09:00"이 있으면 24시간제로 쓴 메일이다."""
    if not 1 <= int(m[1]) <= 12 or (m[2] and len(m[1]) == 2):
        return False
    line = text[text.rfind("\n", 0, m.start()) + 1:].split("\n")[0]
    return not re.search(r"(?<![\d:])(?:0\d|1[3-9]|2[0-4])(?::[0-5]\d|\s*시(?!간))", line)


def _target(text: str, state: TripState, provenance: dict, item_id: str | None) -> Item | None:
    """소식의 대상: 등록 업체의 담당 예약 → 예약번호 → 본문에 이름이 하나만 나오는 예약."""
    items = [i for i in state.items if i.type != "flight"]
    if item_id:
        return next((i for i in items if i.id == item_id), None)
    if (m := _REF.search(text)) and (hit := [i for i in items if _same_ref(provenance.get(i.id, {}).get("ref"), m[1])]):
        return hit[0]
    named = [i for i in items if _norm(_name(i)) and _norm(_name(i)) in _norm(text)]
    return named[0] if len(named) == 1 else None


def mentions(text: str, state: TripState, provenance: dict) -> bool:
    """이 여행의 항공편·예약 이야기인지(편명, 예약 이름, 예약번호). 직접 넣은 약속 이름은 '카페'처럼 흔해 보지 않는다."""
    whole = _norm(text)
    for item in state.items:
        if item.status == "cancelled":
            continue
        if item.type == "flight":
            if item.flight and re.search(rf"(?<![A-Z0-9]){re.escape(item.flight)}(?!\d)", text):
                return True
        elif (item.type != "appointment" or getattr(item, "added_by", None) == "booking_mail") and _norm(_name(item)) in whole:
            return True
    refs = [row.get("ref") for row in provenance.values()]
    return any(_same_ref(ref, m[1]) for m in _REF.finditer(text) for ref in refs)


def update_notice(text: str, state: TripState, provenance: dict, observed_at: datetime, event_id: str,
                  item_id: str | None = None, source: str = "email") -> Notice | None:
    """업체 회신·예약 변경 메일에서: 취소 철회 → 취소 → 확정된 새 시각 → 대신 가능한 시각. 아니면 None(기존 판단 그대로).
    철회를 취소보다 먼저 본다("취소가 철회되었습니다")."""
    item = _target(text, state, provenance, item_id)
    if item is None:
        return None
    common = {"item_type": item.type if item.type != "appointment" else "event", "title": _name(item),
              "observed_at": observed_at, "event_id": event_id, "source": source, "item_id": item.id,
              "reservation_id": m[1] if (m := _REF.search(text)) else None}
    if _WITHDRAWN.search(text):
        return Notice("cancel_withdrawn", **common)
    if _CANCELLED.search(text):
        return Notice("cancelled", **common)
    base = _value(item)
    if base is None:
        return None
    local = base.astimezone(ZoneInfo(state.tz))

    raw, text = text, clock.hhmm(text)

    def at(m: re.Match, day: datetime | None = None) -> datetime:
        """새 시각. 날짜(day)를 말하지 않았으면 원래 예약일이고, 밤 예약을 새벽으로 옮기면 다음 날(새벽 예약을 밤으로는 전날)이다.
        오전·오후를 모르면 원래 시각에 가까운 쪽으로 읽고 카드에 적는다."""
        hour, minute = _clock(m)

        def on(hour):
            moved = (day or local).replace(hour=hour % 24, minute=minute, second=0, microsecond=0) + timedelta(days=hour // 24)
            if day is None and hour < 24:
                moved += timedelta(days=(local.hour >= 18 and hour < 6) - (local.hour < 6 and hour >= 18))
            return moved
        if not _half(text, m):
            return on(hour)
        both = [on(hour % 12), on(hour % 12 + 12)]
        both = [t for t in both if t > observed_at] or both
        near = local if day is None else day.replace(hour=local.hour, minute=local.minute)
        found = min(reversed(both), key=lambda t: abs(t - near))
        if len(both) > 1:
            common["note"] = f"메일에 오전·오후가 없어 {'오전' if found.hour < 12 else '오후'}로 읽었어요. 맞을 때만 승인해 주세요."
        return found

    if m := _PLACE.search(raw):
        return Notice("place_change", location=m[1].strip(), **common)
    if not _NO.search(text) and (m := _DATE_DONE.search(text)) and not _NOT_DONE.match(text, m.end()):
        try:
            moved = local.replace(month=int(m[1] or local.month), day=int(m[2]))
        except ValueError:
            return None
        if m[3]:
            moved = at(re.compile(_TIME).search(text, m.start(3)), moved)
        return Notice("time_change", at=moved, **common)
    if _NO.search(text) and (m := _CAN.search(text)):
        return Notice("offer", at=at(m), **common)
    if not _NO.search(text) and (m := _DONE.search(text)) and not _NOT_DONE.match(text, m.end()):
        return Notice("time_change", at=at(m), **common)
    return None


def from_card(card: Any, observed_at: datetime, event_id: str) -> Notice | None:
    """예약 카드(#113 booking_extract.Card) → 새 예약 소식. 시각을 못 읽었거나 여행 밖이면 None."""
    if card.status == "excluded" or card.kind == "other":
        return None
    at = card.at if card.kind != "hotel" else (card.deadline or card.at)
    if not at:
        return None
    ref = card.values.get("reservation_id")
    flight = card.values.get("flight")
    location = card.values.get("location")
    return Notice("booking", card.kind, card.title, observed_at, event_id, parse_aware(at),
                  reservation_id=ref.value if ref else None, flight=flight.value if flight else
                  (card.title if card.kind == "flight" else None), location=location.value if location else None)
