# 모델 인용 검증 후 재시도 여부 결정하기 (#152)

루티가 항공 지연을 알리면서 실제 도착 안내와 다른 시각을 인용했다면 같은 메일을 다시 읽어 고칠 수 있다. 반면 원문이 없거나 대상이 모호하면 다시 읽어도 근거를 확보할 수 없다. 이 차이를 기준으로 모델 재시도와 보류를 구분한다.

## agent.py에서 호출하는 방법

`AgentOutput`을 받은 뒤 `build_drafts`와 제안 등록 전에 호출한다. 초안이 인용한 문구로 모델 인용 누락을 대신 채우지 않는다.

```python
from reroute.agent import tools_read
from reroute.gates.citations import check_model_citations

check = check_model_citations(
    o.citations, decision=o.decision, origin="small",
    event=event, state=state, impact=impact,
    sources=tools_read.sources(), source_contexts=tools_read.booking_contexts(),
)
record = check.decision.to_dict()  # {"action": "retry", "reason": "quote_not_found"}
```

- `origin`은 실제 응답을 만든 모델의 등급이다. 최초 모델도 상위 모델이면 `"large"`로 전달한다. 재시도할 때는 원문과 예약 조건을 유지하고 상위 모델의 새 응답 전체를 검증한다.
- `check.decision.to_dict()`만 실행 기록에 넣는다. `action`과 `reason`을 키로 갖는 JSON 객체다. NamedTuple을 그대로 직렬화하면 배열이 된다.
- `check.verified`는 검증된 표시용 모델 인용이다. `continue`일 때만 채워진다. 원래의 `o.citations` 전체를 다시 붙이지 않는다.
- `check.retry_errors`는 재시도할 때만 전달한다. 예를 들어 `[{"source_record_id": "notice", "reason": "quote_not_found"}]`이다. 재시도 대상인 필수 ID별로 한 건씩만 남기며 다른 예약 ID, 모델이 지어낸 ID, 인용문과 원문은 제외한다. 이 목록이나 `check` 전체를 기록하지 않는다.

## 필수 원문과 판정 순서

`required_source_ids(event, state, impact, sources=..., source_contexts=..., decision=...)`가 모델이 고른 인용과 독립적으로 대상을 정한다. 호출부에서 다시 계산할 필요가 없다.

1. `intervene`이면 알림 원문 `event.source_record_id`가 필수다. 나머지 판단에서는 잘못된 인용을 제외하되 누락만으로 재시도하지 않는다.
2. 계산상 위험한 렌터카마다 검증된 예약 메타데이터를 대조한다. 여행·일정·예약번호·픽업일과 지정된 지점이 일치하는 원문이 있으면 함께 요구한다. 예약번호가 메타데이터에 없으면 원문에 명시된 단일 예약번호만 허용한다. 후보가 여럿이면 대상을 확정하지 않는다.
3. 위험 항목이 있어도 아직 받지 않은 회신과 미래의 예약 메일은 요구하지 않는다. S8·S9·S17·E34의 첫 알림에는 이 시점에 연결된 예약 메일이 없다. S18처럼 두 위험 예약의 원문이 각각 연결된 경우에는 알림과 두 예약 원문 모두 필요하다.
4. 각 인용을 자기 예약의 문맥으로 검증한 뒤 한 번에 판정한다. 필수 원문마다 통과한 인용이 하나 이상 있으면 잘못된 추가 인용만 제외한다. 필수 원문 두 개 중 하나만 제대로 인용한 경우는 누락이다.

| action | 후속 처리 |
| --- | --- |
| `continue` | `verified` 또는 `optional_excluded`. 통과한 인용으로 진행한다. |
| `retry` | 하위 모델이 필수 인용을 빠뜨리거나 잘못 썼다. 상위 모델이 다르고 호출·토큰 한도가 남은 경우에만 이벤트당 1회 재시도한다. |
| `ask` | `missing_source` 또는 `context_mismatch`. 현재 `questions.apply_answer`에는 두 사유를 해결할 입력 필드가 없다. 두 경우 모두 연동부에서는 `hold`로 처리하고 사용자 확인이 필요하다고 안내한다. 수하물·영업시간 필드로 대체하지 않는다. |
| `hold` | 코드 초안 검증 실패, 상위 모델 필수 근거 검증 실패, 검증 정보 부족. 실패한 결과를 노출하지 않는다. |

필수 자료가 있는데 다른 원문만 인용하면 `required_not_cited`, 인용이 전혀 없으면 `no_citations`, 존재하지 않는 ID만 제시하면 `wrong_source_id`다. 빈 인용과 원문에 없는 인용은 각각 `empty_quote`, `quote_not_found`다.

## 코드가 만든 초안

`build_drafts`의 결과는 기존처럼 `filter_drafts`로 검증한다. 잘못된 예약을 참조한 초안도 `origin="code"`이면 `hold / context_mismatch`로 차단한다. 모델 재시도나 사용자 질문으로 넘기지 않는다. 필수 ID는 해당 초안에 필요한 범위로 지정한다.

```python
from reroute.gates.citations import classify_citation_failure, verify_citations

sources = {"notice": "도착 20:30", "booking": "제주공항점 20시 마감"}
citations = [{"source_record_id": "notice", "quote": "도착 20:30"}]
report = verify_citations({"citations": citations}, sources)
result = classify_citation_failure(
    report, origin="small", sources=sources, required_source_ids={"notice", "booking"},
    source_record_ids=[c["source_record_id"] for c in citations],
)
assert result.to_dict() == {"action": "retry", "reason": "required_not_cited"}
```

`verify_citations`는 기존처럼 `ok`와 `missing`만 반환한다. 이 결과로 직접 판정할 때는 제출한 인용 ID 목록을 중복까지 그대로 넘긴다. 성공 보고서에 ID 정보가 없으면 필수 인용 여부를 알 수 없어 `hold / invalid_report`가 된다. `filter_drafts`의 검증 기록에는 이미 `source_record_ids`가 들어 있다.

## 검증 방법

`python -m pytest -q tests/test_citation_retry.py tests/test_citations.py tests/test_pipeline_citations.py`로 누락·선택 인용·복수 예약·다른 예약 차단과 가짜 모델의 복구 및 재실패를 확인한다.

실제 호출, 횟수와 토큰 상한, 기록 연결은 동현님 후속 PR에서 처리한다. S8·S9·S17·E34는 최초 모델 선택과 실패 후 재시도를 구분해 측정한다. 가짜 모델과 녹화 재생은 실제 모델 성능이나 요금 집계에서 제외한다.
