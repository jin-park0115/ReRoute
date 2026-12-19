"""실내 후보의 두 구간(출발지 → 후보 → 다음 장소) 경로. 조회는 routes 모듈을 공유한다."""

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import timedelta

from reroute.pipeline import routes


def enrich(rows, origin, start, now, destination=None):
    """destination이 없으면 출발지로 돌아온다. 한 구간이라도 실패하면 그 후보는 건드리지 않는다."""
    destination = destination or origin

    def lookup(row):
        target = row["coords"]
        out = routes.leg(origin, target, start, now)
        if not out:
            return
        back = routes.leg(target, destination, start + timedelta(minutes=out["minutes"] + row["visit_min"]), now)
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

    candidates = [r for r in rows if r.get("coords") and (r["one_way_min"] is None or r.get("fee_date"))][:3]
    if candidates:
        with ThreadPoolExecutor(max_workers=3) as pool:
            # 스레드는 요청의 게이트(시연 암호·새로 조회 여부)를 물려받지 않아 요청 문맥을 복사해 넘긴다
            # 한 문맥은 동시에 한 스레드만 들어갈 수 있어 후보마다 요청 스레드에서 복사한다
            contexts = [copy_context() for _ in candidates]
            list(pool.map(lambda ctx, row: ctx.run(lookup, row), contexts, candidates))
