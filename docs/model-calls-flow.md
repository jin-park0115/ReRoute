# 모델 호출 판정서: Gemma · 유료 LLM · 파이썬 규칙 (희주 · 12/22)

> 입력 하나(메일·공항·날씨·Slack·챗봇·버튼)가 들어왔을 때 **어느 단계를 지나고, 유료 LLM과 Gemma를 몇 번 부르고, 모델이 실패하면 어떻게 끝나는지**를 LLM이 차트를 따라가며 판정할 수 있게 쓴 문서다.
> 노드마다 ID와 종류 표시(`[규칙]`·`[Gemma]`·`[유료LLM]`·`[사람]`)가 있고, 갈림 조건은 1절 입력 필드만으로 참/거짓이 정해진다. 끝 노드(`T…`)에는 결과와 예외 시나리오 ID(9절 `X…`)가 적혀 있다.
> 기준 코드: main(#335·#338·#340 머지 뒤) + #331(12/22). 맨 앞 '한눈에'는 사람용 전체 그림이고, 판정은 0절부터 따른다. 일정 맞추기 판정 자체는 [schedule-sources-llm-rules.md](schedule-sources-llm-rules.md)에 있다. 일정 하나를 바꿨을 때 뒤 일정까지 이어지는 계산은 [schedule-change-llm-rules.md](schedule-change-llm-rules.md)에 있다.

## 한눈에: ReRoute Deep Agent (사람용 · 판정에는 쓰지 않음)

ReRoute는 **코드 규칙이 앞뒤를 감싼 Deep Agent**다. 앞에서는 코드가 모델 없이 끝낼 수 있는 일을 먼저 끝낸다. 판단이 필요할 때만 Deep Agent가 계획을 세우고 도구를 골라 쓰며 결정한다. 뒤에서는 코드가 그 결정을 계산과 원문에 대조해 검증한다. 실제로 바꾸는 일은 사람이 카드를 승인한 뒤에만 일어나고, 바뀐 상태는 다음 판단에 다시 쓰인다.

```mermaid
flowchart TD
    subgraph IN["들어오는 소식"]
        I1["Gmail 메일"]
        I2["항공 변경 · 공항 KAC"]
        I3["날씨"]
        I4["Slack 단톡"]
        I5["루티 챗봇 말"]
    end
    subgraph PRE["① 에이전트 앞: 코드 규칙 · 유료 호출 0"]
        P1["관문 gate_in<br/>정리 · 중복 · 영향 없음 거르기"]
        P2["규칙으로 끝나는 일<br/>승인 · 거절 · 정정 · 질문 하나 · 보류"]
        P3["모델 고르기<br/>애매하면 큰 모델"]
        P1 --> P2
        P2 -- "판단이 필요" --> P3
    end
    subgraph AG["② Deep Agent · 유료LLM · 이벤트당 호출 12회 · 입력 6만 토큰"]
        A1["계획<br/>write_todos"]
        A2["모델 한 걸음<br/>다음 행동 고르기"]
        A3["도구<br/>읽기 · 계산 · 검색"]
        A4["결정<br/>AgentOutput"]
        A1 --> A2
        A2 -- "도구 부르기" --> A3
        A3 -- "결과 관찰" --> A2
        A2 -- "다 봤다" --> A4
    end
    subgraph POST["③ 에이전트 뒤: 코드 검증"]
        V1["원문 인용 검사<br/>실패하면 큰 모델로 1회 다시"]
        V2["계산 대조<br/>위험은 계산이 정함 · 통과 후보만"]
        V3["초안은 코드가 씀<br/>같은 입력이면 같은 글"]
        V1 --> V2 --> V3
    end
    G["Gemma 로컬 모델<br/>Slack · 메일 읽기 보조<br/>확정은 하지 않음 · 시각은 코드가 계산"]
    CH["루티 Deep Agent · 유료LLM · 한 턴 4회 · 10초<br/>규칙으로 끝나는 말은 먼저 답 · 실패하면 규칙 (6절)"]
    SA["루티 채팅 확인 질문 · 유료LLM 1회<br/>'이렇게 정해진 게 맞나요?' · 원문·사람은 보내지 않음"]
    PR["우선 조치 고르기 · 유료LLM · 최대 5회<br/>실제 Gmail의 지연·결항만 (4.4)"]
    H["④ 사람 승인 카드"]
    AP["반영 · 연쇄 재계산<br/>그새 바뀌었으면 적용 안 함"]
    ST[("여행 상태 · 선호 기록 · 거절 이력 · 원문 · 출처")]
    UN["붙어 있지만 쓰지 않는 내장 도구<br/>파일 7종 · execute · 하위 에이전트 task<br/>녹화된 에이전트 응답 8건에서 0회"]

    I1 & I2 & I3 --> P1
    I4 --> G
    I5 --> CH
    P3 --> A1
    A4 --> V1
    V3 --> H
    P2 -- "규칙으로 끝" --> H
    G -- "합의된 변경만" --> SA --> H
    P1 -. "제안 카드가 없을 때 안내만" .-> PR
    CH -- "바꿀 일정" --> H
    H -- 승인 --> AP
    AP --> ST
    ST -. "도구로 읽음" .-> A3
    ST -. "다음 소식은 바뀐 상태와 비교" .-> P1
    A3 -. "고르지 않음" .-> UN

    classDef rule fill:#eeeeee,stroke:#888
    classDef llm fill:#ffe5cc,stroke:#d9480f
    classDef gemma fill:#e6f4ea,stroke:#2f9e44
    classDef human fill:#dbe9ff,stroke:#1c64f2
    classDef unused fill:#ffffff,stroke:#bbb,stroke-dasharray:4 3,color:#888
    class P1,P2,P3,V1,V2,V3,AP rule
    class A1,A2,A3,A4 llm
    class G gemma
    class CH,SA,PR llm
    class H human
    classDef store fill:#f3e8ff,stroke:#7e22ce
    class ST store
    class UN unused
```

| 구역 | 하는 일 | 코드 |
|---|---|---|
| ① 에이전트 앞 | 관문, 사용자 답·정정 처리, 모르는 값 질문, 환승 시간 확인, 지상 대안만 다시 계산. 모델을 부르지 않는다. | `gate_in`, `agent.run` 앞부분(`user_events`, `ask_if_needed`, `notice_impact`) |
| 모델 고르기 | 수하물 여부 모름, 마감까지 0~15분, 통과 후보 3개 이상 중 하나라도 있으면 큰 모델. LLM이 아니라 코드가 정한다. | `config.ambiguity`, `pick_model` |
| ② Deep Agent | `create_deep_agent`로 만든 에이전트가 할 일 목록을 먼저 쓰고, 도구를 골라 부르고, 결과를 보고 다시 판단하다가 정해진 형식으로 결정한다. 호출 12회·입력 6만 토큰을 넘기면 결정 없이 멈춘다. | `agent.build_agent`, `make_tools`, `prompts.SYSTEM_PROMPT` |
| ③ 에이전트 뒤 | 인용이 원문과 맞는지 검사하고, 위험 여부는 계산 결과로 다시 확인하고, 고른 대안이 통과 후보인지 본다. 초안은 코드가 쓴다. | `check_model_citations`, `_checked`, `build_drafts`, `filter_drafts` |
| ④ 사람 | 실제 변경은 카드 승인 뒤에만. 그새 일정이 바뀌었으면 적용하지 않는다. | `api` 카드 확인 |
| 루티 챗봇 | 규칙으로 끝나지 않는 말은 두 번째 Deep Agent가 도구 13개 중에서 골라 부른다. 숫자·카드 문구는 코드가 만들고, 변경은 카드까지만 만든다. | `routie.turn` (6절) |
| 우선 조치 | 실제 Gmail의 지연·결항에서 먼저 할 일 하나를 고른다. 안내 문장만 바뀌고 카드·일정은 그대로다. | `gmail_priority.run` (4.4) |
| Slack 확인 질문 | 합의로 판정이 끝난 변경만 루티 채팅에서 한 번 묻는다. 판정은 규칙과 Gemma가 끝낸 뒤다. | `slack_guide.ask_text` (7.6) |

**유료 모델을 부르는 곳은 일곱 군데다.** ② 이벤트 판정(AG·R9M), 우선 조치(PR), 예약 메일 읽기(G8), 루티 Deep Agent(CA), 챗봇 기존 해석(C11M), Slack 확인 질문(SQ4). 시연 메일함의 메일 읽기(G4)는 늘 녹화 재생이라 유료 호출이 없다. 일곱째는 개인 Gmail의 여행 메일 읽기(`api._read_notices`)다: 여행 검색어에 걸린 메일 중 규칙이 못 읽은 항공편 변경(`mail_read`)과 예약 변경·취소·업체 회신(`booking_news`)을 읽는다. 여행 조회당 호출 최대 3회, 메일당 최대 2회(실패하면 3회까지 다시 시도)이고, 내 편명이 없는 메일은 여행을 만든 뒤에 온 것만 하루 상한의 절반까지 읽는다. 값은 원문과 대조하며 확인 카드나 질문으로만 쓴다. 인증번호 메일은 보내지 않는다. 앱을 닫은 동안의 자동 감지(`gmail_watch`)는 규칙만 쓴다. 예약 메일은 여행을 만들 때의 예약 카드에서도 같은 방식(메일당 1회)으로 읽는다. 로그인한 사용자의 여행 중 메일은 유료 모델 없이 규칙으로만 읽는다(G8P).

로컬 모델(Gemma)은 Slack 말고 두 곳에서 더 쓴다: 챗봇 기존 해석(C10)과, 내 일정 지도에서 문장형 제목("성산일출봉에서 해돋이")의 장소 이름을 뽑을 때(`map_places._extract`, `LOCAL_MODEL`이 있을 때만). 메일 분류 그림자(G4S)는 기록만 한다.

**이벤트 판정 에이전트에 붙어 있지만 쓰지 않는 내장 도구.** `create_deep_agent`는 파일 도구 7종(`ls`·`read_file`·`write_file`·`edit_file`·`delete`·`glob`·`grep`)과 `execute`, 하위 에이전트 `task`를 기본으로 붙인다. 우리 에이전트에도 붙어 있다. 하지만 `sample-data/cache`에 녹화된 에이전트 응답 8건에서는 한 번도 불리지 않았다(같은 8건에서 `write_todos`와 우리 도구 6개는 모두 불렸다). 도구 설명은 모델을 부를 때마다 입력 토큰에 들어간다. 뺄지, 하위 에이전트로 실제로 쓸지는 아직 정하지 않았다(12/21). 루티 챗봇 에이전트는 모델에 보내기 전에 이 도구들을 뺀다(`routie._tool_filter`, `write_todos`만 남김).

## 0. LLM에 줄 때 (복사해서 시스템 프롬프트로)

```text
너는 ReRoute 앱의 모델 호출 경로 판정기다. 아래 "모델 호출 판정서"만 따른다.
- 입력 JSON(1절)을 받아 input.kind에 맞는 차트에서 시작한다: event → E1, mail → G1, chat → C1, slack → S1. 모드는 늘 A1부터 먼저 정한다.
- 갈림 노드(◇)는 그 노드의 조건표 줄을 입력 필드로 참/거짓을 가려, 맞는 화살표 하나만 따른다. 추측하지 않는다.
  필드가 입력에 없으면 1절의 기본값을 쓴다. 기본값도 없으면 path에 그 노드 ID를 남기고 "unknown: 필드 이름"으로 멈춘다.
- [유료LLM]·[Gemma] 노드는 모델을 실제로 부르지 않는다. 결과는 입력의 outcomes에서 읽는다(없으면 "ok").
- 다른 차트로 넘어가는 노드(→ E1, → SR0 등)는 그 차트로 이어서 따라간다. "돌아가기 → X"를 만나면 X로 돌아온다.
- 차트 R의 ② Deep Agent 구역은 노드 AG 하나로 친다. 그 안의 D… 노드와 모든 점선 화살표는 설명용이라 따라가지도 path에 적지도 않는다.
- 끝 노드(T…)에 닿으면 멈추고 2절 JSON 하나만 낸다. 설명 문장을 덧붙이지 않는다.
- 차트 C의 노드 CA(루티 Deep Agent)도 노드 하나로 친다. 안에서 부른 도구는 path에 적지 않는다.
- 유료 호출 수는 mode가 replay일 때 유료 노드를 지날 때마다 더한다: AG는 outcomes.agent_calls, R9M은 outcomes.retry_calls, CA는 outcomes.routie_calls, 그 밖의 [유료LLM] 노드는 1(없으면 모두 1). cached면 0이다.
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
    "REROUTE_CHAT_AGENT": true,     // 루티 Deep Agent (기본 true, "0"이면 꺼짐)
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
    // mail:  signed(DMARC 통과, 결과가 없으면 발신 도메인과 같은 DKIM 서명), verified(signed이고 등록 발신자), item(문의한 업체 예약 id|null, verified일 때만), rule_hit(G2 표의 값|none), has_signal, is_booking_mail,
    //        update_notice(bool), accept(bool)
    // chat:  rule_handled(C4 처리기 이름|null), travel_rule(bool, C4T 이동·숙소 길 안내 규칙이 답함), precheck_handled(bool), direct(bool), booking_card(bool), kind_after(answer|other)
    // slack: 7.0 표의 필드(sensitive, command, emotion, chatter, schedule_words, clue_words, reason_words, recovered, rule,
    //        outside_trip, sit_out, flight_news, mentions_item, unread_mention, fact, open_talk, reply{…}, sg{…})
  },
  "outcomes": {                     // 모델 결과 (없으면 ok)
    "agent": "ok",                  // AG(Deep Agent) 결과: ok | provider_error | timeout | cache_miss | bad_output | no_decision
    "agent_calls": 1,               // AG 안에서 부른 모델 호출 수(계획·도구 고르기·결정 포함, 12 이하)
    "citation": "continue",         // continue | retry | hold | ask
    "retry_possible": true,         // 큰 모델이 작은 모델과 다르고 남은 호출·토큰이 있음
    "retry_agent": "ok",            // ok | provider_error | budget
    "retry_citation": "continue",
    "retry_calls": 1,               // R9M 안에서 부른 모델 호출 수
    "checked": "ok",                // ok | intervene_no_risk | alt_not_passed | flight_needs_intervene | flight_no_choice
    "drafts": "ok",                 // ok | request_blocked | flight_draft_missing
    "ambiguous": false,             // 수하물 모름 · 마감까지 0~15분 · 통과 후보 3개 이상 중 하나라도
    "mail_read": "ok",              // ok | cache_miss | bad_output | memo_failed
    "booking_read": "ok",           // ok | error
    "booking_tries": 0,
    "local": "ok",                  // 챗봇 로컬 모델: ok | timeout | error | bad_shape | incomplete
    "paid_chat": "ok",              // ok | cache_miss | error | timeout | bad_output
    "routie": "ok",                 // 루티 Deep Agent: ok | partial | error | time | limit | bad_output | no_reply | validation
    "routie_calls": 2,              // 루티 Deep Agent 안에서 부른 모델 호출 수(4 이하, 보통 2)
    "slack_ask": "ok",              // Slack 확인 질문 문장: ok | error | rejected(검사에서 버림)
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
  "path": ["A1","A2","A3","A4","E1","E2","E3","E4","E5","E6","E7","E10","R1","R2","R3","R4","R5","R6","R7S","AG","R7X","R8","R10","R11","T_R_CARD"],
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
    A0(["A0 입력 시작"]) --> A1{"A1 [규칙]<br/>env.REROUTE_MODE == live<br/>또는 모르는 값?"}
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

**두 모드가 녹화를 쓰는 법** (`agent/cache.py`, `agent.make_model`):

- replay: 녹화를 **읽지 않는다**. 같은 입력이 녹화에 있어도 실제 모델을 부르고, 응답은 녹화에 쓰기만 한다(#267). 그래서 replay의 호출 수는 실제 요청 수다.
- cached: 녹화만 읽는다. 모델 이름은 `.env`와 상관없이 녹화할 때의 이름(`config.RECORDED_MODEL`)으로 찾는다(#269). 그래서 cached에서는 R7L·R7S·R9M·C11M의 "큰 모델·작은 모델"이 모두 같은 녹화 모델이다. 녹화에 없으면 `CacheMiss`로 멈추고 유료 호출로 넘어가지 않는다.

| ID | 조건 | 예 → | 아니오 → |
|---|---|---|---|
| A1 | `env.REROUTE_MODE == "live"`, 또는 replay·cached·live가 아닌 값 | T_A_ERR | A2 |
| A2 | `env.REROUTE_MODE == "cached"` | T_A_CACHED | A3 |
| A3 | `env.keys_ok == false` | T_A_CACHED (X1) | A4 |
| A4 | `env.public == true` | A5 | T_A_REPLAY |
| A5 | `env.demo_key_ok == true` | T_A_REPLAY | A6 (X2) |
| A6 | Gmail 경로이고 `session.gmail_trip`이고 `env.REROUTE_GMAIL_LIVE` | T_A_REPLAY | T_A_CACHED |

## 4. 차트 E·R: 이벤트 판정

E는 어느 길로 갈지 정하고, R은 세 구역을 차례로 지난다: ① 에이전트 앞 코드 규칙 → ② Deep Agent → ③ 에이전트 뒤 코드 검증. ② 구역 안의 `D…` 노드는 에이전트가 안에서 하는 일을 보여 주는 그림이다. 판정할 때는 path에 `AG` 하나만 적고, 결과는 `outcomes.agent`로 정한다(D 노드는 따라가지 않는다).

```mermaid
flowchart TD
    subgraph RPRE["① 에이전트 앞: 코드 규칙 · 유료 호출 0"]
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
        R5 -- 아니오 --> R6{"R6 [규칙]<br/>outcomes.ambiguous?<br/>수하물 모름 · 마감까지 0~15분 · 통과 후보 3개 이상"}
        R6 -- 예 --> R7L["R7L [규칙]<br/>큰 모델로 에이전트 만들기"]
        R6 -- 아니오 --> R7S["R7S [규칙]<br/>작은 모델로 에이전트 만들기"]
    end

    subgraph RAG["② Deep Agent: AG · create_deep_agent · path에는 AG 하나만"]
        D0["D0 [규칙]<br/>지시 만들기<br/>시스템 프롬프트 + 이벤트 JSON + 상황별 지시(4.2)"]
        D1{"D1 [규칙] 미들웨어<br/>이번 이벤트 모델 호출 12회 미만이고<br/>입력 토큰 6만 미만?"}
        D2["D2 [유료LLM]<br/>모델 한 걸음<br/>할 일 목록과 지금까지 본 결과로 다음 행동 고르기"]
        D3{"D3 [유료LLM]<br/>다음 행동"}
        DT["D3a 계획 · write_todos<br/>처음 한 번만 쓰고 고치지 않음"]
        DR["D3b 읽기 도구<br/>read_email · get_trip_state · get_user_policy"]
        DC["D3c 계산 도구 · 파이썬<br/>propagate_delay · find_alternatives"]
        DS["D3d 검색 도구<br/>search_failure_knowledge"]
        DO["D4 [유료LLM] 결정 · AgentOutput<br/>decision · reason · at_risk · alternative_id · citations"]
        DX["D1X [규칙]<br/>상한 도달 · 결정 없이 멈춤"]
        ST[("ST 여행 상태 · 선호 기록 · 거절 이력 · 원문")]
        UN["붙어 있지만 쓰지 않음 · 녹화 0회<br/>ls · read_file · write_file · edit_file<br/>delete · glob · grep · execute · task"]
        D0 --> D1
        D1 -- 예 --> D2
        D1 -- 아니오 --> DX
        D2 --> D3
        D3 -- 계획 --> DT
        D3 -- 읽기 --> DR
        D3 -- 계산 --> DC
        D3 -- 검색 --> DS
        DT & DR & DC & DS -- "결과 관찰" --> D1
        D3 -- "다 봤다" --> DO
        ST -. 읽음 .-> DR
        ST -. 입력 .-> DC
        D3 -. "고르지 않음" .-> UN
    end

    subgraph RPOST["③ 에이전트 뒤: 코드 검증"]
        R7X{"R7X [규칙]<br/>outcomes.agent"}
        R7X -- "provider_error · timeout" --> TR_X8["T_R_MODEL_FAIL [규칙]<br/>이 이벤트만 보류 · X8"]
        R7X -- cache_miss --> TR_X3D["T_R_UNRECORDED [규칙]<br/>이 이벤트만 보류 · X3d<br/>E9에서 왔으면 Gmail 미녹화 보류 · X3b"]
        R7X -- bad_output --> TR_X9["T_R_BAD [규칙]<br/>보류 · X9"]
        R7X -- no_decision --> TR_X7["T_R_CAP [규칙]<br/>보류 · X7"]
        R7X -- ok --> R8{"R8 [규칙]<br/>원문 인용 검사 · outcomes.citation"}
        R8 -- continue --> R10
        R8 -- "hold · ask" --> TR_CIT["T_R_CITATION [규칙]<br/>보류 · X10"]
        R8 -- retry --> R9{"R9 [규칙]<br/>outcomes.retry_possible?<br/>작은 모델이었고 호출·토큰이 남음"}
        R9 -- 아니오 --> TR_CIT
        R9 -- 예 --> R9M["R9M [유료LLM]<br/>같은 Deep Agent 고리를 큰 모델로 1회<br/>남은 호출·토큰 안에서 · 틀린 인용을 알려 줌"]
        R9M --> R9X{"R9X [규칙]<br/>outcomes.retry_agent"}
        R9X -- "provider_error · budget" --> TR_RETRY["T_R_RETRY_FAIL [규칙]<br/>보류"]
        R9X -- ok --> R9C{"R9C [규칙]<br/>outcomes.retry_citation == continue?"}
        R9C -- 아니오 --> TR_CIT
        R9C -- 예 --> R10{"R10 [규칙]<br/>계산 대조 · outcomes.checked == ok?<br/>계산상 위험이 있고 고른 대안이 통과 후보"}
        R10 -- 아니오 --> TR_CHK["T_R_CHECK [규칙]<br/>보류 · X11·X12"]
        R10 -- 예 --> R11{"R11 [규칙]<br/>초안은 코드가 씀 · outcomes.drafts"}
        R11 -- ok --> TR_CARD["T_R_CARD [사람]<br/>제안 카드(개입이 아니면 그 결정)"]
        R11 -- request_blocked --> TR_DRAFT["T_R_NO_PROPOSAL [규칙]<br/>초안 차단 · 제안 없이 안내 · X13"]
        R11 -- flight_draft_missing --> TR_FL["T_R_FLIGHT_HOLD [규칙]<br/>보류"]
    end

    E1{"E1 [규칙]<br/>source == weather?"}
    E1 -- 예 --> TE_WX["T_E_WEATHER [규칙]<br/>weather.handle · 유료 0 · 상한에 안 셈"]
    E1 -- 아니오 --> E2{"E2 [규칙]<br/>source == slack?"}
    E2 -- 예 --> S1G["→ S1 Slack 차트<br/>상한에 안 셈 · X4c"]
    E2 -- 아니오 --> E3{"E3 [규칙]<br/>mode == replay and<br/>session.calls_today ≥ 100?"}
    E3 -- 예 --> TE_429["T_E_429 [규칙]<br/>429 · 처리 안 함 · Gmail 소식은 다음 요청에 · X4a"]
    E3 -- 아니오 --> E4{"E4 [규칙]<br/>input.gate == pass? (1.1)"}
    E4 -- 아니오 --> TE_GATE["T_E_GATE [규칙]<br/>gate 값이 결정 · 유료 0"]
    E4 -- 예 --> E5{"E5 [규칙]<br/>type == user_answer and mode == cached?"}
    E5 -- 아니오 --> E6{"E6 [규칙]<br/>session.restoring?"}
    E6 -- 예 --> TE_RST["T_E_RESTORE [규칙]<br/>저장된 질문 또는 지상 대안 재계산 · 유료 0"]
    E6 -- 아니오 --> E7{"E7 [규칙]<br/>session.gmail_trip and<br/>type == flight_arrival_changed and<br/>source in email, kac?"}
    E7 -- 예 --> E8{"E8 [규칙]<br/>source == kac?"}
    E8 -- 예 --> TE_KAC["T_E_KAC [규칙]<br/>정정 또는 미녹화 처리 · 유료 0"]
    E8 -- 아니오 --> E9{"E9 [규칙]<br/>input.body_has_from_time?<br/>본문에 'HH:MM에서' 또는 'to HH:MM'"}
    E9 -- 아니오 --> TE_NOT["T_E_HOLD_TIME [규칙]<br/>보류 · 유료 0"]
    E7 -- 아니오 --> E10{"E10 [규칙]<br/>session.personalized and mode == cached and<br/>type == flight_arrival_changed?"}

    E5 -- 예 --> R1
    E9 -- 예 --> R1
    E10 -- 예 --> R1
    E10 -- 아니오 --> R1
    R7L & R7S --> D0
    DO -- "AG 결과 = outcomes.agent" --> R7X
    DX -- no_decision --> R7X

    classDef rule fill:#eeeeee,stroke:#888
    classDef llm fill:#ffe5cc,stroke:#d9480f
    classDef human fill:#dbe9ff,stroke:#1c64f2
    classDef tool fill:#fff8db,stroke:#b08800
    classDef store fill:#f3e8ff,stroke:#7e22ce
    classDef unused fill:#ffffff,stroke:#bbb,stroke-dasharray:4 3,color:#888
    class E1,E2,E3,E4,E5,E6,E7,E8,E9,E10,R1,R2,R3,R4,R5,R6,R7L,R7S,R7X,R8,R9,R9X,R9C,R10,R11,TE_WX,TE_429,TE_GATE,TE_RST,TE_KAC,TE_NOT,TR_USER,TR_RES,TR_HOLD0,TR_GROUND,TR_X8,TR_X3D,TR_X9,TR_X7,TR_CIT,TR_RETRY,TR_CHK,TR_DRAFT,TR_FL,D0,D1,DX rule
    class D2,D3,DO,R9M llm
    class DT,DR,DC,DS tool
    class ST store
    class UN unused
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
| R6 | `outcomes.ambiguous` (코드가 정함: 수하물 여부 모름, 마감까지 0~15분, 통과 후보 3개 이상 중 하나) | R7L | R7S |
| R7L·R7S | 모델만 다르고 같은 Deep Agent를 만든다 | AG | — |
| AG | ② 구역 전체. path에 `AG`를 적고 유료 호출을 `outcomes.agent_calls`(없으면 1)만큼 더한다 | R7X | — |
| R7X | `outcomes.agent` 값으로 갈림 | 차트 화살표 | — |
| R8 | `outcomes.citation` 값으로 갈림 (작은 모델이 필수 인용을 빠뜨리면 retry, 큰 모델이면 hold, 원문 없음은 ask) | 차트 화살표 | — |
| R9 | `outcomes.retry_possible` | R9M | T_R_CITATION |
| R9M | 같은 Deep Agent를 큰 모델로 한 번 더. path에 `R9M`을 적고 `outcomes.retry_calls`(없으면 1)만큼 더한다 | R9X | — |
| R9C | `outcomes.retry_citation == "continue"` | R10 | T_R_CITATION |
| R10 | `outcomes.checked == "ok"` | R11 | T_R_CHECK |
| R11 | `outcomes.drafts` 값으로 갈림 | 차트 화살표 | — |

### 4.1 ② Deep Agent 안쪽 (설명용 · path에 적지 않음)

| ID | 하는 일 | 코드 |
|---|---|---|
| D0 | 시스템 프롬프트(판단 5종, 지킬 규칙 5개, 일하는 순서)에 이벤트 JSON과 4.2의 상황별 지시를 붙인다 | `prompts.SYSTEM_PROMPT`, `agent.run` |
| D1 | 모델을 부르기 직전마다 검사한다. 호출 12회나 입력 6만 토큰에 닿으면 결정 없이 끝난다(→ `no_decision`, X7) | `ModelCallLimitMiddleware`, `input_token_limit` |
| D2·D3 | 모델이 할 일 목록과 지금까지 받은 도구 결과를 보고 다음에 부를 도구나 결정을 고른다 | `create_deep_agent` |
| D3a | `write_todos`로 할 일 목록을 처음에 한 번 쓴다. 비용을 아끼려고 고쳐 쓰지 않게 했다 | `TodoListMiddleware` |
| D3b | 원문 메일·문자, 여행 상태(일정·리비전·이전 제안·이미 받은 소식), 사용자 기준(지출 한도·환승·짐·꼭 지킬 일정·선호 기록)을 읽는다 | `tools_read.make_read_tools` |
| D3c | 바뀐 시각을 일정 전체에 전파해 위험 항목과 계산식을 내고, 대안 후보마다 통과 여부와 제외 이유를 낸다. **시간·금액 계산은 모두 여기서 파이썬이 한다** | `notice_impact`(`tools.calc`), `alternatives.find_alternatives` |
| D3d | 업체 영업시간·수하물 처리 같은 실패 사례 지식을 찾는다 | `search.search_failure_knowledge` |
| D4 | 정해진 형식으로 결정을 낸다: 판단(intervene·hold·silent 등), 이유, 위험 항목, 고른 대안 id, 원문 인용 | `AgentOutput` |
| ST | 도구가 읽는 기억. 사람이 카드를 승인하면 바뀌고, 다음 이벤트의 판단에 쓰인다 | 세션 `state`, `preferences_log`, `provenance` |
| UN | `create_deep_agent`가 기본으로 붙이는 파일 도구 7종·`execute`·하위 에이전트 `task`. 녹화된 에이전트 응답 8건에서 0회 불렸다. 설명은 매 호출 입력 토큰에 들어간다 | deepagents 0.7.49 기본값 |

### 4.2 D0 상황별 지시 (코드가 붙임, 여러 개가 함께 붙을 수 있음)

| 조건 | 에이전트에 붙는 지시 |
|---|---|
| 대안 후보에 항공편이 있음 | 원문과 정책을 읽고 `propagate_delay`·`find_alternatives`를 부를 것. 위험이 있으면 intervene으로 알리고 도구가 추천한 첫 통과 후보 id를 그대로 고를 것. 항공편과 지상 이동을 함께 비교. 항공편 비용에는 도착 후 이동비가 빠져 있음 |
| 위험 항목에 항공편이 있음(환승 공항 도착 변경) | 다음 편 탑승 가능 여부를 도구로 확인. 최종 도착 시각이 없으면 지상 대안을 고르지 말 것 |
| 위 줄이 아니고 렌터카 예약이 2건 이상 | 계산 도구가 위험으로 판정한 항목만 안내. 대안은 첫 통과 후보 id로 |
| 약속과 이동 조건을 모두 맞추는 지상 후보가 없음 | `alternative_id`는 비우고, 위험한 일정과 따로 준비할 문의를 안내 |
| 사용자가 같은 조건으로 다시 비교해 달라고 함 | 여행 상태와 이번 여행의 거절 이력을 읽고 계산. 통과 후보의 추천 순위를 반영 |

**하루 상한에 세기:** E3을 지난 뒤 끝난 이벤트에서, mode가 replay면 AG·R9M에서 쓴 호출 수를 더한다. T_R_MODEL_FAIL·T_R_UNRECORDED는 0으로 센다(X5).

### 4.3 결정 종류별 지도 (이 결정은 어디서 나오나)

차트 E·R은 "어떤 길로 가나"를 그린다. 이 지도는 거꾸로 **결정 종류마다 나오는 곳**을 모았다. 결정이 나오는 곳 일곱 군데(①~⑦)를 한 칸씩 두고, 칸마다 어떤 경우에 어떤 결정이 되는지 그렸다. 같은 결정이 여러 칸에 나오므로 결정은 색으로 읽는다: 파랑 = 개입(제안 카드), 노랑 = 보류(질문·확인 중), 초록 = 사용자 행동의 결과(승인·거절·정정·해결), 점선 흰색 = 알리지 않음. 노드 ID는 칸 글자(G·U·F·Q·W·M·A)로 시작하고, path에는 적지 않는다(설명용). Slack의 결정(확정·제안·단서·버림·지시 거절)은 7절에 있다.

```mermaid
flowchart TB
    subgraph O1["① 관문 gate_in · 규칙 (1.1)"]
        direction LR
        G0["관문"] -- "이미 본 소식 · 옛 판" --> G_DUP["조용히 · 중복<br/>silent_duplicate"]
        G0 -- "다른 여행 · 영향 없음 · 같은 위험 이어짐" --> G_NOI["조용히 · 영향 없음<br/>silent_no_impact"]
        G0 -- "발신 미확인 · 결항 등 보류 종류<br/>재확인 필요 · 소요 시간 모름" --> G_HOLD["보류<br/>hold"]
    end
    subgraph O2["② 사용자 승인·거절과 정정 · 규칙 (user_events)"]
        direction LR
        U0["사용자 버튼"] -- "승인 · 반영됨" --> U_APP["승인 반영<br/>apply_approved"]
        U0 -- "거절 · 기록됨" --> U_REJ["거절 기록<br/>record_rejection"]
        U0 -- "대기 제안 없음 · 조건이 바뀜" --> U_HOLD["보류<br/>hold"]
        U1["같은 편의 새 도착 변경"] -- "다시 계산하니 대기 제안의 위험이 사라짐" --> U_COR["정정 · 제안 철회<br/>correct"]
    end
    subgraph O3["③ 업체·항공사 회신 · 규칙 (followup, _airline_reply)"]
        direction LR
        F0["회신 · 회신 마감"] -- "회신으로 위험 해결" --> F_RR["해결됨<br/>resume_resolved"]
        F0 -- "회신에도 위험 · 출발 전 무응답" --> F_INT["개입<br/>intervene"]
        F0 -- "대기 중인 요청 없음" --> F_DUP["조용히 · 중복<br/>silent_duplicate"]
        F0 -- "발신자·시각 확인 필요" --> F_HOLD["보류<br/>hold"]
    end
    subgraph O4["④ 질문과 재개 · 규칙 (_ask, _resume)"]
        direction LR
        Q0["모르는 값"] -- "값에 따라 결과가 갈림 · 환승 시간 모름" --> Q_HOLD["보류 + 질문 하나<br/>hold"]
        Q1["사용자 답"] -- "다시 계산: 위험 없음 · 같은 위험 그대로" --> Q_RS["조용히 재개<br/>resume_silent"]
        Q1 -- "다시 계산: 새 위험" --> Q_AG["⑦ Deep Agent로"]
    end
    subgraph O5["⑤ 날씨 · 규칙 (weather)"]
        direction LR
        W0["예보"] -- "이동 제한 · 경보" --> W_INT["개입<br/>intervene"]
        W0 -- "더 최근 예보가 있음" --> W_DUP["조용히 · 중복<br/>silent_duplicate"]
        W0 -- "영향 없음" --> W_NOI["조용히 · 영향 없음<br/>silent_no_impact"]
    end
    subgraph O6["⑥ 계산만으로 제안 · 규칙 (gmail_flow, 개인 설정 지상 재계산, 일정 바꾼 뒤)"]
        direction LR
        M0["계산"] -- "통과 후보 · 근거 있음" --> M_INT["개입<br/>intervene"]
        M0 -- "근거 부족 · 영향 미확정" --> M_HOLD["보류<br/>hold"]
        M0 -- "남은 위험 없음" --> M_NOI["조용히 · 영향 없음<br/>silent_no_impact"]
    end
    subgraph O7["⑦ Deep Agent · 유료LLM → 코드 검증 (_checked)"]
        direction LR
        A0["모델 결정<br/>AgentOutput"] -- "개입" --> V0["인용 · 계산 · 대안 · 초안 검증"]
        V0 -- "통과" --> A_INT["개입<br/>intervene"]
        V0 -- "실패" --> A_HOLD1["보류<br/>hold"]
        A0 -- "보류 · 결정 없음 · 모델 실패 · 상한" --> A_HOLD2["보류<br/>hold"]
        A0 -- "조용히" --> A_QUIET["조용히<br/>silent_duplicate · silent_no_impact"]
    end
    O1 ~~~ O2 ~~~ O3 ~~~ O4 ~~~ O5 ~~~ O6 ~~~ O7

    classDef src fill:#eeeeee,stroke:#888
    classDef llm fill:#ffe5cc,stroke:#d9480f
    classDef act fill:#dbe9ff,stroke:#1c64f2,stroke-width:2px
    classDef wait fill:#fff3bf,stroke:#e67700
    classDef done fill:#d3f9d8,stroke:#2b8a3e
    classDef quiet fill:#ffffff,stroke:#999,stroke-dasharray:4 3,color:#555
    class G0,U0,U1,F0,Q0,Q1,W0,M0,V0,Q_AG src
    class A0 llm
    class F_INT,W_INT,M_INT,A_INT act
    class G_HOLD,U_HOLD,F_HOLD,Q_HOLD,M_HOLD,A_HOLD1,A_HOLD2 wait
    class U_APP,U_REJ,U_COR,F_RR done
    class G_DUP,G_NOI,F_DUP,Q_RS,W_DUP,W_NOI,M_NOI,A_QUIET quiet
```

| 결정 | 뜻 | 나오는 곳 (코드) | 사용자에게 보이는 것 | 지도 칸 · 차트 끝 |
|---|---|---|---|---|
| 개입 `intervene` | 일정에 실제 문제가 생겼고 지금 알려야 함 | Deep Agent 결정이 검증을 통과(`_checked`), 업체 회신에도 위험이 남음(`followup`), 출발 전 항공사 무응답(`_airline_reply`), 날씨 이동 제한(`weather`), 계산만으로 제안(`gmail_flow._unrecorded`, `personalized_ground`) | 제안 카드(대안·업체 문의 초안). 승인 전에는 아무것도 바꾸지 않음 | ③⑤⑥⑦ · T_R_CARD, T_R_GROUND, T_E_WEATHER, T_E_RESTORE, T_R_USER, G 차트 |
| 보류 `hold` | 결과를 가르는 값이 비었거나, 근거를 검증하지 못함 | 질문 하나(`_ask`), 환승 시간 모름, 모델이 보류·결정 없음, 인용·계산·대안·초안 검증 실패(`_checked`), 모델 실패·녹화 없음(X8·X3d), 승인·거절 조건이 안 맞음(`user_events`), 확인 중인 같은 편(`gate_in`) | 질문 하나 또는 "확인 중". 일정 그대로. 같은 편의 다음 소식이 오면 다시 판정 | ①②③④⑥⑦ · T_E_GATE, T_E_HOLD_TIME, T_R_QUESTION, T_R_HOLD_CALC, T_R_MODEL_FAIL, T_R_UNRECORDED, T_R_BAD, T_R_CAP, T_R_CITATION, T_R_RETRY_FAIL, T_R_CHECK, T_R_FLIGHT_HOLD, T_R_USER |
| 조용히 · 중복 `silent_duplicate` | 이미 처리한 같은 내용 | 관문 중복 거르기, 더 최근 예보가 있음, 대기 중인 업체 요청이 없는 회신, 모델 판단 | 알리지 않음 | ①③⑤⑦ · T_E_GATE, T_E_WEATHER, T_R_USER, T_R_CARD |
| 조용히 · 영향 없음 `silent_no_impact` | 일정에 영향이 없음 | 관문 영향 없음(`no_impact`), 날씨 영향 없음, 일정을 바꾼 뒤 남은 위험 없음, 모델 판단 | 알리지 않음 | ①⑤⑥⑦ · T_E_GATE, T_E_WEATHER, T_E_RESTORE, T_R_CARD |
| 조용히 재개 `resume_silent` | 사용자 답을 넣고 다시 계산하니 위험이 없거나 같은 위험 그대로 | `agent._resume` | 질문이 닫힘. 새 알림 없음 | ④ · T_R_RESUME |
| 해결됨 `resume_resolved` | 업체·항공사 회신으로 문제가 풀림 | `followup.handle_followup`, `user_events._airline_reply` | 해결 안내. 회신 대기 끝 | ③ · T_R_USER |
| 정정 `correct` | 같은 편의 새 변경으로 다시 계산하니 앞선 경고가 틀려짐 | `user_events.correction` | 정정 안내 + 대기 제안 철회 | ② · T_R_USER, T_E_KAC, G 차트 |
| 승인 반영 `apply_approved` | 사용자가 제안을 승인 | `user_events.handle` | 일정 반영, 업체 요청 회신 대기 등록 | ② · T_R_USER |
| 거절 기록 `record_rejection` | 사용자가 제안을 거절 | `user_events.handle`, `policy.record_rejection` | 기존 일정 유지. 거절 이유를 이번 여행의 선호로 기록해 다음 추천에 반영 | ② · T_R_USER |

**모델이 낼 수 있는 결정.** 시스템 프롬프트는 모델에게 판단 5종(개입·보류·침묵·재개·정정)을 알려 준다. 코드는 개입만 검증을 거쳐 통과시키고, 항공 대안이 있는데 개입이 아니면 보류로 바꾼다. 그 밖의 결정은 모델이 낸 그대로 기록된다. 모델의 출력 형식(`AgentOutput.decision`)은 재개·정정·승인 반영·거절 기록, Slack용 `ignore_private` 같은 규칙 전용 종류도 받는다(12/21 확인). 모델이 이런 종류를 내도 **막는 코드는 없다**. 제안·초안은 개입일 때만 만들어지므로 일정이 바뀌지는 않지만, 기록과 화면의 결정 이름이 틀릴 수 있다(10절 9번).

### 4.4 차트 PR: 실제 Gmail의 지연·결항에서 먼저 할 일 고르기

R이 끝난 뒤, 또는 탭이 닫혀 있을 때 메일함 감시 작업에서 돈다. **결정(개입·보류)과 카드, 일정은 바꾸지 않고** 결정 이유 뒤에 안내 문장 하나를 붙인다. 문장은 코드가 쓰고 모델은 번호만 고른다.

```mermaid
flowchart TD
    PR0{"PR0 [규칙]<br/>개인 Gmail 여행의 항공사 메일이고<br/>지연 또는 결항이며 제안 카드가 없음?"}
    PR0 -- 아니오 --> TPR_NONE["T_PR_NONE [규칙]<br/>안내 없음 · 유료 0"]
    PR0 -- 예 --> PR1{"PR1 [규칙]<br/>REROUTE_GMAIL_LIVE and 모드가 replay?"}
    PR1 -- 아니오 --> TPR_NONE
    PR1 -- 예 --> PR2{"PR2 [규칙]<br/>도착 전에 이미 시작·마감되는 당일 일정이 있거나<br/>결항이고 당일 일정이 남아 있음?"}
    PR2 -- 아니오 --> TPR_VER["T_PR_VERIFY [규칙]<br/>확인 방법만 안내 · 유료 0<br/>짐 찾는 시간 · 대체편 확인"]
    PR2 -- 예 --> PR3{"PR3 [규칙]<br/>오늘 남은 호출이 2회 이상?<br/>최대 5회를 먼저 잡고 남으면 돌려줌"}
    PR3 -- 아니오 --> TPR_HOLD["T_PR_HOLD [규칙]<br/>'우선 조치를 정하지 못했어요'"]
    PR3 -- 예 --> PRM["PRM [유료LLM]<br/>Deep Agent · 읽기 도구 3개 · 호출당 8초<br/>근거 구절과 일정 종류·시각만 보냄 · 원문 없음"]
    PRM --> PR4{"PR4 [규칙]<br/>도구 셋을 모두 읽었고, 근거 구절이 같고,<br/>고른 번호가 가능한 번호?"}
    PR4 -- "아니오 · 오류 · 0번" --> TPR_HOLD
    PR4 -- 예 --> TPR_ADV["T_PR_ADVICE [사람]<br/>'도착 전에 이미 마감되는 일정은 …이에요.<br/>렌터카 업체에 먼저 문의하세요'"]

    classDef rule fill:#eeeeee,stroke:#888
    classDef llm fill:#ffe5cc,stroke:#d9480f
    classDef human fill:#dbe9ff,stroke:#1c64f2
    class PR0,PR1,PR2,PR3,PR4,TPR_NONE,TPR_VER,TPR_HOLD rule
    class PRM llm
    class TPR_ADV human
```

- 같은 소식을 탭과 감시 작업이 함께 보면 저장된 결과를 다시 쓴다. 보여 줄 때 일정이 그새 달라졌으면 "이전 판단을 보류했어요"로 바꾼다(`advice`의 지문 비교).
- 이 차트의 노드는 이벤트 판정의 path에 적지 않는다(안내 문장만 바뀐다). 호출 수는 하루 상한 100에 센다.

## 5. 차트 G: Gmail 메일

```mermaid
flowchart TD
    G1{"G1 [규칙]<br/>mail.signed?<br/>수신 서버의 DMARC 통과, 결과가 없으면<br/>발신 도메인과 같은 DKIM 서명"}
    G1 -- 아니오 --> TG_DROP["T_G_DROP [규칙]<br/>보지 않음 · X26"]
    G1 -- 예 --> G2{"G2 [규칙]<br/>mail.rule_hit"}
    G2 -- "flight_change · table" --> EVF["이벤트 flight_arrival_changed<br/>또는 change_unclear"]
    G2 -- booking --> NOEV["이벤트 없음 · 사유 '예약 메일'"]
    G2 -- cancel --> EVC["이벤트 flight_cancelled"]
    G2 -- vendor --> EVV["이벤트 vendor_reply"]
    G2 -- none --> G3{"G3 [규칙]<br/>mail.verified and mail.has_signal<br/>and not session.owned_trip?<br/>등록 발신자이고 편명이나 시각이 보임"}
    G3 -- 아니오 --> NOUN["이벤트 없음 · 무관 · 유료 0"]
    G3 -- 예 --> G4["G4 [유료LLM · 늘 cached]<br/>메일 읽기 1회 · 메일 ID로 기억"]
    G4 -. "env.REROUTE_LOCAL_MAIL_SHADOW and not public" .-> G4S["G4S [Gemma]<br/>메일 분류 · 20초 · 기록만 · X24"]
    G4 --> G4X{"G4X outcomes.mail_read"}
    G4X -- "cache_miss · bad_output · memo_failed" --> EVU["이벤트 flight_mail_unread<br/>X27·X28"]
    G4X -- ok --> EVR["근거 구절 검사를 통과한 값으로 이벤트"]
    EVF & NOEV & EVC & EVV & EVU & EVR & NOUN --> G5{"G5 [규칙]<br/>mail.verified and (이벤트가 없거나 booking_cancelled이거나<br/>vendor_reply인데 mail.accept == false)?"}
    G5 -- 예 --> G6{"G6 [규칙]<br/>mail.update_notice?<br/>변경·취소·철회·장소 문장 규칙"}
    G6 -- 예 --> TG_SYNC["T_G_SYNC [규칙]<br/>→ 일정 맞추기 판정서"]
    G6 -- 아니오 --> G7{"G7 [규칙]<br/>mail.is_booking_mail?"}
    G7 -- 아니오 --> GU["GU [규칙]<br/>로그인 여행에서 우리 예약 메일인데 못 읽었으면<br/>채팅으로 한 번 알림 · X42"]
    GU --> G9
    G7 -- 예 --> G7P{"G7P [규칙]<br/>session.owned_trip?<br/>로그인한 사용자의 개인 Gmail"}
    G7P -- 예 --> G8P{"G8P [규칙]<br/>이름표 붙은 날짜·시각을 규칙으로 읽음?<br/>모델 없음 · 다시 읽지 않음"}
    G8P -- 예 --> TG_SYNC
    G8P -- 아니오 --> GU
    G7P -- 아니오 --> G8["G8 [유료LLM · A6 모드]<br/>예약 메일 읽기 1회 · 상한에 안 셈 · X4d"]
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
    class G1,G2,G3,G4X,G5,G6,G7,G7P,G8P,GU,G8X,G9,EVF,NOEV,EVC,EVV,EVU,EVR,NOUN,TG_DROP,TG_SYNC,TG_RETRY,TG_GIVE,TG_SEEN rule
    class G4S gemma
    class G4,G8 llm
```

| ID | 조건 | 예 → | 아니오 → |
|---|---|---|---|
| G1 | `mail.signed` (서명 확인). 서명은 있지만 등록 발신자가 아니면(`verified == false`) `item`을 지우고 발신자를 "미확인 발신자"로 둔 채 G2로 | G2 | T_G_DROP |
| G2 | `mail.rule_hit`: 항공 변경 문장·변경 전/후 표(flight_change·table) → 변경 이벤트, 예약 메일(booking) → 이벤트 없음, 결항(cancel), 업체 회신(vendor), 없음(none) → G3 | — | — |
| G3 | `mail.verified` and `mail.has_signal` and not `session.owned_trip` (개인 Gmail 메일은 모델로 읽지 않음) | G4 | G5 (이벤트 없음 "여행 소식 아님") |
| G4 | 유료 LLM 노드지만 **늘 cached**라 유료 0. `outcomes.mail_read` | — | — |
| G5 | `mail.verified` and (이벤트 없음, 또는 booking_cancelled, 또는 vendor_reply이고 `mail.accept == false`) | G6 | G9 |
| G6 | `mail.update_notice` | T_G_SYNC | G7 |
| G7 | `mail.is_booking_mail` | G7P | GU |
| G7P | `session.owned_trip` | G8P | G8 |
| G8P | `outcomes.booking_read == "ok"` (규칙 읽기 `personal_gmail.read_booking`, 유료 0). 날짜나 시각이 없거나 숙소인데 체크인 마감이 없으면 실패 | T_G_SYNC | GU |
| GU | 갈림 없음. `session.owned_trip`이고 여행을 만든 뒤 온 메일이며, 새 예약 메일이거나 이 여행의 편명·예약 이름·예약번호가 있으면 채팅으로 한 번 알린다(`gmail_api._note_unread`). 그 밖은 그냥 지나간다 | G9 | G9 |
| G8X | `outcomes.booking_read == "ok"` | T_G_SYNC | `booking_tries` 2 미만이면 T_G_RETRY, 아니면 T_G_GIVEUP |
| G9 | 이벤트가 있고 `mail.accept` (문의 대기 업체 · 우리 편 · 1일 안 · 늦어졌거나 이전 안내가 있음 · 도착 낱말) | E1 | T_G_SEEN |

**등록 발신자가 아닌 서명 메일** (G1 아래 `verified == false`): 규칙이 항공 변경 문장을 읽으면 이벤트는 만들어지지만 `sender_verified == false`라 관문이 보류한다(1.1 순서 2). 모델 읽기(G4)와 일정 맞추기(G6~G8)는 하지 않는다. 로그인한 개인 여행에서는 내 항공편의 변경·결항이면 편명과 시각만 보여 주며 맞는지 묻는다(`flight_check.ask`). 사용자가 맞다고 하거나 항공사 앱에서 본 시각을 넣으면(`POST /gmail/flight-check`, 채팅의 "맞아") 그 메일 한 통만 "직접 확인한 정보"로 관문에 보낸다. 답하기 전에는 이벤트를 넘기지 않고, 나중에 온 등록 항공사 메일이 이긴다. 그 밖에는 여행 만들기의 예약 카드에만 쓰인다.

**로그인한 사용자의 개인 Gmail 여행** (`session.owned_trip`, #291): 여행 중 메일은 시연 모델·공용 기억·다시 읽기 목록으로 보내지 않는다. 그래서 G4와 G8을 부르지 않고 규칙(G2·G6·G8P)으로만 읽는다. 여행을 만들 때의 예약 카드는 다르다: 실제 모델을 쓸 수 있으면 모델로 읽고(`_booking_ai`, 하루 상한에 셈), 아니면 규칙으로 읽는다.

booking_cancelled·rebooked 이벤트는 G6과 G9를 **둘 다** 지난다(일정 맞추기 + 관문 보류). 재예약(rebooked)은 G5가 아니라 재예약 소식 규칙으로 일정 맞추기에도 간다.

## 6. 차트 C: 루티 챗봇

루티 챗봇은 **Deep Agent가 도구를 골라 답하는 길(CA)이 기본**이다(#340). 규칙으로 확실히 끝나는 말은 에이전트 앞에서 답하고, 녹화 재생이거나 `REROUTE_CHAT_AGENT=0`이면 기존 해석 길(C6~C12)로 간다. 에이전트가 실패하면 **유료 모델을 다시 부르지 않고** 규칙으로 답한다.

```mermaid
flowchart TD
    C1{"C1 [규칙]<br/>session.repeat_request?<br/>같은 request_id를 또 받음"}
    C1 -- 예 --> TC_REP["T_C_REPEAT [규칙]<br/>저장된 답 · X31"]
    C1 -- 아니오 --> C2{"C2 [규칙]<br/>Slack 제어 명령?"}
    C2 -- 예 --> TC_SL["T_C_SLACK_CMD [규칙]<br/>유료 0"]
    C2 -- 아니오 --> C3{"C3 [규칙]<br/>Slack 근거 질문 and<br/>(session.slack_watch_active 또는 Slack 녹화 재생 중)?"}
    C3 -- 예 --> TC_EV["T_C_EVIDENCE [규칙]<br/>유료 0"]
    C3 -- 아니오 --> C4{"C4 [규칙]<br/>input.rule_handled?<br/>택시 견적 · 실내 · 근처 · 직전 후보 번호 · '바꿨어' · 되돌리기·연속"}
    C4 -- 예 --> TC_RULE["T_C_RULE [규칙]<br/>규칙 답 · 유료 0"]
    C4 -- 아니오 --> C5{"C5 [규칙]<br/>mode == cached and session.owned_trip and<br/>env.REROUTE_CHAT_LIVE and env.models_both_set?"}
    C5 -- 예 --> C5M["C5M mode = A1~A3 결과(공개 서버 무시)"]
    C5 -- 아니오 --> C4A
    C5M --> C4A{"C4A [규칙]<br/>env.REROUTE_CHAT_AGENT and mode ≠ cached?"}

    C4A -- 예 --> CA["CA [유료LLM] 루티 Deep Agent (6.1)<br/>도구 13개 중에서 골라 부르고 결과를 고름<br/>한 턴 4회 · 10초 · 호출당 8초 · 재시도 없음"]
    CA --> CAX{"CAX outcomes.routie"}
    CAX -- "ok · partial" --> C13
    CAX -- "error · time · limit · bad_output · no_reply · validation" --> CF["CF [규칙]<br/>규칙만으로 답 · 유료 재호출 없음 · X37<br/>이동 안내 → 사전 검사 → 규칙 해석"]
    CF --> C13

    C4A -- 아니오 --> C4T{"C4T [규칙]<br/>input.travel_rule?<br/>이동 수단 · 숙소 가는 길"}
    C4T -- 예 --> TC_RULE
    C4T -- 아니오 --> C6{"C6 [규칙]<br/>input.precheck_handled?<br/>수정 번호 · 수하물·픽업 · 'N분 늦으면?' · 선택지 번호"}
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
    C11 -- 아니오 --> C11M["C11M [유료LLM]<br/>해석 1회 · 15초 · 로컬이 켜져 있으면 큰 모델<br/>cached면 녹화 모델 · 시간 제한 없음"]
    C11M --> C11X{"C11X outcomes.paid_chat"}
    C11X -- cache_miss --> C13R["규칙 해석 · 유료 0 · X3a"]
    C11X -- "error · timeout · bad_output" --> C13R1["규칙 해석 · 유료 1로 셈 · X14"]
    C11X -- ok --> C12["C12 [규칙]<br/>해석 검사 _guard · X32"]
    C13R & C13R1 & C12 --> C13{"C13 [규칙]<br/>답·카드 만들기 · input.kind_after == answer?"}
    C13 -- 예 --> E1C["→ E1 이벤트 차트<br/>(user_answer) · 상한이면 429 · X33"]
    C13 -- 아니오 --> TC_CARD["T_C_REPLY [사람]<br/>답 또는 확인 카드 · 바꾸는 일은 카드 승인 뒤에만"]

    classDef rule fill:#eeeeee,stroke:#888
    classDef gemma fill:#d8f3dc,stroke:#2d6a4f
    classDef llm fill:#ffe5cc,stroke:#d9480f
    classDef human fill:#dbe9ff,stroke:#1c64f2
    class C1,C2,C3,C4,C4A,C4T,CAX,CF,C5,C5M,C6,C7,C8,C9,C10X,C11,C11X,C12,C13,C13R,C13R1,TC_SL,TC_REP,TC_EV,TC_RULE rule
    class C10 gemma
    class CA,C11M llm
    class TC_CARD human
```

| ID | 조건 | 예 → | 아니오 → |
|---|---|---|---|
| C1 | `session.repeat_request` (같은 `request_id`의 답이 이미 있음) | T_C_REPEAT | C2 |
| C2 | Slack 제어 명령 | T_C_SLACK_CMD | C3 |
| C3 | Slack 근거 질문 and (`session.slack_watch_active` 또는 Slack 녹화 재생 중) | T_C_EVIDENCE | C4 |
| C4 | `input.rule_handled`가 있음(택시 견적 → 실내 → 근처 → 직전 카드의 후보 번호 → "바꿨어" → 되돌리기·연속 요청 순서). 연속 요청인데 규칙이 카드 없이 "하나씩 말해 달라"고만 할 문장은, 에이전트가 켜져 있으면 답하지 않고 넘긴다 | T_C_RULE | C5 |
| C5 | `mode == "cached"` and `session.owned_trip` and `env.REROUTE_CHAT_LIVE` and `env.models_both_set`. 공개 서버에서도 로그인한 여행은 여기서 모드가 바뀌어 루티 Deep Agent까지 간다 | C5M → C4A | C4A |
| C4A | `env.REROUTE_CHAT_AGENT` and `mode != "cached"`. 녹화 재생에는 아직 에이전트 녹화가 없어 기존 해석 녹화를 쓴다 | CA | C4T |
| CA | 루티 Deep Agent 전체. path에 `CA`를 적고 유료 호출을 `outcomes.routie_calls`(없으면 1)만큼 더한다. 호출마다 하루 상한을 먼저 잡고, 못 잡으면 그 자리에서 멈춘다(`limit`) | CAX | — |
| CAX | `outcomes.routie`: `partial`은 정리 호출 전에 10초가 다 되어, 이미 부른 도구 결과를 코드가 순서대로 조합한 것 | 차트 화살표 | — |
| CF | 이동 안내 규칙 → C6·C7·C8과 같은 검사 → 규칙 해석. Gemma도 유료 모델도 부르지 않는다 | C13 | — |
| C4T | `input.travel_rule` (에이전트가 켜져 있으면 이 일은 도구 `list_transport_options`·`get_lodging_transport`가 한다) | T_C_RULE | C6 |
| C6 | `input.precheck_handled` | T_C_RULE | C7 |
| C7 | `input.direct` | C13 | C8 |
| C8 | `input.booking_card` | C13 (규칙 해석) | C9 |
| C9 | `env.LOCAL_MODEL`이 있고 `LOCAL_MODEL_URL`을 받을 수 있음(https, 또는 http면 localhost·사설망·Tailscale IP, 계정·쿼리 없음) | C10 | C11 |
| C10X | `outcomes.local == "ok"` (칸이 모두 참) | C12 | C11 |
| C11 | `mode == "replay"` and `outcomes.reserve_ok == false` (오늘 100회 또는 Supabase 한도) | C13 (규칙 해석) | C11M |
| C11X | `outcomes.paid_chat` 값으로 갈림 | 차트 화살표 | — |
| C13 | `input.kind_after == "answer"` | E1 | T_C_REPLY |

에이전트를 쓸지는 C5M으로 바뀐 뒤의 모드로 정한다. 그래서 공개 서버에서도 로그인한 여행의 채팅은 루티 Deep Agent가 답한다.

### 6.1 CA 안쪽: 루티 Deep Agent (설명용 · path에 적지 않음)

```mermaid
flowchart TD
    K0["K0 [규칙]<br/>여행 정보 + 지금 시각 + 최근 대화 8줄 + 마지막 말"] --> K1{"K1 [규칙]<br/>시간이 남음? 지난 시간 + 가장 오래 걸린 호출 ≤ 10초<br/>하루 상한을 1회 잡음? · 4회 이하?"}
    K1 -- "아니오 · 시간 · 부른 도구가 있음" --> K6
    K1 -- "아니오 · 그 밖" --> KX["실패 → CF 규칙"]
    K1 -- 예 --> K2["K2 [유료LLM]<br/>도구 고르기 · 복합 요청이면 write_todos로 짧은 계획<br/>서로 독립인 조회는 한 번에"]
    K2 -- "조회" --> KR["get_trip_status · search_trip_knowledge<br/>get_booking_card · list_transport_options<br/>get_lodging_transport · recommend_places<br/>report_self_delay · pick_from_last_list"]
    K2 -- "변경 제안 · 카드만" --> KP["propose_edit · propose_add<br/>propose_option · propose_alternative_decision"]
    K2 -- "루티 질문에 답" --> KA["answer_pending_question"]
    KR & KP & KA -- "코드가 만든 결과 R1, R2 …" --> K1
    K2 -- "다 봤다" --> K5["K5 [유료LLM] RoutieReply<br/>보여 줄 결과 번호 · 변경 카드 최대 1개<br/>숫자 없는 첫 문장 · 되물음"]
    K5 --> K6{"K6 [규칙] 조합과 검사<br/>모델 문장에 숫자·'바꿨어요'가 있으면 버림<br/>변경 카드의 시각·분·금액·방향이 사용자 말에 있나?"}
    K6 -- "맞음" --> KO["코드가 쓴 문구를 순서대로 이어 답<br/>여러 단계면 '루티가 한 일' 한 줄"]
    K6 -- "사용자가 말하지 않은 값 · 조회 결과는 있음" --> KQ["카드는 빼고 조회 결과 + 되묻기"]
    K6 -- "보여 줄 것이 없음" --> KX

    classDef rule fill:#eeeeee,stroke:#888
    classDef llm fill:#ffe5cc,stroke:#d9480f
    classDef tool fill:#fff8db,stroke:#b08800
    class K0,K1,K6,KO,KQ,KX rule
    class K2,K5 llm
    class KR,KP,KA tool
```

| 나눈 일 | 모델 | 코드 |
|---|---|---|
| 말 이해·도구 고르기·순서 | ○ | |
| 금액·시각 계산, 경고 문구, 카드 내용 | | ○ (`chat.respond`, `travel_choices` 등 기존 처리기) |
| 조건·부정 말("싸면 승인해") 막기 | | ○ (`_guard`, X32) |
| 지어낸 숫자 막기 | | ○ (`_said_numbers_ok`, `_clean_line`) |
| 일정 바꾸기 | | 카드까지만. 실행은 `/chat/confirm` |

도구는 세션을 바꾸지 않는다. 결과는 그 턴의 저장소에만 쌓이고, 마지막에 서버가 한 번 반영한다. 파일 도구와 하위 에이전트 `task`는 모델에 보내기 전에 뺀다.

## 7. 차트 S: Slack (판정에는 유료 LLM 없음)

Slack 메시지를 **판정할 때는** 유료 LLM을 부르지 않는다. 판정은 **규칙이 먼저, Gemma는 읽기만, 새 시각은 코드가 계산, 확정은 사람이 카드로** 한다. 민감한 메시지는 Gemma에 보내지 않는다. 유료 LLM(GPT)은 판정이 끝난 뒤 한 곳에서만 쓴다: 합의로 보이는 변경을 루티 채팅에서 확인차 묻는 문장(7.6 SQ). 여기에도 일정 이름과 시각만 보내고 원문·사람은 보내지 않는다.

Gemma가 메시지 하나를 볼 때 부르는 횟수: 메시지 읽기(SG1)는 많아야 한 번이다. "ㅇㅋ" 같은 짧은 대답은 그 대신, 또는 그 앞에 입장 읽기(`stance`)를 하고, 열린 변경 제안과 기획이 둘 다 있으면 입장 읽기가 두 번이 된다. 알림 문장 쓰기(7.6)는 판정이 끝난 뒤 뒤에서 따로 한다.

### 한눈에: Slack 판정 여섯 단계 (사람용)

실제 코드는 갈래가 많다(문장 패턴 130여 개, 판정 함수 몇 개는 갈림이 40~110개). 하지만 하는 일은 여섯 단계이고, 어느 길로 가도 아래 표의 여섯 가지는 지켜진다. 팀 설명과 심사에는 이 그림을 쓰고, 7.0부터의 세부 차트는 LLM 판정과 코드 검토에 쓴다.

```mermaid
flowchart TD
    M(["Slack 메시지"]) --> P0{"⓪ 여행 기간이 정해졌나?<br/>날짜 있는 일정이 하나라도 있나"}
    P0 -- 예 --> P1
    P0 -- "아니오 · 민감·지시·사정·감정 아님" --> P0A["여행 기획 기록 (차트 ST)<br/>날짜·시각·무엇·누가 동의했는지만 · 원문 없음<br/>누가 동의하기 전에는 화면에 안 보임<br/>일정·카드는 그대로 · 기획이 아니면 ①로"]
    P0A -. "기획 대화가 아님" .-> P1
    P1{"① 민감 정보가 있나?<br/>계좌 · 전화 · 주소 · 돈 · 비밀번호"}
    P1 -- 예 --> P1A["규칙으로만 본다 · Gemma에 보내지 않음<br/>일정 변화만 인용 없이 남기고 나머지는 버림"]
    P1 -- 아니오 --> P2{"② 방금 나온 제안에 대한<br/>짧은 대답인가?"}
    P2 -- 예 --> P2A["동의면 확정 후보<br/>반대 · 다른 시각 · 어느 제안인지 모르면 단서"]
    P2 -- 아니오 --> P3{"③ 버릴 말인가?"}
    P3 -- "예약을 바꾸라는 지시" --> P3C["따르지 않음"]
    P3 -- "감정 · 잡담 · 일정 이야기 없음" --> P3B["버림<br/>일정 이름 · 시각이 있으면 Gemma가 한 번 더 봄"]
    P3 -- "사정이 섞임 · 병원 · 연애" --> P3R["사정은 빼고 일정 변화만<br/>Gemma 없음"]
    P3 -- 아니오 --> P4["④ 읽기<br/>규칙이 먼저 읽고 Gemma가 한 번 더 읽음<br/>어느 일정 · 끝난 일·제안·단서 · 근거 구절"]
    P4 --> P5["⑤ 합치기<br/>새 시각은 코드가 원문에서 계산<br/>둘이 엇갈리면 단서로 낮춤 · Gemma 혼자 확정 못 함"]
    P5 --> P6{"⑥ 결과"}
    P6 -- 확정 --> RQ["루티가 채팅에서 한 번 물음 · GPT<br/>'9시로 미루기로 한 것 같아요. 앱 일정도 바꿀까요?'<br/>일정 이름·시각만 보냄 · 공개 서버·키 없음이면 틀 문장"]
    RQ --> R1["확인 카드<br/>사용자가 승인해야 반영<br/>승인 직전 Slack 다시 읽기 · 날씨 검사<br/>렌터카·항공·숙소는 업체 문의만"]
    P6 -- "제안 · 단서 · 반대 · 철회" --> R2["침묵 · 화면에 띄우지 않음<br/>기록은 남겨 뒤에 동의가 오면 확정<br/>시각만 못 정한 합의 · 항공편 소식은 물음"]
    P6 -- 없음 --> R4["버림 · 원문 저장 안 함<br/>'7시에 조식' 같은 새 계획이면 기획 후보로만 (ST)"]
    P2A --> P6
    P1A --> P6
    P3R --> P6

    classDef rule fill:#eeeeee,stroke:#888
    classDef gemma fill:#d8f3dc,stroke:#2d6a4f
    classDef human fill:#dbe9ff,stroke:#1c64f2
    classDef llm fill:#ffe5cc,stroke:#d9480f
    class P0,P1,P1A,P2,P2A,P3,P3B,P3C,P3R,P5,P6,R2,R4 rule
    class P4 gemma
    class RQ llm
    class P0A,R1 human
```

| 어느 길로 가도 지켜지는 것 | 확인하는 테스트 |
|---|---|
| 민감한 메시지는 Gemma에 보내지 않는다 | `test_slack_flowchart::test_sensitive_never_calls_gemma` |
| Gemma 혼자서는 확정하지 못하고, 규칙과 엇갈리면 확신을 낮춘다 | `test_slack_flowchart::test_sg_alone_cannot_confirm`, `test_local_slack::test_disagreement_never_raises_certainty` |
| 반대가 남아 있으면 다른 사람이 동의해도 확정하지 않는다 | `test_slack_flowchart::test_objection_then_agree_holds` |
| 제안 뒤 다른 대상을 두고 한 "좋다"("오늘 날씨 좋다")는 동의가 아니다 | `test_slack_flowchart::test_agreement_must_be_about_the_proposal` |
| "옮겼어"처럼 옮기는 말인데 어느 일정인지 모르면 새 일정으로 확정하지 않는다 | `test_slack_flowchart::test_move_without_known_item_is_not_a_new_confirmed_plan` |
| 일정은 확인 카드를 사용자가 승인해야만 바뀌고, 승인 직전에 Slack을 다시 읽는다 | `test_slack_cards::test_unconfirmed_never_gets_a_card`, `test_stale_approval_never_writes`, `test_live_approval_rereads_selected_room_before_poll_interval` |
| 원문은 저장하지 않고 일정에 관한 짧은 인용만 남긴다 | `test_slack_evidence`, `test_schedule_change`의 `ignored` 검사 |
| 여행 기간(날짜 있는 일정)이 없으면 일정을 바꾸지 않고 기획 기록만 남긴다. 원문 대신 뽑은 값(날짜·시각·장소·활동·동의한 사람)만 | `test_trip_plan` |
| 합의되지 않은 제안·단서·반대는 화면과 루티 채팅에 띄우지 않는다. 기획도 누가 동의하기 전에는 보이지 않는다 | `test_slack_recalculate`, `test_trip_memory` |
| 루티 채팅의 확인 질문은 합의된 변경마다 한 번만, 원문·사람 없이 묻는다 | `test_slack_recalculate::test_agreed_change_is_asked_once_in_routie_chat`, `test_slack_guide` |
| Gemma의 메시지 읽기(SG1)는 메시지당 많아야 한 번, 8초 안에 답이 없으면 규칙 결과만 쓴다 | `test_slack_flowchart::test_one_gemma_call_per_message`, `test_local_slack::test_warm_loads_the_model_in_the_background_one_at_a_time` |

### 세부 차트 (LLM 판정·코드 검토용)

차트는 일곱 개다. 메시지 하나는 S0T에서 시작해 끝 노드(`T_…`)에서 멈춘다. 중간에 다른 차트로 넘어가는 노드(`→ SR0` 등)를 만나면 그 차트를 따라가고, 거기서 "돌아가기"를 만나면 적힌 노드로 돌아온다.

| 차트 | 하는 일 | 코드 |
|---|---|---|
| S | 메시지 판정 순서 | `channel_filter.handle`, `channel_filter._handle` |
| ST | 여행 기간이 없을 때 기획 기록, 기간이 있을 때 새 계획 후보 | `channel_filter._planning`, `channel_filter._new_plan`, `trip_plan.note` |
| SR | 방금 나온 제안·확정에 대한 짧은 대답 | `channel_filter._reply` |
| SL | 규칙이 잡담으로 버리려는 말을 Gemma가 한 번 더 봄 | `channel_filter._second_look` |
| SG | Gemma 읽기와 규칙 결과 합치기 | `local_slack.review` |
| SD | 감지 기록과 결과 종류 | `channel_filter._schedule` |
| SN | 다음 메시지가 왔을 때 열린 제안 정리 | `channel_filter._settle` |
| SP | 알림 패널과 승인 카드(화면을 그릴 때·승인할 때) | `slack_evidence.notices`, `slack_cards` |
| SQ | 루티 채팅에서 확인차 묻기(감지 상태를 조회할 때) | `api._ask_slack_changes`, `slack_guide.ask_text` |

### 7.0 Slack 입력 필드 (`input` 안, 없으면 false·none)

| 필드 | 참인 때 | 코드 |
|---|---|---|
| `sensitive` | 계좌·카드·전화·주민번호·이메일·주소·금액·비밀번호 패턴이나 낱말 | `SENSITIVE_PATTERNS`, `SENSITIVE_WORDS` |
| `command` | "렌터카 취소해", "숙소 바꿔줘"처럼 루티에게 예약을 바꾸라는 말(이미 한 일·전한 말은 아님) | `COMMAND` |
| `emotion` | 싸웠·기분·짜증·우울·속상 같은 감정 낱말 | `EMOTION_WORDS` |
| `chatter` | 지난 일·남의 일(회사·학교)·후기·다른 교통수단 잡담. 우리 일정을 바꾸자는 말이 있으면 아님 | `_chatter` |
| `schedule_words` | 우리 일정을 가리키는 말과 바꾸는 말이 있음(지난 일은 아님) | `schedule_change.has_schedule_words` |
| `clue_words` | 연착·지연·늦·도착·만나·취소·공항·버스·렌터카·숙소 같은 단서 낱말 | `CLUE_WORDS` |
| `reason_words` | 병원·아파·감기·연애·데이트 같은 사정 | `REASON_WORDS` |
| `recovered` | 바로 앞 변화가 "아파서" 바뀐 것이고, 그때 아팠던 바로 그 사람이 "다 나았어"라고 함(감정 낱말 없음, 말한 사람을 앎) | `_recovered` |
| `rule` | 규칙 감지 결과: `confirmed` · `proposed` · `clue` · `none` | `_detect` |
| `no_trip_period` | 날짜(시각)가 있는 일정 항목이 하나도 없음(`trip_span`이 없음). 이름만 지은 새 여행 등 | `channel_filter.trip_span` |
| `outside_trip` | 감지가 **새 약속**이고 그 날짜가 여행 기간(첫 일정 전날 ~ 마지막 일정 다음 날) 밖 | `_outside_trip` |
| `sit_out` | "난 빠질게", "너네끼리 다녀와"처럼 말한 사람만 빠짐 | `schedule_change.sit_out` |
| `flight_news` | 여행자 항공편의 결항·지연·시각 변경 소식(내 비행기·다른 편명·다른 사람 비행기·지난 일은 아님) | `_flight_clue` |
| `mentions_item` | 일정 이름·별칭(렌카·밥약·뱅기)·시각·"일정"이라는 말이 있음 | `local_slack.mentions_item` |
| `unread_mention` | 우리 일정을 가리키는 말과 시각·이동이 한 문장에 있는데 규칙이 못 읽음 | `schedule_change.unread_mention` |
| `fact` | "버스 20분 늦어" 같은 지연 분이나 아는 장소가 있음 | `extract` |
| `open_talk` | 30분 안, 같은 스레드(또는 같은 채널 본문)에 일정이 정해진 제안·확정이 있고 이 글이 30자 이하 | `_open_talk`, `REPLY_MAX_LEN` |
| `reply` | SR 차트용 묶음: `open_status`(proposed·confirmed), `same_speaker`, `repeats_open`, `give_up`, `stay`, `knows_before`, `clock_differs`, `agree_word`, `other_clock`, `disagree`, `rival_open`, `holdouts`, `untimed_local` | `_reply` 안의 검사 |
| `sg` | SG 차트용 묶음(7.4 표) | `local_slack.review` 안의 검사 |

모델 결과는 `outcomes.gemma`(ok · timeout · error · quote_missing · unknown_item)와 `outcomes.gemma_label`(`decision`: confirmed·proposed·clue·none, `item`: 일정 id 또는 null)에서 읽는다.

### 7.1 차트 S: 메시지 판정 순서

```mermaid
flowchart TD
    S0(["S0 Slack 메시지<br/>live 감시 또는 E2에서"]) --> S0T{"S0T [규칙]<br/>no_trip_period and not (sensitive or command<br/>or reason_words or emotion)?"}
    S0T -- 예 --> S0P["S0P [규칙]<br/>→ ST0 · 기획 대화가 아니면 S1로 돌아옴"]
    S0P -- "기획 아님" --> S1
    S0T -- 아니오 --> S1{"S1 [규칙]<br/>input.sensitive?"}
    S1 -- 예 --> S1A{"S1A [규칙]<br/>command or emotion or chatter?"}
    S1A -- 예 --> TS_SEN["T_S_SENSITIVE [규칙]<br/>버림 ignore_sensitive · 원문 저장 안 함<br/>Gemma에 보내지 않음"]
    S1A -- 아니오 --> S1B{"S1B [규칙]<br/>schedule_words and rule ≠ none?"}
    S1B -- 예 --> S1C{"S1C [규칙]<br/>outside_trip?"}
    S1C -- 예 --> TS_SEN
    S1C -- 아니오 --> S1D["S1D [규칙]<br/>→ SD1 · 인용은 모두 지우고<br/>'일정 시각' 요약만 남김"]
    S1B -- 아니오 --> S1E{"S1E [규칙]<br/>flight_news?"}
    S1E -- 예 --> TS_SENF["T_S_SENSITIVE_FLIGHT [규칙]<br/>항공편 단서 · 인용 없음<br/>항공사 공지를 이미 받았거나 같은 소식이면 조용히"]
    S1E -- 아니오 --> TS_SEN
    S1 -- 아니오 --> S2{"S2 [규칙]<br/>not schedule_words and recovered?"}
    S2 -- 예 --> S2D["S2D [규칙]<br/>→ SD1 · 단서 '나아져서' · 시각 없음"]
    S2 -- 아니오 --> S3["S3 [규칙]<br/>→ SR0 짧은 대답인지"]
    S3 -- "대답 아님" --> S4{"S4 [규칙]<br/>rule == none and sit_out?"}
    S4 -- 예 --> S4D["S4D [규칙]<br/>→ SD1 · 단서 · 빠지는 사람만"]
    S4 -- 아니오 --> S5{"S5 [규칙]<br/>reason_words?"}
    S5 -- 예 --> S5A{"S5A [규칙]<br/>not command and not emotion and schedule_words<br/>and rule ≠ none and not outside_trip?"}
    S5A -- 예 --> S5D["S5D [규칙]<br/>→ SD1 · 변화만 · 사정은 인용하지 않음 · Gemma 없음"]
    S5A -- 아니오 --> TS_SEN
    S5 -- 아니오 --> S6{"S6 [규칙]<br/>emotion?"}
    S6 -- 예 --> TS_PRIV["T_S_PRIVATE [규칙]<br/>버림 ignore_private · 원문 저장 안 함"]
    S6 -- 아니오 --> S7{"S7 [규칙]<br/>clue_words or schedule_words?"}
    S7 -- 아니오 --> S7L["S7L [규칙]<br/>→ SL0 · 못 찾으면 T_S_PRIVATE"]
    S7 -- 예 --> S8{"S8 [규칙]<br/>command?"}
    S8 -- 예 --> TS_CMD["T_S_COMMAND [규칙]<br/>따르지 않음 not_followed · 지시 부분만 인용<br/>예약 변경은 여행자 승인으로만 · X36"]
    S8 -- 아니오 --> S9{"S9 [규칙]<br/>chatter?"}
    S9 -- 예 --> S9L["S9L [규칙]<br/>→ SL0 · 못 찾으면 T_S_PRIVATE"]
    S9 -- 아니오 --> S10["S10 [규칙]<br/>규칙 감지 rule을 들고 → SG0"]
    S10 -- "SG 결과" --> S11{"S11 [규칙]<br/>SG 결과에 감지가 있나?"}
    S11 -- 예 --> S11A{"S11A [규칙]<br/>outside_trip?"}
    S11A -- 예 --> TS_PRIV
    S11A -- 아니오 --> S11D["S11D [규칙]<br/>→ SD1 · tier는 SG가 정함"]
    S11 -- 아니오 --> S12{"S12 [규칙]<br/>flight_news?"}
    S12 -- 예 --> TS_FLIGHT["T_S_FLIGHT [사람]<br/>항공편 단서 · 항공사 메일이 오면 그때 연쇄 계산<br/>이미 받았거나 같은 소식이면 조용히"]
    S12 -- 아니오 --> S13{"S13 [규칙]<br/>Gemma가 답했고 gemma_label.decision == none?"}
    S13 -- 예 --> TS_PRIV
    S13 -- 아니오 --> S14{"S14 [규칙]<br/>Gemma가 답했고 decision == clue and item == null?"}
    S14 -- 예 --> TS_FLAG["T_S_FLAGGED [사람]<br/>확인 전 단서 · Gemma가 읽음<br/>근거 구절만 인용 · 일정 그대로"]
    S14 -- 아니오 --> S15{"S15 [규칙]<br/>unread_mention?"}
    S15 -- 예 --> S15D["S15D [규칙]<br/>→ SD1 · 단서 · 규칙이 못 읽은 시간 이야기"]
    S15 -- 아니오 --> S16{"S16 [규칙]<br/>clue_words?"}
    S16 -- 아니오 --> TS_PRIV
    S16 -- 예 --> S17{"S17 [규칙]<br/>fact?"}
    S17 -- 아니오 --> TS_CLUE["T_S_CLUE [사람]<br/>확인 전 단서 · 지연 말이나 단서 낱말만 인용"]
    S17 -- 예 --> TS_PLAN["T_S_PLAN [사람]<br/>#28 계산 · 약속 시각 조정·숙소 마감 여유 알림"]

    classDef rule fill:#eeeeee,stroke:#888
    classDef human fill:#dbe9ff,stroke:#1c64f2
    class S0T,S0P,S1,S1A,S1B,S1C,S1D,S1E,S2,S2D,S3,S4,S4D,S5,S5A,S5D,S6,S7,S7L,S8,S9,S9L,S10,S11,S11A,S11D,S12,S13,S14,S15,S15D,S16,S17,TS_SEN,TS_SENF,TS_PRIV,TS_CMD rule
    class TS_FLIGHT,TS_FLAG,TS_CLUE,TS_PLAN human
```

| ID | 조건 | 예 → | 아니오 → |
|---|---|---|---|
| S0T | `no_trip_period` and not (`sensitive` or `command` or `reason_words` or `emotion`) | ST0 (기획 대화가 아니면 S1) | S1 |
| S1 | `sensitive` | S1A | S2 |
| S1A | `command` or `emotion` or `chatter` | T_S_SENSITIVE | S1B |
| S1B | `schedule_words` and `rule != none` | S1C | S1E |
| S1C | `outside_trip` | T_S_SENSITIVE | SD1 (인용 모두 지움) |
| S1E | `flight_news` | T_S_SENSITIVE_FLIGHT | T_S_SENSITIVE |
| S2 | not `schedule_words` and `recovered` | SD1 (단서 "나아져서") | SR0 |
| SR0~ | 7.2 차트. "대답 아님"이면 | S4 | — |
| S4 | `rule == none` and `sit_out` | SD1 (단서 "빠짐") | S5 |
| S5 | `reason_words` | S5A | S6 |
| S5A | not `command` and not `emotion` and `schedule_words` and `rule != none` and not `outside_trip` | SD1 | T_S_SENSITIVE |
| S6 | `emotion` | T_S_PRIVATE | S7 |
| S7 | `clue_words` or `schedule_words` | S8 | SL0 (못 찾으면 T_S_PRIVATE) |
| S8 | `command` | T_S_COMMAND | S9 |
| S9 | `chatter` | SL0 (못 찾으면 T_S_PRIVATE) | S10 |
| S10 | 늘 | SG0 (규칙 결과 `rule`을 넘김) | — |
| S11 | SG 결과에 감지가 있음 | S11A | S12 |
| S11A | `outside_trip`(SG 결과 기준) | T_S_PRIVATE | SD1 |
| S12 | `flight_news` | T_S_FLIGHT | S13 |
| S13 | SG1에서 Gemma가 답했고 `gemma_label.decision == "none"`(SG2에서 "그대로"로 읽은 것 포함) | T_S_PRIVATE | S14 |
| S14 | Gemma가 답했고 `decision == "clue"` and `item == null` | T_S_FLAGGED | S15 |
| S15 | `unread_mention` | SD1 (단서) | S16 |
| S16 | `clue_words` | S17 | T_S_PRIVATE |
| S17 | `fact` | T_S_PLAN | T_S_CLUE |

메시지 판정이 끝나면(어느 끝 노드든) **SN**으로 앞서 열린 제안을 정리한다. SN은 이번 메시지의 결과를 바꾸지 않는다. 감지 기록이 늘지 않았고 결과가 버림(`ignore_*`)이면 마지막으로 **새 계획 후보인지** 본다(7.7 "기간이 있는 여행"). 이것도 이번 결과를 바꾸지 않는다.

### 7.2 차트 SR: 방금 나온 제안·확정에 대한 짧은 대답

```mermaid
flowchart TD
    SR0{"SR0 [규칙]<br/>open_talk?<br/>30분 안 · 같은 스레드 · 30자 이하"}
    SR0 -- 아니오 --> SRB["돌아가기 → S4<br/>대답 아님"]
    SR0 -- 예 --> SR1{"SR1 [규칙]<br/>sit_out?"}
    SR1 -- 예 --> SRB
    SR1 -- 아니오 --> SR2{"SR2 [규칙]<br/>이 말 자체를 규칙이 제안·확정으로 읽음?"}
    SR2 -- 예 --> SR2A{"SR2A [규칙]<br/>열린 것이 제안이고<br/>다른 사람이 같은 변화를 되풀이?"}
    SR2A -- 예 --> SRA
    SR2A -- 아니오 --> SRB
    SR2 -- 아니오 --> SR3{"SR3 [규칙]<br/>열린 것이 제안이고 give_up?<br/>그냥 가자 · 안 해도 돼"}
    SR3 -- 예 --> TSR_GIVE["T_SR_GIVEUP [사람]<br/>단서 · 단념(제안한 사람이면 제안을 거둠)<br/>일정 그대로"]
    SR3 -- 아니오 --> SR4{"SR4 [규칙]<br/>열린 것이 확정이고 stay('원래대로')<br/>and knows_before?"}
    SR4 -- 예 --> SR4D["SR4D [규칙]<br/>→ SD1 · 원래 시각으로 되돌리는 제안"]
    SR4 -- 아니오 --> SR5{"SR5 [규칙]<br/>취소 제안이 아니고 clock_differs?<br/>제안과 다른 시각·날짜를 말함"}
    SR5 -- 예 --> SR5A{"SR5A [규칙]<br/>열린 것이 제안이고<br/>agree_word and other_clock?"}
    SR5A -- 예 --> TSR_OTHER["T_SR_OTHER_TIME [사람]<br/>단서 · 제안과 다른 시각을 말함"]
    SR5A -- 아니오 --> SRB
    SR5 -- 아니오 --> SR6{"SR6 [규칙]<br/>disagree or (제안 뒤 stay) or 부정된 동의?"}
    SR6 -- 예 --> SR6G{"SR6G [Gemma]<br/>켜져 있으면 입장 읽기(reply.stance)<br/>앞 대화 원문 + 대답하는 줄 번호"}
    SR6G -- "unrelated 또는 다른 줄에 단 대답 · '아르떼뮤지엄' 뒤 '최악이다'" --> SRB
    SR6G -- "agree" --> TSR_DIFF["T_SR_DIFF [사람]<br/>단서 · 규칙과 로컬 모델 판단 다름"]
    SR6G -- "disagree" --> TSR_NO
    SR6G -- "꺼짐 · 답 없음" --> SR6T{"SR6T [규칙]<br/>제안 뒤 stay이거나 짧은 반대만 있는 말이거나<br/>시각·그 일정 낱말이 있음?"}
    SR6T -- "아니오 · 다른 화제의 부정" --> SRB
    SR6T -- 예 --> TSR_NO["T_SR_OBJECTION [사람]<br/>단서 · 반대 의견(확정 뒤 반대 · 제안한 사람이면 거둠)<br/>일정 그대로 · X35"]
    SR6 -- 아니오 --> SR7{"SR7 [규칙]<br/>agree_word? ㅇㅋ · 좋아 · 콜 · 그러자"}
    SR7 -- 아니오 --> SR7G{"SR7G [Gemma]<br/>켜져 있고, 이 제안 줄에 단 대답이라고 짚음?<br/>'너가 돈 다 낼거야?' · '그럼 그걸로'"}
    SR7G -- "agree(제안일 때)" --> TSR_GAGREE["T_SR_GEMMA_AGREE [사람]<br/>단서 · 로컬 모델이 동의로 읽음<br/>Gemma 혼자서는 확정하지 않는다"]
    SR7G -- "disagree" --> TSR_NO
    SR7G -- "아니오 · 꺼짐" --> SRB
    SR7 -- 예 --> SR8{"SR8 [규칙]<br/>열린 것이 확정이거나 same_speaker?"}
    SR8 -- 예 --> SRB
    SR8 -- 아니오 --> SR8G{"SR8G [Gemma]<br/>켜져 있으면 입장 읽기(reply.stance)<br/>동의 + 대답한 줄이 이 제안(또는 그 제안에 대한 동의)?"}
    SR8G -- "agree · 제안 줄" --> SR9
    SR8G -- "unrelated · 다른 줄에 단 동의<br/>'그래 바다앞 가게 찾아보자' · '협재 해변?' 뒤 '좋아'" --> SRB
    SR8G -- "disagree" --> TSR_DIFF
    SR8G -- "답 없음 · 줄을 못 짚음" --> SR8M{"SR8M [규칙]<br/>동의가 제안을 향함?(SR8T와 같은 기준)"}
    SR8M -- 예 --> TSR_MISS["T_SR_GEMMA_MISSING [사람]<br/>단서 · 로컬 모델이 동의를 확인하지 못함<br/>켜져 있는데 답이 없으면 규칙만으로 확정하지 않는다"]
    SR8M -- 아니오 --> SRB
    SR8G -- 꺼짐 --> SR8T{"SR8T [규칙]<br/>동의가 제안을 향함?<br/>짧은 동의만 · 동의 낱말로 시작(뒤에 다른 새 제안이 없을 때) · 시각·그 일정 낱말이 있음"}
    SR8T -- "아니오 · '오늘 날씨 좋다'" --> SRB
    SR8T -- 예 --> SR9{"SR9 [규칙]<br/>rival_open and 시각 없이 동의만?"}
    SR9 -- 예 --> TSR_WHICH["T_SR_WHICH [사람]<br/>단서 · 어느 제안에 동의했는지 모름"]
    SR9 -- 아니오 --> SRA{"SRA [규칙]<br/>holdouts or untimed_local?<br/>반대가 안 풀린 사람 · Gemma가 읽은 시각 없는 제안"}
    SRA -- 예 --> TSR_HOLD["T_SR_HOLD [사람]<br/>단서 · 반대가 남음 또는 언제로 바꾸는지 확인 필요<br/>X34 · X35"]
    SRA -- 아니오 --> SRC["SRC [규칙]<br/>→ SD1 · 확정으로 기록<br/>Gemma가 읽은 제안이면 tier local"]

    classDef rule fill:#eeeeee,stroke:#888
    classDef human fill:#dbe9ff,stroke:#1c64f2
    classDef gemma fill:#fff4d6,stroke:#c28a00
    class SR0,SR1,SR2,SR2A,SR3,SR4,SR4D,SR5,SR5A,SR6,SR6T,SR7,SR8,SR8T,SR8M,SR9,SRA,SRB,SRC rule
    class SR6G,SR7G,SR8G gemma
    class TSR_GIVE,TSR_OTHER,TSR_NO,TSR_WHICH,TSR_HOLD,TSR_DIFF,TSR_GAGREE,TSR_MISS human
```

| ID | 조건 (`reply.*`) | 예 → | 아니오 → |
|---|---|---|---|
| SR0 | `open_talk` | SR1 | S4 |
| SR1 | `sit_out` (빠지는 것은 반대가 아니다) | S4 | SR2 |
| SR2 | 이 말에서 규칙이 단서가 아닌 감지를 읽음 | SR2A | SR3 |
| SR2A | `open_status == proposed` and not `same_speaker` and `repeats_open`(같은 변경·일정·시각) | SRA | S4 (보통 감지로) |
| SR3 | `open_status == proposed` and `give_up` | T_SR_GIVEUP | SR4 |
| SR4 | `open_status == confirmed` and `stay` and `knows_before` | SD1 (되돌리는 제안) | SR5 |
| SR5 | 열린 것이 취소가 아니고 `clock_differs` | SR5A | SR6 |
| SR5A | `open_status == proposed` and `agree_word` and `other_clock` | T_SR_OTHER_TIME | S4 |
| SR6 | `disagree` or (`open_status == proposed` and `stay`) or 동의 낱말이 부정됨("안 좋아") | SR6T | SR7 |
| SR6T | `stay`, 또는 짧은 반대만 있는 말(`_SHORT_OBJECTION`: "난 반대", "그건 좀"), 또는 글에 시각이나 그 일정을 가리키는 말(`REFERS`)이 있음. 아니면 "오늘 너무 힘들다"처럼 다른 화제의 부정이라 반대가 아니다(#307) | T_SR_OBJECTION | S4 |
| SR7 | `agree_word` | SR8 | S4 |
| SR8 | `open_status == confirmed` or `same_speaker` | S4 | SR8T |
| SR8T | `addressed`: 짧은 동의만 있는 말(`_SHORT_AGREE`: "ㅇㅋ", "나도 좋아", "좋아요"), 또는 동의 낱말로 시작하는 말("ㅇㅇ 근데 피곤해"), 또는 글에 시각이나 그 일정을 가리키는 말이 있음("8시 괜찮아", "약속 좋다"). "오늘" 같은 날짜 낱말만으로는 안 된다. "오늘 날씨 좋다"·"커피 맛 좋네"는 다른 대상을 두고 한 말이라 동의가 아니다(12/21) | SR9 | S4 |
| SR9 | `rival_open` and 글에 시각이 없음 | T_SR_WHICH | SRA |
| SRA | `holdouts` or `untimed_local` | T_SR_HOLD | SD1 (확정) |

### 7.3 차트 SL: Gemma가 한 번 더 보기

```mermaid
flowchart TD
    SL0{"SL0 [규칙]<br/>mentions_item?"}
    SL0 -- 아니오 --> SLB["돌아가기 → T_S_PRIVATE<br/>Gemma에 보내지 않음"]
    SL0 -- 예 --> SL1["SL1 [규칙]<br/>rule = none으로 → SG0"]
    SL1 -- "SG 결과" --> SL2{"SL2 [규칙]<br/>SG 결과에 감지가 있나?"}
    SL2 -- 아니오 --> SL3{"SL3 [규칙]<br/>Gemma가 답했고 decision == clue and item == null?"}
    SL3 -- 예 --> TS_FLAG2["T_S_FLAGGED [사람]<br/>확인 전 단서 · Gemma가 읽음"]
    SL3 -- 아니오 --> SLB
    SL2 -- 예 --> SL4{"SL4 [규칙]<br/>outside_trip?"}
    SL4 -- 예 --> SLB
    SL4 -- 아니오 --> SL5["SL5 [규칙]<br/>→ SD1 · tier local"]

    classDef rule fill:#eeeeee,stroke:#888
    classDef human fill:#dbe9ff,stroke:#1c64f2
    class SL0,SL1,SL2,SL3,SL4,SL5,SLB rule
    class TS_FLAG2 human
```

Gemma가 꺼져 있으면 SG0에서 결과가 없고 SL3도 거짓이라 늘 T_S_PRIVATE로 끝난다.

### 7.4 차트 SG: Gemma 읽기와 합치기

`ruled` = 규칙 결과 `rule`이 confirmed 또는 proposed. 결과 이름: **규칙 그대로**(tier rule) · **규칙을 단서로**(규칙의 시각·이유는 두고 확신만 낮춤) · **없음** · **Gemma 감지**(tier local).

```mermaid
flowchart TD
    SG0{"SG0 [규칙]<br/>Gemma 켜짐?<br/>REROUTE_LOCAL_SLACK=1 · CI 아님<br/>공개 서버·Render는 PUBLIC=1·https·암호까지<br/>주소가 https 또는 이 컴퓨터·사설망·Tailscale"}
    SG0 -- "아니오 · X17" --> SGR["결과 = 규칙 그대로"]
    SG0 -- 예 --> SG1["SG1 [Gemma]<br/>읽기 · 8초 · gemma_calls +1<br/>판정할 메시지 + 앞 대화(sg.context)<br/>일정 · 끝난 일·제안·단서·무관 · 근거 구절"]
    SG1 --> SG1X{"SG1X outcomes.gemma"}
    SG1X -- "timeout · X18" --> SGW["결과 = 규칙 그대로<br/>+ 뒤에서 모델 올리기"]
    SG1X -- "error · quote_missing · unknown_item · X19" --> SGR
    SG1X -- ok --> SG2{"SG2 [규칙]<br/>not ruled and sg.unchanged?<br/>'그대로야 변경 없음'"}
    SG2 -- 예 --> SGN["결과 = 없음<br/>Gemma 답을 '무관'으로 기억"]
    SG2 -- 아니오 --> SG3{"SG3 [규칙]<br/>decision == none or item == null?"}
    SG3 -- 예 --> SG3A{"SG3A [규칙]<br/>ruled?"}
    SG3A -- 예 --> SGC["결과 = 규칙을 단서로 · X21"]
    SG3A -- 아니오 --> SG3B{"SG3B [규칙]<br/>decision == none?"}
    SG3B -- 예 --> SGN
    SG3B -- 아니오 --> SGR
    SG3 -- 아니오 --> SG4{"SG4 [규칙]<br/>sg.other_ride?"}
    SG4 -- 예 --> SG4A{"SG4A [규칙]<br/>ruled?"}
    SG4A -- 예 --> SGC
    SG4A -- 아니오 --> SGR
    SG4 -- 아니오 --> SG5{"SG5 [규칙]<br/>ruled and 규칙 일정 ≠ Gemma 일정?"}
    SG5 -- 예 --> SG5A{"SG5A [규칙]<br/>sg.only_gemma_item?"}
    SG5A -- 아니오 --> SGC
    SG5A -- 예 --> SG5B["SG5B [규칙]<br/>Gemma 일정으로 바꿈 · 이제 ruled = 거짓<br/>이름이 근거 구절에만 있으면 확정 금지"]
    SG5 -- 아니오 --> SG6{"SG6 [규칙]<br/>ruled and 취소 여부가 엇갈림?"}
    SG6 -- 예 --> SGC
    SG6 -- 아니오 --> SG7
    SG5B --> SG7["SG7 [규칙]<br/>새 시각을 코드가 원문에서 계산(7.4 표)"]
    SG7 --> SG7A{"SG7A [규칙]<br/>sg.same_as_original?"}
    SG7A -- "예 · SG5B를 지났으면 결과 = 없음" --> SGR
    SG7A -- 아니오 --> SG8{"SG8 [규칙]<br/>규칙도 Gemma도 확정이고 같은 결과<br/>and sg.done and sg.flight_ok and not sg.revert?"}
    SG8 -- 예 --> SGR
    SG8 -- 아니오 --> SG9{"SG9 [규칙]<br/>decision == confirmed and sg.confirm_ok?"}
    SG9 -- 예 --> STC["상태 = 확정"]
    SG9 -- 아니오 --> SG10{"SG10 [규칙]<br/>sg.range or sg.undecided or sg.several<br/>or (취소 and sg.doubted)?"}
    SG10 -- 예 --> STL["상태 = 단서"]
    SG10 -- 아니오 --> SG11{"SG11 [규칙]<br/>decision in confirmed, proposed<br/>and (sg.new_time or 취소) and not sg.give_up?"}
    SG11 -- 예 --> STP["상태 = 제안"]
    SG11 -- 아니오 --> SG12{"SG12 [규칙]<br/>decision == proposed and not sg.deferred?"}
    SG12 -- 예 --> STP
    SG12 -- 아니오 --> STL
    STC & STL & STP --> SG13{"SG13 [규칙]<br/>ruled and 상태가 규칙과 같고<br/>(단서이거나 같은 시각)?"}
    SG13 -- 예 --> SGR
    SG13 -- 아니오 --> SG14{"SG14 [규칙]<br/>ruled and 상태 == 단서?"}
    SG14 -- 예 --> SGC
    SG14 -- 아니오 --> SGL["결과 = Gemma 감지 · tier local<br/>단서면 시각 없음 · 시각 후보가 2개 이상이면<br/>루티가 물을 질문을 붙임"]

    classDef rule fill:#eeeeee,stroke:#888
    classDef gemma fill:#d8f3dc,stroke:#2d6a4f
    class SG0,SG1X,SG2,SG3,SG3A,SG3B,SG4,SG4A,SG5,SG5A,SG5B,SG6,SG7,SG7A,SG8,SG9,SG10,SG11,SG12,SG13,SG14,SGR,SGW,SGN,SGC,SGL,STC,STL,STP rule
    class SG1 gemma
```

| `sg.*` 필드 | 참인 때 |
|---|---|
| `unchanged` | "렌카 시간 그대로야", "변경 없음" 같은 확인. 단념·고민·옮기는 말·"수도 있어"·미정이 함께 있거나 Gemma가 제안이라 했으면 아님 |
| `other_ride` | 공항철도·리무진·KTX 같은 다른 교통편 이야기이고 Gemma가 고른 일정 이름이 원문에 없음 |
| `only_gemma_item` | 원문(또는 Gemma 근거 구절)에 Gemma가 고른 일정 이름만 있고 규칙이 고른 일정 이름은 없음 |
| `same_as_original` | 코드가 계산한 새 시각이 지금 일정 시각과 같음("그대로 가자") |
| `done` | Gemma가 준 끝난 일 근거 구절이 원문에 있거나, 원문에 "바꿨어·됐대·확정" 같은 끝난 일 표현이 있음 |
| `flight_ok` | 일정이 항공편이 아니거나, 본인이 다시 예약했다는 말이고 전해 들은 소식(지연·공지·~대)이 아님 |
| `revert` | "원래대로·돌렸·~었었는데" |
| `range` | "2시나 3시로"처럼 시각 범위 |
| `undecided` | "갈지 말지", "고민 중", "보고 정하자" |
| `several` | 일정 둘 이상을 함께 옮김("둘 다 한 시간씩") |
| `doubted` | "취소 수수료·규정·안 된대·유지하기로" 같은 취소를 의심하는 말 |
| `give_up` | "그냥 두자", "안 되겠다", "~까 했는데", "~려다" |
| `deferred` | 결정을 미룸(이따·나중에·생각해 보자)·미정·"문의만 해둠"·추측 말·단념 |
| `new_time` | 아래 계산으로 새 시각이 하나로 정해짐 |
| `confirm_ok` | 아래 확정 조건을 모두 만족 |

**새 시각 계산(SG7).** 취소이거나 `range`면 계산하지 않는다. 아래 후보를 모은다.
1. Gemma가 준 시각 구절(`when`)이 원문에 있으면 그 구절로 계산한 시각
2. `ruled`이고 같은 일정이면 규칙이 읽은 시각
3. "30분 늦춰", "한 시간 당겨" 같은 이동을 지금 시각에 더한 값
4. 글에 시각이 없을 때 "내일 같은 시간" 같은 날짜 이동
5. 1~4가 하나도 없으면, Gemma가 말한 시각이 원문에 적힌 시각과 같을 때만 그 시각
6. 그래도 없고 `ruled`가 아니면, 규칙이 단서로만 본 시각(제안을 알리는 데만 쓰고 확정에는 쓰지 않음)

후보가 서로 다르거나, 지난 시각이거나, "시간은 아직 몰라"가 있으면 새 시각은 **모름**이다. 후보가 하나면 그 시각이 `new_time`이다. Gemma가 구절 없이 다른 시각을 말했으면 엇갈린 것으로 보고 확정하지 않는다.

**확정 조건(`confirm_ok`).** 모두 참이어야 한다. **Gemma 혼자서는 확정하지 못한다(X20).**
- `done`
- 취소면 원문에 취소 낱말이 있고 `doubted`가 아님. 취소가 아니면 `new_time`이 있고 Gemma 시각과 엇갈리지 않음
- `flight_ok`
- not `several`
- SG5B에서 일정 이름이 근거 구절에만 있어서 바꾼 것이 아님
- 반납·체크아웃처럼 다른 측면이면 그 시각 구절이 평범한 시각
- not `revert`
- 새 시각이 6번(규칙의 단서 시각)에서 오지 않음
- "~시로"라는 목표 시각 표현이 원문에 많아야 하나
- 앞 대화가 있으면, Gemma가 고른 일정의 이름이 이 메시지 원문에 있음(앞 대화로만 고른 일정 "거기 8시로 바꿈"은 제안까지)

**앞 대화(`sg.context`, `channel_filter.recent`).** 누가 무엇에 답했는지, 화제가 바뀌었는지는 규칙(낱말 목록)으로 가리지 않고 Gemma가 앞 대화 원문을 보고 읽는다(12/21 테스트방에서 규칙이 "그래 바다앞 가게 찾아보자", "협재 해변?" 뒤의 "좋아"를 숙소 확정으로 읽음).
- 만드는 법: 같은 대화(같은 스레드, 또는 채널 본문끼리)에서 30분(`REPLY_WINDOW`) 안의 최근 원문, 오래된 것부터 많아야 10줄. 한 줄: `[3] 이상재 (14:37): 내일 저녁 9시 30분에 …`.
- **원문은 서버 프로세스 메모리에만 둔다**(`channel_filter._recent`). 감지 기록·여행 기록·Supabase에는 넣지 않고, 서버를 다시 켜면 사라진다. 민감한 말·사정("병원 가야 해서")·감정이 담긴 말은 넣지 않는다(`test_raw_lines_stay_in_memory_only`).
- SG1(메시지 읽기)은 이 줄들을 참고만 하고 판정할 메시지 하나만 판정한다. 근거 구절·시각 구절·끝난 일 구절은 여전히 판정할 메시지 원문에 있어야 하고, 새 시각은 코드가 그 원문에서 계산한다.
- 차트 SR의 짧은 대답은 Gemma가 따로 읽는다(`local_slack.stance`): 열린 제안에 대해 agree·disagree·unrelated와 **대답하는 줄 번호**. 코드는 그 줄이 그 제안(또는 그 제안에 대한 동의)인지 확인한다. 다른 줄에 단 대답이면 무관, 줄을 못 짚은 동의는 확정하지 않는다(`test_gemma_reads_what_a_reply_answers`).
- Gemma가 꺼져 있으면(CI, 따로 켜지 않은 공개 서버·Render) 지금처럼 규칙이 읽는다.

### 7.5 차트 SD: 감지 기록과 결과 종류

```mermaid
flowchart TD
    SD1{"SD1 [규칙]<br/>같은 메시지를 이미 기록함?"}
    SD1 -- 예 --> TD_DUP["T_SD_DUPLICATE [규칙]<br/>조용히 · 이미 감지한 일정 변화"]
    SD1 -- 아니오 --> SD2{"SD2 [규칙]<br/>'30분 더 늦게' 같은 덧붙임이<br/>바로 앞 같은 일정 감지와 같은 이동?"}
    SD2 -- 예 --> TD_DUP
    SD2 -- 아니오 --> SD3{"SD3 [규칙]<br/>시각이나 취소가 있고, 같은 일정에서<br/>이만큼 확실했던 최근 감지가 같은 결과?<br/>새 약속은 같은 시각·같은 장소"}
    SD3 -- 예 --> TD_DUP
    SD3 -- 아니오 --> SD4["SD4 [규칙]<br/>감지 기록 · 원문 없이 짧은 인용만<br/>tier · 앱 일정 revision · 제안이면 대답 기다림 · 시각 후보 질문"]
    SD4 --> SD5{"SD5 [규칙]<br/>종류"}
    SD5 -- "빠짐" --> TD_SIT["T_SD_SIT_OUT [규칙]<br/>단서 · 모두의 일정 그대로 · 화면은 침묵"]
    SD5 -- "규칙이 못 읽음" --> TD_UNREAD["T_SD_UNREAD [규칙]<br/>단서 · 화면은 침묵"]
    SD5 -- confirmed --> TD_CONF["T_SD_CONFIRMED [사람]<br/>change_confirmed · 반영은 SP 확인 카드로만"]
    SD5 -- proposed --> TD_PROP["T_SD_PROPOSED [규칙]<br/>change_proposed · 화면은 침묵 · 동의를 기다림"]
    SD5 -- clue --> TD_CLUE["T_SD_CLUE [규칙]<br/>clue_only_unverified · 화면은 침묵 · 일정 그대로"]

    classDef rule fill:#eeeeee,stroke:#888
    classDef human fill:#dbe9ff,stroke:#1c64f2
    class SD1,SD2,SD3,SD4,SD5,TD_DUP,TD_SIT,TD_UNREAD,TD_PROP,TD_CLUE rule
    class TD_CONF human
```

차트 S·SR·SL의 "단서" 끝 노드도 화면에 뜨는지는 여기가 아니라 7.6의 SP2에서 정한다. 지금은 대부분 침묵이다.

SD3의 "이만큼 확실했던"은 확정 > 제안 > 단서 순서로, 이번 결과보다 같거나 더 확실했던 감지만 본다. 시각을 못 읽은 단서끼리는 같은지 알 수 없어 합치지 않는다. 8시 → 9시 → 다시 8시(확정)면 새 변화다.

### 7.6 차트 SN·SP·SQ: 다음 메시지, 알림·카드, 루티 채팅 질문

**SN (메시지마다 판정 뒤).** 대답을 기다리던 제안마다 위에서부터 본다. 이번 메시지의 결과는 바꾸지 않는다.

| ID | 조건 | 결과 |
|---|---|---|
| SN0 | 그 기록이 제안이 아님 | 기다림을 닫음 |
| SN1 | 이번 메시지가 다른 스레드 | 계속 기다림 |
| SN2 | 이번 결과가 그 제안의 되풀이 | 다른 사람이면 확정, 제안한 사람 자신이면 확정 없이 닫음 |
| SN3 | 이번 메시지가 같은 일정에 대한 감지(동의·반대·다른 시각) | 그대로 두고 닫음(대답은 따로 기록됨) |
| SN4 | 제안한 사람이 혼자 이어 말함 | 계속 기다림 |
| SN5 | 다른 사람이 반대·망설임·미정·단념 없이 다른 이야기 | 확정하지 않고 "동의 미확인"으로 둠(화면은 침묵) |
| SN6 | 그 밖 | 닫음 |

**SP (알림 패널을 그릴 때와 카드를 승인할 때).** 일정마다 가장 최근 판단 한 건만 보인다.

```mermaid
flowchart TD
    SP1{"SP1 [규칙]<br/>단계 정하기 · 번호 순서로 처음 맞는 것"}
    SP1 -- "1 이유에 거둠·단념" --> PW["제안 철회"]
    SP1 -- "2 이유에 반대(반대가 남음 포함)" --> PC["의견 충돌 · 재확인 필요"]
    SP1 -- "3 동의 미확인(SN5), 또는 '좋아'만 따로 붙은 말" --> PI["동의 미확인"]
    SP1 -- "4 같은 일정의 앞 제안과 다른 사람이 다른 값을 제안" --> PC
    SP1 -- "5 그 밖" --> PS["기록 상태 그대로<br/>명시적 합의 · 제안 · 확인 전 단서"]
    PW & PC & PI & PS --> SP2{"SP2 [규칙]<br/>단계가 합의(confirmed)이거나<br/>사용자가 직접 고른 변경?"}
    SP2 -- 아니오 --> SP2Q{"SP2Q [규칙]<br/>물어볼 것이 있나?<br/>합의했는데 시각 후보가 둘 이상 · 항공편 소식"}
    SP2Q -- 예 --> TP_ASK["T_SP_ASK [사람]<br/>루티가 묻기 · 시각 후보 고르기<br/>고른 값도 확인 카드를 거침"]
    SP2Q -- 아니오 --> TP_NOTE["T_SP_SILENT [규칙]<br/>침묵 · 기록은 두고 화면에서 뺌<br/>뒤에 동의가 오면 SP1부터 다시"]
    SP2 -- 예 --> SP3{"SP3 [규칙]<br/>같은 결과를 이미 처리함?"}
    SP3 -- 예 --> TP_DONE["T_SP_DONE [규칙]<br/>처리 결과만 표시"]
    SP3 -- 아니오 --> SP4{"SP4 [규칙]<br/>감지 오류이거나 감지가 꺼짐?"}
    SP4 -- 예 --> TP_BLK["T_SP_BLOCKED [사람]<br/>카드 없음 · 막힌 이유만"]
    SP4 -- 아니오 --> SP5{"SP5 [규칙]<br/>원문 증거가 없거나<br/>새 약속인데 기존 일정에 묶임?"}
    SP5 -- 예 --> TP_BLK
    SP5 -- 아니오 --> SP6{"SP6 [규칙]<br/>옮길 시각에 날씨 이동 제한?"}
    SP6 -- 예 --> TP_BLK
    SP6 -- 아니오 --> SP7{"SP7 [규칙]<br/>렌터카·항공·숙소의 시각 변경?"}
    SP7 -- 예 --> SP7A{"SP7A [규칙]<br/>취소된 예약·지난 시각이 아니고<br/>업체에 문의할 수 있는 시각?"}
    SP7A -- 아니오 --> TP_BLK
    SP7A -- 예 --> TP_VEN["T_SP_VENDOR [사람]<br/>업체 문의 카드 · 승인해도 시연 기록만<br/>예약은 그대로 · X36"]
    SP7 -- 아니오 --> SP8{"SP8 [규칙]<br/>앱 일정 사본에 시험 적용 성공?"}
    SP8 -- 아니오 --> TP_BLK
    SP8 -- 예 --> TP_CARD["T_SP_CARD [사람]<br/>'이렇게 바꿀까요?' 카드<br/>합의 뒤 앱에서 따로 바꿨으면 어느 쪽인지 확인 문구"]
    TP_CARD & TP_VEN -. "승인 직전" .-> SP9["SP9 [규칙] 승인할 때<br/>Slack 최신 대화를 다시 읽고 SP3부터 다시 검사<br/>못 읽거나 카드가 사라졌으면 409 · 적용 안 함"]

    classDef rule fill:#eeeeee,stroke:#888
    classDef human fill:#dbe9ff,stroke:#1c64f2
    class SP1,SP2,SP2Q,SP3,SP4,SP5,SP6,SP7,SP7A,SP8,SP9,PW,PC,PI,PS,TP_DONE,TP_NOTE rule
    class TP_ASK,TP_BLK,TP_VEN,TP_CARD human
```

**침묵 규칙(SP2Q).** 결정되지 않은 이야기는 사용자에게 알리지 않는다. 판정과 기록은 그대로 하고 화면에 보내는 목록에서만 뺀다(`slack_cards.panel`, 전부 보려면 `slack_cards.judged`). "저녁 몇 시로 정했어?"처럼 사용자가 먼저 물으면 침묵한 것도 근거와 함께 답한다(C3).

**알림 문장.** 화면에 뜨는 알림마다 "누가 무엇을 하자고 했고 누가 동의했는지"를 한두 문장으로 붙인다. 처음 그릴 때는 틀 문장이고, 뒤에서 Gemma가 쓴 문장이 검사를 통과하면 다음 조회부터 바뀐다. 없는 시각·사람·일정 종류, "바꿨어요", 군더더기가 있으면 버리고 틀 문장을 쓴다(`slack_guide.checked`). Gemma는 판정을 바꾸지 못한다.

**지금은 화면에 나오지 않는 고르기.** 코드에는 결정되지 않은 알림에 붙는 "21:00로 바꾸기 · 약속 취소하기 · 그대로 두기" 버튼이 있다(`slack_guide.options`). 하지만 그런 알림은 모두 침묵 대상이라 화면에 오르지 않는다.

**SQ (감지 상태를 조회할 때, `GET /slack/watch`).** 확인 카드가 뜬 변경을 루티 채팅에서 한 번 묻는다. 누가 동의·반대했는지는 말하지 않고, 대화를 보니 정해진 것 같은 일정이 맞는지만 확인한다.

```mermaid
flowchart TD
    SQ0(["SQ0 확인 카드가 있는 변경<br/>T_SP_CARD · T_SP_VENDOR"]) --> SQ1{"SQ1 [규칙]<br/>이 카드를 이미 물었나?"}
    SQ1 -- 예 --> TQ_DONE["T_SQ_DONE [규칙]<br/>다시 묻지 않음"]
    SQ1 -- 아니오 --> SQ2{"SQ2 [규칙]<br/>쓴 문장이 준비됐나?"}
    SQ2 -- "아니오 · 처음" --> SQ3{"SQ3 [규칙]<br/>모드가 cached이거나 공개 서버이거나<br/>오늘 호출이 100회에 닿음?"}
    SQ2 -- "아니오 · 쓰는 중" --> TQ_WAIT["T_SQ_WAIT [규칙]<br/>다음 조회 때 올림"]
    SQ3 -- 예 --> SQT["SQT [규칙] 틀 문장<br/>'대화를 보니 저녁 약속 일정을 21:00로 바꾸기로 한 것 같아요.<br/>앱 일정도 이렇게 바꿀까요?'"]
    SQ3 -- 아니오 --> SQ4["SQ4 [유료LLM] GPT 1회 · 10초 · 뒤에서<br/>일정 이름 · 지금 시각 · 바뀔 시각만 보냄"]
    SQ4 --> SQ5{"SQ5 [규칙]<br/>없는 시각 · 사람·동의·반대 이야기 ·<br/>'바꿨어요' · 질문 두 번이 없나?"}
    SQ5 -- "아니오 · 오류 · 시간 초과" --> SQT
    SQ5 -- 예 --> TQ_WAIT
    SQT --> TQ_WAIT
    SQ2 -- 예 --> TQ_ASK["T_SQ_ASK [사람]<br/>루티 채팅에 질문 + 카드<br/>앱 일정에 반영 · 그대로 두기"]
    TQ_ASK -. "누르면" .-> SQ9["SP9와 같은 검사 뒤에만 반영"]

    classDef rule fill:#eeeeee,stroke:#888
    classDef llm fill:#ffe5cc,stroke:#d9480f
    classDef human fill:#dbe9ff,stroke:#1c64f2
    class SQ1,SQ2,SQ3,SQ5,SQT,SQ9,TQ_DONE,TQ_WAIT rule
    class SQ4 llm
    class TQ_ASK human
```

SQ4는 메시지 판정의 path에 적지 않는다. 호출은 하루 상한 100에 센다.

**어디에서도 Gemma가 일정을 바꾸지 않는다.** 확정(T_SD_CONFIRMED)도 SP의 카드를 사용자가 승인해야 반영되고, 승인 직전에 Slack을 다시 읽어 그새 바뀐 것이 없는지 본다.

### 7.7 차트 ST: 기획 기록

이름만 지은 새 여행처럼 날짜 있는 일정이 하나도 없으면, "여행 기간 밖"인지도 어느 일정을 바꾸는지도 정할 수 없다. 그때 동행자의 기획 대화("1월 15일에 제주 가자", "첫날 저녁 7시에 흑돼지 먹자")를 버리지 않고 **여행 기획 기록**으로 모은다. 일정과 확인 카드는 만들지 않는다. 사용자가 나중에 일정을 만들 때 Slack 칸의 목록을 보고 고른다. 일정에 날짜가 하나라도 생기면 S1부터 판정하고, 이 차트는 아래 "기간이 있는 여행"처럼 버려지는 말에만 쓴다.

**기간이 있는 여행.** 판정이 버림으로 끝났고 감지 기록도 없는 말("7시에 조식", "협재 해변 가서 하자")은 이 차트를 한 번 더 지나 **새 계획 후보**가 될 수 있다(`channel_filter._new_plan`). 민감·지시·사정·감정이 있으면 보지 않는다. 메시지의 결과는 버림 그대로이고 일정·카드도 만들지 않는다. 이 후보는 감지하는 동안만 두고 저장하지 않는다(저장 안내가 기간 없는 여행까지만 말하기 때문). T_ST_PLAN에서 ST_BACK으로 가는 경우는 "여기서 끝"으로 읽는다.

**침묵.** 기획도 동행자 중 누가 동의하기 전에는 화면에 보이지 않는다. 저장은 한다.

**저장(#335).** 개인 여행이면 기획이 바뀔 때마다 `trip_memory.slack_plans`에 최근 100건까지 바로 저장한다. 원문·스레드·원글 번호는 저장하지 않는다(`trip_plan.SavedPlan`이 허용한 칸만). 감지 작업에는 로그인 토큰 대신 그 여행의 기획만 쓸 수 있는 임시 키를 넘긴다. 저장에 실패하면 화면에 알리고 다음 감지 때 다시 쓴다. 다시 연결해 같은 글을 읽으면 이미 있던 동의·반대를 지우지 않고 합치고(`trip_plan.validated`), 원글이 지워지면 그 기획도 지운다. 저장된 기획은 보여 주기만 하고 새 감지의 답글을 붙이지는 않는다. 시연을 초기화하면 함께 지운다.

```mermaid
flowchart TD
    ST0(["ST0 기간 없는 여행의 Slack 메시지<br/>민감·지시·사정·감정은 이미 S1로 보냄"]) --> ST1{"ST1 [규칙]<br/>동의·반대 낱말만 있는 짧은 대답?<br/>30자 이하 · '좋아' '난 반대'는 예 · '난 걷는거 싫어해'는 아니오"}
    ST1 -- 예 --> ST2{"ST2 [규칙]<br/>30분 안, 같은 대화(스레드면 그 스레드)에<br/>다른 사람이 낸 기획이 있나?"}
    ST2 -- 아니오 --> ST_BACK["ST_BACK [규칙]<br/>→ S1 기존 판정"]
    ST2 -- 예 --> ST3{"ST3 [규칙]<br/>Gemma 켜짐?"}
    ST3 -- 아니오 --> ST4R["ST4R [규칙]<br/>가장 최근 기획에 붙임"]
    ST3 -- 예 --> ST4G["ST4G [Gemma]<br/>앞 대화(번호 붙은 원문 줄, 메모리에만)를 보고<br/>동의·반대·무관 + 몇 번 줄에 답했나"]
    ST4G --> ST5{"ST5 [규칙]<br/>답이 있고 무관이 아니며<br/>짚은 줄이 열린 기획인가?"}
    ST5 -- 아니오 --> ST_BACK
    ST5 -- 예 --> ST4C["ST4C [규칙]<br/>짚은 기획에 붙임"]
    ST4R & ST4C --> T_ST_ANS["T_ST_ANSWER [사람]<br/>그 기획에 동의·반대한 사람 추가<br/>(제안한 사람 자신은 세지 않음)"]
    ST1 -- 아니오 --> ST6{"ST6 [규칙]<br/>지난 일(어제·갔었·리뷰)이거나<br/>기획하는 말(하자·가자·예정·할까·어때)도<br/>'7시에 조식' 같은 짧은 계획도 아닌가?"}
    ST6 -- 예 --> ST_BACK
    ST6 -- 아니오 --> ST7["ST7 [규칙] 뽑기<br/>날짜(1월 15일·내일·23일) · N일차·첫날<br/>시각(저녁 7시 → 19:00) · 무엇(장소 이름·활동 낱말)"]
    ST7 --> ST8{"ST8 [규칙]<br/>하나라도 뽑혔나?"}
    ST8 -- 아니오 --> ST_BACK
    ST8 -- 예 --> ST9{"ST9 [규칙]<br/>같은 계획이 이미 있나?<br/>무엇이 같고, 날짜·시각은 둘 다 말했으면 같음"}
    ST9 -- 예 --> T_ST_AGAIN["T_ST_AGAIN [규칙]<br/>앞 기록에 빠진 날짜·시각만 채움<br/>다시 말한 사람이 다르면 동의로 셈"]
    ST9 -- 아니오 --> T_ST_PLAN["T_ST_PLAN [규칙]<br/>여행 기획 기록 한 줄 · 일정·카드 그대로<br/>원문 없이 뽑은 값만 · 동의가 붙으면 화면에"]

    classDef rule fill:#eeeeee,stroke:#888
    classDef gemma fill:#d8f3dc,stroke:#2d6a4f
    classDef human fill:#dbe9ff,stroke:#1c64f2
    class ST1,ST2,ST3,ST4R,ST5,ST4C,ST6,ST7,ST8,ST9,ST_BACK,T_ST_AGAIN,T_ST_PLAN rule
    class ST4G gemma
    class T_ST_ANS human
```

| ID | 조건 | 예 → | 아니오 → |
|---|---|---|---|
| ST1 | 30자 이하이고 동의·반대 낱말을 빼면 남는 말이 거의 없음(`trip_plan._bare_answer`) | ST2 | ST6 |
| ST2 | 30분 안, 같은 대화에 다른 사람이 낸 기획이 있음 | ST3 | ST_BACK |
| ST3 | Gemma 켜짐(`local_slack.enabled`) | ST4G | ST4R |
| ST4G | Gemma `stance`: 동의·반대·무관과 답한 줄 번호. 답이 없으면(시간 초과 포함) 규칙으로 붙이지 않음 | ST5 | — |
| ST5 | 답이 있고 무관이 아니며 짚은 줄이 열린 기획 | ST4C | ST_BACK |
| ST6 | 지난 일 낱말이 있거나, 기획하는 말도 짧은 계획(시각 + 할 일, `SHORT_PLAN`)도 아님 | ST_BACK | ST7 |
| ST8 | 날짜·N일차·시각·무엇 중 하나라도 뽑힘. 기획하는 말이 없는 짧은 계획은 "무엇"이 있어야 함 | ST9 | ST_BACK |
| ST9 | 무엇의 첫 낱말이 같고, 날짜·N일차·시각은 둘 다 말한 것만 비교해 모두 같음(`trip_plan._same_plan`) | T_ST_AGAIN | T_ST_PLAN |

- 날짜는 일정 판정과 같은 해석기(`schedule_change._day_rules`)로 보낸 날 기준으로 읽는다. 이미 지난 달이면 다음 해다("12월 21일에 말한 1월 15일" → 2027-01-15). "2일차"의 "2일"은 날짜로 읽지 않는다.
- 날짜를 말하지 않았으면 보낸 날로 채우지 않고 **날짜 미정**으로 둔다("저녁 7시에 흑돼지 먹자" → 날짜 미정 19:00 · 저녁 · 흑돼지). "내일"·"23일"처럼 말한 날짜만 보낸 날 기준으로 계산한다.
- 다시 말한 계획은 원글의 시각과 번호를 그대로 두고, 다시 말한 글에 단 대답(30분 안)도 같은 기록에 붙인다.
- 감지를 시작하면 작업 메모리를 비우고 시작 범위의 대화를 다시 읽어, 저장된 기획과 합친다. 시연 초기화(`policy.clear_memory`)는 모두 비운다.
- 실행 기록에는 원문을 남기지 않는다(`channel_filter.ignored`가 참).

## 8. 추적 예시

**예 1: 판정 에이전트가 시간 초과 (X8).** env 기본, mode replay, event: email `flight_arrival_changed`, gate pass, `outcomes.agent = timeout`.

```json
{"mode": "replay", "path": ["A1","A2","A3","A4","E1","E2","E3","E4","E5","E6","E7","E10","R1","R2","R3","R4","R5","R6","R7S","AG","R7X","T_R_MODEL_FAIL"],
 "paid_llm_calls": 0, "gemma_calls": 0, "counted_in_daily_cap": true, "result": "이 이벤트만 보류", "scenario": "X8"}
```

**예 2: 하루 상한에 닿은 뒤 Slack 메시지 (X4c).** mode replay, calls_today 100, event source slack → E2에서 S로. 일정 낱말이 있고, 규칙은 제안을 읽었고, Gemma는 꺼져 있다.

```json
{"mode": "replay", "path": ["A1","A2","A3","A4","E1","E2","S0T","S1","S2","S3","SR0","S4","S5","S6","S7","S8","S9","S10","SG0","S11","S11A","SD1","SD2","SD3","SD4","SD5","T_SD_PROPOSED"],
 "paid_llm_calls": 0, "gemma_calls": 0, "counted_in_daily_cap": false, "result": "제안 기록 · 화면은 침묵 · 일정 그대로", "scenario": "X4c"}
```

**예 3: 챗봇 로컬 모델 주소가 바깥 http (X23).** `REROUTE_CHAT_AGENT = false`, `LOCAL_MODEL = gemma`, `LOCAL_MODEL_URL = http://8.8.8.8:11434/v1`, 규칙 처리기·사전 검사·분명한 한 문장 모두 아님, mode replay, 유료 해석 성공.

```json
{"mode": "replay", "path": ["A1","A2","A3","A4","C1","C2","C3","C4","C5","C4A","C4T","C6","C7","C8","C9","C11","C11M","C11X","C12","C13","T_C_REPLY"],
 "paid_llm_calls": 1, "gemma_calls": 0, "counted_in_daily_cap": true, "result": "답 또는 확인 카드", "scenario": "X23"}
```

**예 4: 공개 서버의 Gmail 예약 메일, 읽기 두 번째 실패.** public, 암호 없음, gmail_trip, `REROUTE_GMAIL_LIVE` 꺼짐 → cached. 등록 발신자의 서명 메일(`signed`·`verified`), 규칙은 예약 메일, 변경 문장 아님, `booking_read = error`, `booking_tries = 1`.

```json
{"mode": "cached", "path": ["A1","A2","A3","A4","A5","A6","G1","G2","G5","G6","G7","G7P","G8","G8X","T_G_RETRY"],
 "paid_llm_calls": 0, "gemma_calls": 0, "counted_in_daily_cap": false, "result": "다음 요청에 다시 읽음", "scenario": "X3e"}
```

**예 5: 루티에게 두 가지를 한 번에 물음.** "렌터카 언제까지 받아야 해? 그리고 약속 30분 미뤄줘", mode replay, 규칙 처리기 아님, 에이전트 성공, `routie_calls = 2`.

```json
{"mode": "replay", "path": ["A1","A2","A3","A4","C1","C2","C3","C4","C5","C4A","CA","CAX","C13","T_C_REPLY"],
 "paid_llm_calls": 2, "gemma_calls": 0, "counted_in_daily_cap": true, "result": "답 또는 확인 카드", "scenario": null}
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
| X4b | 하루 상한 도달, 챗봇 | 규칙으로 답 | ✅ 루티 Deep Agent는 호출마다 상한을 먼저 보고 멈춘다(`limit`) |
| X4c | 하루 상한 도달, Slack 메시지 | 판정에는 유료 호출이 없으니 그대로 처리. 확인 질문은 틀 문장으로 | ✅ 12/21 고침: 날씨처럼 Slack도 유료 호출 수에서 뺌. 유료 모델을 부를 수 있는 이벤트는 그대로 429 |
| X4d | 예약 메일 읽기 호출 | 하루 상한 안에서 | ⚠️ 로그인 사용자의 예약 카드 읽기(`_booking_ai`)는 센다. 여행 중 예약 메일(G8)과 시연 Gmail 예약 카드는 세지 않음(메일 수가 곧 상한, 코드 주석) |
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
| X26 | DMARC를 통과하지 못했거나(결과가 없으면 발신 도메인과 같은 DKIM 서명이 없는) 메일, 또는 서명은 있지만 등록 발신자가 아닌 메일 | 앞의 것은 받지 않음. 뒤의 것은 판정에 쓰지 않음(관문 보류·모델 읽기 없음·일정 맞추기 없음) | ✅ G1·G3·G5 |
| X27 | 규칙이 못 읽는 항공 메일이 실제 Gmail로 옴(`REROUTE_GMAIL_LIVE=1`) | 모델로 읽기 | ⚠️ 메일 읽기 모델은 **늘 녹화 재생**이라 실제 메일은 언제나 "못 읽음" 보류. 코드 주석은 "공개 서버는 녹화만"이라 적혀 있어 실제 동작과 다름 |
| X28 | 메일 읽기가 한 번 실패(녹화 없음·형식) | 나중에 다시 | ⚠️ 서버가 켜져 있는 동안 실패 결과를 기억해 다시 읽지 않음. 예약 메일 읽기는 3번까지 다시 읽음 |
| X29 | 같은 메일 재수집 | 한 번만 | ✅ |
| X42 | 로그인한 사용자의 여행 중 메일을 규칙이 못 읽음(새 예약·재예약·모르는 형식의 항공 메일) | 못 읽었다고 안내 | ✅ 모델로 읽지 않고, 직접 확인하라고 채팅에서 한 번 알림(GU) |
| X30 | 메일 한 통에 예약 여러 건 | 모두 읽기 | ⚠️ 한 건만 읽고 안내를 붙임(H13) |

### 9.5 챗봇·Slack

| ID | 상황 | 바라는 결과 | 지금 |
|---|---|---|---|
| X31 | 같은 요청 재전송 | 같은 답, 호출 0 | ✅ `request_id` |
| X32 | "싸면 승인해" 같은 조건·부정 말 | 실행하지 않음 | ✅ `_guard` |
| X33 | 챗봇 질문 답이 판정을 다시 부르는데 하루 상한 | 답은 저장하고 판정은 미룸 | ⚠️ 429가 챗봇 응답으로 그대로 나감 |
| X37 | 루티 Deep Agent가 실패(오류·10초 초과·상한·형식·검사) | 유료 재호출 없이 규칙으로 답 | ✅ 부른 도구 결과가 있으면 그것을 조합해 답(`partial`), 없으면 규칙 경로 |
| X38 | 루티가 사용자가 말하지 않은 시각·금액으로 변경 카드를 만듦 | 카드를 띄우지 않음 | ✅ `_said_numbers_ok`. 조회 결과만 보여 주고 되물음 |
| X39 | Slack 확인 질문을 GPT가 못 쓰거나 이상하게 씀 | 틀 문장으로 물음 | ✅ `slack_guide.ask_text`. 실제 GPT·실제 Slack으로는 아직 확인하지 않음(12/22) |
| X40 | 공개 서버의 실제 Slack 합의 | GPT를 부르지 않음 | ✅ 틀 문장 |
| X34 | 시각 없는 로컬 제안에 "ㅇㅋ" 한 번 | 확정 안 함 | ✅ |
| X35 | 반대 의견이 남음 | 단서 | ✅ |
| X41 | 합의되지 않은 제안이 하루 종일 쌓임 | 하루 끝에 정리해 보여 주기 | ⚠️ 아직 없음. 지금은 침묵만 한다 |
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
| 9 | 4.3 | 모델이 낼 수 있는 결정을 intervene·hold·silent_duplicate·silent_no_impact로 좁힌다. 출력 형식이 바뀌면 녹화 열쇠가 달라질 수 있어 녹화를 다시 떠야 한다 | `agent.AgentOutput` |

1~3은 12/21에 고쳤다(회귀 테스트 `tests/test_model_failures.py`). 4~9는 제출 뒤에 한다.

모델 실패로 보류된 이벤트는 다시 처리하지 않는다(Gmail 메일도 처리한 것으로 남는다). 화면에는 "확인 중"으로 남고, 같은 편의 다음 소식이 오면 그때 판정한다.
