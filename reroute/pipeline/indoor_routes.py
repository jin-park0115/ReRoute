"""실내 후보의 두 구간(출발지 → 후보 → 다음 장소) 경로. 조회는 routes 모듈을 공유한다."""

import math
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from reroute import external
from reroute.pipeline import routes
from reroute.tools.alternatives import no_last_ride


def _km(a, b) -> float:
    """직선거리(km). 조회 순서를 정할 때만 쓰고 이동 시간으로 바꾸지 않는다."""
    la1, lo1, la2, lo2 = map(math.radians, (a["latitude"], a["longitude"], b["latitude"], b["longitude"]))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 12742 * math.asin(math.sqrt(h))


def enrich(rows, origin, start, now, destination=None, mode=None, budget=None, deadline=None):
    """destination이 없으면 출발지로 돌아온다. 한 구간이라도 실패하면 그 후보는 건드리지 않는다.
    mode=None: 택시 우선(실패하면 대중교통)으로 계산하고, 비교용으로 대중교통 편도 시간(transit_min)을 붙인다.
    mode='transit': 사용자가 대중교통을 고른 경우. 두 구간 모두 대중교통 상세(노선·시각)로 다시 조회하고,
    실패하면 그 후보의 이동 시간을 지워 추천에서 빠지게 한다(택시로 대신하지 않는다).
    rows는 출발지에서 가까운 순으로 다시 정렬한다(구글 기본 순서는 인기순이라 옆 건물이 조회에서 빠졌다).
    budget: 택시로는 예산 안인 후보가 하나도 없으면, 가장 가까운 초과 후보 1곳만 대중교통 왕복으로 다시 본다.
    deadline: 그 대중교통 왕복이 이 시각 안에 돌아와야 바꾼다."""
    destination = destination or origin
    rows.sort(key=lambda r: _km(origin, r["coords"]) if r.get("coords") else math.inf)

    def go(a, b, when):
        if mode == "transit":
            return routes.leg_for_mode(a, b, when, now, "transit", detail=True)
        return routes.leg(a, b, when, now)

    def lookup(row, how=None):
        target = row["coords"]
        row.pop("late_ride", None)
        if mode == "transit":
            row.update(one_way_min=None, return_min=None, mode=None, steps=None)
        leg = (lambda a, b, when: routes.leg_for_mode(a, b, when, now, "transit")) if how == "transit" else go
        out = leg(origin, target, start)
        if not out:
            return
        leave = start + timedelta(minutes=out["minutes"] + row["visit_min"])
        back = leg(target, destination, leave)
        if not back or back["mode"] != out["mode"]:
            return
        # 공항 이동편과 같은 기준: 막차를 모르는 대중교통을 밤에 타야 하면 추천하지 않는다
        if any(no_last_ride({"no_timetable": ride["basis"] == routes.NO_TIMETABLE and ride.get("steps") != []}, at, "Asia/Seoul")
               for ride, at in ((out, start), (back, leave))):
            row["late_ride"] = True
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

    def cost(row):  # 확인된 부분(운임·입장료)만 더한 하한
        return (row.get("known_fare") or 0) + (row.get("admission") or 0)

    routed = [r for r in candidates if r.get("one_way_min") is not None and r.get("mode") == "택시"]
    if mode is None and budget is not None and routed and all(cost(r) > budget for r in routed):
        # 입장료만으로 예산을 넘는 곳은 대중교통으로 바꿔도 소용없다. 대중교통 왕복이 모두 조회될 때만 바꾼다
        # 입장료가 확인된 곳을 먼저(실내 추천은 총액을 모르면 예산이 있을 때 빼므로)
        ordered = sorted(routed, key=lambda r: r.get("admission") is None)
        retry = next((r for r in ordered if (r.get("admission") or 0) <= budget), None)
        if retry:
            keys = ("one_way_min", "return_min", "mode", "basis", "fare", "known_fare", "price_krw")
            taxi = {k: retry.get(k) for k in keys}
            lookup(retry, "transit")  # 왕복이 모두 조회될 때만 row를 바꾼다
            back = (start + timedelta(minutes=retry["one_way_min"] + retry["visit_min"] + retry["return_min"])
                    if retry.get("mode") == "대중교통" else None)
            if back is not None and deadline is not None and back > deadline:
                retry.update(taxi)  # 대중교통으론 늦으면 택시 값을 남긴다(예산 초과 참고로라도 보여 줄 수 있게)
            elif retry.get("mode") == "대중교통":
                retry["car_min"] = taxi["one_way_min"]  # 비교 문구에 택시 시간을 남긴다
    if mode is None:
        _each(compare, candidates)


def _each(fn, rows):
    if not rows:
        return
    with ThreadPoolExecutor(max_workers=3) as pool:
        # 스레드는 요청의 게이트(시연 암호·새로 조회 여부)를 물려받지 않아 요청 문맥을 복사해 넘긴다
        # 한 문맥은 동시에 한 스레드만 들어갈 수 있어 후보마다 요청 스레드에서 복사한다
        contexts = [copy_context() for _ in rows]
        list(pool.map(lambda ctx, row: ctx.run(fn, row), contexts, rows))


def compare_text(row) -> str:
    """'가는 길 차 25분 · 대중교통 약 40분(예상)'. 조회 못 한 쪽은 '조회 못 함'.
    오는 길은 다를 수 있어(배차) 가는 길만 비교한다고 밝힌다."""
    # 택시 조회 또는 지도 검색의 차량 시간. 예산 때문에 대중교통으로 바꾼 곳은 바꾸기 전 택시 시간
    car = row.get("one_way_min") if row.get("mode") != "대중교통" else row.get("car_min")
    parts = [f"차 {car}분" if car else "차 조회 못 함"]
    transit = row.get("transit_min")
    parts.append(f"대중교통 약 {transit}분(예상)" if transit else "대중교통 조회 못 함")
    return "가는 길 " + " · ".join(parts) + "(오는 길은 다를 수 있어요)"


def transit_reason(row, start, deadline, tz, limit_label="다음 일정") -> str:
    """대중교통으로 고른 곳이 빠진 이유. 조회 한도·장소 없음·노선 없음·늦음을 나눈다.
    그 밖의 이유(영업시간·예산)는 빈 문자열: 부르는 쪽이 기존 안내를 쓴다."""
    if row is None:
        return "이 장소를 다시 찾지 못했어요."
    if row.get("late_ride"):
        return "밤 10시~새벽 6시에 대중교통을 타야 하는데 막차를 확인할 수 없어요."
    if row.get("one_way_min") is None or row.get("return_min") is None:
        if external.limited():  # 경로가 비었을 때만: 마지막 허용 호출로 조회에 성공한 경우를 한도로 오해하지 않게
            return f"오늘 지도 조회 한도({external.daily_limit()}회)에 닿아 대중교통 경로를 확인하지 못했어요."
        return "대중교통 경로를 확인하지 못했어요."
    back = start + timedelta(minutes=row["one_way_min"] + row["visit_min"] + row["return_min"])
    if deadline is not None and back > deadline:
        hm = lambda t: t.astimezone(ZoneInfo(tz)).strftime("%H:%M")
        late = math.ceil((back - deadline).total_seconds() / 60)
        return (f"대중교통으로 다녀오면 가는 길 {row['one_way_min']}분, 오는 길 {row['return_min']}분이라 "
                f"{hm(back)}에 돌아와 {limit_label}({hm(deadline)})보다 {late}분 늦어요.")
    return ""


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
            f"{t['from'] or '정류장 미확인'}에서 {t['line'] or '노선 미확인'} 승차, {t['to'] or '정류장 미확인'} 하차"
            if not t["depart"] and not t["arrive"] else
            f"{hm(t['depart'])} {t['from'] or '정류장 미확인'}에서 {t['line'] or '노선 미확인'} 승차, {hm(t['arrive'])} {t['to'] or '정류장 미확인'} 하차"
            for t in steps))
    if routes.NO_TIMETABLE in (row.get("basis") or ""):
        return "\n".join(lines) + "\n탈 시각은 확인하지 못했어요. 막차와 배차를 확인해 주세요."
    note = "\n먼 날짜라 같은 요일 시간표로 추정한 노선·시각이에요. 그날 시간표와 다를 수 있어요." if "추정" in (row.get("basis") or "") else ""
    return "\n".join(lines) + "\n시간표 기준이라 배차·지연은 반영하지 않았어요." + note
