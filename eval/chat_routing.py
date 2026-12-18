"""python -m eval.chat_routing

실제 규칙과 카드 생성은 CSV 정답으로 평가한다. 모델 경로는 모의 응답으로만
검사한다. 상위 모델의 캐시 미스 뒤 규칙으로 돌아온 답은 모델 성능에 넣지 않는다.
"""

import csv
import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

from reroute.agent import chat
from reroute.agent.cache import CacheMiss
from reroute.tools.loader import load_trip_state
from reroute.types import Proposal

PHRASES = Path(__file__).resolve().parents[1] / "tests" / "chat_phrases.csv"
NOW = datetime.fromisoformat("2027-05-24T17:00:00+09:00")


def _states():
    taxi = load_trip_state("S1")
    taxi.proposals = [Proposal(proposal_id="PRP-EVT-101", alternative_id="ALT-TAXI")]
    flight = taxi.model_copy(deep=True)
    flight.alternatives.append({"id": "ALT-FLT", "name": "KE9002 대체편", "kind": "flight"})
    flight.proposals = [Proposal(proposal_id="P-FLT", alternative_id="ALT-FLT")]
    return {"taxi": taxi, "flight": flight}


def _card(out):
    action = (out["card"] or {}).get("action")
    return f"{action['type']}:{action.get('proposal_ref') or action.get('item_id')}" if action else ""


def evaluate():
    states = _states()
    with PHRASES.open(encoding="utf-8") as source:
        rows = list(csv.DictReader(source))
    errors = []
    direct_errors = []
    routes = Counter()
    local = Mock()
    local_invoke = local.with_structured_output.return_value.invoke
    local_invoke.side_effect = TimeoutError
    upper = Mock()
    invoke = upper.with_structured_output.return_value.invoke
    invoke.side_effect = CacheMiss
    with patch.object(chat.agent, "local_model", return_value=local), patch.object(
        chat.agent, "make_model", return_value=upper
    ):
        for row in rows:
            state = states[row["state"]]
            text = row["text"]
            out = chat.reply(text, state, None, NOW)
            actual = (out["intent"]["kind"], _card(out))
            if actual != (row["kind"], row["card"]):
                errors.append({**row, "actual": actual})
            before = invoke.call_count
            routed = chat.reply(text, state, "cached", NOW)
            route = "upper" if invoke.call_count > before else routed["by"]
            routes[route] += 1
            actual = (routed["intent"]["kind"], _card(routed))
            if route == "rules" and actual != (row["kind"], row["card"]):
                direct_errors.append({**row, "actual": actual})

        # 같은 문장에 대한 고정 모델 응답. 실제 Gemma 정확도와 무관하다.
        attempts = local_invoke.call_count
        probes = {}
        local_invoke.side_effect = None
        invoke.side_effect = None
        invoke.return_value = chat.Intent(kind="booking_card")
        for kind in ("booking_card", "unclear"):
            local_invoke.return_value = chat.Intent(kind=kind)
            _, by, _ = chat.interpret("저녁 걸로 갈 수 있어?", states["taxi"], "cached", NOW)
            probes[kind] = by

    return {
        "rows": len(rows),
        "rules_exact": len(rows) - len(errors),
        "errors": errors,
        "direct_errors": direct_errors,
        "simulated_local_timeout_attempts": attempts,
        "simulated_local_timeout_routes": dict(routes),
        "simulated_local_output_routes": probes,
    }


if __name__ == "__main__":
    print(json.dumps(evaluate(), ensure_ascii=False, indent=2))
