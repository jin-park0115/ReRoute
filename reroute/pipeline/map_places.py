"""내 일정 지도. 검색어는 기존 일정에서, 위치는 지도 제공사에서만 가져온다."""

import re
from dataclasses import dataclass

from langsmith import tracing_context
from pydantic import BaseModel

from reroute import trip_history
from reroute.agent import agent
from reroute.pipeline import routes
from reroute.pipeline.indoor_routes import _km
from reroute.tools.indoor import place_coords
from reroute.tools.place_recommendations import unresolved

# 위치 후보를 검증할 때만 쓴다. 도시 중심을 일정 좌표로 대체하지 않는다.
_CENTERS = {"제주": (33.39, 126.55, 55), "제주시": (33.5, 126.53, 50), "서울": (37.57, 126.98, 35), "부산": (35.18, 129.08, 40),
            "인천": (37.46, 126.7, 50), "김포": (37.62, 126.72, 35), "서귀포": (33.25, 126.56, 50)}
_JAPAN = {"NRT": "도쿄", "HND": "도쿄", "KIX": "오사카", "FUK": "후쿠오카", "CTS": "삿포로", "OKA": "나하"}
_CITIES = (*_CENTERS, *_JAPAN.values(), "교토", "일본", "파리", "런던", "뉴욕", "방콕", "타이베이", "싱가포르")
_PLACE = re.compile(r"(공항|터미널|역|호텔|리조트|펜션|스테이|렌터카|지점|점|뮤지엄|아트센터|박물관|미술관|전시관|기념관|"
                    r"성당|궁|공원|수목원|동물원|정원|오름|해변|해수욕장|시장|타워|식당|카페|도서관|봉|폭포|다리|항)$")
_SKIP = re.compile(r"가상|예제|생일|파티|기념일|동창회|회식|결혼식|미정|미확인|개인 정보|민감 정보|모름|우리집|자택|비밀번호|예약번호|연락처|https?|(?:님|랑|와|과|에게|하고|만나서|데리러|모임|약속|우리|같이|예약자|동행자)\s|\d{5}|0\d{1,2}[-. ]?\d{3,4}[-. ]?\d{4}")
_ACTIVITY = re.compile(r"\s+(?:방문|관람|산책|숙박|체크인|픽업|에서 식사|투어)$")


@dataclass(frozen=True)
class Target:
    item_id: str
    revision: int
    text: str
    region: str
    from_title: bool
    booked: bool = False  # 예약 메일에서 읽은 업체 이름


def _district(text):
    match = re.search(r"서귀포|제주시(?=$|\s)", text)
    return match[0] if match else ""


def _booked(item):
    return item.id.startswith(("BOOK-", "MAIL-")) or getattr(item, "added_by", None) == "booking_mail"


def region_of(session, item=None) -> str:
    """검색어 앞에 붙일 지역. 일정의 날씨 지역 → 여행 이름 → 항공편 도착지 순. 하나로 정해지지 않으면 빈 글자."""
    label = session.get("label") or ""
    area = getattr(item, "weather_area", None) or ""
    region = next((c for c in _CITIES if c in area), "")
    if not region:
        region = next((c for c in _CITIES if label.startswith(c)), "")
    if not region or region == "제주":
        region = _district(area) or _district(label) or region
    if not region:
        cities = {(trip_history.CITY | _JAPAN).get(getattr(i, "location", None)) for i in session["state"].items
                  if i.type == "flight" and i.status != "cancelled"}
        if len(cities) == 1:
            region = cities.pop() or ""
    return region


def target(session, item):
    if (item.status == "cancelled" or item.type == "flight" or unresolved(item)
            or place_coords(getattr(item, "place_coords", None)) or routes.point(item)):
        return None
    if "가상" in str(getattr(item, "name", "")):
        return None
    if not all(isinstance(getattr(item, field, None) or "", str) for field in ("location", "name", "weather_area")):
        return None
    location = (getattr(item, "location", None) or "").strip()
    text = location or (getattr(item, "name", None) or "").strip()
    if (not re.fullmatch(r"[\w .(),·&'’-]{2,100}", text) or _SKIP.search(text)
            or trip_history.clean(text) != text):
        return None
    return Target(item.id, item.revision, text, region_of(session, item), not location or location == getattr(item, "name", None),
                  _booked(item))


class PlaceName(BaseModel):
    name: str


def _extract(text: str, region: str) -> str:
    """문장형 제목은 설정된 로컬 모델만 사용하고 원문에 없는 지명은 버린다."""
    try:
        with tracing_context(enabled=False):
            model = agent.local_model()
            if not model:
                return ""
            result = model.with_structured_output(PlaceName, method="json_schema").invoke([
                ("system", ("일정 제목에서 공개 장소의 고유명사 한 곳을 그대로 발췌하세요. 사람 이름, 개인 주소, "
                           "설명, 좌표는 제외하고 불명확하면 빈 문자열로 답하세요.")),
                ("human", f"지역 {region}\n제목 {text}"),
            ])
            name = result.name.strip()
            return name if len(name) >= 2 and name in text else ""
    except Exception:  # noqa: BLE001 — 선택 기능. 모델 장애 때 일반 문장을 그대로 지도 서비스에 보내지 않는다.
        return ""


def _near(region, point):
    if region not in _CENTERS:
        return False
    lat, lon, radius = _CENTERS[region]
    return _km({"latitude": lat, "longitude": lon}, point) <= radius


def _compact(text):
    return "".join(text.split()).casefold()


def lookup(t: Target) -> dict:
    """카카오 응답은 저장하지 않는다. 해외 검색 링크에도 일정에서 얻은 검색어만 사용한다."""
    name = _ACTIVITY.sub("", t.text) if t.from_title else t.text
    explicit = _district(name) or next((c for c in _CITIES if name.startswith(c)), "")
    region = explicit or t.region
    if _SKIP.search(name):
        return {}
    if t.region and explicit and t.region != explicit:
        if "제주" in (t.region, explicit) and {t.region, explicit} & {"제주시", "서귀포"}:
            region = explicit if t.region == "제주" else t.region
        elif "일본" in (explicit, t.region) and (set(_JAPAN.values()) | {"교토"}) & {explicit, t.region}:
            region = t.region if explicit == "일본" else explicit
        else:
            return {}
    abroad = bool(region and region not in _CENTERS)
    if not region or (not abroad and not routes.allowed()):
        return {}
    extracted = False
    # 예약 메일의 업체 이름은 통째로 찾는다. 마지막 낱말("함덕점")만으로는 다른 가게가 나온다.
    if t.from_title and not t.booked:
        # 제목의 인명·행사 등 앞 문맥을 통째로 넘기지 않는다. 지역은 따로 조합한다.
        fragment = name.split("에서", 1)[0].strip()
        words = fragment.split()
        if not words:
            return {}
        if len(words) > 1:
            if words[-1] in _CITIES or not _PLACE.search(words[-1]):
                return {}
            name = words[-1]
            extracted = True
        elif fragment != name or (not _PLACE.search(name) and not abroad):
            name = _extract(fragment, region)
            extracted = True
    if len(name) < 2 or name in _CITIES or _PLACE.fullmatch(name) or name in ("숙소", "식사", "저녁", "약속", "숙박"):
        return {}
    query = f"{region} {name}" if region and region not in name else name
    if abroad:
        return {"maps_query": query}
    results = routes.taxi_places(query, automatic=True)
    choices = []
    for label, coords in results:
        point = place_coords(coords)
        if not point or not _near(region, point) or not isinstance(label, str):
            continue
        title, _, address = label.partition(" · ")
        if not address and not t.from_title and re.search(r"(?:로|길|동|리)\s*\d", title):
            address = title
        if not re.match({"제주시": r"^(?:제주(?:특별자치도)?\s+)?제주시(?:\s|$)",
                         "서귀포": r"^(?:제주(?:특별자치도)?\s+)?서귀포시",
                         "김포": r"^(?:경기(?:도)?\s+)?김포시"}.get(region, "^" + region), address):
            continue
        match = _compact(name) in (_compact(title), _compact(address))
        if t.booked and explicit:  # "제주산방식당"과 "산방식당"처럼 앞의 지역 이름만 다르면 같은 곳
            match = match or _compact(name).removeprefix(explicit) == _compact(title).removeprefix(explicit)
        choices.append({"label": label, "point": point})
    if not choices:
        return {}
    return {"choices": choices, "automatic": len(results) == 1 and match and not extracted}
