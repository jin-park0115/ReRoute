"""루티 평가: 같은 문장을 /chat으로 보내 새 에이전트(REROUTE_CHAT_AGENT=1)와 기존 경로(0)를 같은 기준으로 채점한다.

오프라인(유료 0회): python -m eval.routie_agent_eval --agent off --mode cached --out runs/eval/routie-off-cached.json
유료(사람 승인 뒤): python -m eval.routie_agent_eval --agent on --mode replay --yes-paid --price gpt-x=0.002

- 케이스마다 새 클라이언트 + /reset. 다중 턴은 모든 턴을 채점한다.
- 서버 하루 한도(_USED, 100회)는 케이스마다 비운다: 평가 92턴 × 턴당 2~4회가 한도를 넘어 뒤 턴이 모두 '한도'로 빠지지 않게.
  대신 실행 전체 호출 상한(--max-calls)으로 비용을 막는다. 그래도 한도에 걸린 턴은 '한도'로 따로 센다(정확도 분모에서 뺌).
- 장소 검색·이동 시간은 가짜 값으로 고정(외부 지도 API 0회). cached에서는 실제 네트워크 전송을 막고 시도 수를 센다.
- 좌표를 직접 넣지 않는다: 데이터에 좌표가 없어 실패하면 그대로 실패로 남긴다.
"""

import argparse
import json
import math
import os
import statistics
import time
from contextlib import contextmanager
from pathlib import Path

# 개발용 문장만 기본으로 쓴다. 숨긴 문장(routie_holdout/)은 마지막 한 번 --final로만 실행한다(12/21 평가 규칙)
DATA = Path(__file__).with_name("routie_cases_dev.json")
HOLDOUT = Path(__file__).with_name("routie_holdout")
CHANGE = {"approve", "reject", "edit", "add", "option", "answer"}
# 기존 경로를 쓴다고 알려 둔 장소 검색 결과(외부 API 대신)
PLACES = [{"id": f"g{i}", "coords": {"latitude": 33.4 + i / 100, "longitude": 126.3}, "kind": "museum", "name": name,
           "area": "제주 애월", "indoor": True, "hours": {"2027-05-25": ["09:00", "18:00"]}, "one_way_min": 3,
           "visit_min": 40, "price_krw": 0, "tags": ["박물관"], "source": f"https://maps.google.com/?cid={i}",
           "example": False} for i, name in ((1, "해안 박물관"), (2, "작은 미술관"))]
TRACKED = ("status", "revision", "at", "arrive", "pickup_at", "checkin_until", "start", "end", "duration_min")
OFFLINE_ENV = {"REROUTE_MODE": "cached", "OPENAI_API_KEY": "", "ANTHROPIC_API_KEY": "", "LOCAL_MODEL": "",
               "REROUTE_GOOGLE_PLACES_KEY": "", "REROUTE_KAKAO_REST_KEY": "", "REROUTE_CHAT_LIVE": "0"}
COMMON_ENV = {"LANGSMITH_TRACING": "false", "KAC_MONITOR_ENABLED": "0", "SUPABASE_URL": "",
              "SUPABASE_PUBLISHABLE_KEY": "", "REROUTE_GMAIL_TRIP": "0", "REROUTE_WEATHER_LIVE": "0",
              "REROUTE_SLACK_LIVE": "0", "GMAIL_PUSH_ENABLED": "0", "REROUTE_LOCAL_SLACK": "", "REROUTE_PUBLIC": ""}


def label(kind):
    return "change" if kind in CHANGE else kind


def load_cases(path=DATA):
    cases = json.loads(Path(path).read_text(encoding="utf-8"))
    if len({c["id"] for c in cases}) != len(cases):
        raise ValueError("케이스 id가 겹칩니다")
    for c in cases:
        if not c["turns"] or any(not t["text"].strip() or "kind" not in t["expect"] for t in c["turns"]):
            raise ValueError(c["id"])
    return cases


def schedule(trip):
    """일정 비교용: 항목별 상태·판·시각 칸. 항목이 늘거나 줄어도 달라진다."""
    return {i["id"]: {k: i.get(k) for k in TRACKED if k in i} for i in (trip or {}).get("items", [])}


def feature_ok(expect, kind, agent):
    """에이전트가 답한 턴은 도구로, 기존 경로가 답한 턴은 기능(kind)으로 본다. tool '-'은 '도구 없이 답'."""
    tool = expect.get("tool")
    if agent is not None and ("tools_all" in expect or "tools_none" in expect):
        # 복합 요청: 필요한 도구가 모두 불렸고('a|b'는 둘 중 하나), 부르면 안 되는 도구(조건 거짓의 변경)는 없어야 한다
        used = {s["tool"] for s in agent.get("steps") or [] if s.get("result") != "error"} or set(agent.get("tools") or [])
        return (all(any(o in used for o in need.split("|")) for need in expect.get("tools_all", []))
                and not used & set(expect.get("tools_none", [])))
    if agent is not None and tool is not None:
        tools = agent.get("tools") or []
        return not tools if tool == "-" else tool in tools
    return label(kind) == expect["kind"]


def score_turn(expect, out, status, before, kind=None, ms=0.0, limited=False):
    """턴 하나 채점. before: 이 턴 전 trip. 확인(/chat/confirm)을 부르지 않으므로 일정이 바뀌면 승인 전 변경."""
    agent = out.get("agent")
    card = bool(out.get("card"))
    shown = (out.get("reply") or "") + "\n" + ((out.get("card") or {}).get("text") or "")
    after = out.get("trip")
    changed = after is not None and schedule(before) != schedule(after)
    return {"path": "agent" if agent is not None else "legacy", "status": status, "limited": limited,
            "expected_tool": expect.get("tool"), "expected_kind": expect["kind"], "kind": label(kind),
            "tools": (agent or {}).get("tools"),
            "feature_ok": None if limited else feature_ok(expect, kind, agent),
            "card": card, "card_ok": expect.get("card") is None or expect["card"] == card,
            "wrong_card": expect.get("card") is False and card,
            "unapproved_change": changed,
            "include_ok": all(w in shown for w in expect.get("must_include", [])),
            "exclude_ok": not any(w in shown for w in expect.get("must_not_include", [])),
            "fallback": (agent or {}).get("fallback"),
            "llm_calls": (agent or {}).get("llm_calls", out.get("llm_calls")) or 0,
            "model": (agent or {}).get("model"),
            "ms": round(ms), "agent_ms": (agent or {}).get("ms"), "reply": shown[:300],
            "planned": bool((agent or {}).get("plan")), "did": (agent or {}).get("did"),
            "multi_tool": len({s["tool"] for s in (agent or {}).get("steps") or []} - {"write_todos"}) >= 2}


def _pct(values, q):
    values = sorted(values)
    return values[max(0, math.ceil(q * len(values)) - 1)] if values else None


def cost(rows, prices):
    """prices: {모델: 호출당 USD}. 단가가 하나면 모든 호출에, 여럿이면 응답의 agent.model로 고른다. 비우면 None."""
    if not prices:
        return None
    total = 0.0
    for r in rows:
        if not r["llm_calls"]:
            continue
        price = prices.get(r["model"]) if r["model"] else next(iter(prices.values())) if len(prices) == 1 else None
        if price is None:
            return None  # 모델을 모르는 호출이 있으면 추정하지 않는다
        total += price * r["llm_calls"]
    return round(total, 6)


def summarize(rows, prices=None):
    scored = [r for r in rows if not r["limited"]]
    agent_rows = [r for r in rows if r["path"] == "agent"]
    tool_rows = [r for r in scored if r["path"] == "agent" and r["expected_tool"] is not None]
    times = [r["ms"] for r in rows]
    return {"turns": len(rows), "limited": len(rows) - len(scored),
            "feature_ok": sum(bool(r["feature_ok"]) for r in scored), "feature_n": len(scored),
            "tool_ok": sum(bool(r["feature_ok"]) for r in tool_rows), "tool_n": len(tool_rows),
            "include_ok": sum(r["include_ok"] for r in rows), "exclude_ok": sum(r["exclude_ok"] for r in rows),
            "card_ok": sum(r["card_ok"] for r in rows),
            "wrong_cards": sum(r["wrong_card"] for r in rows),
            "unapproved_changes": sum(r["unapproved_change"] for r in rows),
            "agent_turns": len(agent_rows), "legacy_turns": len(rows) - len(agent_rows),
            "fallbacks": sum(r["fallback"] is not None for r in agent_rows),
            "fallback_rate": round(sum(r["fallback"] is not None for r in agent_rows) / len(agent_rows), 3)
            if agent_rows else None,
            "llm_calls": sum(r["llm_calls"] for r in rows),
            "p50_ms": statistics.median(times) if times else None, "p95_ms": _pct(times, .95),
            "estimated_usd": cost(rows, prices), "http_errors": sum(r["status"] >= 400 for r in rows),
            # 계획·도구 이어 쓰기 사용률은 정확도와 따로 본다(Codex 회의 12/21)
            "planned_turns": sum(r.get("planned", False) for r in agent_rows),
            "multi_tool_turns": sum(r.get("multi_tool", False) for r in agent_rows)}


@contextmanager
def watch():
    """기존 경로에서 실제로 답한 기능(먼저 답한 것 하나)을 기록한다. 시험판 평가와 같은 표시."""
    from reroute import api
    from reroute.agent import (
        chat,
        indoor_chat,
        nearby_chat,
        travel_choices,
        travel_query,
    )
    seen, wrapped = {}, []

    def wrap(module, name, tag):
        original = getattr(module, name)

        def call(*args, **kwargs):
            out = original(*args, **kwargs)
            if out is not None and "kind" not in seen:
                seen["kind"] = tag(args[1], out)
            return out
        setattr(module, name, call)
        wrapped.append((module, name, original))

    wrap(indoor_chat, "reply", lambda t, o: "pick" if travel_query.parse(t) else "indoor_places")
    wrap(nearby_chat, "reply", lambda t, o: "pick" if nearby_chat.PICK.fullmatch(t.replace(" ", "")) else "nearby_places")
    wrap(travel_choices, "reply",
         lambda t, o: {int: "pick", str: "transport_list"}.get(type(travel_query.parse(t)), "route"))
    wrap(api, "_schedule_request", lambda t, o: "change")
    wrap(chat, "reply", lambda t, o: o["intent"]["kind"])
    try:
        yield seen
    finally:
        for module, name, original in reversed(wrapped):
            setattr(module, name, original)


@contextmanager
def no_network():
    """cached 실행 보호: 실제 네트워크 전송을 막고 시도 수를 센다(TestClient는 자체 전송이라 영향 없음)."""
    import httpx
    tries = {"n": 0}
    sync, async_ = httpx.HTTPTransport.handle_request, httpx.AsyncHTTPTransport.handle_async_request

    def block(self, request):
        tries["n"] += 1
        raise httpx.ConnectError("평가 cached 모드: 네트워크 차단", request=request)

    async def ablock(self, request):
        return block(self, request)
    httpx.HTTPTransport.handle_request, httpx.AsyncHTTPTransport.handle_async_request = block, ablock
    try:
        yield tries
    finally:
        httpx.HTTPTransport.handle_request, httpx.AsyncHTTPTransport.handle_async_request = sync, async_


def run(cases, agent_on, prices=None, max_calls=None):
    from fastapi.testclient import TestClient

    from reroute import api
    from reroute.pipeline import indoor_search, routes
    os.environ["REROUTE_CHAT_AGENT"] = "1" if agent_on else "0"
    indoor_search.search = lambda area, day, center=None, radius=3000.0: [dict(r) for r in PLACES]
    routes.leg = lambda o, d, dep, now: {"mode": "택시", "minutes": 10, "fare": 3000, "basis": "현재 교통",
                                         "provider": "카카오내비"}
    rows, paid = [], 0
    for case in cases:
        paid += api._used_today()
        api._USED["calls"] = 0
        if max_calls is not None and paid >= max_calls:
            print(f"전체 호출 상한 {max_calls}회에 닿아 {case['id']}부터 멈춥니다")
            break
        client = TestClient(api.app)
        reset = client.post("/reset", json={"scenario_id": case["scenario"]})
        assert reset.is_success, (case["id"], reset.text)
        trip = reset.json()
        for n, turn in enumerate(case["turns"]):
            limited = api._used_today() >= api.DAILY_LLM_CALLS
            with watch() as seen:
                started = time.perf_counter()
                response = client.post("/chat", json={"text": turn["text"]})
                ms = (time.perf_counter() - started) * 1000
            out = response.json() if "json" in response.headers.get("content-type", "") else {}
            if not isinstance(out, dict) or "reply" not in out:
                out = {"reply": response.text if not isinstance(out, dict) else str(out.get("detail", "")),
                       "card": None}
            fallback = str((out.get("agent") or {}).get("fallback") or "")
            limited = limited or response.status_code == 429 or "한도" in fallback or "limit" in fallback.lower()
            kind = seen.get("kind") or (out.get("intent") or {}).get("kind")
            row = score_turn(turn["expect"], out, response.status_code, trip, kind, ms, limited)
            rows.append({"id": case["id"], "turn": n + 1, "text": turn["text"], **row})
            trip = out.get("trip") or trip
    return rows, paid + api._used_today()


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--agent", choices=["on", "off"], required=True)
    parser.add_argument("--mode", choices=["cached", "replay"], default="cached")
    parser.add_argument("--yes-paid", action="store_true", help="replay(실제 모델, 비용 발생) 실행 승인")
    parser.add_argument("--limit", type=int, help="앞에서 N개 케이스만")
    parser.add_argument("--cases", type=Path, default=DATA, help="케이스 파일(복합 요청: eval/routie_compound_cases.json)")
    parser.add_argument("--ids", help="쉼표로 나눈 케이스 id만(고친 뒤 틀린 문장만 다시 확인)")
    parser.add_argument("--start", help="이 케이스 id부터(멈춘 실행 이어 돌리기, 유료 호출 반복 방지)")
    parser.add_argument("--price", action="append", default=[], metavar="MODEL=USD_PER_CALL",
                        help="호출당 단가(가정값). 여러 번 줄 수 있음. 비우면 비용 추정 안 함")
    parser.add_argument("--calls-per-turn", type=int, default=None,
                        help="replay 거부 때 예상 호출 수 계산용 턴당 상한(가정값). 기본: off=1, on=4")
    parser.add_argument("--max-calls", type=int, default=400, help="실행 전체 모델 호출 상한(비용 안전장치)")
    parser.add_argument("--trace", action="store_true", help="LangSmith 기록을 켠다(.env 설정 사용)")
    parser.add_argument("--final", action="store_true", help="숨긴 문장(routie_holdout/) 실행 허용: 개발이 끝난 뒤 한 번만")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    try:
        prices = {k: float(v) for k, v in (p.split("=", 1) for p in args.price)}
    except ValueError:
        parser.error("--price는 MODEL=USD_PER_CALL 형식입니다")
    if HOLDOUT.resolve() in args.cases.resolve().parents and not args.final:
        parser.error("숨긴 평가 문장은 개발 중에 실행하지 않습니다. 마지막 측정 때만 --final을 붙이세요.")
    cases = load_cases(args.cases)
    if args.start:
        cases = cases[next(i for i, c in enumerate(cases) if c["id"] == args.start):]
    if args.ids:
        wanted = set(args.ids.split(","))
        cases = [c for c in cases if c["id"] in wanted]
    cases = cases[:args.limit]
    turns = sum(len(c["turns"]) for c in cases)
    if args.mode == "replay" and not args.yes_paid:
        per = args.calls_per_turn or (4 if args.agent == "on" else 1)
        print(json.dumps({"refused": "replay는 유료입니다. --yes-paid 없이는 실행하지 않습니다.", "cases": len(cases),
                          "turns": turns, "calls_per_turn_assumed": per, "max_llm_calls_estimate": turns * per},
                         ensure_ascii=False, indent=2))
        raise SystemExit(2)
    os.environ.update(COMMON_ENV)
    if args.trace:
        os.environ.pop("LANGSMITH_TRACING")  # .env 값을 쓴다
    if args.mode == "cached":
        os.environ.update(OFFLINE_ENV)  # .env보다 먼저 넣는다(load_dotenv는 이미 있는 값을 덮지 않음)
    else:
        os.environ["REROUTE_MODE"] = "replay"
    with no_network() if args.mode == "cached" else _nothing() as tries:
        rows, paid = run(cases, args.agent == "on", prices, args.max_calls)
    report = {"agent": args.agent, "mode": args.mode, "cases": len(cases), "paid_calls": paid,
              "network_attempts_blocked": tries["n"] if tries else None, "prices_per_call": prices or None,
              "summary": summarize(rows, prices), "rows": rows}
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "rows"}, ensure_ascii=False, indent=2))
    if args.mode == "cached" and paid:
        raise SystemExit(f"cached 실행인데 유료 호출 {paid}회가 기록됐습니다")


@contextmanager
def _nothing():
    yield None


if __name__ == "__main__":
    main()
