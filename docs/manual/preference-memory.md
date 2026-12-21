# 같은 여행에서 두 번 거절하면 다음 추천이 바뀐다

제주공항에서 20시 50분에 출발한다. 예산은 5만 원, 환승은 한 번까지 허용한다. 택시와 리무진 모두 23시 체크인 마감을 지킬 수 있다. 여행자는 이동 비용을 아끼려고 택시를 거절하고 리무진을 골랐다.

| 같은 조건으로 다시 비교한 시점 | 첫 번째 이동편 | 요금 | 숙소 도착 |
| --- | --- | --- | --- |
| 거절 전 | 택시 | 42,000원 | 21:40 |
| 비용을 이유로 한 번 거절 | 택시 | 42,000원 | 21:40 |
| 별개의 제안을 같은 이유로 두 번 거절 | 리무진 버스 | 5,500원 | 22:10 |
| 이번 여행의 선호 기억 삭제 | 택시 | 42,000원 | 21:40 |

첫 거절은 일시적인 선택일 수 있어 기본 순위를 유지한다. 사용자가 다시 비교를 요청했을 때의 순위이며, 거절한 제안은 즉시 닫힌다. 같은 제안의 거절을 두 번 받아도 한 건으로 센다.

같은 사유가 두 번 쌓이면 사용자가 직접 고른 대안을 우선한다. 이때 리무진은 30분 더 걸리고 36,500원 저렴하다. 마감이 22시라면 리무진이 늦으므로 택시가 앞선다. 에이전트가 조건을 위반한 후보를 제시하면 보류한다.

## 재현 방법

저장소 루트에서 실행한다.

```bash
python -m reroute memory-demo
```

S5의 예제 여행과 거절 입력을 사용해 별개의 제안 두 건을 구성한다. 두 번째 거절은 첫 거절 5분 뒤로 설정했다. 실제 추천 함수와 거절·삭제 코드를 실행하며, 모델 호출이나 저장된 모델 응답은 필요 없다. 시연 결과는 개발·평가 24건의 점수에 포함하지 않는다.

## Deep Agents로 판단 과정 확인하기

| 명령 | 실행 방식 | LangSmith 전송 |
| --- | --- | --- |
| `python -m reroute memory-demo` | Python 추천 규칙 비교 | 없음 |
| `python -m reroute memory-demo --mode scripted` | Deep Agents와 로컬 테스트 모델 | 없음 |
| `python -m reroute memory-demo --mode scripted --langsmith` | 같은 테스트를 한 트레이스에 기록 | 있음 |
| `python -m reroute memory-demo --mode replay --langsmith` | 설정된 모델 사용, 비용 발생 가능 | 있음 |

테스트 모델은 도구를 호출할 순서만 정해 둔다. 여행 상태와 현재 선호를 읽고 지연을 계산한 뒤, 이동 대안 도구가 반환한 통과 후보 중 첫 번째를 고른다. 도구가 제시한 이동편과 최종 제안, 초안까지 이어지는 과정을 검증한다. 모델이 스스로 도구를 선택하는 능력은 이 테스트로 평가할 수 없다.

`--langsmith`를 쓸 때는 실행 환경에 `LANGSMITH_TRACING=true`와 `LANGSMITH_API_KEY`를 설정한다. 예제 입력과 도구 결과가 선택한 위치에 기록된다. 팀 APAC 키를 쓰면 `LANGSMITH_ENDPOINT=https://apac.api.smith.langchain.com`을 설정한다.

- 에이전트에 기록하려면 `LANGSMITH_AGENT_ID=reroute`와 `LANGSMITH_AGENT_ENVIRONMENT=local`을 함께 설정하고 기존 `LANGSMITH_PROJECT`는 제거한다.
- 프로젝트에 기록하려면 `LANGSMITH_PROJECT`만 지정한다. 두 방식을 모두 생략하면 `reroute-dev`를 사용한다.
- 두 방식을 섞거나 에이전트 설정 중 하나만 넣으면 시연 전송을 시작하지 않는다. 환경변수를 바꾸면 실행 중인 프로세스를 다시 시작한다.

`replay`는 OpenAI 키와 모델 설정이 필요하고 기존 로컬 응답을 재사용할 수도 있다.

LangSmith에서 `memory-demo` 태그를 찾는다. 테스트 기록 이름에는 `TEST · scripted`가 표시된다. 상위 실행의 Outputs에서 이력 건수와 추천 결과를 확인한 뒤, 세 번째 단계의 `get_user_policy`와 `find_alternatives`를 펼치면 거절 두 건이 추천 순위에 반영된 과정을 볼 수 있다. 네 번째 단계에서는 비교 입력의 선호 이력이 비어 있다.

## 화면에서 읽는 기록

- 기본 출력은 `runs/demo/S5-memory-demo.json`이다. `--out 폴더`로 위치를 바꿀 수 있다. 같은 폴더에서 다시 실행하면 이 예제 파일을 갱신한다.
- Deep Agents 실행은 모드에 따라 `S5-memory-scripted.json` 또는 `S5-memory-replay.json`에 기록한다. 전송 옵션을 선택하면 `trace_id`가 함께 저장된다. `model_steps`는 그래프 안의 모델 실행 횟수이며 테스트 모델과 캐시도 포함한다.
- 네 시점의 `steps[].recommendation_id`를 `alternative_names`와 연결한다. `shown.alternatives`에는 요금, 도착 시각, 통과 여부와 정렬 사유가 있다.
- `preferences_log`에는 거절한 제안 ID, 이유, 직접 선택한 이동편, 같은 이유의 누적 횟수와 시각이 남는다. 일반 `replay`의 `.state.json`에서도 `initial`과 각 `steps[]`에서 확인할 수 있다.
- 삭제 후에는 현재 여행의 선호가 비고 과거 제안은 거절 상태로 유지된다. 이전 시점의 예제 기록은 전후 비교를 위해 파일에 남는다.
