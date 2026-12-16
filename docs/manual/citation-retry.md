# 근거 검증 뒤 상위 모델에 다시 물어볼 때 (#152)

예를 들어 제주공항점의 원문에 ‘20시 마감’이라고 적혀 있다. 하위 모델이 ‘21시 마감’으로 인용했다면 같은 원문을 다시 읽으면 바로잡을 수 있다. 어느 지점인지 모르거나 해당 원문이 없으면 먼저 사용자에게 확인한다.

## 호출 예시

```python
from reroute.gates.citations import classify_citation_failure, verify_citations

sources = {"booking": "제주공항점 20시 마감"}
report = verify_citations(
    {"citations": [{"source_record_id": "booking", "quote": "21시 마감"}]},
    sources,
)
decision = classify_citation_failure(
    report, origin="small", sources=sources, required_source_ids={"booking"},
)
assert (decision.action, decision.reason) == ("retry", "quote_not_found")
```

- 한 번에 `verify_citations`의 결과 하나 또는 `filter_drafts`의 검증 기록 한 건을 넘긴다. 여러 예약이 섞이면 검증 단계에서 `context`와 `source_contexts`도 전달한다.
- `required_source_ids`는 현재 예약에서 확인한 **필수 원문 전체**다. 모델이 답한 ID나 전체 메일함의 키로 채우면 안 된다. 대상이 모호하면 `None`, 필요한 원문을 찾지 못했다면 빈 집합을 준다.
- 필수 근거를 확보한 뒤 별도로 검증하는 선택 인용에만 `required=False`를 쓴다. 기존 `agent.py`의 모델 보충 인용이 이에 해당한다. 현재 코드가 만드는 초안에는 `origin="code"`를 쓴다.

## 결과 처리

| action | 의미와 후속 동작 |
|---|---|
| `continue` | 검증 통과 또는 선택 인용 제외. 실패한 인용은 표시하지 않는다. |
| `ask` | 예약·지점·날짜가 모호하거나 필수 원문이 없다. 확인할 항목만 질문한다. |
| `retry` | 필수 원문이 모두 있고 하위 모델 인용이 누락되거나 틀렸다. 호출·토큰 한도 안에서 상위 모델로 한 번만 다시 검증한다. |
| `hold` | 코드가 만든 초안 오류, 상위 모델 실패, 알 수 없는 검증 오류가 해당한다. 실패한 결과는 차단한다. |

원문 ID 오류가 나도 필수 원문이 모두 있으면 `wrong_source_id`, 실제 자료가 부족하면 `missing_source`다. 한 검증 결과에 오류가 섞이면 `context_mismatch`가 우선이다. 여러 결과를 모을 때도 필수 근거의 대상과 자료부터 확인한 다음 재시도를 결정한다.

이 함수는 모델을 호출하지 않는다. 연동부에서 상위 모델 결과에 동일한 원문과 예약 조건으로 다시 검증을 적용하고 `origin="large"`로 판정한다. 사용자에게는 통과한 인용과 `filter_drafts`가 허용한 초안만 보여 준다. 실행 기록에는 판정 코드만 남기고 원문과 평가 정답을 추가하지 않는다.

## 검증 방법

`python -m pytest -q tests/test_citation_retry.py`로 가짜 모델이 21시를 20시로 고치는 경우와 22시로 다시 틀리는 경우를 확인한다.

실제 모델 비교에서는 S8·S9·S17·E34의 **최초 모델 선택**과 하위 모델의 **검증 실패 후 재시도**를 나눠 집계한다. 시나리오별 최초·최종 판단, 재시도 사유와 횟수, 정확도와 총비용을 비교한다. 가짜 모델과 녹화 재생 결과는 실측에서 제외한다.
