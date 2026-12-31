# ReRoute 여행 데이터 ERD

#198에서 만든 `travel_preferences`에 온보딩 두 화면의 공통 취향을 저장한다. #199에서는 `trip_memory`에 일정, 대화, 최근 저장 시각, 종료 시각을 추가했다. Supabase의 `auth.users`는 연결에 사용하는 기본 키만 표시한다.

```mermaid
erDiagram
    AUTH_USERS ||--o| USER_ONBOARDING : "첫 설정"
    AUTH_USERS ||--o| TRAVEL_PREFERENCES : "공통 취향"
    AUTH_USERS ||--o{ TRIP_MEMORY : "소유"
    AUTH_USERS ||--o{ BOOKING_REVIEW : "확인"
    TRIP_MEMORY ||--o{ BOOKING_REVIEW : "예약 선택"

    AUTH_USERS {
        uuid id PK "사용자 ID"
    }
    USER_ONBOARDING {
        uuid user_id PK, FK "사용자"
        boolean onboarding_done "온보딩 완료"
        timestamptz completed_at "첫 완료 시각"
    }
    TRAVEL_PREFERENCES {
        uuid user_id PK, FK "사용자"
        jsonb options "명시한 공통 취향"
        integer revision "설정 버전"
    }
    TRIP_MEMORY {
        uuid id PK "여행 UUID"
        uuid user_id FK "소유자"
        text scenario_id "예제 ID 또는 custom"
        jsonb memory "설정과 거절 기록"
        bigint revision "여행 버전"
        jsonb itinerary "일정, 이동 구간, 처리한 제안"
        jsonb chat_log "루티 대화 순서"
        jsonb slack_plans "Slack 여행 기획 최근 100건"
        text slack_plan_writer "기획 쓰기용 임시 키의 해시"
        timestamptz updated_at "최근 저장 시각"
        timestamptz finished_at "종료 시각"
    }
    BOOKING_REVIEW {
        uuid user_id PK, FK "사용자"
        uuid trip_id PK, FK "여행 UUID"
        text source PK "gmail 또는 slack"
        text source_record_id PK "원문 식별자"
        boolean picked "선택 여부"
        timestamptz reviewed_at "확인 시각"
    }
```

## 여행별 JSON 항목

- `travel_preferences.options`에 `preferred_transport`, `decide_style`, `buffer_min`, `max_extra_cost`, `checked_bag`, `heavy_luggage`, `allow_flight_change` 중 사용자가 지정한 항목을 저장한다.
- `trip_memory.memory`는 `options`, 거절 이력 `rejections`, 삭제한 제안 ID `cleared`를 담는다. `options`에는 공통 취향 7종, 환승 상한, 운전 가능 여부, 필수 일정, 알림 방식이 들어갈 수 있다. 여행별 지정값은 `overrides`와 `overrides_version`으로 구분한다.
- `trip_memory.itinerary`는 `trip_id`, `label`, 새 여행을 만들 때 고른 시작일 `start`(선택), `tz`, `items`, `plan`, `legs`, `scenario_time`, `clock`, `approved`, `settled`, 선택적 `bookings`를 담는다. `settled`에는 처리가 끝난 제안의 ID, 상태, 대안, 원래 사건과 요청 대상이 남는다. 업체 요청은 일정 항목의 `vendor_proposal_id`와 `vendor_requested_at`으로 회신과 연결한다. 이 안의 `trip_id`는 시나리오 내부 값이다. 다른 테이블에서 참조하는 여행 UUID는 `trip_memory.id`다.
- `trip_memory.itinerary.bookings`는 예약 메일과 일정을 맞춘 기록이다. `sources`는 일정마다 값을 누가 언제 말했는지(출처, 시각, 메일 해시 ID, 예약번호 해시, 취소한 쪽), `declined`는 거절한 카드의 해시, `told`는 못 읽었다고 알린 메일의 해시 ID를 담는다. `told`는 조회 때 추가되며 `revision`을 올리지 않는다. 메일 제목과 본문은 넣지 않는다. 종료한 여행에는 남기지 않는다. [판정 규칙](../schedule-sources-llm-rules.md)
- `trip_memory.chat_log`는 `id`, `role`, `text`, `at`, `historical_card`, 선택적 `request_id`를 가진 메시지의 배열이다. 같은 사용자라도 제주와 일본의 여행 UUID가 다르면 서로 다른 행에 쌓인다.
- 마지막 루티 응답에만 선택적 `resume`을 둔다. 버전과 메시지 ID, 여행지 날짜, 일정·후보 비교용 해시, 시각 질문의 위치나 일정 변경 조건, 남은 요청 등을 담는다. 실행할 카드와 승인 번호는 저장하지 않는다. 서버는 여행을 열 때 진행 정보만 따로 검사한다. 기록이 없거나 읽지 못해도 기존 대화는 열린다. 30분은 복원 가능 시간이며 데이터 삭제 시점과 다르다.
- 기존 JSONB 열을 사용하므로 별도 SQL 변경은 없다. 구버전 서버는 알 수 없는 메시지 필드를 거부하므로 같은 DB에 연결하는 API 서버는 함께 업데이트한다.
- `trip_memory.slack_plans`는 Slack 감지에서 뽑은 기획의 `event_id`, `day`, `day_label`, `time`, `topic`, `summary`, `who`, `at`, `agreed`, `objected`를 담는다. 사람은 익명 이름이고 대화 원문은 넣지 않는다. 일정 버전 `revision`과 따로 저장한다. 종료된 여행에서는 바꿀 수 없다. [저장 방식](slack-watch.md#연결과-감지)
- `finished_at`이 비어 있으면 진행 중이다. 종료 시각부터 720시간 뒤 해당 행과 연결된 예약 선택을 삭제한다. [보관 정책과 복원 방법](trip-memory.md)

## 공항 운항 감시

다음 세 테이블은 `reroute_kac` 스키마에 있으며 개인 여행과 외래 키로 연결되지 않는다.

```mermaid
erDiagram
    WATCH {
        text id PK "운항일과 항공편 식별자"
        jsonb value "감시 상태"
        timestamptz updated_at "갱신 시각"
    }
    BUDGET {
        date day PK "호출 기준일"
        integer used "호출 횟수"
        timestamptz last_call "최근 호출"
    }
    CONFIG {
        boolean singleton PK "단일 설정"
        text token "서버 인증값"
    }
```
