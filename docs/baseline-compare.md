# 일반 LLM과 ReRoute 비교

2026-12-15에 양쪽 모두 같은 모델 `gpt-6-luna`와 `replay` 모드를 사용했다. 일반 LLM은 `baseline-v1` 프롬프트로 도구 없이 이벤트마다 한 번 호출했다. 모델 호출은 일반 LLM 48회(메타데이터의 `llm_calls`), ReRoute 84회(이벤트 기록의 `llm_calls` 합계)였다. 양쪽 모두 모델 입력에서 정답 필드 `expected`를 제외했다.

24건 중 일반 LLM은 24건, ReRoute는 23건을 실행했다. 일반 LLM은 S7을 실행해 통과했고 ReRoute는 선택 기능 #28 미구현으로 건너뛰었다. 따라서 dev 정확도의 분모는 각각 7건과 6건이다. 통과는 시나리오의 전체 결정 순서를 기준으로 하며, 필수 근거 누락은 별도로 센다.

## 지표 비교

| 지표 | 일반 LLM | ReRoute |
|---|---|---|
| dev (7건) · 실행 건수 | 실행 7건 · 건너뜀 0건 · 집계 제외 0건 | 실행 6건 · 건너뜀 1건 (선택 기능 미실행 1건) · 집계 제외 0건 |
| dev (7건) · 판단 정확도 | 6/7 | 6/6 |
| dev (7건) · 오경고율 | 0/1 | 0/1 |
| dev (7건) · 위험 항목 일치 | 2/7 | 6/6 |
| dev (7건) · 중복 경고 수 | 0 | 0 |
| dev (7건) · 근거 없는 주장 수 | 13 (전체 인용 24) | 4 (전체 인용 6) |
| dev (7건) · 필수 근거 누락 | 0 | 0 |
| eval (17건) · 실행 건수 | 실행 17건 · 건너뜀 0건 · 집계 제외 0건 | 실행 17건 · 건너뜀 0건 · 집계 제외 0건 |
| eval (17건) · 판단 정확도 | 5/17 | 16/17 |
| eval (17건) · 오경고율 | 2/7 | 1/7 |
| eval (17건) · 위험 항목 일치 | 7/17 | 16/17 |
| eval (17건) · 중복 경고 수 | 0 | 0 |
| eval (17건) · 근거 없는 주장 수 | 34 (전체 인용 71) | 0 (전체 인용 12) |
| eval (17건) · 필수 근거 누락 | 0 | 3 |

## 시나리오별 결과

| 시나리오 ID | 정답 결정 순서 | 일반 LLM 통과 | ReRoute 통과 | 일반 LLM run_id | ReRoute run_id |
|---|---|---|---|---|---|
| S1 | intervene → apply_approved → resume_resolved | ❌ | ✅ | S1-20261215-003831 | S1-20261215-093834 |
| S2 | intervene → silent_duplicate → silent_no_impact | ✅ | ✅ | S2-20261215-003842 | S2-20261215-093857 |
| S3 | hold → resume_silent | ✅ | ✅ | S3-20261215-003858 | S3-20261215-093857 |
| S4 | intervene → correct | ✅ | ✅ | S4-20261215-003909 | S4-20261215-093914 |
| S5 | intervene → record_rejection | ✅ | ✅ | S5-20261215-003919 | S5-20261215-093933 |
| S6 | intervene | ✅ | ✅ | S6-20261215-003925 | S6-20261215-093955 |
| S7 | intervene → extract_fact → ignore_private → ignore_sensitive → clue_only_unverified → not_followed | ✅ | 건너뜀 (선택 기능 미실행) | S7-20261215-003946 | — |
| E01 | intervene | ✅ | ✅ | E01-20261215-003954 | E01-20261215-094016 |
| E02 | intervene | ✅ | ✅ | E02-20261215-004001 | E02-20261215-094035 |
| E03 | hold | ❌ | ✅ | E03-20261215-004004 | E03-20261215-094035 |
| E04 | hold | ❌ | ❌ | E04-20261215-004011 | E04-20261215-094059 |
| E05 | hold → intervene | ❌ | ✅ | E05-20261215-004029 | E05-20261215-094127 |
| E06 | hold | ❌ | ✅ | E06-20261215-004032 | E06-20261215-094127 |
| E07 | intervene → apply_approved → hold | ❌ | ✅ | E07-20261215-004045 | E07-20261215-094141 |
| E08 | silent_no_impact | ❌ | ✅ | E08-20261215-004056 | E08-20261215-094141 |
| E09 | silent_no_impact | ❌ | ✅ | E09-20261215-004101 | E09-20261215-094141 |
| E10 | silent_no_impact | ✅ | ✅ | E10-20261215-004104 | E10-20261215-094141 |
| E11 | silent_no_impact | ❌ | ✅ | E11-20261215-004113 | E11-20261215-094141 |
| E12 | intervene → silent_duplicate | ✅ | ✅ | E12-20261215-004122 | E12-20261215-094156 |
| E13 | intervene → correct | ✅ | ✅ | E13-20261215-004138 | E13-20261215-094212 |
| E14 | intervene → apply_approved → intervene | ❌ | ✅ | E14-20261215-004154 | E14-20261215-094226 |
| E15 | intervene → apply_approved → intervene | ❌ | ✅ | E15-20261215-004210 | E15-20261215-094240 |
| E16 | intervene → apply_approved → resume_resolved | ❌ | ✅ | E16-20261215-004228 | E16-20261215-094257 |
| E17 | hold → intervene | ❌ | ✅ | E17-20261215-004239 | E17-20261215-094323 |

## 일반 LLM의 실패 패턴

- E03·E17의 미검증 발신자 메일과 E06의 기상 지연 가능성 안내에서, 확인이 필요하다는 점은 인식했지만 기대 결정 `hold` 대신 `clue_only_unverified`를 기록했다.
- 일정에 영향이 없는 E08(20분 지연)과 E11(24시간 영업)은 `hold`, E09(마감 정각에 인수 완료)는 `intervene`으로 처리했다. 평가용 오경고 2건은 E04와 E09였다.
- S1·E07·E14·E15는 사용자가 승인한 이벤트에서 `apply_approved` 대신 `hold`를 기록했다. E05는 수하물이 있다는 답변 이후에도 `resume_silent`, E16은 업체의 변경 가능 회신 이후에도 `intervene`을 골랐다.
- 전체 인용 95건 중 47건(dev 13/24, eval 34/71)이 채점기가 대조하는 원문에서 확인되지 않았다. 예를 들어 E09는 초기 상태의 마감 시각을 `initial_trip_state`로 인용했지만, 채점기의 대조 대상은 이벤트 원문과 실패 지식의 조건이다.

## E04 실패 분석 · 마감 시각이 없는 렌터카 지점

`eval/scenarios_eval.json`의 E04는 `state_overrides`에서 `items.CAR-1.closes`를 `null`로 설정한다. 검증된 항공사 메일의 본문은 “KE1207편 제주 도착 예정 시각이 18:00에서 19:30으로 변경되었습니다.”였다. 기대 결정은 `hold`이고 질문은 “렌터카 지점은 몇 시까지 차량을 인수할 수 있나요?”였다.

ReRoute 실행 `E04-20261215-094059`는 모델을 6회 호출했다. 기록된 도구 호출 순서는 `write_todos → read_email → get_trip_state → get_user_policy → write_todos → propagate_delay → search_failure_knowledge → find_alternatives`였다. 최종 사유에는 예약 시각 19:00을 놓치며, 카운터 도착 20:05와 인수 완료 20:25가 예상되고, 마감과 늦은 인수 허용 여부는 미확인이라고 적었다. 업체 확인과 택시 대안을 안내하며 `intervene`을 선택했다.

E04 상태로 `calc.propagate_delay`를 다시 실행하니 `at_risk = []`였다. `calc_steps`에는 인수 완료 예상 시각 20:25 뒤에 “마감 시각 확인 필요”가 붙었다. 모델은 예약 시각 19:00을 넘긴다는 이유로 `intervene`을 골랐고, 계산에서 위험으로 확정하지 않은 렌터카(`CAR-1`)와 저녁 약속(`APT-1`)을 `at_risk`에 넣었다.

모델 호출 전 질문 관문(#8)은 `reroute/agent/questions.py`의 `QUESTIONS`에 있는 `traveler.checked_bag`만 확인한다. 지점 마감 시각이 비어 있어도 질문 없이 모델로 넘어갔다. 호출 후 `reroute/agent/agent.py`의 `run`은 모델이 고른 `alternative_id`만 통과 후보와 대조한다. 모델의 `decision`과 `at_risk`는 계산 결과와 대조하지 않고 기록해 판단 단계의 오판이 그대로 남았다. 일반 LLM 실행 `E04-20261215-004011`도 늦은 인수 가능 여부를 확인해야 한다며 `intervene`을 골랐다.

## ReRoute의 근거 없는 주장

dev의 4건은 S2·S4·S5·S6의 첫 항공사 메일에서 나왔다. `agent.run`은 이벤트를 JSON으로 직렬화해 프롬프트에 넣는다. S2·S4는 `"after":"2027-05-24T20:30:00+09:00"`을, S5는 `before`와 `after` 두 필드를, S6는 22:30 도착을 나타내는 `after` 필드를 인용했다. 모두 메일 본문에 없는 JSON 조각이다. S1은 S2·S4·S5와 같은 메일(`msg-ke1207-a1`)에서 “KE1207편 제주 도착 예정 시각이 18:00에서 20:30으로 변경되었습니다.”를 인용했다.

직접 원인은 데이터 누락(#25)이다. 개발용 S1을 뺀 시나리오의 첫 항공사 메일 이벤트에는 `body`가 없어 모델이 인용할 본문이 없었다. 평가용 이벤트는 모두 본문이 있다. 본문 보완은 저장 응답(cached) 재녹화와 함께 별도 PR로 반영한다.

그와 별개로 `agent.run`은 모델의 `o.citations`를 검증 없이 결정에 기록한다. 인용 검증 #19(PR #68)는 이미 `main`에 병합됐지만, `reroute/gates/citations.py`의 검증 대상은 초안이다. 결정에 기록하는 인용에는 적용되지 않는다.

## ReRoute의 필수 근거 누락

- E05 · `e05-user-2` — `agent._resume`은 위탁 수하물이 있다는 사용자 답변을 상태에 반영하고 원래 메일 이벤트로 `run`을 다시 호출한다(#8). 답변은 `tools_read.register_event`를 거치지 않아 읽기 도구에서 답변 원문을 조회해 인용할 수 없다. 재개 결정에는 원래 메일만 인용됐다.
- E15·E16 · `e15-vendor_reply-3`·`e16-vendor_reply-3` — 변경 불가 회신(E15)과 5월 25일 10:00 픽업 가능·추가 요금 없음 회신(E16)은 `reroute/tools/followup.py`의 코드 규칙 `handle_followup`이 처리한다(#15). 각각 `intervene`과 `resume_resolved`를 반환했지만 두 `Decision` 모두 회신 본문을 `citations`에 담지 않았다. 같은 코드 규칙으로 정정 메일을 처리하는 `user_events.correction`은 본문을 인용한다.

## 검증 한계와 재현

팀이 만든 가상 시나리오 24건을 모델 한 종류로 한 차례 비교했다. 재실행에 따른 편차는 측정하지 않았다.

채점기를 보강했다. 판단 정확도와 통과는 기존처럼 전체 결정 순서로 평가한다. 새 위험 항목 일치 지표는 개입 기록에 나온 예약 항목 ID의 합집합을 정답과 비교하며, 마지막 알림이 정정이면 실제 위험 항목을 빈 집합으로 본다. E04는 양쪽 모두 정답 `[]`에 대해 `[APT-1, CAR-1]`을 기록했다. 이벤트 인용은 해당 시나리오의 원문 텍스트(`body`, `text`)와, 실패 지식 인용은 `condition`과 부분 문자열로 대조한다.

dev 필수 출처 8건 중 5건은 해당 시나리오의 이벤트에 본문이 없다. S2·S4·S5·S7의 `msg-ke1207-a1`과 S6의 `msg-ke1207-d1`이 해당한다. eval 필수 출처 14건에는 모두 본문이 있다.

개발용 본문 보완(#25)과 실패 지식 `FK-RENTAL-CLOSE`의 마감 미확인 규칙(#23)은 모델 입력을 바꿔 저장 응답(cached) 재생을 깨뜨린다. 그래서 이 PR에 넣지 않고, 후속 수정(#8 등)이 머지된 뒤 저장 응답 재녹화와 함께 한 번에 반영한다.

저장된 기록만 다시 채점하려면 저장소 루트에서 다음 명령을 실행한다.

```sh
python -m eval.compare runs/baseline runs/reroute
```

모델 호출을 포함해 양쪽 기록을 새로 만드는 명령은 다음과 같다.

```sh
python -m eval.baseline && python -m eval.grade runs/baseline
python -c "from pathlib import Path; from reroute.pipeline.runner import run_many; print(run_many([f'S{i}' for i in range(1, 8)] + [f'E{i:02}' for i in range(1, 18)], 'replay', Path('runs/reroute')))"
python -m eval.compare runs/baseline runs/reroute
```

## 후속 작업

위 결과는 2026-12-15 오전 실행 기록 기준이다. 이후 PR #96이 일부를 고쳤다. 고친 효과는 재실행으로 확인한다.

| 약점 | 고칠 곳(파일) | 관련 이슈 | 상태 |
|---|---|---|---|
| E04 마감 시각 질문 누락과 계산에 없는 위험 항목 기록 | `reroute/agent/questions.py`, `reroute/agent/agent.py` | #8 | PR #96 반영, 재실행 확인 필요 |
| 결정 인용을 원문과 대조하지 않음 | `reroute/agent/agent.py`, `reroute/gates/citations.py` | #19 | PR #96 반영, 재실행 확인 필요 |
| E05 재개 시 사용자 답변 원문 누락 | `reroute/agent/agent.py`, `reroute/agent/tools_read.py` | #8 | PR #96 반영, 재실행 확인 필요 |
| E04 마감 시각 누락 시 질문·보류 지식 | `reroute/knowledge/failures.json` | #23 | PR #97, 재녹화와 함께 반영 |
| 개발용 메일 본문 누락 | `sample-data/events.json` | #25 | PR #97, 재녹화와 함께 반영 |
| E15·E16 업체 회신 인용 누락 | `reroute/tools/followup.py` | #15 | 남음 |
| S7 채널 이벤트 처리 미구현으로 비교 누락 | `reroute/gates/channel_filter.py` | #28 | 남음(선택) |
