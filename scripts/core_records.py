"""제출용 핵심 시나리오 6개의 실행 기록을 만든다. 저장된 응답(cached)만 써서 유료 호출이 없다.

python scripts/core_records.py --out runs/core    # 문서(핵심_시나리오_6개_실행_기록.md)와 원본 기록
"""

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
for key in ("OPENAI_API_KEY", "SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY"):
    os.environ[key] = ""  # .env가 있어도 키와 개인 데이터를 쓰지 않는다
os.environ.update(REROUTE_MODE="cached", LANGSMITH_TRACING="false", REROUTE_SLACK_LIVE="0")

from fastapi.testclient import TestClient

from reroute import api
from reroute.agent import cache, config
from reroute.pipeline import preference_demo, runner
from reroute.tools.loader import load_all_scenarios
from reroute.tools.timeutil import as_utc

DECISION = {
    "intervene": "개입", "apply_approved": "승인 반영", "change_proposed": "변경 제안 감지(알림만)",
    "clue_only_unverified": "보류(합의 전)", "change_confirmed": "합의 확인(확인 카드로 승인 요청)",
    "silent_duplicate": "침묵(중복)", "silent_no_impact": "침묵(영향 없음)", "hold": "보류(질문)",
    "resume_silent": "재개(문제 없음)", "correct": "정정 · 제안 철회", "record_rejection": "승인 거절 기록",
}
TRACES = ROOT / "sample-data" / "core_traces.json"  # 녹화할 때 남긴 LangSmith 트레이스 ID (키나 주소는 없다)
REASON = {"cost_over": "비용 부담", "transfer_inconvenient": "환승 불편", "time_mismatch": "시간이 맞지 않음", "custom": "직접 입력"}
CORE = [
    ("S34", "행동", "지연을 먼저 알아채고 승인과 단톡방 합의까지 이어 간다"),
    ("S36", "침묵 · 정정", "중복과 영향 없는 소식에는 침묵하고, 정정되면 제안을 거둔다"),
    ("S37", "보류", "결과를 가르는 정보가 없으면 한 번만 묻는다"),
    ("S38", "승인 거절", "비싼 택시를 거절하면 고른 리무진으로 일정을 잇고 이유를 남긴다"),
    ("S39", "날씨", "비가 오면 다른 시간을 권하고, 위험해지면 이동을 보류한다"),
]


DID = {
    "read_email": "메일 원문 조회", "get_trip_state": "여행 일정 조회", "get_user_policy": "사용자 기준 조회",
    "propagate_delay": "지연이 전체 일정에 미치는 영향 계산", "find_alternatives": "이동 대안 비교",
}
TYPE = {"rental": "렌터카", "appointment": "약속", "hotel": "숙소", "flight": "항공", "ticket": "입장권"}


def agent_did(message) -> str:
    """저장된 모델 응답 하나가 고른 다음 행동을 한 줄로 옮긴다."""
    done = []
    for call in message.tool_calls:
        name, args = call["name"], call["args"]
        if name == "write_todos":
            todos = [t["content"] for t in args["todos"]]
            done.append(f"할 일 {len(todos)}개 계획: " + " / ".join(todos))
        elif name == "search_failure_knowledge":
            done.append(f"{TYPE.get(args.get('type'), args.get('type') or '전체')} 규정과 예외 검색")
        else:
            done.append(DID.get(name, name))
    return ", ".join(done) or "근거를 모아 결정"


def recorded_calls(run) -> list[str]:
    """재생에 쓰인 저장 응답마다 에이전트가 한 일, 응답 ID, 녹화 시각."""
    rows = []
    cls = next(c for c in vars(cache).values() if isinstance(c, type) and c.__module__ == cache.__name__ and "lookup" in vars(c))
    original = cls.lookup

    def lookup(self, prompt, llm):
        found = original(self, prompt, llm)
        if found:
            meta = found[0].message.response_metadata
            at = datetime.fromtimestamp(meta["created_at"], ZoneInfo("Asia/Seoul"))
            rows.append(f"| {len(rows) + 1} | {agent_did(found[0].message)} | `{meta['id']}` | {at:%Y-%m-%d %H:%M:%S} |")
        return found

    cls.lookup = lookup
    try:
        run()
    finally:
        cls.lookup = original
    return rows


def app_ending() -> list[tuple[str, str]]:
    """S34를 앱 서버에서 이어서 처리한다: 리무진 승인 → 단톡방 확인 카드 승인 → 업체 회신(예제)."""
    with TestClient(api.app) as client:
        def ok(reply):
            reply.raise_for_status()
            return reply.json()

        ok(client.post("/reset", json={"scenario_id": "S34"}))
        ok(client.post("/approve", json={"proposal_id": "first_proposal"}))
        ok(client.post("/slack/watch", json={"action": "select", "value": "C-TRIP-JEJU"}))
        ok(client.post("/slack/watch", json={"action": "start", "value": ok(client.get("/slack/watch"))["ticket"]}))
        for _ in range(60):
            notices = ok(client.get("/slack/watch"))["notices"]
            if notices and "card" in notices[0]:
                break
            time.sleep(0.5)
        dinner = ok(client.post("/chat/confirm", json={"card_id": notices[0]["card"]["card_id"], "ok": True}))["reply"]
        car = next(i for i in ok(client.get("/trip"))["items"] if i["id"] == "CAR-1")
        vendor = ok(client.post("/chat/demo-reply", json={"request_id": car["demo_request_id"], "outcome": "confirmed"}))["reply"]
    return [("약속 확인 카드 승인", dinner), ("렌터카 업체의 예제 회신(09:00 가능)", vendor)]


def commit() -> str:
    def git(*args):
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()

    try:
        sha = git("rev-parse", "HEAD")
    except (OSError, subprocess.CalledProcessError):  # ZIP으로 받은 폴더에는 Git 정보가 없다
        return "확인 불가(Git 정보가 없는 폴더에서 생성)"
    return f"`{sha}`" + (" + 커밋하지 않은 변경 있음(제출 전 다시 생성)" if git("status", "--porcelain") else "")


def one_line(text: str) -> str:
    return " / ".join(line.strip() for line in text.splitlines() if line.strip())


def picked(who: str, result: dict) -> str:
    state = result["final_state"]
    ride = next(a for a in state.alternatives if a["id"] == state.proposals[0].alternative_id)
    step = json.loads(result["path"].with_suffix(".state.json").read_text(encoding="utf-8"))["steps"][0]
    arrive = next(a["arrive"] for a in step["shown"]["alternatives"] if a["id"] == ride["id"])
    return (f"| {who} | {state.traveler['max_extra_cost']:,}원 | {ride['name']} | {ride['cost']:,}원 "
            f"| {arrive[11:16]} | {result['log'][0]['llm_calls']}회 |")


def next_day(state) -> str:
    """업체가 09:00를 확정한 뒤의 둘째 날. 여행 데이터의 이동 시간으로 잇는다."""
    items, legs = {i.id: i for i in state.items}, {(g["from"], g["to"]): g["travel_min"] for g in state.legs}
    walk, museum = items["APT-2"], items["TKT-1"]

    def hm(value):
        return f"{as_utc(value).astimezone(ZoneInfo(state.tz)):%H:%M}"

    return (f"09:20 인수 완료 → 이동 {legs['CAR-1', 'APT-2']}분 → {hm(walk.at)} {walk.name}({walk.duration_min}분) → "
            f"이동 {legs['APT-2', 'TKT-1']}분 → {hm(museum.at)} {museum.name}")


def weather_line(text: str) -> str:
    """시간마다 값이 같은 예보는 한 줄로 줄인다."""
    head, *hours = text.splitlines()
    times, values = zip(*(h.split(" ", 2)[1:] for h in hours), strict=True)
    if len(set(values)) > 1:
        return one_line(text)
    return f"{head} / {hours[0].split(' ')[0]} {times[0].split('~')[0]}~{times[-1].split('~')[1]} 매시간 {values[0]}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="핵심 시나리오 6개 제출 기록")
    parser.add_argument("--out", type=Path, default=ROOT / "runs" / "core")
    out = parser.parse_args(argv).out
    out.mkdir(parents=True, exist_ok=True)
    sha, rows = commit(), {s["scenario_id"]: s for s in load_all_scenarios("dev")}
    results = {}
    traces = json.loads(TRACES.read_text(encoding="utf-8")) if TRACES.exists() else {}

    def replay(sid):
        results[sid] = runner.replay(sid, "cached", runs_dir=out / "raw")

    try:
        calls = {sid: recorded_calls(lambda sid=sid: replay(sid)) for sid, *_ in CORE}
    except cache.CacheMiss as exc:
        raise SystemExit(f"저장된 모델 응답이 없는 장면이 있어 문서를 만들지 않았습니다. 먼저 녹화하세요.\n{exc}") from None
    with contextlib.redirect_stdout(io.StringIO()):
        prefs = preference_demo.run_demo(out / "raw")
        ending = app_ending()

    first = results["S34"]["log"][0]
    doc = [
        "# ReRoute 핵심 시나리오 6개 실행 기록", "", f"팀 ReRoute · 커밋 {sha}", "",
        "## 역할 분담", "",
        f"- **Deep Agents**: 지연 메일의 원문과 일정을 조회하고, 다음에 무엇을 확인할지 고르고, 근거를 모아 개입 여부와 대안을 결정한다. 1번에서 도구 {len(set(first['tool_calls']))}종을 쓰고 모델을 {first['llm_calls']}회 호출했다.",
        "- **코드 규칙**: 에이전트가 부르는 시각 계산과 대안 순위, 결정 뒤의 인용 검증, 중복 차단, 정정 철회, 합의 확인, 날씨 기준, 승인과 거절을 맡는다. 답이 정해진 일에 모델을 쓰지 않아 비용과 잘못된 판단을 줄이려는 의도다. 그래서 이 단계의 모델 호출은 0회다.",
        "- **사용자**: 추천과 일정 변경을 승인하거나 거절한다. 메일 발송, 예약 변경, 결제는 앱이 하지 않는다.", "",
        "같은 모델에 도구 없이 맡긴 일반 LLM과 비교했을 때 평가용 17건의 판단 정확도는 ReRoute 17/17, 일반 LLM 6/17이었다(2026-12-15 측정, `docs/baseline-compare.md`). 이후 코드가 바뀌었으므로 현재 커밋의 재측정값은 아니다.", "",
        "## 재현", "",
        "```bash", "python -m reroute replay S34 --mode cached   # S36, S37, S38, S39도 같다. API 키 필요 없음",
        "python -m reroute preference-demo            # 6번 개인화 비교", "python scripts/core_records.py               # 이 문서 다시 만들기", "```", "",
        "저장된 실제 모델 응답을 재생하므로 새 모델 호출은 없다. 장소, 주소, 요금, 이동 시간은 조회한 실제 정보이고 예약, 항공 안내, 대화, 예보, 업체 회신은 예제다.", "",
        "예제로 단순하게 만든 부분과 한계:", "",
        "- 렌터카 마감은 정규 영업시간인 19:45로 두었다. 업체 안내로는 사전운전 등록자에 한해 21시 전까지 추가 요금을 내고 무인으로 받을 수 있지만, 이 선택지는 제안에 넣지 않았다.",
        "- 다음 날 아침 숙소에서 렌터카 영업소까지 가는 방법과 비용은 계산하지 않는다.",
        "- 예약번호는 예제 메일에 없으므로 지어내지 않고, 보내기 전에 확인하라고 표시한다.", "",
        "| 순서 | 번호 | 유형 | 내용 |", "| --- | --- | --- | --- |",
        *(f"| {n} | {sid} | {kind} | {title} |" for n, (sid, kind, title) in enumerate(CORE, 1)),
        "| 6 | S34·S38 | 개인화 | 같은 지연에서 예산과 거절 이력이 바뀌면 추천도 바뀐다 |",
    ]
    for n, (sid, kind, title) in enumerate(CORE, 1):
        events = {e["event_id"]: e for e in rows[sid]["events"]}
        steps = json.loads(results[sid]["path"].with_suffix(".state.json").read_text(encoding="utf-8"))["steps"]
        doc += ["", f"## {n}. {title} ({sid} · {kind})", ""]
        for i, line in enumerate(results[sid]["log"]):
            event = events[line["event_id"]]
            text = event.get("body") or event.get("text") or event["type"]
            kept = " · 이동 보류" if "이동 추천을 보류" in line["reason"] else ""
            doc += [f"### {n}-{i + 1}. {DECISION[line['decision']]}{kept}", "",
                    f"- 입력: {weather_line(text) if event['source'] == 'weather' else one_line(text)}"]
            if line["llm_calls"] and line["reason"] == first["reason"] and sid != "S34":
                doc += ["- 1-1과 같은 지연 안내다. 판단, 근거, 초안도 같다(리무진 추천, 승인 대기).", ""]
                continue
            label = "판단(모델이 쓴 문장 그대로)" if line["llm_calls"] else "판단"
            doc += [f"- {label}: {line['reason']}",
                    f"- 도구: {', '.join(dict.fromkeys(line['tool_calls'])) or '없음(코드 규칙)'} · 모델 호출 {line['llm_calls']}회"]
            quotes = [line["citations"][0]["source_record_id"]] if event["source"] == "weather" else [
                f"“{c['quote']}” ({c['source_record_id']})" for c in line["citations"]]
            if quotes:
                doc.append("- 근거: " + " / ".join(dict.fromkeys(quotes)))
            for card in (steps[i].get("shown") or {}).get("weather") or []:
                if card.get("comparisons"):
                    doc += ["- 비교(앞뒤 3시간 안에서 30분 간격, 확률이 같으면 가장 이른 시간). 확률이 10%인 14:00 시작은 이 범위 밖이고 14:00 박물관 입장과도 겹친다:",
                            *(f"  - {c}" for c in card["comparisons"])]
            if line["decision"] == "record_rejection":
                saved = results[sid]["final_state"].preferences_log[-1]
                names = {a["id"]: a["name"] for a in results[sid]["final_state"].alternatives}
                doc.append(f"- 저장된 선호: 선택 {names[saved['chosen']]} · 이유 {REASON[saved['reason']]} · {saved['count']}회째")
            if line["llm_calls"] or line["decision"] == "record_rejection":
                doc += [f"- 초안: {one_line(d['text'])}" for d in (steps[i].get("shown") or {}).get("drafts") or []]
            if line["llm_calls"]:
                doc += ["", f"에이전트가 앞 결과를 보고 다음 행동을 고른 순서(녹화 모델 {config.RECORDED_MODEL}):", "", "| 호출 | 에이전트가 한 일 | OpenAI 응답 ID | 녹화 시각(KST) |",
                        "| --- | --- | --- | --- |", *calls[sid]]
                if trace := traces.get(sid):
                    doc += ["", f"녹화 때 LangSmith에 남긴 트레이스 ID: `{trace}`"]
            doc.append("")
        if sid == "S34":
            doc += ["### 결말: 앱에서 승인한 뒤", "", *(f"- {what}: {one_line(reply)}" for what, reply in ending), "",
                    ("약속을 옮기면 승인한 리무진으로도 늦지 않는다. 업체 회신에는 필수 일정인 박물관만 나오지만, "
                    f"다음 날 전체 흐름은 {next_day(results['S34']['final_state'])}이다.")]
    doc += ["", "## 6. 같은 지연에서 예산과 거절 이력이 바뀌면 추천도 바뀐다 (S34·S38 · 개인화)", "",
            "### 같은 지연, 예산이 다른 두 사용자", "",
            "1번과 4번은 여행과 지연이 같고 예산만 다르다. 두 결정 모두 저장된 실제 모델 응답이다.", "",
            "| 사용자 | 추가 예산 | 에이전트가 고른 이동편 | 비용 | 숙소 도착 | 모델 호출 |", "| --- | --- | --- | --- | --- | --- |",
            *(picked(who, results[sid]) for who, sid in (("1번(S34)", "S34"), ("4번(S38)", "S38"))), "",
            "### 예산과 거절 이력을 하나씩 바꾼 비교", "",
            "추천 순위를 정하는 코드 규칙만 돌린 결과다(모델 호출 0회).", "",
            "| 단계 | 바꾼 것 | 추천 | 비용 | 숙소 도착 |", "| --- | --- | --- | --- | --- |",
            *(f"| 6-{i} | {p['label']} | {p['name']} | {p['cost']:,}원 | {p['arrive'][11:16]} |" for i, p in enumerate(prefs, 1)), "",
            "한 번의 거절은 기록만 하고, 같은 이유로 두 번 거절하면 그때 고른 이동편을 먼저 권한다. 기억을 지우면 원래 추천으로 돌아간다."]
    path = out / "핵심_시나리오_6개_실행_기록.md"
    path.write_text("\n".join(doc).rstrip() + "\n", encoding="utf-8")
    print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
