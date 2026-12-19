"""실내 후보의 두 구간(출발지 → 후보 → 다음 장소) 경로. 조회는 routes 모듈을 공유한다."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from reroute.pipeline import routes


def enrich(rows, origin, start, now, destination=None, mode=None):
    """destination이 없으면 출발지로 돌아온다. 한 구간이라도 실패하면 그 후보는 건드리지 않는다.
    mode=None: 택시 우선(실패하면 대중교통)으로 계산하고, 비교용으로 대중교통 편도 시간(transit_min)을 붙인다.
    mode='transit': 사용자가 대중교통을 고른 경우. 두 구간 모두 대중교통 상세(노선·시각)로 다시 조회하고,
    실패하면 그 후보의 이동 시간을 지워 추천에서 빠지게 한다(택시로 대신하지 않는다)."""
    destination = destination or origin

    def go(a, b, when):
        if mode == "transit":
            return routes.leg_for_mode(a, b, when, now, "transit", detail=True)
        return routes.leg(a, b, when, now)

    def lookup(row):
        target = row["coords"]
        if mode == "transit":
            row.update(one_way_min=None, return_min=None, mode=None, steps=None)
        out = go(origin, target, start)
        if not out:
            return
        back = go(target, destination, start + timedelta(minutes=out["minutes"] + row["visit_min"]))
        if not back or back["mode"] != out["mode"]:
            return
        fare = out["fare"] + back["fare"] if out["fare"] is not None and back["fare"] is not None else None
        admission = row.get("admission", row["price_krw"])
        row.update(
            one_way_min=out["minutes"],
            return_min=back["minutes"],
            mode=out["mode"],
            basis=out["basis"] if out["basis"] == back["basis"] else f"가는 길 {out['basis']}, 오는 길 {back['basis']}",
            fare=fare,
            known_fare=sum(leg["fare"] for leg in (out, back) if leg["fare"] is not None),  # 예산 하한 판단용
            admission=admission,
            price_krw=admission + fare if admission is not None and fare is not None else None,
        )
        if mode == "transit":
            row["steps"] = {"out": out.get("steps") or [], "back": back.get("steps") or []}

    def compare(row):
        # 비교는 가는 편도만(호출 수 절약). 이미 대중교통으로 계산됐으면 다시 부르지 않는다.
        if row.get("mode") == "대중교통":
            row["transit_min"] = row["one_way_min"]
            return
        found = routes.leg_for_mode(origin, row["coords"], start, now, "transit")
        row["transit_min"] = found["minutes"] if found else None

    if mode == "transit":
        candidates = [r for r in rows if r.get("coords")][:3]
    else:
        candidates = [r for r in rows if r.get("coords") and (r["one_way_min"] is None or r.get("fee_date"))][:3]
    _each(lookup, candidates)
    if mode is None:
        _each(compare, [r for r in rows if r.get("coords")][:3])


def _each(fn, rows):
    if not rows:
        return
    with ThreadPoolExecutor(max_workers=3) as pool:
        # 스레드는 요청의 게이트(시연 암호·새로 조회 여부)를 물려받지 않아 요청 문맥을 복사해 넘긴다
        # 한 문맥은 동시에 한 스레드만 들어갈 수 있어 후보마다 요청 스레드에서 복사한다
        contexts = [copy_context() for _ in rows]
        list(pool.map(lambda ctx, row: ctx.run(fn, row), contexts, rows))


def compare_text(row) -> str:
    """'편도 차 25분 · 대중교통 약 40분(시간표 기준)'. 조회 못 한 쪽은 '조회 못 함'."""
    car = row.get("one_way_min") if row.get("mode") != "대중교통" else None  # 택시 조회 또는 지도 검색의 차량 시간
    parts = [f"차 {car}분" if car else "차 조회 못 함"]
    transit = row.get("transit_min")
    parts.append(f"대중교통 약 {transit}분(시간표 기준)" if transit else "대중교통 조회 못 함")
    return "편도 " + " · ".join(parts)


def steps_text(row, tz) -> str:
    """탈 노선과 시각. 시각은 여행 시간대로. 노선 정보가 없으면 그렇다고 쓴다(만들지 않는다)."""
    def hm(value):
        try:
            return datetime.fromisoformat(value).astimezone(ZoneInfo(tz)).strftime("%H:%M")
        except (AttributeError, ValueError):
            return "시각 미확인"

    lines = []
    for label, steps in (("가는 길", (row.get("steps") or {}).get("out")), ("돌아오는 길", (row.get("steps") or {}).get("back"))):
        if not steps:
            lines.append(f"{label}: 노선 정보 없음(도보이거나 확인 못 함)")
            continue
        lines.append(f"{label}: " + " → ".join(
            f"{hm(t['depart'])} {t['from'] or '정류장 미확인'}에서 {t['line'] or '노선 미확인'} 승차, {hm(t['arrive'])} {t['to'] or '정류장 미확인'} 하차"
            for t in steps))
    note = "\n먼 날짜라 같은 요일 시간표로 추정한 노선·시각이에요. 그날 시간표와 다를 수 있어요." if "추정" in (row.get("basis") or "") else ""
    return "\n".join(lines) + "\n시간표 기준이라 배차·지연은 반영하지 않았어요." + note
