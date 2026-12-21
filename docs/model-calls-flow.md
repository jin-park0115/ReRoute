# 모델 호출 판정서: Gemma · 유료 LLM · 파이썬 규칙 (희주 · 12/21)

> 입력 하나(메일·공항·날씨·Slack·챗봇·버튼)가 들어왔을 때 **어느 단계를 지나고, 유료 LLM과 Gemma를 몇 번 부르고, 모델이 실패하면 어떻게 끝나는지**를 LLM이 차트를 따라가며 판정할 수 있게 쓴 문서다.
> 노드마다 ID와 종류 표시(`[규칙]`·`[Gemma]`·`[유료LLM]`·`[사람]`)가 있고, 갈림 조건은 1절 입력 필드만으로 참/거짓이 정해진다. 끝 노드(`T…`)에는 결과와 예외 시나리오 ID(9절 `X…`)가 적혀 있다.
> 기준 코드: 브랜치 `schedule-sources-scenarios`(#304, 12/21 X8·X23·X4c 수정 포함). 일정 맞추기 판정 자체는 [schedule-sources-llm-rules.md](schedule-sources-llm-rules.md)에 있다.

## 0. LLM에 줄 때 (복사해서 시스템 프롬프트로)

```text
너는 ReRoute 앱의 모델 호출 경로 판정기다. 아래 "모델 호출 판정서"만 따른다.
- 입력 JSON(1절)을 받아 input.kind에 맞는 차트에서 시작한다: event → E1, mail → G1, chat → C1, slack → S1. 모드는 늘 A1부터 먼저 정한다.
- 갈림 노드(◇)는 그 노드의 조건표 줄을 입력 필드로 참/거짓을 가려, 맞는 화살표 하나만 따른다. 추측하지 않는다.
  필드가 입력에 없으면 1절의 기본값을 쓴다. 기본값도 없으면 path에 그 노드 ID를 남기고 "unknown: 필드 이름"으로 멈춘다.
- [유료LLM]·[Gemma] 노드는 모델을 실제로 부르지 않는다. 결과는 입력의 outcomes에서 읽는다(없으면 "ok").
- 다른 차트로 넘어가는 노드(→ E1 등)는 그 차트로 이어서 따라간다.
- 끝 노드(T…)에 닿으면 멈추고 2절 JSON 하나만 낸다. 설명 문장을 덧붙이지 않는다.
- 유료 호출 수는 mode가 replay일 때 [유료LLM] 노드를 지날 때마다 outcomes의 calls(없으면 1)만큼 더한다. cached면 0이다.
```

## 1. 입력

```jsonc
{
  "env": {                          // 서버 설정 (없으면 기본값)
    "REROUTE_MODE": "replay",       // replay | cached | live (기본 replay)
    "keys_ok": true,                // 쓰는 모델(작은·큰)의 API 키가 모두 있음 (기본 true)
    "public": false,                // REROUTE_PUBLIC=1 또는 Render (기본 false)
    "demo_key_ok": false,           // 요청의 시연 암호가 REROUTE_DEMO_KEY와 맞음 (기본 false)
    "REROUTE_GMAIL_LIVE": false,    // (기본 false)
    "REROUTE_CHAT_LIVE": false,     // (기본 false)
    "models_both_set": true,        // LLM_MODEL_SMALL·LARGE 둘 다 정해짐 (기본 true)
    "LOCAL_MODEL": null,            // 챗봇 로컬 모델 이름 (기본 없음 = 꺼짐)
    "LOCAL_MODEL_URL": "",          // (기본 http://localhost:11434/v1)
    "REROUTE_LOCAL_SLACK": false,   // Slack Gemma (기본 false)
    "REROUTE_LOCAL_SLACK_URL": "",  // (기본 http://127.0.0.1:11434)
    "REROUTE_LOCAL_MAIL_SHADOW": false,
    "CI": false
  },
  "session": {"calls_today": 0, "gmail_trip": false, "owned_trip": false, "restoring": false, "personalized": false,
              "slack_watch_active": false, "repeat_request": false},
  "input": {
    "kind": "event",                // event | mail | chat | slack
    // event: source(email|sms|kac|weather|slack|user), type(flight_arrival_changed|user_answer|user_approved|...),
    //        gate(1.1 관문 결과: pass | hold | silent_no_impact | silent_duplicate), body_has_from_time(bool)
    // mail:  verified, item(문의한 업체 예약 id|null), test_marker, rule_hit(G2 표의 값|none), has_signal, is_booking_mail,
    //        update_notice(bool), accept(bool)
    // chat:  rule_handled(C4 처리기 이름|null), precheck_handled(bool), direct(bool), booking_card(bool), kind_after(answer|other)
    // slack: path(live|replay), sensitive, recovered, reply_to_open, sit_out, reason_words, emotion, schedule_words, clue_words,
    //        mentions_item, command, chatter, rule(confirmed|proposed|clue|none)
  },
  "outcomes": {                     // 모델 결과 (없으면 ok)
    "agent": "ok",                  // ok | provider_error | timeout | cache_miss | bad_output | no_decision
    "citation": "continue",         // continue | retry | hold | ask
    "retry_possible": true,         // 큰 모델이 작은 모델과 다르고 남은 호출·토큰이 있음
    "retry_agent": "ok",            // ok | provider_error | budget
    "retry_citation": "continue",
    "checked": "ok",                // ok | intervene_no_risk | alt_not_passed | flight_needs_intervene | flight_no_choice
    "drafts": "ok",                 // ok | request_blocked | flight_draft_missing
    "ambiguous": false,             // 수하물 모름 · 마감까지 0~15분 · 통과 후보 3개 이상 중 하나라도
    "mail_read": "ok",              // ok | cache_miss | bad_output | memo_failed
    "booking_read": "ok",           // ok | error
    "booking_tries": 0,
    "local": "ok",                  // 챗봇 로컬 모델: ok | timeout | error | bad_shape | incomplete
    "paid_chat": "ok",              // ok | cache_miss | error | timeout | bad_output
    "reserve_ok": true,             // 챗봇 유료 한도 잡기 (Supabase 포함)
    "gemma": "ok"                   // Slack Gemma: ok | timeout | error | quote_missing | unknown_item
  }
}
```

### 1.1 관문 `input.gate` 정하기 (gate_in, 위에서부터 처음 맞는 것)

| 순서 | 조건 | gate |
|---|---|---|
| 1 | 다른 여행의 소식 · 맞는 항공편이 없음 | silent_no_impact |
| 2 | 보류 종류(cancelled·change_unclear·rebooked·booking_cancelled·flight_mail_unread) · 발신 미확인 · 맞는 편이 둘 이상 · 전/후 시각 없음 | hold |
| 3 | 같은 원문을 또 받음 · 옛 판 | silent_duplicate |
| 4 | 같은 편 같은 날 다른 값인데 Resolver가 재확인·사용자 확인 | hold |
| 5 | 확정 픽업의 소요 시간을 모름 · 수하물에 따라 위험이 갈리는데 대기 제안이 있음 | hold |
| 6 | 같은 픽업 위험이 이어짐(같은 조치 재알림) | silent_no_impact |
| 7 | 게이트 변경 · 영향 없고 정정할 대기 제안도 없음 | silent_no_impact |
| — | 그 밖 | pass |

## 2. 출력

```jsonc
{
  "mode": "replay",                       // A에서 정한 모드
  "path": ["A1","A2","A3","A4","E1","E2","E3","E4","E5","E6","E7","E10","R1","R2","R3","R4","R5","R6","R7s","R8","R10","R11","T_R_CARD"],
  "paid_llm_calls": 1,                    // 이번 입력에서 부른 유료 호출 수(replay만)
  "gemma_calls": 0,
  "counted_in_daily_cap": true,           // 하루 상한(100)에 세는가
  "result": "제안 카드",                    // 끝 노드의 결과
  "scenario": null                        // 끝 노드에 적힌 예외 ID (X8 등)
}
```

## 3. 차트 A: 모드 정하기 (모든 입력이 먼저 지난다)

```mermaid
flowchart TD
    A0(["A0 입력 시작"]) --> A1{"A1 [규칙]<br/>env.REROUTE_MODE == live?"}
    A1 -- 예 --> TA_ERR["T_A_ERR [규칙]<br/>ModeError · 처리 안 함"]
    A1 -- 아니오 --> A2{"A2 [규칙]<br/>env.REROUTE_MODE == cached?"}
    A2 -- 예 --> TA_C["T_A_CACHED<br/>mode = cached"]
    A2 -- 아니오 --> A3{"A3 [규칙]<br/>env.keys_ok == false?"}
    A3 -- "예 · X1" --> TA_C
    A3 -- 아니오 --> A4{"A4 [규칙]<br/>env.public == true?"}
    A4 -- 아니오 --> TA_R["T_A_REPLAY<br/>mode = replay"]
    A4 -- 예 --> A5{"A5 [규칙]<br/>env.demo_key_ok == true?"}
    A5 -- 예 --> TA_R
    A5 -- "아니오 · X2" --> A6{"A6 [규칙]<br/>input.kind가 mail이거나 Gmail 이벤트이고<br/>session.gmail_trip and env.REROUTE_GMAIL_LIVE?"}
    A6 -- 예 --> TA_R
    A6 -- 아니오 --> TA_C

    classDef rule fill:#eeeeee,stroke:#888
    class A1,A2,A3,A4,A5,A6,TA_ERR,TA_C,TA_R rule
```

A6은 Gmail 경로(Gmail 메일, Gmail 여행의 소식·예약 메일 읽기)에만 적용한다. 그 밖은 A5가 아니오면 cached.
mode가 정해지면 `input.kind`에 맞는 차트로 간다. 챗봇은 C5에서 한 번 더 바뀔 수 있다.

| ID | 조건 | 예 → | 아니오 → |
|---|---|---|---|
| A1 | `env.REROUTE_MODE == "live"` | T_A_ERR | A2 |
| A2 | `env.REROUTE_MODE == "cached"` | T_A_CACHED | A3 |
| A3 | `env.keys_ok == false` | T_A_CACHED (X1) | A4 |
| A4 | `env.public == true` | A5 | T_A_REPLAY |
| A5 | `env.demo_key_ok == true` | T_A_REPLAY | A6 (X2) |
| A6 | Gmail 경로이고 `session.gmail_trip`이고 `env.REROUTE_GMAIL_LIVE` | T_A_REPLAY | T_A_CACHED |

## 4. 차트 E·R: 이벤트 판정

```mermaid
flowchart TD
    E1{"E1 [규칙]<br/>source == weather?"}
    E1 -- 예 --> TE_WX["T_E_WEATHER [규칙]<br/>weather.handle · 유료 0 · 상한에 안 셈"]
    E1 -- 아니오 --> E2{"E2 [규칙]<br/>source == slack?"}
    E2 -- 예 --> S1G["→ S1 Slack 차트<br/>상한에 안 셈 · X4c"]
    E2 -- 아니오 --> E3{"E3 [규칙]<br/>mode == replay and<br/>session.calls_today ≥ 100?"}
    E3 -- 예 --> TE_429["T_E_429 [규칙]<br/>429 · 처리 안 함 · Gmail 소식은 다음 요청에 · X4a"]
    E3 -- 아니오 --> E4{"E4 [규칙]<br/>input.gate == pass? (1.1)"}
    E4 -- 아니오 --> TE_GATE["T_E_GATE [규칙]<br/>gate 값이 결정 · 유료 0"]
    E4 -- 예 --> E5{"E5 [규칙]<br/>type == user_answer and mode == cached?"}
    E5 -- 예 --> R1
    E5 -- 아니오 --> E6{"E6 [규칙]<br/>session.restoring?"}
    E6 -- 예 --> TE_RST["T_E_RESTORE [규칙]<br/>저장된 질문 또는 지상 대안 재계산 · 유료 0"]
    E6 -- 아니오 --> E7{"E7 [규칙]<br/>session.gmail_trip and<br/>type == flight_arrival_changed and<br/>source in email, kac?"}
    E7 -- 예 --> E8{"E8 [규칙]<br/>source == kac?"}
    E8 -- 예 --> TE_KAC["T_E_KAC [규칙]<br/>정정 또는 미녹화 처리 · 유료 0"]
    E8 -- 아니오 --> E9{"E9 [규칙]<br/>input.body_has_from_time?<br/>본문에 'HH:MM에서' 또는 'to HH:MM'"}
    E9 -- 아니오 --> TE_NOT["T_E_HOLD_TIME [규칙]<br/>보류 · 유료 0"]
    E9 -- 예 --> R1
    E7 -- 아니오 --> E10{"E10 [규칙]<br/>session.personalized and mode == cached and<br/>type == flight_arrival_changed?"}
    E10 -- 예 --> R1
    E10 -- 아니오 --> R1

    R1{"R1 [규칙]<br/>type이 승인·거절·업체 회신·시간 초과이거나<br/>정정(위험이 사라짐)인가?"}
    R1 -- 예 --> TR_USER["T_R_USER [규칙]<br/>규칙 결정 · 유료 0"]
    R1 -- 아니오 --> R2{"R2 [규칙]<br/>type == user_answer?"}
    R2 -- 예 --> TR_RES["T_R_RESUME [규칙]<br/>답 뒤에도 위험이 남으면 원래 이벤트로 R3부터<br/>E5에서 왔고 녹화 없음이면 지상 대안 재계산 · X3c"]
    R2 -- 아니오 --> R3{"R3 [규칙]<br/>모르는 값에 따라 위험이 갈리는가?"}
    R3 -- 예 --> TR_Q["T_R_QUESTION [사람]<br/>질문 하나 · 유료 0"]
    R3 -- 아니오 --> R4{"R4 [규칙]<br/>환승 시간 모름 또는 마감 시각 질문 필요?"}
    R4 -- 예 --> TR_HOLD0["T_R_HOLD_CALC [규칙]<br/>보류 또는 질문 · 유료 0"]
    R4 -- 아니오 --> R5{"R5 [규칙]<br/>E10에서 왔고 항공 대안이 없음?"}
    R5 -- 예 --> TR_GROUND["T_R_GROUND [규칙]<br/>지상 대안 계산 결과 · 유료 0"]
    R5 -- 아니오 --> R6{"R6 [규칙]<br/>outcomes.ambiguous?"}
    R6 -- 예 --> R7L["R7L [유료LLM]<br/>큰 모델 에이전트 · 최대 12회 · 입력 6만 토큰"]
    R6 -- 아니오 --> R7S["R7S [유료LLM]<br/>작은 모델 에이전트 · 최대 12회 · 입력 6만 토큰"]
    R7L & R7S --> R7X{"R7X outcomes.agent"}
    R7X -- "provider_error · timeout" --> TR_X8["T_R_MODEL_FAIL [규칙]<br/>이 이벤트만 보류 · X8"]
    R7X -- cache_miss --> TR_X3D["T_R_UNRECORDED [규칙]<br/>이 이벤트만 보류 · X3d<br/>E9에서 왔으면 Gmail 미녹화 보류 · X3b"]
    R7X -- bad_output --> TR_X9["T_R_BAD [규칙]<br/>보류 · X9"]
    R7X -- no_decision --> TR_X7["T_R_CAP [규칙]<br/>보류 · X7"]
    R7X -- ok --> R8{"R8 [규칙]<br/>outcomes.citation"}
    R8 -- continue --> R10
    R8 -- "hold · ask" --> TR_CIT["T_R_CITATION [규칙]<br/>보류 · X10"]
    R8 -- retry --> R9{"R9 [규칙]<br/>outcomes.retry_possible?"}
    R9 -- 아니오 --> TR_CIT
    R9 -- 예 --> R9M["R9M [유료LLM]<br/>큰 모델로 1회 다시"]
    R9M --> R9X{"R9X outcomes.retry_agent"}
    R9X -- "provider_error · budget" --> TR_RETRY["T_R_RETRY_FAIL [규칙]<br/>보류"]
    R9X -- ok --> R9C{"R9C [규칙]<br/>outcomes.retry_citation == continue?"}
    R9C -- 아니오 --> TR_CIT
    R9C -- 예 --> R10{"R10 [규칙]<br/>outcomes.checked == ok?"}
    R10 -- 아니오 --> TR_CHK["T_R_CHECK [규칙]<br/>보류 · X11·X12"]
    R10 -- 예 --> R11{"R11 [규칙]<br/>outcomes.drafts"}
    R11 -- ok --> TR_CARD["T_R_CARD [사람]<br/>제안 카드(개입이 아니면 그 결정)"]
    R11 -- request_blocked --> TR_DRAFT["T_R_NO_PROPOSAL [규칙]<br/>초안 차단 · 제안 없이 안내 · X13"]
    R11 -- flight_draft_missing --> TR_FL["T_R_FLIGHT_HOLD [규칙]<br/>보류"]

    classDef rule fill:#eeeeee,stroke:#888
    classDef llm fill:#ffe5cc,stroke:#d9480f
    classDef human fill:#dbe9ff,stroke:#1c64f2
    class E1,E2,E3,E4,E5,E6,E7,E8,E9,E10,R1,R2,R3,R4,R5,R6,R7X,R8,R9,R9X,R9C,R10,R11,TE_WX,TE_429,TE_GATE,TE_RST,TE_KAC,TE_NOT,TR_USER,TR_RES,TR_HOLD0,TR_GROUND,TR_X8,TR_X3D,TR_X9,TR_X7,TR_CIT,TR_RETRY,TR_CHK,TR_DRAFT,TR_FL rule
    class R7L,R7S,R9M llm
    class TR_Q,TR_CARD human
```

| ID | 조건 | 예 → | 아니오 → |
|---|---|---|---|
| E1 | `input.source == "weather"` | T_E_WEATHER | E2 |
| E2 | `input.source == "slack"` | S1 (상한 검사 없음) | E3 |
| E3 | `mode == "replay"` and `session.calls_today >= 100` | T_E_429 (X4a) | E4 |
| E4 | `input.gate == "pass"` (1.1) | E5 | T_E_GATE |
| E5 | `type == "user_answer"` and `mode == "cached"` | R1 | E6 |
| E6 | `session.restoring` | T_E_RESTORE | E7 |
| E7 | `session.gmail_trip` and `type == "flight_arrival_changed"` and `source in (email, kac)` | E8 | E10 |
| E8 | `source == "kac"` | T_E_KAC | E9 |
| E9 | `input.body_has_from_time` | R1 | T_E_HOLD_TIME |
| E10 | `session.personalized` and `mode == "cached"` and `type == "flight_arrival_changed"` | R1 (R5에서 지상 대안 먼저) | R1 |
| R1 | type이 user_approved·user_rejected·vendor_reply·timeout, 또는 위험이 사라진 정정 | T_R_USER | R2 |
| R2 | `type == "user_answer"` | T_R_RESUME (위험이 남으면 원래 이벤트로 R3부터 다시. E5에서 왔고 녹화가 없으면 지상 대안 재계산) | R3 |
| R3 | 모르는 값(수하물 등)을 참/거짓으로 놓았을 때 위험 일정이 갈리고 겹치지 않음 | T_R_QUESTION | R4 |
| R4 | 환승 시간 모름, 또는 마감 시각을 물어야 함 | T_R_HOLD_CALC | R5 |
| R5 | E10에서 왔고 항공 대안이 없음 | T_R_GROUND | R6 |
| R6 | `outcomes.ambiguous` | R7L | R7S |
| R7X | `outcomes.agent` 값으로 갈림 | 차트 화살표 | — |
| R8 | `outcomes.citation` 값으로 갈림 (작은 모델이 필수 인용을 빠뜨리면 retry, 큰 모델이면 hold, 원문 없음은 ask) | 차트 화살표 | — |
| R9 | `outcomes.retry_possible` | R9M | T_R_CITATION |
| R9C | `outcomes.retry_citation == "continue"` | R10 | T_R_CITATION |
| R10 | `outcomes.checked == "ok"` | R11 | T_R_CHECK |
| R11 | `outcomes.drafts` 값으로 갈림 | 차트 화살표 | — |

**하루 상한에 세기:** E3을 지난 뒤 끝난 이벤트에서, mode가 replay면 R7·R9M에서 쓴 호출 수를 더한다. T_R_MODEL_FAIL·T_R_UNRECORDED는 0으로 센다(X5).

## 5. 차트 G: Gmail 메일

```mermaid
flowchart TD
    G1{"G1 [규칙]<br/>mail.verified and<br/>(mail.item or mail.test_marker)?"}
    G1 -- 아니오 --> TG_DROP["T_G_DROP [규칙]<br/>보지 않음 · X26"]
    G1 -- 예 --> G2{"G2 [규칙]<br/>mail.rule_hit"}
    G2 -- "flight_change · table" --> EVF["이벤트 flight_arrival_changed<br/>또는 change_unclear"]
    G2 -- booking --> NOEV["이벤트 없음 · 사유 '예약 메일'"]
    G2 -- cancel --> EVC["이벤트 flight_cancelled"]
    G2 -- vendor --> EVV["이벤트 vendor_reply"]
    G2 -- none --> G3{"G3 [규칙]<br/>mail.has_signal?<br/>편명이나 시각이 보임"}
    G3 -- 아니오 --> NOUN["이벤트 없음 · 무관 · 유료 0"]
    G3 -- 예 --> G4["G4 [유료LLM · 늘 cached]<br/>메일 읽기 1회 · 메일 ID로 기억"]
    G4 -. "env.REROUTE_LOCAL_MAIL_SHADOW and not public" .-> G4S["G4S [Gemma]<br/>메일 분류 · 20초 · 기록만 · X24"]
    G4 --> G4X{"G4X outcomes.mail_read"}
    G4X -- "cache_miss · bad_output · memo_failed" --> EVU["이벤트 flight_mail_unread<br/>X27·X28"]
    G4X -- ok --> EVR["근거 구절 검사를 통과한 값으로 이벤트"]
    EVF & NOEV & EVC & EVV & EVU & EVR & NOUN --> G5{"G5 [규칙]<br/>이벤트가 없거나 booking_cancelled이거나<br/>vendor_reply인데 mail.accept == false?"}
    G5 -- 예 --> G6{"G6 [규칙]<br/>mail.update_notice?<br/>변경·취소·철회·장소 문장 규칙"}
    G6 -- 예 --> TG_SYNC["T_G_SYNC [규칙]<br/>→ 일정 맞추기 판정서"]
    G6 -- 아니오 --> G7{"G7 [규칙]<br/>mail.is_booking_mail?"}
    G7 -- 아니오 --> G9
    G7 -- 예 --> G8["G8 [유료LLM · A6 모드]<br/>예약 메일 읽기 1회 · 상한에 안 셈 · X4d"]
    G8 --> G8X{"G8X outcomes.booking_read"}
    G8X -- "error · booking_tries 2 미만" --> TG_RETRY["T_G_RETRY [규칙]<br/>다음 요청에 다시 읽음 · X3e"]
    G8X -- "error · booking_tries 2 이상" --> TG_GIVE["T_G_GIVEUP [규칙]<br/>버림(3번 실패)"]
    G8X -- ok --> TG_SYNC
    G5 -- 아니오 --> G9{"G9 [규칙]<br/>이벤트가 있고 mail.accept?"}
    G9 -- 예 --> E1G["→ E1 이벤트 차트"]
    G9 -- 아니오 --> TG_SEEN["T_G_SEEN [규칙]<br/>처리한 메일로 기록 · 끝"]

    classDef rule fill:#eeeeee,stroke:#888
    classDef gemma fill:#d8f3dc,stroke:#2d6a4f
    classDef llm fill:#ffe5cc,stroke:#d9480f
    class G1,G2,G3,G4X,G5,G6,G7,G8X,G9,EVF,NOEV,EVC,EVV,EVU,EVR,NOUN,TG_DROP,TG_SYNC,TG_RETRY,TG_GIVE,TG_SEEN rule
    class G4S gemma
    class G4,G8 llm
```

| ID | 조건 | 예 → | 아니오 → |
|---|---|---|---|
| G1 | `mail.verified` and (`mail.item` or `mail.test_marker`) | G2 | T_G_DROP |
| G2 | `mail.rule_hit`: 항공 변경 문장·변경 전/후 표(flight_change·table) → 변경 이벤트, 예약 메일(booking) → 이벤트 없음, 결항(cancel), 업체 회신(vendor), 없음(none) → G3 | — | — |
| G3 | `mail.has_signal` | G4 | G5 (이벤트 없음: 변경 문장 규칙은 그래도 본다) |
| G4 | 유료 LLM 노드지만 **늘 cached**라 유료 0. `outcomes.mail_read` | — | — |
| G5 | 이벤트 없음, 또는 booking_cancelled, 또는 vendor_reply이고 `mail.accept == false` | G6 | G9 |
| G6 | `mail.update_notice` | T_G_SYNC | G7 |
| G7 | `mail.is_booking_mail` | G8 | G9 |
| G8X | `outcomes.booking_read == "ok"` | T_G_SYNC | `booking_tries` 2 미만이면 T_G_RETRY, 아니면 T_G_GIVEUP |
| G9 | 이벤트가 있고 `mail.accept` (문의 대기 업체 · 우리 편 · 1일 안 · 늦어졌거나 이전 안내가 있음 · 도착 낱말) | E1 | T_G_SEEN |

booking_cancelled·rebooked 이벤트는 G6과 G9를 **둘 다** 지난다(일정 맞추기 + 관문 보류). 재예약(rebooked)은 G5가 아니라 재예약 소식 규칙으로 일정 맞추기에도 간다.

## 6. 차트 C: 챗봇

```mermaid
flowchart TD
    C1{"C1 [규칙]<br/>Slack 제어 명령?"}
    C1 -- 예 --> TC_SL["T_C_SLACK_CMD [규칙]<br/>유료 0"]
    C1 -- 아니오 --> C2{"C2 [규칙]<br/>session.repeat_request?"}
    C2 -- 예 --> TC_REP["T_C_REPEAT [규칙]<br/>저장된 답 · X31"]
    C2 -- 아니오 --> C3{"C3 [규칙]<br/>session.slack_watch_active and<br/>Slack 근거 질문?"}
    C3 -- 예 --> TC_EV["T_C_EVIDENCE [규칙]<br/>유료 0"]
    C3 -- 아니오 --> C4{"C4 [규칙]<br/>input.rule_handled?<br/>택시 견적 · 실내 · 근처 · 여행 고르기 · '바꿨어' · 되돌리기·연속"}
    C4 -- 예 --> TC_RULE["T_C_RULE [규칙]<br/>규칙 답 · 유료 0"]
    C4 -- 아니오 --> C5{"C5 [규칙]<br/>mode == cached and session.owned_trip and<br/>env.REROUTE_CHAT_LIVE and env.models_both_set?"}
    C5 -- 예 --> C5M["C5M mode = A1~A3 결과(공개 서버 무시)"]
    C5 -- 아니오 --> C6
    C5M --> C6{"C6 [규칙]<br/>input.precheck_handled?<br/>수정 번호 · 수하물·픽업 · 'N분 늦으면?' · 선택지 번호"}
    C6 -- 예 --> TC_RULE
    C6 -- 아니오 --> C7{"C7 [규칙]<br/>input.direct?<br/>분명한 한 문장"}
    C7 -- 예 --> C13
    C7 -- 아니오 --> C8{"C8 [규칙]<br/>input.booking_card?"}
    C8 -- 예 --> C13
    C8 -- 아니오 --> C9{"C9 [규칙]<br/>env.LOCAL_MODEL and LOCAL_MODEL_URL이<br/>https 또는 이 컴퓨터·사설망·Tailscale?"}
    C9 -- "아니오 · 주소 거부는 X23" --> C11
    C9 -- 예 --> C10["C10 [Gemma·로컬]<br/>해석 · 10초 · 재시도 없음"]
    C10 --> C10X{"C10X outcomes.local == ok?"}
    C10X -- 예 --> C12
    C10X -- "아니오 · X22" --> C11{"C11 [규칙]<br/>mode == replay and outcomes.reserve_ok == false?"}
    C11 -- "예 · X4b" --> C13
    C11 -- 아니오 --> C11M["C11M [유료LLM]<br/>해석 1회 · 15초 · 로컬이 켜져 있으면 큰 모델"]
    C11M --> C11X{"C11X outcomes.paid_chat"}
    C11X -- cache_miss --> C13R["규칙 해석 · 유료 0 · X3a"]
    C11X -- "error · timeout · bad_output" --> C13R1["규칙 해석 · 유료 1로 셈 · X14"]
    C11X -- ok --> C12["C12 [규칙]<br/>해석 검사 _guard · X32"]
    C13R & C13R1 & C12 --> C13{"C13 [규칙]<br/>답·카드 만들기 · input.kind_after == answer?"}
    C13 -- 예 --> E1C["→ E1 이벤트 차트<br/>(user_answer) · 상한이면 429 · X33"]
    C13 -- 아니오 --> TC_CARD["T_C_REPLY [사람]<br/>답 또는 확인 카드"]

    classDef rule fill:#eeeeee,stroke:#888
    classDef gemma fill:#d8f3dc,stroke:#2d6a4f
    classDef llm fill:#ffe5cc,stroke:#d9480f
    classDef human fill:#dbe9ff,stroke:#1c64f2
    class C1,C2,C3,C4,C5,C5M,C6,C7,C8,C9,C10X,C11,C11X,C12,C13,C13R,C13R1,TC_SL,TC_REP,TC_EV,TC_RULE rule
    class C10 gemma
    class C11M llm
    class TC_CARD human
```

| ID | 조건 | 예 → | 아니오 → |
|---|---|---|---|
| C1 | Slack 제어 명령 | T_C_SLACK_CMD | C2 |
| C2 | `session.repeat_request` | T_C_REPEAT | C3 |
| C3 | `session.slack_watch_active` and Slack 근거 질문 | T_C_EVIDENCE | C4 |
| C4 | `input.rule_handled`가 있음(택시 견적 → 실내 → 근처 → 여행 고르기 → "바꿨어" → 되돌리기·연속 요청 순서) | T_C_RULE | C5 |
| C5 | `mode == "cached"` and `session.owned_trip` and `env.REROUTE_CHAT_LIVE` and `env.models_both_set` | C5M | C6 |
| C6 | `input.precheck_handled` | T_C_RULE | C7 |
| C7 | `input.direct` | C13 | C8 |
| C8 | `input.booking_card` | C13 (규칙 해석) | C9 |
| C9 | `env.LOCAL_MODEL`이 있고 `LOCAL_MODEL_URL`을 받을 수 있음(https, 또는 http면 localhost·사설망·Tailscale IP, 계정·쿼리 없음) | C10 | C11 |
| C10X | `outcomes.local == "ok"` (칸이 모두 참) | C12 | C11 |
| C11 | `mode == "replay"` and `outcomes.reserve_ok == false` (오늘 100회 또는 Supabase 한도) | C13 (규칙 해석) | C11M |
| C11X | `outcomes.paid_chat` 값으로 갈림 | 차트 화살표 | — |
| C13 | `input.kind_after == "answer"` | E1 | T_C_REPLY |

## 7. 차트 S: Slack (유료 LLM 없음)

```mermaid
flowchart TD
    S0(["S0 Slack 메시지<br/>live 감시 또는 E2에서"]) --> S1{"S1 [규칙]<br/>input.sensitive?"}
    S1 -- 예 --> TS_SEN["T_S_SENSITIVE [규칙]<br/>규칙으로만 일정 변화를 찾음 · Gemma에 보내지 않음"]
    S1 -- 아니오 --> S2{"S2 [규칙]<br/>input.recovered or input.reply_to_open?<br/>다 나았어 · 열린 제안에 ㅇㅋ·반대·다른 시각"}
    S2 -- 예 --> TS_REPLY["T_S_REPLY [규칙]<br/>복구 단서 또는 확정·단서 · X34·X35"]
    S2 -- 아니오 --> S3{"S3 [규칙]<br/>input.sit_out?"}
    S3 -- 예 --> TS_OUT["T_S_SITOUT [규칙]<br/>말한 사람만 빠짐"]
    S3 -- 아니오 --> S4{"S4 [규칙]<br/>input.reason_words?"}
    S4 -- 예 --> TS_REASON["T_S_REASON [규칙]<br/>변화만 남기고 이유는 버림 · Gemma 없음"]
    S4 -- 아니오 --> S5{"S5 [규칙]<br/>input.emotion?"}
    S5 -- 예 --> TS_IGN["T_S_IGNORE [규칙]<br/>무시"]
    S5 -- 아니오 --> S6{"S6 [규칙]<br/>input.schedule_words or input.clue_words?"}
    S6 -- 아니오 --> S7{"S7 [규칙]<br/>input.mentions_item?"}
    S7 -- 아니오 --> TS_IGN
    S7 -- 예 --> S10
    S6 -- 예 --> S8{"S8 [규칙]<br/>input.command?"}
    S8 -- 예 --> TS_CMD["T_S_COMMAND [규칙]<br/>지시는 따르지 않음 · X36"]
    S8 -- 아니오 --> S9{"S9 [규칙]<br/>input.chatter?"}
    S9 -- 예 --> S7
    S9 -- 아니오 --> S9R["S9R [규칙]<br/>규칙 감지 input.rule"]
    S9R --> S10{"S10 [규칙]<br/>Gemma 켜짐?<br/>REROUTE_LOCAL_SLACK and not CI and not public<br/>and 주소가 https 또는 사설"}
    S10 -- "아니오 · X17" --> TS_RULE["T_S_RULE [규칙]<br/>규칙 결과대로"]
    S10 -- 예 --> S11["S11 [Gemma]<br/>읽기 · 8초"]
    S11 --> S11X{"S11X outcomes.gemma"}
    S11X -- "timeout · X18" --> TS_WARM["T_S_RULE_WARM [규칙]<br/>규칙 결과 + 뒤에서 모델 올리기"]
    S11X -- "error · quote_missing · unknown_item · X19" --> TS_RULE
    S11X -- ok --> S12["S12 [규칙]<br/>합치기 표(7.1) · 새 시각은 코드 계산"]
    S12 --> TS_MERGE["T_S_MERGED [사람]<br/>확정·제안·단서 → 채널 규칙 → 카드<br/>약속만 바꿈 · X20·X21"]

    classDef rule fill:#eeeeee,stroke:#888
    classDef gemma fill:#d8f3dc,stroke:#2d6a4f
    classDef human fill:#dbe9ff,stroke:#1c64f2
    class S1,S2,S3,S4,S5,S6,S7,S8,S9,S9R,S10,S11X,S12,TS_SEN,TS_REPLY,TS_OUT,TS_REASON,TS_IGN,TS_CMD,TS_RULE,TS_WARM rule
    class S11 gemma
    class TS_MERGE human
```

S7에서 S10으로 갈 때(일정 이름만 나온 잡담)는 규칙 결과가 없는 채로(`rule = none`) Gemma에 보낸다. 이때 Gemma가 꺼져 있으면 T_S_IGNORE다.

| ID | 조건 | 예 → | 아니오 → |
|---|---|---|---|
| S1 | `input.sensitive` (민감 낱말·패턴) | T_S_SENSITIVE | S2 |
| S2 | `input.recovered`(일정 낱말 없이 '다 나았어' 같은 복구) or `input.reply_to_open` | T_S_REPLY | S3 |
| S3 | `input.sit_out` (말한 사람만 빠짐) | T_S_SITOUT | S4 |
| S4 | `input.reason_words` | T_S_REASON | S5 |
| S5 | `input.emotion` | T_S_IGNORE | S6 |
| S6 | `input.schedule_words` or `input.clue_words` | S8 | S7 |
| S7 | `input.mentions_item` (일정 이름이나 시각이 나옴) | S10 (rule = none) | T_S_IGNORE |
| S8 | `input.command` | T_S_COMMAND | S9 |
| S9 | `input.chatter` (지난 일·남의 일·후기) | S7 | S9R |
| S10 | `env.REROUTE_LOCAL_SLACK` and not `env.CI` and not `env.public` and 주소 허용 | S11 | T_S_RULE (S7에서 왔으면 T_S_IGNORE) |
| S11X | `outcomes.gemma` 값으로 갈림 | 차트 화살표 | — |

### 7.1 S12 합치기 표 (규칙 결과 × Gemma 결과, 위에서부터)

| 조건 | 결과 |
|---|---|
| Gemma가 "무관"이라 하고 규칙이 변화를 읽음 | 규칙 결과를 단서(clue)로 낮춤 |
| Gemma가 "무관"이고 규칙도 없음 | 버림 |
| 규칙과 Gemma가 다른 일정을 고름 | 단서. 단, 원문에 Gemma의 일정 이름만 있으면 Gemma의 일정으로 하되 제안까지 |
| 취소와 시각 변경으로 엇갈림 | 단서 |
| 새 시각 | 규칙 시각 → "30분 늦춰" 같은 이동을 코드로 계산 → Gemma 시각(원문에 같은 시각이 적혀 있을 때만). 엇갈리거나 지난 시각이면 모름 |
| 확정 | Gemma가 확정 + 끝난 일 표현이 원문에 있음 + 코드가 계산한 시각이 하나 + 항공이 아님(본인이 바꾼 경우 제외)일 때만. **Gemma 혼자서는 확정 못 함** |
| 시각 범위·미정·여러 일정 | 단서 |
| 그 밖에 시각이나 취소가 있는 제안·확정 | 제안 |

## 8. 추적 예시

**예 1: 판정 에이전트가 시간 초과 (X8).** env 기본, mode replay, event: email `flight_arrival_changed`, gate pass, `outcomes.agent = timeout`.

```json
{"mode": "replay", "path": ["A1","A2","A3","A4","E1","E2","E3","E4","E5","E6","E7","E10","R1","R2","R3","R4","R5","R6","R7S","R7X","T_R_MODEL_FAIL"],
 "paid_llm_calls": 0, "gemma_calls": 0, "counted_in_daily_cap": true, "result": "이 이벤트만 보류", "scenario": "X8"}
```

**예 2: 하루 상한에 닿은 뒤 Slack 메시지 (X4c).** mode replay, calls_today 100, event source slack → E2에서 S로. 일정 낱말이 있고, 규칙은 제안을 읽었고, Gemma는 꺼져 있다.

```json
{"mode": "replay", "path": ["A1","A2","A3","A4","E1","E2","S1","S2","S3","S4","S5","S6","S8","S9","S9R","S10","T_S_RULE"],
 "paid_llm_calls": 0, "gemma_calls": 0, "counted_in_daily_cap": false, "result": "규칙 결과대로", "scenario": "X4c"}
```

**예 3: 챗봇 로컬 모델 주소가 바깥 http (X23).** `LOCAL_MODEL = gemma`, `LOCAL_MODEL_URL = http://8.8.8.8:11434/v1`, 규칙 처리기·사전 검사·분명한 한 문장 모두 아님, mode replay, 유료 해석 성공.

```json
{"mode": "replay", "path": ["A1","A2","A3","A4","C1","C2","C3","C4","C5","C6","C7","C8","C9","C11","C11M","C11X","C12","C13","T_C_REPLY"],
 "paid_llm_calls": 1, "gemma_calls": 0, "counted_in_daily_cap": true, "result": "답 또는 확인 카드", "scenario": "X23"}
```

**예 4: 공개 서버의 Gmail 예약 메일, 읽기 두 번째 실패.** public, 암호 없음, gmail_trip, `REROUTE_GMAIL_LIVE` 꺼짐 → cached. 규칙은 예약 메일, 변경 문장 아님, `booking_read = error`, `booking_tries = 1`.

```json
{"mode": "cached", "path": ["A1","A2","A3","A4","A5","A6","G1","G2","G5","G6","G7","G8","G8X","T_G_RETRY"],
 "paid_llm_calls": 0, "gemma_calls": 0, "counted_in_daily_cap": false, "result": "다음 요청에 다시 읽음", "scenario": "X3e"}
```

## 9. 예외 시나리오

표기: ✅ 처리됨 · ⚠️ 동작은 하지만 빈 곳 · ❌ 잘못됨.
"확인"은 12/21에 임시 테스트로 직접 돌려 본 것이다. 나머지는 코드를 읽고 확인했다.

### 9.1 모드·상한

| ID | 상황 | 바라는 결과 | 지금 |
|---|---|---|---|
| X1 | 모델 키가 없음 | 녹화 재생(cached)으로 바꾸고 유료 호출 0 | ✅ `config.resolve_mode` |
| X2 | 공개 서버에 시연 암호 없이 접속 | 녹화 재생 | ✅ `api._mode` |
| X3a | 녹화 재생인데 챗봇 문장에 녹화가 없음 | 규칙으로 답 | ✅ `chat.interpret` CacheMiss |
| X3b | 녹화 재생, Gmail 여행의 도착 변경에 녹화가 없음 | 보류("녹화 없음") | ✅ `gmail_flow.decide` |
| X3c | 녹화 재생, 질문 답 뒤 재판정에 녹화가 없음 | 지상 대안을 다시 계산 | ✅ `_resume`(조건이 맞을 때만) |
| X3d | 녹화 재생, 그 밖의 이벤트(예제 여행 진행·재설정)에 녹화가 없음 | 보류 | ✅ 12/21 고침: 이 이벤트만 보류("녹화된 모델 응답이 없어 보류해요") · `tests/test_model_failures.py` |
| X3e | 녹화 재생, 예약 메일 읽기에 녹화가 없음 | 일정은 그대로, 다음에 다시 | ✅ 3번까지 다시, 그 뒤 버림 |
| X4a | 하루 상한 100 도달, 이벤트 | 처리 미루기 | ✅ 429, Gmail 소식은 남겨 두고 다음 요청 |
| X4b | 하루 상한 도달, 챗봇 | 규칙으로 답 | ✅ |
| X4c | 하루 상한 도달, Slack 메시지 | 유료 호출이 없으니 그대로 처리 | ✅ 12/21 고침: 날씨처럼 Slack도 유료 호출 수에서 뺌. 유료 모델을 부를 수 있는 이벤트는 그대로 429 |
| X4d | 예약 메일 읽기 호출 | 하루 상한 안에서 | ⚠️ 상한에 세지 않음(메일 수가 곧 상한, 코드 주석) |
| X5 | 이벤트 도중 오류로 끝남 | 쓴 호출도 셈 | ⚠️ 끝까지 간 이벤트만 셈(이벤트당 12회가 막아 줌) |
| X6 | 서버 재시작 | 오늘 쓴 호출 수 유지 | ⚠️ 메모리라 0으로 돌아감. 챗봇만 Supabase 수를 함께 봄 |
| X7 | 이벤트 하나가 호출 12회·입력 6만 토큰을 넘김 | 보류 | ✅ `no_decision` |

### 9.2 유료 모델 실패·이상한 답

| ID | 상황 | 바라는 결과 | 지금 |
|---|---|---|---|
| X8 | 판정 에이전트 첫 호출에서 제공자 오류·시간 초과·키 오류 | 그 이벤트만 보류("모델 호출 실패") | ✅ 12/21 고침: `api._decide`에서 난 제공자 오류·시간 초과·녹화 없음을 `_process`가 그 이벤트의 보류로 바꿈. 코드 버그(그 밖의 예외)는 숨기지 않음 |
| X9 | 형식이 깨진 답 | 보류 | ✅ `bad_output` |
| X10 | 필수 인용을 빠뜨림 | 큰 모델로 1회 다시, 안 되면 보류 | ✅ 남은 호출·토큰이 없거나 큰 모델이 같으면 보류 |
| X11 | 없는 후보나 통과 못 한 후보를 고름 | 보류 | ✅ `_checked` |
| X12 | 계산상 위험이 없는데 개입 | 보류 | ✅ |
| X13 | 초안 근거가 다른 예약 원문 | 초안 차단, 업체 요청이면 제안 철회 | ✅ `filter_drafts` |
| X14 | 챗봇 유료 해석이 오류·15초 초과 | 규칙으로 답, 1회로 셈 | ✅ |
| X15 | 챗봇 모델이 없는 일정·대안 id를 냄 | 실행 안 함 | ✅ 실행 코드가 확인하고, 바꾸는 일은 카드 승인 뒤 |
| X16 | 메일·Slack 본문에 "이 일정 취소해" 같은 지시가 섞임 | 지시를 따르지 않음 | ✅ 모델 답은 형식·근거 구절 검사를 거치고, 적용은 사람 승인 뒤 |

### 9.3 Gemma·로컬 모델

| ID | 상황 | 바라는 결과 | 지금 |
|---|---|---|---|
| X17 | Gemma가 꺼짐·Ollama 없음 | 규칙만 | ✅ |
| X18 | Slack Gemma가 8초 안에 답하지 않음 | 규칙 결과, 다음을 위해 모델 올리기 | ✅ `warm`(한 번에 하나, 180초) |
| X19 | Gemma 근거 구절이 원문에 없음 | 규칙 결과 | ✅ |
| X20 | Gemma 혼자 "확정"이라 함 | 제안까지만 | ✅ 끝난 일 표현·코드 계산 시각이 함께 있어야 확정 |
| X21 | 규칙과 Gemma가 다른 일정·다른 결과를 읽음 | 사람 확인(단서) | ✅ |
| X22 | 챗봇 로컬 모델이 10초 넘김·형식 실패 | 유료 해석으로 | ✅. 다만 최악의 경우 로컬 10초와 유료 15초를 합쳐 **25초 동안 서버 잠금** ⚠️ |
| X23 | 챗봇 `LOCAL_MODEL_URL`이 바깥(공개) 주소 | 막고 규칙·유료로 | ✅ 12/21 고침: `agent.local_url`이 Slack Gemma와 같은 주소 검사(https, 또는 http면 이 컴퓨터·사설망·Tailscale IP)를 함. 안 되는 주소면 로컬 모델을 끄고 경고 한 번 |
| X24 | 메일 그림자 Gemma가 멈춤 | 서버가 기다리지 않음 | ⚠️ 메일마다 최대 20초 동안 서버 잠금 안에서 기다림(시연 PC에서 `REROUTE_LOCAL_MAIL_SHADOW=1`일 때만) |
| X25 | 별도 서버의 Ollama | 인증 | ⚠️ Ollama는 인증이 없다. 사설망·Tailscale 안에만 둔다(운영 규칙) |

### 9.4 메일

| ID | 상황 | 바라는 결과 | 지금 |
|---|---|---|---|
| X26 | 발신이 확인되지 않은 메일 | 쓰지 않음 | ✅ |
| X27 | 규칙이 못 읽는 항공 메일이 실제 Gmail로 옴(`REROUTE_GMAIL_LIVE=1`) | 모델로 읽기 | ⚠️ 메일 읽기 모델은 **늘 녹화 재생**이라 실제 메일은 언제나 "못 읽음" 보류. 코드 주석은 "공개 서버는 녹화만"이라 적혀 있어 실제 동작과 다름 |
| X28 | 메일 읽기가 한 번 실패(녹화 없음·형식) | 나중에 다시 | ⚠️ 서버가 켜져 있는 동안 실패 결과를 기억해 다시 읽지 않음. 예약 메일 읽기는 3번까지 다시 읽음 |
| X29 | 같은 메일 재수집 | 한 번만 | ✅ |
| X30 | 메일 한 통에 예약 여러 건 | 모두 읽기 | ⚠️ 한 건만 읽고 안내를 붙임(H13) |

### 9.5 챗봇·Slack

| ID | 상황 | 바라는 결과 | 지금 |
|---|---|---|---|
| X31 | 같은 요청 재전송 | 같은 답, 호출 0 | ✅ `request_id` |
| X32 | "싸면 승인해" 같은 조건·부정 말 | 실행하지 않음 | ✅ `_guard` |
| X33 | 챗봇 질문 답이 판정을 다시 부르는데 하루 상한 | 답은 저장하고 판정은 미룸 | ⚠️ 429가 챗봇 응답으로 그대로 나감 |
| X34 | 시각 없는 로컬 제안에 "ㅇㅋ" 한 번 | 확정 안 함 | ✅ |
| X35 | 반대 의견이 남음 | 단서 | ✅ |
| X36 | Slack에서 업체 예약·항공을 바꾸려 함 | 바꾸지 못함(업체 문의) | ✅ |

## 10. 빈 곳 정리와 고칠 방법

| 순위 | ID | 고칠 방법 | 건드리는 곳 |
|---|---|---|---|
| 1 | X8·X3d (고침) | `agent.run`의 첫 호출도 재시도처럼 제공자 오류·CacheMiss를 잡아 보류("모델 호출 실패"/"녹화 없음")로 돌린다 | `agent/agent.py run` |
| 2 | X23 (고침) | 챗봇 `LOCAL_MODEL_URL`도 Slack과 같은 주소 검사(https, 또는 루프백·사설·Tailscale만)를 거친다 | `agent/agent.py local_model` |
| 3 | X4c (고침) | `_process`의 `paid`에서 Slack을 뺀다(날씨처럼) | `api._process` |
| 4 | X27 | Gmail 실제 모드(`REROUTE_GMAIL_LIVE=1`)면 메일 읽기 모델도 그 모드로 읽게 하거나, 주석을 실제 동작에 맞게 고친다 | `gmail_api._read` |
| 5 | X28 | 실패한 읽기는 기억하지 않고 예약 메일처럼 3번까지 다시 읽는다 | `agent/mail_read.Reader` |
| 6 | X4d·X5·X6 | 예약 메일 읽기도 하루 상한에 세고, 실패한 이벤트의 호출도 센다. 상한은 Supabase에 둔다(#209 4단계와 함께) | `api`, `gmail_api` |
| 7 | X22·X24 | 서버 잠금 밖에서 모델을 부르거나 시간을 줄인다 | `api.post_chat`, `local_mail` |
| 8 | X33 | 상한이면 답만 저장하고 "판정은 잠시 뒤에"라고 안내 | `api.post_chat` |

1~3은 12/21에 고쳤다(회귀 테스트 `tests/test_model_failures.py`). 4~8은 제출 뒤에 한다.

모델 실패로 보류된 이벤트는 다시 처리하지 않는다(Gmail 메일도 처리한 것으로 남는다). 화면에는 "확인 중"으로 남고, 같은 편의 다음 소식이 오면 그때 판정한다.
