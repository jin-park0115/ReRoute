# 일정 맞추기 실행 규칙 (LLM에 그대로 넘기는 판정서, 희주 · 12/22)

> 이 문서만 보고 LLM이 예약 소식 하나를 받아 **코드(`reroute/pipeline/booking_sync.py`, `api._booking_sync`, `api._confirm_booking`)와 같은 판정**을 내도록 쓴 규칙이다.
> 사람이 보는 설명과 시나리오 표는 [schedule-sources-scenarios.md](schedule-sources-scenarios.md)에 있다. 두 문서가 다르면 **코드가 기준**이다.
> 규칙 버전: booking_sync(#304) + Conflict Resolver `cr-2` + 개인 Gmail 메일 읽기(#291). 코드에 아직 남은 빈틈은 12절에 모았다.

## 0. LLM에 줄 때 (복사해서 시스템 프롬프트로)

```text
너는 여행 일정 맞추기 판정기다. 아래 "일정 맞추기 실행 규칙"만 따른다.
- 입력에 notice가 있으면 3.1 차트 P의 P0에서, answer가 있으면 3.6 차트 A의 A0에서 시작한다.
- 갈림 노드(◇)는 같은 ID의 4~8절 표 줄을 입력 필드로 참/거짓을 가려, 맞는 화살표 하나만 따른다. 표에 줄이 없는 노드(K·Z1B·W1B·Q0·Q3A~Q3E·A1B·A2B·A3B 등)는 노드 글자에 적힌 조건을 그대로 쓴다. 다른 차트로 가는 노드(→ 차트 C 등)는 그 차트로 이어서 따라간다.
- 판정 결과 노드(J_…)에 닿으면 끝이 아니다: 3.5 차트 Q로 이어서 따라간다. 끝 노드(T_…)에 닿으면 멈춘다.
- 지나온 노드 ID를 모두(J_·T_ 포함) steps에 순서대로 적는다. 필드가 입력에 없어 조건을 못 가리면 steps에 그 노드까지 적고 action을 "none", reason을 "unknown: 필드 이름"으로 낸다.
- 규칙에 없는 판단을 하지 않는다. 값을 추측하지 않는다. 모르는 값은 "미상"으로 두고 규칙이 정한 대로 보류(none)한다.
- 앱 일정은 직접 바꾸지 않는다. 바꾸는 일은 사용자가 카드를 승인한 뒤 8절(승인 처리)에서만 한다.
- 시각 비교는 같은 순간인지로 본다(시간대 표기가 달라도 같은 순간이면 같다). "같은 날"은 여행지 시간대(tz) 날짜로 본다.
- 카드 문구는 9절 틀을 글자 그대로 쓴다. 출력은 2절 JSON 하나만 낸다. 설명 문장을 덧붙이지 않는다.
```

## 1. 입력

```jsonc
{
  "now": "2027-05-24T12:00:00+09:00",          // 지금 시각
  "tz": "Asia/Seoul",                            // 여행지 시간대
  "items": [                                     // 앱 일정 (취소된 것도 포함)
    {"id": "CAR-1", "type": "rental", "name": "바른렌터카 제주공항점",
     "time": "2027-05-24T19:00:00+09:00",       // 대표 시각 (1.1)
     "status": "booked",                         // booked | cancelled
     "revision": 1, "location": "제주공항", "flight": null}
  ],
  "provenance": {                                // 값의 출처 (항목 id → 기록). 없을 수 있다
    "CAR-1": {"source": "email",                 // email | vendor_reply | user | kac
              "observed_at": "2027-05-24T09:00:00+09:00", "event_id": "EVT-M1",
              "ref": "R-7788",                   // 예약번호
              "old_refs": ["R-1000"],            // 새 번호로 바뀌기 전 예약번호들 (H2)
              "status": "booked", "status_by": "email", "status_at": "...",  // 누가 언제 취소·유지라고 했나
              "claimed": {"value": "2027-05-24T20:00:00+09:00"}}             // 사용자가 "바꿨어"라고 말한 값 (H5)
  },
  "vendor_requests": [{"item_id": "HTL-1", "cancel": true}],   // 사용자가 업체에 보낸 요청
  "pending_cards": [ /* 아직 답하지 않은 카드. 2절 출력과 같은 모양 + card_id + notice */ ],
  "declined_keys": [ ["update", "CAR-1", "2027-05-24T20:00:00+09:00", null] ],  // 거절한 카드의 열쇠 (H9)
  "seen_event_ids": ["EVT-M1"],                  // 이미 본 소식
  "answer": null,                                // 사용자가 카드에 답할 때만: {"card_id": "...", "ok": true}. 있으면 notice 대신 차트 A
  "notice": {                                    // 이번에 판정할 소식 하나
    "kind": "booking",        // booking | time_change | cancelled | cancel_withdrawn | rebooked | offer | place_change
    "item_type": "rental",    // flight | rental | hotel | ticket | event
    "title": "바른렌터카 제주공항점",
    "at": "2027-05-24T18:00:00+09:00",            // 소식이 말한 대표 시각 (없을 수 있다)
    "observed_at": "2027-05-24T11:00:00+09:00",   // 출처가 말한 시각(메일 발송 시각, 개인 Gmail은 메일함 수신 시각 internalDate). 처리한 순서가 아니다
    "event_id": "EVT-M2",
    "source": "email",        // email | vendor_reply
    "reservation_id": null, "flight": null, "new_flight": null, "location": null,
    "item_id": null,          // 대상이 이미 정해진 소식(업체 회신·예약번호·이름으로 찾음)
    "note": null              // 카드 끝에 붙일 안내 (H13)
  }
}
```

### 1.1 용어

| 이름 | 뜻 |
|---|---|
| 대표 시각 `time` | 항공 = 도착(`arrive`), 렌터카 = 픽업(`pickup_at`), 숙소 = 체크인 마감(`checkin_until`), 그 밖(약속·입장권) = 시작(`at`) |
| 종류 이름 `label` | flight=항공편, rental=렌터카, hotel=숙소, ticket=입장권, event=예약, appointment=일정, 그 밖=예약 |
| 이름 `name(item)` | 항공이면 편명 표시 이름, 아니면 `name`, 그것도 없으면 `id` |
| 정규화 `norm(x)` | 소문자로 바꾸고 글자·숫자가 아닌 것(공백·기호·밑줄)을 모두 지운다. `norm("바른렌터카 제주공항점") = "바른렌터카제주공항점"` |
| 가깝다 `close(a,b)` | `norm(a) == norm(b)`, 또는 둘 다 비어 있지 않고 한쪽이 다른 쪽을 포함 |
| 같은 종류 `same_kind` | `item.type == notice.item_type`, 또는 소식이 event이고 항목이 appointment |
| 종류가 맞을 수 있음 `kind_fits` | `same_kind`, 또는 항목이 appointment(사용자가 넣은 약속)이고 소식이 flight가 아님 |
| `hm(t)` | 여행지 시각 `HH:MM` |
| `hmd(t)` | 여행지 시각 `MM/DD HH:MM` |
| 아주 예전 | `2000-01-01T00:00:00Z`. 출처 기록이 없는 값의 `observed_at`으로 쓴다 |
| 근접 | 2시간. 이름이 달라도 같은 날 이 안이면 물어볼 후보 |

## 2. 출력

```jsonc
{
  "steps": ["P0","P1","M","K","B1","B2","B3","B4","B5","C1","C2","C3","Z1","Z2","Z3","C4","J_UPDATE","Q0","Q2","Q3","Q4","T_CARD"],  // 지나온 노드(J_·T_ 포함)
  "action": "update",     // merge | add | same_item | update | cancel | restore | rebook | offer | relocate | bulk | notify | none
  "item_id": "CAR-1",     // 대상 일정 (add·bulk는 null)
  "revision": 1,          // 카드를 만들 때의 대상 revision (승인 때 달라졌으면 적용 안 함)
  "value": "2027-05-24T18:00:00+09:00",   // 바꿀 시각 (없으면 null)
  "card_text": "...",     // 카드 문구 (9절). 카드가 없으면 null
  "message": null,        // notify일 때 채팅에 보낼 안내
  "reason": "...",        // 짧은 사유 (none·merge의 사유 포함)
  "extra": {"others": [], "location": null, "old_ref": null, "status": null, "parts": [], "days": null},
  "close_cards": [],      // 닫을 이전 카드 card_id (Q3·Q4)
  "edit_card": null,      // {"card_id": "...", "card_text": "..."}: 새 카드 대신 이전 카드 문구만 고칠 때 (Q3 keep)
  "provenance_update": null   // merge일 때 남길 출처 (Q1)
}
```

`card_text`가 있는 action(add·same_item·update·cancel·restore·rebook·offer·relocate·bulk)만 카드가 뜬다. merge·none·notify는 카드가 없다.

## 3. 플로우차트 (노드 이름 = 아래 단계 ID)

읽는 법:
- 노드 앞의 `[규칙]`은 코드 규칙(모델 없음), `[사람]`은 사용자에게 보이는 카드·안내다. 이 문서에는 모델 노드가 없다(소식을 만드는 모델 읽기는 5절과 [model-calls-flow.md](model-calls-flow.md)).
- ◇ 갈림 노드의 조건은 1절 입력 필드만으로 참/거짓이 정해진다. 자세한 조건은 같은 ID의 4~8절 표 줄이다.
- `J_…`는 **판정 결과**(plan의 Suggestion)다. 끝이 아니다: 차트 Q(카드 정리)로 이어진다.
- 노드 글자 끝의 `시나리오 A2` 같은 표시는 [schedule-sources-scenarios.md](schedule-sources-scenarios.md)의 시나리오 ID다(노드 ID가 아니다).
- `T_…`는 **끝**이다. 여기서 멈추고 2절 JSON을 낸다.
- 차트 A는 소식이 아니라 사용자가 카드에 답했을 때(`input.answer`) 시작한다.

### 3.1 차트 P: 앞 검사와 종류 갈림

```mermaid
flowchart TD
    P0{"P0 [규칙]<br/>notice.event_id in seen_event_ids?"}
    P0 -- 예 --> T_SEEN["T_SEEN [규칙]<br/>출력 없이 끝 · 시나리오 F2"]
    P0 -- 아니오 --> P1{"P1 [규칙]<br/>notice.kind in booking, time_change, offer<br/>and notice.at ≤ now?"}
    P1 -- 예 --> J_PAST["J_PAST<br/>none: 이미 지난 일정 · 시나리오 F3"]
    P1 -- 아니오 --> M["M [규칙]<br/>후보 찾기 4.2<br/>found · live 만들기"]
    M --> K{"K [규칙]<br/>notice.kind"}
    K -- booking --> B1G["→ 차트 B · B1"]
    K -- place_change --> L1G["→ 차트 O · L1"]
    K -- "time_change · offer" --> T1G["→ 차트 O · T1"]
    K -- cancelled --> X1G["→ 차트 O · X1"]
    K -- cancel_withdrawn --> W1G["→ 차트 O · W1"]
    K -- rebooked --> Y1G["→ 차트 O · Y1"]
    K -- 그 밖 --> J_OTHER["J_OTHER<br/>none: 처리하지 않는 소식"]
```

### 3.2 차트 B: 새 예약 메일 (`kind == booking`)

```mermaid
flowchart TD
    B1{"B1 [규칙]<br/>gone(취소됐고 weak 아님)이 있고<br/>provenance[gone0].status_by 있고 ≠ user<br/>and (live 없음 or live0 == weak)?"}
    B1 -- 예 --> B1B{"B1B [규칙]<br/>취소보다 먼저 보낸, 취소된 바로 그 예약의 메일인가?<br/>(예약번호가 같음 · 번호를 모르면 시각이 같음)"}
    B1B -- 예 --> J_B1N["J_NONE_B1<br/>none: 취소되기 전에 보낸 예약 메일"]
    B1B -- 아니오 --> J_B1["J_RESTORE_B1<br/>restore · 대상 gone0 · value = notice.at · 시나리오 H2"]
    B1 -- 아니오 --> B2{"B2 [규칙]<br/>live가 비었나?"}
    B2 -- 예 --> J_B2["J_ADD<br/>add · value = notice.at · 시나리오 F4·A3"]
    B2 -- 아니오 --> B3{"B3 [규칙]<br/>live0 등급 == exact?"}
    B3 -- 예 --> J_B3["J_MERGE_B3<br/>merge · 대상 live0"]
    B3 -- 아니오 --> B4{"B4 [규칙]<br/>live0 등급 == ref?"}
    B4 -- 예 --> C1G["→ 차트 C · C1<br/>대상 = live0"]
    B4 -- 아니오 --> B5{"B5 [규칙]<br/>live0 == strong and same_kind<br/>and same의 개수 == 1?"}
    B5 -- 예 --> C1G
    B5 -- 아니오 --> J_B6["J_SAME<br/>same_item · 대상 candidates0<br/>extra.others = 나머지 · 시나리오 H3·A1"]
```

### 3.3 차트 O: 장소·시각 변경·취소·철회·재예약

```mermaid
flowchart TD
    L1{"L1 [규칙]<br/>live가 비었나?"}
    L1 -- 예 --> J_L1["J_NONE_L1<br/>none: 맞는 예약이 없어 보류"]
    L1 -- 아니오 --> L2{"L2 [규칙]<br/>norm(live0.location) == norm(notice.location)?"}
    L2 -- 예 --> J_L2["J_MERGE_L2<br/>merge: 같은 장소"]
    L2 -- 아니오 --> J_L3["J_RELOCATE<br/>relocate · extra.location · 시나리오 H4"]

    T1{"T1 [규칙]<br/>live가 비었나?"}
    T1 -- 예 --> J_T1["J_NONE_T1<br/>none: 맞는 예약이 없어 보류"]
    T1 -- 아니오 --> T2{"T2 [규칙]<br/>notice.kind == offer?"}
    T2 -- 예 --> J_T2["J_OFFER<br/>offer · value = notice.at · 시나리오 B3"]
    T2 -- 아니오 --> C1G["→ 차트 C · C1<br/>대상 = live0"]

    X1{"X1 [규칙]<br/>live가 비었나?"}
    X1 -- 예 --> J_X1["J_NONE_X1<br/>none: 이미 취소했거나 맞는 예약 없음"]
    X1 -- 아니오 --> X2{"X2 [규칙]<br/>notice.reservation_id in<br/>provenance[live0].old_refs?"}
    X2 -- 예 --> J_X2["J_NONE_X2<br/>none: 예전 예약번호의 취소 · 시나리오 H2"]
    X2 -- 아니오 --> X3{"X3 [규칙]<br/>provenance[live0].status == booked<br/>and status_at > notice.observed_at?"}
    X3 -- 예 --> J_X3["J_NONE_X3<br/>none: 더 늦게 보낸 예약 유지가 이미 옴 · 시나리오 D4"]
    X3 -- 아니오 --> J_X4["J_CANCEL<br/>cancel · 대상 live0 · 시나리오 D2·D3"]

    W1{"W1 [규칙]<br/>gone(취소됐고 weak 아님)이 비었나?"}
    W1 -- 예 --> W1B{"W1B [규칙]<br/>found에 exact·ref가 있나?"}
    W1B -- 예 --> J_W1["J_MERGE_W1<br/>merge · extra.status = booked<br/>먼저 보낸 취소를 막음"]
    W1B -- 아니오 --> J_W1N["J_NONE_W1<br/>none: 맞는 예약이 없어요"]
    W1 -- 아니오 --> W2{"W2 [규칙]<br/>provenance[gone0].status_by<br/>없음 or == user?"}
    W2 -- 예 --> J_W2["J_NONE_W2<br/>none: 사용자가 취소한 일정 · 시나리오 D1"]
    W2 -- 아니오 --> W3{"W3 [규칙]<br/>provenance[gone0].status_at ≥ notice.observed_at?"}
    W3 -- 예 --> J_W3["J_NONE_W3<br/>none: 취소 뒤에 온 소식이 아님"]
    W3 -- 아니오 --> J_W4["J_RESTORE_W4<br/>restore · value 없음 · 시나리오 D4"]

    Y1{"Y1 [규칙]<br/>live 중 flight가 없나?"}
    Y1 -- 예 --> J_Y1["J_NONE_Y1<br/>none: 맞는 항공편 없음"]
    Y1 -- 아니오 --> Y2{"Y2 [규칙]<br/>notice.new_flight and notice.at 둘 다 있나?"}
    Y2 -- 아니오 --> J_Y2["J_NONE_Y2<br/>none: 새 편 확인 필요"]
    Y2 -- 예 --> J_Y3["J_REBOOK<br/>rebook · 대상 첫 flight · 시나리오 C6"]
```

### 3.4 차트 C: 같은 예약의 값 비교 (B4·B5·T2에서 옴)

```mermaid
flowchart TD
    C1{"C1 [규칙]<br/>notice.at이 없나?"}
    C1 -- 예 --> J_C1["J_NONE_C1<br/>none: 바뀐 시각을 읽지 못함"]
    C1 -- 아니오 --> C2{"C2 [규칙]<br/>item.time == notice.at?"}
    C2 -- 예 --> J_C2["J_MERGE_C2<br/>merge: 같은 값"]
    C2 -- 아니오 --> C3{"C3 [규칙]<br/>row.source in email, vendor_reply<br/>and row.observed_at == notice.observed_at<br/>and row.event_id ≠ notice.event_id?"}
    C3 -- 예 --> J_C3["J_NOTIFY<br/>notify: 같은 시각 다른 값 · 시나리오 H6"]
    C3 -- 아니오 --> Z1{"Z1 [규칙]<br/>앱 값과 소식이 같은 계열이고<br/>말한 시각이 다른가? (4.10)"}
    Z1 -- 예 --> Z1B{"Z1B [규칙]<br/>앱 값이 더 늦게 말했나?"}
    Z1B -- 예 --> J_Z["J_NONE_Z<br/>none: 늦게 온 옛 소식 · 지금 일정 유지 · 시나리오 B4·F1"]
    Z1B -- 아니오 --> C4
    Z1 -- 아니오 --> Z2{"Z2 [규칙]<br/>계열이 다르고 권한이 낮은 쪽이<br/>더 늦게 다른 값을 말했나?"}
    Z2 -- "예 · 확인 필요" --> C4
    Z2 -- 아니오 --> Z3{"Z3 [규칙]<br/>권한이 높은 쪽이 앱 값인가?<br/>(같은 계열·같은 시각이면 Z4)"}
    Z3 -- 예 --> J_Z
    Z3 -- 아니오 --> C4["C4 [규칙]<br/>앞말 고르기 4.9: claimed → 사용자 값 → 메일"]
    C4 --> J_C4["J_UPDATE<br/>update · value = notice.at · 시나리오 A2·A4·H5"]
```

### 3.5 차트 Q: 카드 정리 (모든 `J_…`가 여기로)

```mermaid
flowchart TD
    Q0{"Q0 [규칙]<br/>J의 action"}
    Q0 -- merge --> T_MERGE["T_MERGE [규칙]<br/>provenance_update만 · 카드 없음 · Q1"]
    Q0 -- none --> T_NONE["T_NONE [규칙]<br/>사유만 · 카드 없음"]
    Q0 -- notify --> T_NOTIFY["T_NOTIFY [사람]<br/>채팅 안내만 · Q5"]
    Q0 -- "카드 action" --> Q2{"Q2 [규칙]<br/>key in declined_keys?"}
    Q2 -- 예 --> T_DECLINED["T_DECLINED [규칙]<br/>none: 전에 거절한 내용 · 시나리오 H9"]
    Q2 -- 아니오 --> Q3{"Q3 [규칙]<br/>item_id가 있고 pending_cards에<br/>같은 item_id 카드가 있나?"}
    Q3 -- 아니오 --> Q4
    Q3 -- 예 --> Q3A{"Q3A [규칙]<br/>둘 다 update이고 observed_at 같고 value 다름?"}
    Q3A -- 예 --> T_TIE["T_TIE [사람]<br/>이전 카드 닫고 notify 안내 · 시나리오 H6"]
    Q3A -- 아니오 --> Q3B{"Q3B [규칙]<br/>이전 = booking 소식의 update·same_item·restore<br/>and 이번 = cancel and 예약번호 다름?"}
    Q3B -- 예 --> T_KEEP["T_KEEP [사람]<br/>새 카드 없음 · 이전 카드 문구에 REF1 · 시나리오 H2"]
    Q3B -- 아니오 --> Q3C{"Q3C [규칙]<br/>이전 = cancel and 이번 = booking 소식의<br/>update·same_item·restore and 예약번호 다름?"}
    Q3C -- 예 --> Q3D["Q3D [규칙]<br/>이전 카드 닫고 이번 문구에 REF2 · 시나리오 H2"]
    Q3C -- 아니오 --> Q3E["Q3E [규칙]<br/>이전 카드 닫기 · 시나리오 H1"]
    Q3D & Q3E --> Q4{"Q4 [규칙]<br/>action == update이고 시각은 같고 날짜만 d일 옮김<br/>and 다른 일정의 같은 d일 카드가 떠 있나?"}
    Q4 -- 예 --> T_BULK["T_BULK [사람]<br/>그 카드들 닫고 bulk 카드 · 시나리오 H12"]
    Q4 -- 아니오 --> T_CARD["T_CARD [사람]<br/>J의 카드 띄우기 · Q6"]
```

Q3에서 같은 일정의 이전 카드가 여럿이면 Q3A~Q3E를 카드마다 차례로 본다. T_TIE 뒤에 남은 이전 카드는 모두 닫는다.

### 3.6 차트 A: 사용자가 카드에 답함 (`input.answer`)

```mermaid
flowchart TD
    A0{"A0 [규칙]<br/>answer.card_id가 pending_cards에 있나?"}
    A0 -- 아니오 --> T_404["T_404 [사람]<br/>더 새 소식이 있어 닫혔어요 · 시나리오 H1"]
    A0 -- 예 --> A1{"A1 [규칙]<br/>answer.ok == true?"}
    A1 -- 아니오 --> A1B{"A1B [규칙]<br/>카드 action == same_item?"}
    A1B -- 아니오 --> T_DEC["T_DECLINE [사람]<br/>바뀐 것 없음 · 열쇠를 declined_keys에"]
    A1B -- 예 --> T_NEXT["T_NEXT [사람]<br/>열쇠 기록 + 다음 후보 SAME 카드<br/>후보 없으면 ADD2 카드 · 시나리오 H3"]
    A1 -- 예 --> A2{"A2 [규칙]<br/>action == bulk?"}
    A2 -- 예 --> A2B{"A2B [규칙]<br/>모든 부분의 대상 revision이 그대로인가?"}
    A2B -- 아니오 --> T_409["T_409 [사람]<br/>그새 일정이 바뀌었어요"]
    A2B -- 예 --> A3B
    A2 -- 아니오 --> A3{"A3 [규칙]<br/>대상이 있는데 없어졌거나 revision이 다른가?"}
    A3 -- 예 --> T_409
    A3 -- 아니오 --> A3B{"A3B [규칙]<br/>value ≤ now and action in<br/>add, update, same_item, rebook, offer?<br/>(bulk는 부분마다 봄)"}
    A3B -- 예 --> T_409P["T_409_PAST [사람]<br/>이미 지난 시각이라 바꾸지 않음"]
    A3B -- 아니오 --> T_APPLY["T_APPLY [사람]<br/>8절 표대로 적용 + 출처 기록 + 연쇄 재계산"]
```

## 4. 판정 단계표

조건은 위에서부터 보고 **처음 참인 줄에서 멈춘다.** "→"는 결과다.

### 4.1 앞 검사

| ID | 조건 | → |
|---|---|---|
| P0 | `notice.event_id`가 `seen_event_ids`에 있음 | 출력 없이 끝 (같은 메일 재수집, F2) |
| P1 | `notice.kind`가 booking·time_change·offer이고 `notice.at`이 있으며 `notice.at ≤ now` | `none`, 사유 "이미 지난 일정이라 바꾸지 않아요" |
| — | 그 밖 | M으로 |

### 4.2 M: 후보 찾기

`items`의 **모든 항목(취소된 것 포함)** 을 하나씩 본다. 한 항목에 대해 위에서부터 보고 처음 맞는 줄로 그 항목의 등급을 정한다.

| ID | 조건 | 등급 |
|---|---|---|
| M1 | `notice.item_id == item.id`, 또는 `notice.reservation_id`가 있고 `provenance[item].ref`와 같음 | `notice.at`이 있고 `item.time == notice.at`이면 **exact**, 아니면 **ref** |
| M2 | `notice.item_id`가 있음 (그런데 이 항목이 아님) | 후보 아님 |
| M3 | `notice.item_type == "flight"` | 항목이 flight이고 `item.flight == notice.flight`이고 (둘 중 시각이 없거나, 같은 날이거나, 소식이 booking이 아님)이면: 시각이 같으면 **exact**, 아니면 **strong**. 그 밖은 후보 아님 (항공은 편명으로만 맞춘다) |
| M4 | `kind_fits`가 아님 | 후보 아님 |
| M5 | `notice.at`이나 `item.time`이 없거나, 같은 날이 아님 | 후보 아님 (A5: 날짜가 다르면 다른 건) |
| M6 | `same_kind`이고 `norm(name) == norm(title)`이고 `item.time == notice.at` | **exact** |
| M7 | `same_kind`이고 `close(name, title)` | **strong** |
| M8 | `close(name, title)`이거나 `|item.time − notice.at| ≤ 2시간` | **weak** |
| — | 그 밖 | 후보 아님 |

정렬: 등급 순서(exact → ref → strong → weak), 같은 등급이면 `|item.time − notice.at|`이 작은 순(시각이 없으면 아주 예전 시각으로 계산).
`found` = 정렬된 후보 전부, `live` = 그중 `status != "cancelled"`.

### 4.3 B: 새 예약 메일 (`kind == "booking"`)

| ID | 조건 | → |
|---|---|---|
| B1 | `gone` = found 중 취소됐고 weak가 아닌 것. `gone`이 있고, `provenance[gone[0]].status_by`가 있으며 `"user"`가 아니고(없으면 user로 본다), live가 없거나 live 첫째가 weak | B1B로 |
| B1B | `provenance[gone[0]].status_at ≥ notice.observed_at`이고, `ref`와 `notice.reservation_id`가 둘 다 있으면 서로 같음, 하나라도 없으면 `gone[0].time == notice.at` | `none`, "취소되기 전에 보낸 예약 메일이라 그대로 둬요". 예약번호가 다르면 먼저 보냈어도 대체 예약이라 막지 않는다 |
| — | B1은 참, B1B는 거짓 | `restore` (대상 `gone[0]`, value = `notice.at`). 문구 9.RST1/9.RST2 (H2: 업체가 취소한 예약의 재확인·대체 예약) |
| B2 | live가 없음 | `add` (value = `notice.at`). 문구 9.ADD. 사용자가 취소한 예약과 이름이 같아도 되살리지 않고 새 예약으로 묻는다 |
| B3 | live 첫째가 exact | `merge`, 사유 "앱 일정과 모두 같은 예약이라 출처만 남겨요" |
| B4 | live 첫째가 ref | C1로 (대상 = live 첫째) |
| B5 | `same` = live 중 strong이고 same_kind인 것. live 첫째가 strong이고 same_kind이고 `len(same) == 1` | C1로 (대상 = live 첫째) |
| B6 | 그 밖 | `same_item`. `candidates` = `same`이 2개 이상이면 `same`, 아니면 live 중 strong·weak 전부. 대상 = `candidates[0]`, `extra.others` = 나머지 id들, value = `notice.at`. 문구 9.SAME. 자동으로 고르지 않는다 (H3, A1) |

### 4.4 L: 장소 변경 (`place_change`)

| ID | 조건 | → |
|---|---|---|
| L1 | live가 없음 | `none`, "맞는 예약이 없어 보류해요" |
| L2 | `norm(live[0].location) == norm(notice.location)` | `merge`, "같은 장소라 출처만 남겨요" |
| L3 | 그 밖 | `relocate` (대상 live[0], `extra.location` = `notice.location`). 문구 9.LOC |

### 4.5 T: 시각 변경·대안 제안 (`time_change`, `offer`)

| ID | 조건 | → |
|---|---|---|
| T1 | live가 없음 | `none`, "맞는 예약이 없어 보류해요" |
| T2 | `kind == "offer"` | `offer` (대상 live[0], value = `notice.at`). 문구 9.OFR. 예약 값은 그대로 |
| — | 그 밖 | C1로 (대상 live[0]) |

### 4.6 X: 취소 (`cancelled`)

| ID | 조건 | → |
|---|---|---|
| X1 | live가 없음 | `none`, "이미 취소했거나 맞는 예약이 없어요" |
| X2 | `notice.reservation_id`가 `provenance[live[0]].old_refs`에 있음 | `none`, "새 예약번호로 바뀐 예전 예약의 취소라 그대로 둬요" (H2) |
| X3 | `provenance[live[0]].status == "booked"`이고 `status_at > notice.observed_at` | `none`, "취소보다 늦게 보낸 '예약 유지' 소식이 이미 와서 그대로 둬요" (D4) |
| X4 | 그 밖 | `cancel` (대상 live[0]). `vendor_requests`에 `{item_id: 대상, cancel: true}`가 있으면 문구 9.CXL의 앞말은 "요청한 취소가 확인됐어요"(D3), 없으면 "{label} 예약이 취소됐다는 메일이 왔어요" |

### 4.7 W: 취소 철회 (`cancel_withdrawn`)

| ID | 조건 | → |
|---|---|---|
| W1a | `gone`(found 중 취소됐고 weak 아님)이 없고, found 중 exact·ref가 있음 | `merge` (대상 그 첫째), `extra.status = "booked"`. 아직 취소 전이라 기억만 해서 **먼저 보낸 취소 메일**을 X3에서 막는다 |
| W1b | `gone`이 없음 | `none`, "맞는 예약이 없어요" |
| W2 | `provenance[gone[0]].status_by`가 `"user"`이거나 없음 | `none`, "사용자가 취소한 일정이라 되살리지 않아요" (D1) |
| W3 | `provenance[gone[0]].status_at ≥ notice.observed_at` | `none`, "취소 뒤에 온 소식이 아니라 그대로 둬요" |
| W4 | 그 밖 | `restore` (대상 gone[0], value 없음). 문구 9.RST3 |

### 4.8 Y: 항공 재예약 (`rebooked`)

| ID | 조건 | → |
|---|---|---|
| Y1 | live 중 flight가 없음 | `none`, "맞는 항공편이 없어 보류해요" |
| Y2 | `notice.new_flight`나 `notice.at`이 없음 | `none`, "새 편의 편명·도착 시각을 확인해야 해서 보류해요" |
| Y3 | 그 밖 | `rebook` (대상 live 중 첫 flight, value = `notice.at`). 문구 9.RBK |

### 4.9 C: 같은 예약의 값 비교

대상 항목을 `item`, `old = item.time`, `row = provenance[item.id]`(없으면 빈 기록)이라 한다.

| ID | 조건 | → |
|---|---|---|
| C1 | `notice.at`이 없음 | `none`, "바뀐 시각을 읽지 못해 보류해요" |
| C2 | `old == notice.at` | `merge`, "같은 값이라 출처만 남겨요" |
| C3 | `row.source`가 email·vendor_reply이고 `row.observed_at == notice.observed_at`이고 `row.event_id != notice.event_id` | `notify`. 안내 9.TIE1. 받은 순서로 정하지 않는다 (H6) |
| Z | 4.10 값 판정 | Z가 **유지**면 `none`, 사유 "{Z 사유} · 늦게 온 옛 소식이라 지금 일정을 유지해요". 그 밖(새 값, 확인 필요)은 C4로 |
| C4 | 그 밖 | `update` (value = `notice.at`, reason = Z 사유). 문구 9.UPD |

C4의 앞말(먼저 맞는 것):
1. `row.claimed.value == notice.at` → "말씀하신 {new} 변경이 업체 소식으로 확인됐어요." (H5)
2. `row.source == "user"`, 또는 `row.source`가 없고 `item.type == "appointment"` → "앱에서 직접 정한 {old}과 메일의 {new}가 달라요." (A2·A4)
3. 그 밖 → "{label} 메일에 {new}로 바뀌었다고 와 있어요."

`{old}`·`{new}`는 `old`와 `notice.at`의 날짜(여행지 기준)가 다르거나 `old`가 없으면 `hmd`, 같으면 `hm`로 쓴다(H4). `old`가 없으면 "미상".

### 4.10 Z: 값 판정 (Conflict Resolver를 두 주장으로 줄인 것)

주장 둘을 만든다.
- **앱 값**: 출처 = `row.source`. 없으면 appointment는 `user`, 그 밖은 `email`. 대상이 항공이고 출처가 `user`면 `email`로 본다. 말한 시각 = `row.observed_at`, 없으면 아주 예전.
- **소식 값**: 출처 = `notice.source`(vendor_reply 또는 email). 말한 시각 = `notice.observed_at`.

`email`은 모두 발신 확인된 메일(email_verified)로 본다(확인 안 된 메일은 5절에서 이미 버렸다).

| 대상 | 권한 (앞이 높다) | 계열 (같은 곳이 보낸 소식) |
|---|---|---|
| 항공 | kac(공항) > email > sms | kac = 공항 · email·sms = 항공사 |
| 그 밖 예약 | vendor_reply > email > user | vendor_reply·email = 업체 · user = 사용자 |

권한표에 없는 출처의 주장은 값으로 쓰지 않는다.

| ID | 조건 | → |
|---|---|---|
| Z1 | 두 주장이 같은 계열이고 말한 시각이 다름 | 늦게 말한 쪽이 정정. 앱 값이 더 늦으면 **유지**, 사유 "{앱 출처}의 더 늦은 소식이에요". 소식이 더 늦으면 **새 값** |
| Z2 | 계열이 다름: 권한이 높은 쪽을 고른다. 낮은 쪽이 **더 늦게** 다른 값을 말했으면 | **확인 필요** (예약: "{높은 쪽} 뒤에 온 {낮은 쪽}가 다른 값을 말해요 · 어느 쪽이 맞는지 확인해 주세요") |
| Z3 | 계열이 다르고 높은 쪽이 같거나 더 늦음 | 높은 쪽이 앱 값이면 **유지**, 소식이면 **새 값**. 사유 "{높은 쪽}가 {낮은 쪽}보다 우선해요" |
| Z4 | 같은 계열·같은 시각 (C3에 안 걸린 경우: 같은 event_id) | 권한이 높은 쪽. 권한도 같으면 **확인 필요** |

**유지**만 `none`이다. 확인 필요도 사용자에게 묻는 update 카드가 된다. 예: 사용자가 14:00에 직접 넣은 값 뒤에 10:00 발송 메일이 늦게 도착하면 Z2(확인 필요) → 9.UPD 카드의 앞말 2번.

## 5. 받기: 메일 → 소식

### 5.1 어느 메일을 보나

**개인 Gmail에서 선택한 예약의 업체 회신(#353)**

여행을 만들 때 확인된 발신자와 예약번호 또는 Gmail 대화 식별자를 조합한 해시를 일정별로 남긴다. 기존 여행에 이 연결 정보가 없으면 업체 이름만 보고 회신을 연결하지 않는다.

앱에서 Gmail 연결을 유지한 채 여행을 조회할 때 변경 공지를 먼저 읽는다. 한 번에 읽는 8통 중 남는 자리에 등록 발신자의 인수·입실·저녁 관련 회신을 채운다. 앱을 닫은 동안의 항공편 감지 범위는 유지한다.

- 기존 변경 검색에서 항공편 공지와 문의 중인 업체의 회신은 기존 관문이 먼저 처리한다. 추가 검색에서만 찾은 메일은 업체 회신 확인에만 사용한다.
- 발신자와 예약번호가 일치해야 한다. 답장에 번호가 없을 때만 같은 발신자의 같은 대화를 확인한다. 인용문, 예약보다 오래된 메일, 대상이 여러 개인 회신은 제외한다.
- 예약일과 그다음 날의 명시된 시각을 확인한다. 확정된 렌터카 픽업·식당 예약 시각과 숙소 체크인 마감 변경, 장소 변경은 확인 카드로 보낸다. 가능 시간·불가·단순 마감 안내는 루티 화면에만 표시한다. 일반 검색에서 해석하지 못한 회신은 기존 예약 판정에 넘긴다.
- 같은 예약의 기존 확정을 명시적으로 번복하면 시각을 생략해도 이전 카드를 닫고 승인할 때 다시 검사한다. 특정 시각만 거절하면 그 시각만 막고, 이후 새로 확정된 시각은 유지한다.
- ‘14:30 이전 방문 불가’는 14:30 픽업 거절로 보지 않는다. ‘23:00까지 연장 불가’는 연장 철회로 보고 철회된 마감까지의 여유 시간 대신 재확인을 안내한다. 변경 요청이나 조건문으로는 승인 카드를 만들지 않는다.
- 변경 요청에 따라 처리했다는 확정 회신은 카드로 보여 준다. 추가 변경 금지와 방문 시각 제한은 기존 확정을 유지한다. 연장 가능 안내만으로 마감이나 여유 시간을 바꾸지 않는다.
- 한 회신에 현재 마감과 연장 문의가 함께 있으면 둘 다 표시한다. 여유 시간은 현재 마감을 기준으로 계산하고 연장 시각에는 ‘업체 확인 중’을 붙인다.
- 업체가 시각을 변경했다고 해도 다음 문장에서 아직 확정되지 않았거나 승인 대기 중이라고 밝히면 카드를 만들지 않는다. 결제해야 변경이 확정되거나 미결제 시 원래 시각으로 돌아가는 경우도 같다.
- 확정 뒤에 붙은 방문 방법, 요청 물품, 기존 요금 유지, 결제 방법 안내는 예약번호 유무와 관계없이 변경 카드를 유지한다. 결제·조식만 별도로 확인하거나 취소가 불가하다는 안내도 확정을 뒤집지 않는다.
- 예약 변경 카드의 항공편 안내는 제안된 날짜와 시각을 기준으로 계산한다. 숙소 마감이 06시 전이면 전날 도착편도 다음 항공편 출발 전까지 연결한다. 승인 전에 항공편 소식으로 안내가 달라지면 이전 카드를 닫고 새 카드로 다시 확인한다. 사용자가 승인할 때까지 원래 일정은 유지한다.
- 숙소 마감이 18시 이후이고 06시 전으로 연장되면 다음 날로 계산한다. ‘1월 15일 22:00에서 00:30’은 16일이다. 새 시각에 날짜를 명시하면 그 날짜를 따른다. 승인 뒤에도 원래 도착일의 최신 항공편 시각으로 여유 시간을 계산한다.
- 여행을 다시 열면 같은 숙소의 변경 이력을 거슬러 자정을 넘기기 전의 마감일을 찾는다. 숙소 마감 변경을 승인했을 때만 해당 회신의 수신 시각을 예약 연결 정보에 남긴다. 같은 회신은 여유 시간을 다시 계산하고, 그보다 오래된 회신은 마감을 덮어쓰지 않는다. ‘연장해 드릴 수 있습니다’, ‘연장해 드릴까요?’는 확정이 아닌 제안으로 안내한다.
- 체크인 마감까지 남은 분은 해당 날짜에 도착하는 항공편을 하나로 특정할 수 있을 때만 계산한다. 수하물 수령과 이동 시간은 포함하지 않는다.

| ID | 조건 | → |
|---|---|---|
| R1 | 발신이 확인되지 않은 메일 | 버림 (H7) |
| R2a | 관문이 항공 재예약으로 읽음 | R5 |
| R2b | 관문 이벤트가 아님 / 예약 취소로 읽음 / 문의하지 않은 업체의 회신 | R3 (`source` = 업체 회신이면 vendor_reply, 아니면 email) |
| R2c | 문의한 업체의 회신 (관문을 통과한 vendor_reply) | 관문 판단은 그대로 하고, 회신 본문을 R3 (`source = vendor_reply`, `item_id` = 문의한 예약) |
| R3 | 5.2 규칙으로 소식이 나옴 | 그 소식 |
| R4a | R3에서 소식이 없고 관문 사유가 "예약 메일"로 시작하고, **시연 Gmail 여행** | 예약 읽기(모델)로 새 예약 소식을 만든다 (5.3) |
| R4b | 같은 조건이고, **로그인한 사용자의 개인 Gmail 여행** | 예약 읽기(규칙, 모델 없음)로 새 예약 소식을 만든다 (5.3) |

로그인한 사용자의 메일은 시연 모델·공용 기억·다시 읽기 목록으로 보내지 않는다(`gmail_api._booking_mail`의 `personal`). 그래서 여행 중 소식은 모두 규칙으로만 읽는다.

**R6 못 읽은 개인 메일 알리기** (`gmail_api._note_unread`). 개인 Gmail 여행에서 R3과 R4b로 아무 소식도 나오지 않은 메일은, 아래를 모두 만족하면 채팅으로 한 번 알린다: "메일 {n}통을 자동으로 읽지 못했어요: {제목들}. 메일을 직접 확인하고, 예약이 새로 생겼거나 바뀌었으면 일정에 반영해 주세요." 일정과 카드는 그대로다.
- 발신이 확인된 메일이고(R1), 여행을 만든 뒤에 왔다. 그 전 메일은 여행을 만들 때 이미 봤다.
- 새 예약 메일로 보이거나(제목이 회신·취소·변경인 것은 제외), 본문에 이 여행의 편명·예약 이름·예약번호가 있다. 직접 넣은 약속 이름은 "카페"처럼 흔해서 보지 않는다.
- 전에 알린 메일이 아니다.

### 5.2 R3: 변경 문장 규칙 (모델 없이)

**대상 찾기** (항공편은 처음부터 뺀다. 나머지 중 처음 맞는 것): ① `item_id`가 주어짐 → 그 항목(없으면 소식 없음, ②③으로 가지 않음) ② 본문의 첫 예약번호가 `provenance[*].ref`와 같은 항목 ③ `norm(name)`이 `norm(본문)`에 들어 있는 것이 **딱 하나**. 못 찾으면 소식 없음.

**종류 정하기** (위에서부터, 처음 맞는 것. 철회를 취소보다 먼저 본다: "취소가 철회되었습니다"):

| 순서 | 본문 조건 (부록 A의 패턴) | 소식 |
|---|---|---|
| 1 | 취소 철회·예약 유지 (`WITHDRAWN`) | `cancel_withdrawn` |
| 2 | 취소 완료 (`CANCELLED`) | `cancelled` |
| — | 대상의 대표 시각이 없음 | 소식 없음 |
| 3 | 장소 변경 (`PLACE`) | `place_change`, location = 잡힌 장소 |
| 4 | "불가"류가 없고 날짜 변경 (`DATE_DONE`) | `time_change`, at = 그 월·일(+시각, 없으면 원래 시각). 없는 날짜면 소식 없음 |
| 5 | "불가"류가 있고 가능 시각 (`CAN`) | `offer`, at = 원래 날짜의 그 시각 |
| 6 | "불가"류가 없고 확정 시각 (`DONE`) | `time_change`, at = 원래 날짜의 그 시각 |
| — | 그 밖 | 소식 없음 (기존 관문 판단 그대로) |

공통 값: `item_type` = 항목 종류(appointment는 event), `title` = `name(item)`, `item_id` = 대상, `reservation_id` = 본문의 첫 예약번호, `observed_at` = 메일 수신 시각, `event_id` = `"EVT-" + 메일 ID 대문자`(R2c는 관문 이벤트의 시각과 ID를 그대로 쓴다).
4번과 6번은 바로 뒤에 `NOT_DONE`이 오면 소식이 아니다: "14:30으로 변경 가능합니다", "변경했는지 확인 중", "변경 완료 전", "변경됐다는 안내는 잘못".

**메일의 시각 읽기** (업체 변경 메일·예약 메일·항공 공지 모두 `tools/clock.py`의 `hhmm`. 비교 테스트 `tests/test_one_answer.py`)

| 메일의 말 | 읽는 법 |
|---|---|
| "14:30", "14시 30분", "오후 2:30", "오후 2시 30분", "2:30 PM", "저녁 8시 반" | 24시간제 시각 하나로 |
| "밤 12시", "자정", "24:00" | 다음 날 00:00 |
| 날짜 없이 밤 예약(18시 이후)을 새벽(6시 전)으로 변경 | 다음 날. 새벽 예약을 밤으로 옮기면 전날 |
| 변경 메일의 "8시", "8:30"(오전·오후 없음) | 원래 시각에 가까운 쪽으로 읽고, 카드에 "메일에 오전·오후가 없어 오후로 읽었어요. 맞을 때만 승인해 주세요."를 붙인다. 같은 줄에 "14:30"·"09:00"이 있으면 24시간제로 쓴 메일로 본다 |
| 예약 메일의 "8시"(오전·오후 없음) | 읽지 않는다. 예약 카드에서 사용자가 확인한다 |

### 5.3 R4·R5: 새 예약과 재예약 읽기

- **R4a 시연 Gmail (모델)**: 예약 카드 읽기(#113)를 메일당 한 번 하고 결과를 기억한다. 읽기에 실패하면 일정은 그대로 두고 다음 확인 때 다시 읽는다(최대 3번, H8).
- **R4b 개인 Gmail (규칙, `personal_gmail.read_booking`)**: "픽업 일시: 5월 24일 19:00"처럼 이름표가 붙은 날짜와 시각만 읽는다. 날짜나 시각이 없거나, 숙소인데 체크인 마감이 없으면 소식 없음. 제목이 회신이거나 제목에 취소·결항·변경이 있으면 새 예약으로 읽지 않는다. 못 읽은 메일은 **다시 읽지 않고 사용자에게 알린다**(R6). 예약번호는 읽지 않으므로 소식의 `reservation_id`가 없다(5.2의 변경·취소 소식에는 있다).
- **R4 공통**: 카드가 여행 밖(excluded)이거나 종류가 other거나 시각이 없으면 소식 없음. 숙소는 체크인 마감(없으면 시작) 시각을 쓴다. 메일에 예약번호가 둘 이상이거나 `MULTI` 패턴이 맞으면 `note` = "이 메일에는 예약이 여러 건 있어 보여요. 한 건만 읽었으니 나머지는 메일에서 확인해 주세요." (H13). 예약자 이름으로 거르지 않는다(H10).
- **R5 재예약**: 모델이 읽은 재예약 메일에서만 나온다. 개인 Gmail 여행에서는 모델로 읽지 않으므로 이 소식 대신 R6으로 알린다. 새 편명·도착 시각·날짜를 모두 읽었고, 같은 날 여행에 새 편명과 다른 항공편이 딱 하나일 때만 `rebooked` 소식(flight = 원래 편, new_flight = 새 편, at = 새 편 도착).

## 6. 카드 정리 (판정 뒤, `api._booking_sync`)

| ID | 조건 | → |
|---|---|---|
| Q1 | action이 `merge` | `provenance_update`: 대상에 `source`·`observed_at`·`event_id`(소식 값)와 `ref`(reservation_id가 있으면)를 남긴다. `extra.status`가 있으면 `status`·`status_by`(= 소식 출처)·`status_at`(= observed_at)도 남기고, 이때 이미 있던 source·observed_at·event_id는 바꾸지 않는다. 끝 |
| Q2 | 카드가 필요한 action이고 열쇠가 `declined_keys`에 있음 | 출력 action `none`, 사유 "전에 거절한 내용이라 다시 묻지 않아요". 끝 (H9) |
| Q3 | `item_id`가 있고, `pending_cards` 중 같은 `item_id`가 있음 | 그 카드마다 아래 **짝 맞추기**. keep이면 끝 |
| Q4 | action이 `update`이고 바꾸는 값이 시각은 같고 날짜만 정수 일만큼 옮긴 것(`d`일) | `pending_cards` 중 다른 일정이면서 같은 `d`일 옮김인 update 카드, 또는 `extra.days == d`인 bulk 카드가 있으면: 그 카드들을 닫고(`close_cards`) 부분(bulk면 그 parts)과 이번 판정을 모아 `bulk` 카드. 문구 9.BULK (H12) |
| Q5 | action이 `notify` | `message`에 안내를 넣고 카드 없음 |
| Q6 | 카드가 필요한 action | `card_text`로 카드를 띄운다 |

**열쇠** `key` = `[action, 대상, value, extra.location]`. 대상 = `item_id`, 없으면 `[notice.item_type, norm(notice.title)]`. 코드는 이 네 값을 해시로 바꿔 비교한다. 다른 메일이 같은 값을 다시 말해도 열쇠가 같으면 다시 묻지 않는다. 값이 다르면 묻는다.

**짝 맞추기** (이전 카드 `old`, 이번 판정 `new`):

| 조건 | → |
|---|---|
| 둘 다 `update`이고 두 소식의 `observed_at`이 같고 value가 다름 | `old`를 닫고, `new`를 `notify`로 바꾼다. 안내 9.TIE2 (H6). 남은 이전 카드가 더 있으면 계속 짝 맞추기(그 카드들은 닫힌다) |
| `old`가 update·same_item·restore이고 그 소식이 booking이며, `new`가 `cancel`이고 두 예약번호가 다름 | **keep**: 새 카드를 띄우지 않는다. `old.extra.old_ref` = new의 예약번호, `old` 문구 끝에 9.REF1을 붙여 `edit_card`로 낸다 (H2) |
| `old`가 `cancel`이고, `new`가 update·same_item·restore이며 그 소식이 booking이고 두 예약번호가 다름 | `old`를 닫고, `new.extra.old_ref` = old의 예약번호, `new` 문구 끝에 9.REF2를 붙인다 (H2) |
| 그 밖 | `old`를 닫는다(`close_cards`). 예전 카드를 승인해 옛 값이 들어가지 않게 (H1) |

**서버를 다시 켜도 남는 것** (`trip_history.BookingMemory`). 개인 여행은 `provenance`, `declined_keys`(최근 100개), R6으로 알린 메일(최근 100개)을 `trip_memory.itinerary.bookings`에 함께 저장한다. 메일 제목·본문은 저장하지 않고, 예약번호와 열쇠는 해시로만 남긴다. `pending_cards`와 `seen_event_ids`는 저장하지 않는다. 다시 열면 최근 메일을 처음부터 다시 읽으므로 답하지 않은 카드는 다시 뜨고, 이미 답한 내용은 저장한 기록이 막는다. R6으로 알린 메일은 조회(GET) 때도 바로 저장한다(`Store.save_told`). 이때 여행 버전은 올리지 않아 떠 있던 카드의 승인을 막지 않는다. 그 밖에 메일만 받고 아무것도 바꾸지 않은 조회는 저장하지 않으므로, 카드 없이 합친 기록(merge)은 다음에 사용자가 무언가를 바꿀 때 함께 저장된다.

## 7. 판정에 쓰는 상수 한눈에

| 이름 | 값 |
|---|---|
| 근접 | 2시간 |
| 다시 읽기 | 3번 |
| 예전 예약번호 기억 | 최근 5개 |
| 자동 합치기 | exact(종류·이름·시각 모두 같음) 또는 C2(같은 예약이고 값이 같음)일 때만 |

## 8. 사용자 답 처리 (`api._confirm_booking`, `booking_sync.apply`)

| ID | 조건 | → |
|---|---|---|
| A0 | 카드가 `pending_cards`에 없음 (닫혔음) | 404 "더 새 소식이 있어 이 카드는 닫혔어요. 최신 알림을 확인해 주세요." |
| A1 | 거절 | "취소했어요. 바뀐 것은 없어요." 열쇠를 `declined_keys`에 넣는다. bulk는 부분마다 열쇠를 남긴다(같은 내용의 메일이 예약별로 다시 와도 묻지 않게). `same_item`이면: `extra.others` 중 아직 취소 안 된 첫 항목으로 다시 9.SAME(others = 나머지), 없으면 9.ADD2 add 카드 (H3) |
| A2 | 승인 + bulk | 모든 부분의 대상 revision이 그대로인지 먼저 보고, 하나라도 다르면 409. 아니면 부분을 차례로 A3~A4. 부분 하나라도 A3·A3B에 걸리면 일정도 출처도 하나도 바꾸지 않는다. "예약 {n}건을 모두 {|d|}일 옮겼어요." |
| A3 | 승인, 대상이 있는데 없어졌거나 revision이 다름 | 409 "그새 일정이 바뀌었어요. 최신 알림을 확인해 주세요." |
| A3B | 승인, value가 있고 value ≤ now이고 action이 add·update·same_item·rebook·offer | 409 "이미 지난 시각이라 바꾸지 않았어요." |
| A4 | 승인 | 아래 표대로 적용 → 변경 기록 한 줄 → 연쇄 영향 다시 계산 |

| action | 적용 | 출처 기록 |
|---|---|---|
| add | 새 항목 `MAIL-n`(n = 기존 MAIL- 수 + 1). 숙소 → hotel(checkin_until), 입장권 → ticket(at), 그 밖 → appointment(렌터카면 이름 끝에 " 픽업", added_by = booking_mail) | 소식 출처·시각·event_id·예약번호 |
| update | 대표 시각 = value, revision +1 | 같음. `claimed` 지움. `old_ref`(또는 예약번호가 바뀌었으면 예전 ref)를 `old_refs`에 |
| same_item | update와 같고, 약속이 숙소·입장권 예약이면 종류도 바꾼다. 이름 = 소식 제목(렌터카면 " 픽업"), added_by = booking_mail | update와 같음 |
| relocate | location = `extra.location`, 좌표(coords·place_coords·lat·lng)를 지운다, revision +1 | 소식 출처 |
| cancel | status = cancelled, revision +1 | `status=cancelled`, `status_by` = 소식 출처 |
| restore | status = booked, value가 있고 다르면 대표 시각도, revision +1 | `status=booked`, `status_by`·`status_at` = 소식 출처·시각, `ref`·`old_refs` 갱신. value가 있으면(새 예약 메일, B1) `source`·`observed_at`·`event_id`도 소식 값으로 바꾸고, 없으면(취소 철회, W4) 이미 있던 값을 그대로 둔다 |
| rebook | flight = 새 편, arrive = value, depart·departure_airport 지움, revision +1 | 소식 출처 |
| offer | 일정은 그대로. 업체 재요청을 모의 발송으로 기록 | 없음 |

## 9. 카드·안내 문구 틀 (글자 그대로)

`{note}`는 `notice.note`가 있으면 앞에 공백 하나를 두고 붙이고, 없으면 지운다.

| ID | 문구 |
|---|---|
| ADD | `새 {label} 예약을 찾았어요: {title} {hmd(at) 또는 "시각 미상"}. 일정에 추가할까요?{note}` |
| ADD2 | `그럼 새 {label}으로 볼게요: {title} {hmd(at) 또는 "시각 미상"}. 일정에 추가할까요?{note}` |
| SAME | `{앞말}{label} 예약 메일 '{title} {hm(at)}'이(가) 앱 일정 '{name}'({hm(old) 또는 "시각 미상"})과 같은 예약인가요? 같으면 메일의 예약 정보로 바꿔요.{note}`, 앞말 = others가 있으면 `비슷한 일정이 {len(others)+1}개예요. `, 없으면 빈칸 |
| UPD | `{C4 앞말} {name}을(를) {old} → {new}로 바꿀까요?{note}` |
| RST1 | (B1, 값이 같음) `취소됐던 {name} 예약이 다시 확인됐어요. 앱 일정을 되살릴까요?{note}` |
| RST2 | (B1, 값이 다름) `취소된 {name} 대신 새 예약({title} {hmd(at)})이 왔어요. 일정을 되살려 새 예약 정보로 바꿀까요?{note}` |
| RST3 | (W4) `{name} 예약이 다시 유지된다는 메일이 왔어요. 앱 일정을 되살릴까요?` |
| LOC | `{name}의 장소가 '{location}'(으)로 바뀌었다는 소식이 왔어요(지금: {현재 장소}). 일정의 장소를 바꿀까요?` (현재 장소가 없으면 괄호째 뺀다) |
| OFR | `업체가 {name}을(를) {hm(at)}에는 할 수 있다고 해요. {hm(at)}로 다시 요청할까요? 예약은 업체가 확정할 때까지 그대로예요.` |
| CXL | `{앞말}: {name}. 앱 일정에서도 취소할까요?` |
| RBK | `항공편이 {name}에서 {new_flight}(도착 {hmd(at)})로 바뀌었다는 메일이 왔어요. 일정의 항공편을 바꿀까요?` |
| BULK | `예약 {n}건이 모두 {d}일 미뤄졌어요: {이름들, 쉼표}. 여행 날짜가 바뀐 것 같아요. 모두 바꿀까요?` (d < 0이면 `{|d|}일 당겨졌어요`) |
| TIE1 | `{name}에 대해 같은 시각에 보낸 소식이 서로 달라요({hm(old) 또는 "미상"} / {hm(at)}). 업체에 확인해 주세요. 일정은 그대로 둬요.` |
| TIE2 | `{title}에 대해 같은 시각에 보낸 소식이 서로 달라요({hm(old.value)} / {hm(new.value)}). 업체에 확인해 주세요. 일정은 그대로 둬요.` |
| REF1 | ` 예전 예약번호({예약번호 또는 "이전 예약"})의 취소 메일도 왔어요. 바꾸면 예전 예약은 정리돼요.` |
| REF2 | ` 예전 예약번호({예약번호 또는 "이전 예약"})는 취소됐다고 와 있어요. 바꾸면 예전 예약은 정리돼요.` |

## 10. 사용자 경로 (소식이 아닌 입력)

| ID | 들어오는 것 | 규칙 |
|---|---|---|
| U1 | 화면·챗봇·근처 추천·Slack 새 약속으로 일정 추가 | 같은 날, 취소 안 된 항목 중 `close(이름)`이고 시각까지 같은 것이 있으면 **추가하지 않는다**: "이미 있는 일정이에요: …" (G1·G3). 화면 추가였으면 그 항목 출처에 `also: ["user"]`를 남긴다(H11). 같은 날 `close(이름)`이거나 종류 힌트(부록 A `HINT`)가 맞는 항목이 있으면 추가하되 ` 이미 있는 {name}({hm} 또는 "시각 미상")과 같은 일정인지 확인해 주세요.`를 붙인다(G2) |
| U2 | 챗봇 "렌터카 20시로 바꿨어"처럼 **이미 바꿨다**는 말(`SAID`)과 시각 | 취소 안 된 렌터카·숙소·입장권 중 이름이 본문에 있거나 종류 힌트가 맞는 항목이 **딱 하나**일 때만. 시각이 12시 전이고 "오후·저녁·밤"이 있으면 +12. 지금 값과 같으면 "{name}은(는) 이미 {hm}로 되어 있어요." 다르면 예약 값은 그대로 두고 `provenance[항목].claimed = {value, at: now}`, 답 "알겠어요. {name}을(를) {hm(말한 값)}로 바꾸셨다고 적어 둘게요. 예약 정보는 업체 확인 메일이 올 때까지 {hm(지금 값)}로 둬요. 메일이 오면 맞춰 보고 알려 드릴게요." (H5. "바꿔줘"는 기존 업체 요청 흐름) |
| U3 | 사용자가 앱에서 직접 추가·수정·취소, Slack 카드 승인 | 바뀐 항목마다 `source = user`, `observed_at = now`, `event_id = "user:{id}@r{revision}"`. 새로 취소했으면 `status = cancelled`, `status_by = user`, `status_at = now`만 남기고, 이미 있던 `source`·`observed_at`·`event_id`는 바꾸지 않는다 |

## 11. 예시 (코드로 돌려 확인한 결과)

공통: `now = 05/24 12:00`, 여행 일정은 예제 여행
- FLT-1 KE1207 도착 18:00
- CAR-1 바른렌터카 제주공항점 픽업 19:00
- APT-1 친구와 저녁 약속 20:45
- HTL-1 해솔 스테이 체크인 23:00
- TKT-1 제주 박물관 입장권 05/25 14:00

모두 revision 1이다.

**예 1 (A2, 사용자 값 ≠ 예약 메일).** `provenance.CAR-1 = {source: user, observed_at: 10:00}`. 소식: booking·rental "바른렌터카 제주공항점" at 18:00, 11:00 발송.
- M: CAR-1 strong (같은 종류·같은 이름·시각 다름). APT-1은 2시간 밖, HTL-1은 종류가 안 맞음.
- B5 → C1·C2·C3 통과 → Z3 (업체 > 사용자, 사용자 값이 더 늦지 않음) 새 값 → C4 앞말 2번.

```json
{"steps": ["P0","P1","M","K","B1","B2","B3","B4","B5","C1","C2","C3","Z1","Z2","Z3","C4","J_UPDATE","Q0","Q2","Q3","Q4","T_CARD"],
 "action": "update", "item_id": "CAR-1", "revision": 1, "value": "2027-05-24T18:00:00+09:00",
 "card_text": "앱에서 직접 정한 19:00과 메일의 18:00가 달라요. 바른렌터카 제주공항점을(를) 19:00 → 18:00로 바꿀까요?"}
```

**예 2 (H3, 같은 날 렌터카 둘).** CAR-2 "하늘렌터카" 픽업 19:30을 더한다. 소식: booking·rental "렌터카" at 19:10.
- M: CAR-1·CAR-2 모두 strong ("렌터카"가 두 이름에 들어 있음). 19:10에 가까운 순서는 CAR-1(10분), CAR-2(20분)이다.
- B5 실패(strong 둘) → B6.

```json
{"action": "same_item", "item_id": "CAR-1", "extra": {"others": ["CAR-2"]},
 "card_text": "비슷한 일정이 2개예요. 렌터카 예약 메일 '렌터카 19:10'이(가) 앱 일정 '바른렌터카 제주공항점'(19:00)과 같은 예약인가요? 같으면 메일의 예약 정보로 바꿔요."}
```

거절하면 A1에 따라 CAR-2로 같은 질문을 하고, 그것도 거절하면 9.ADD2 add 카드를 띄운다.

**예 3 (B4·F1, 늦게 도착한 옛 변경 메일).** `provenance.CAR-1 = {source: email, observed_at: 11:30, event_id: EVT-A}`. 소식: time_change, item_id CAR-1, at 18:30, 11:00 발송, event EVT-B.
- M1 ref → T → C3 통과(발송 시각 다름) → Z1 (같은 업체 계열, 앱 값이 더 늦음) 유지.

```json
{"action": "none", "item_id": "CAR-1", "reason": "항공사 메일(발신 확인)의 더 늦은 소식이에요 · 늦게 온 옛 소식이라 지금 일정을 유지해요"}
```

(출처 이름표는 Resolver 공용이라 메일을 "항공사 메일(발신 확인)"로 부른다.)

**예 4 (H6, 같은 시각 다른 값).** 예 3에서 소식의 발송 시각만 11:30으로 바꾼다 → C3.

```json
{"action": "notify", "item_id": "CAR-1",
 "message": "바른렌터카 제주공항점에 대해 같은 시각에 보낸 소식이 서로 달라요(19:00 / 18:30). 업체에 확인해 주세요. 일정은 그대로 둬요."}
```

**예 5 (D4 거꾸로 도착: 철회 먼저, 취소 나중).** ① cancel_withdrawn(HTL-1, 11:30 발송) → W1a merge, `status = booked`, `status_at = 11:30`. ② cancelled(HTL-1, 11:00 발송) → X3.

```json
{"action": "none", "item_id": "HTL-1", "reason": "취소보다 늦게 보낸 '예약 유지' 소식이 이미 와서 그대로 둬요"}
```

**예 6 (H2, 예약번호가 바뀜).** `provenance.HTL-1.ref = H-100`.
1. 새 예약 메일 booking·hotel "해솔 스테이" at 22:00, 예약번호 H-200, 11:00 발송 → update 카드 (문구 끝: "…23:00 → 22:00로 바꿀까요?").
2. 취소 메일 cancelled, HTL-1, 예약번호 H-100, 11:05 발송 → X4는 cancel이지만, Q3 짝 맞추기 keep에 걸린다. 새 카드는 없고 1번 카드 문구에 9.REF1이 붙는다.
3. 승인 → `old_refs = ["H-100"]`.
4. 그 뒤 H-100 취소 메일이 또 오면 X2에서 none이다.

## 12. 코드에 남은 빈틈 (12/22 코드로 돌려 확인)

판정할 때는 위 규칙을 그대로 따른다. 이 표는 지금 결과가 바라는 결과와 다른 곳이다.

| ID | 상황 | 지금 | 바라는 결과 |
|---|---|---|---|
| K7 | 개인 Gmail 여행에서 새 예약 메일에 지연·결항·변경·취소라는 말이 하나도 없음 | 여행 중 검색어(`personal_gmail._NEWS`)에 걸리지 않아 읽지도 알리지도 못한다 | 예약 확정 메일도 함께 찾기. 검색 결과를 8통까지만 읽으므로 변경 메일이 밀려나지 않게 따로 찾아야 한다 |

K1~K6은 12/22에 고쳤다(`tests/test_booking_sync.py`의 `test_h2_late_old_change_mail_…`, `test_h12_declined_shift_…`, `test_h12_failed_shift_…`, `test_h2_booking_mail_sent_before_…`, `test_restart_…`, `test_unread_personal_mail_…`).

## 부록 A. 문장 패턴 (정규식, 코드와 같음)

```text
TIME      (\d{1,2})(?::(\d{2})|\s*시(?!간)(?:\s*(\d{1,2})\s*분|\s*반)?)      (clock.hhmm을 거친 글에서 찾는다)
DONE      TIME\s*(?:으로|로)\s*(?:변경|연장|조정|확정)\s*(?:완료|됐|되었|해\s*드렸|처리|합니다|드립니다)?
NOT_DONE  [^\s.!?]* *(?:가능|원하|희망|문의|요청(?!하신)|신청|하려면|하시려면|할까요|드릴까요|완료 *전|전입니다|안 |못|(?:해 *)?(?:드릴|할) *수 *있)
          |[^\s.!?]*(?:는지|다[는고]|습니다만|(?:면|다가|을 *때|지만)(?=[ ,]))      (DONE·DATE_DONE 바로 뒤)
NO        불가|어렵|안\s*되|안됩|곤란
CAN       TIME\s*(?:은|는|에는|이면|으로는|로는)?\s*(?:가능|됩니다|돼요|괜찮)
WITHDRAWN 취소\s*(?:가|를|요청(?:이|을)?)?\s*(?:철회|취소\s*(?:되었|됐|처리))|예약\s*(?:이|은)?\s*(?:다시\s*)?(?:정상\s*)?유지
CANCELLED 예약\s*(?:이|은|을)?\s*취소\s*(?:되었|됐|완료|처리)|취소\s*(?:가|를)?\s*(?:완료|처리\s*(?:되었|됐|했))
REF       (?:예약|예매)\s*번호\s*[:：#]?\s*([A-Z0-9-]{4,})            (대소문자 무시)
DATE_DONE (?:(\d{1,2})\s*월\s*)?(\d{1,2})\s*일\s*(?:TIME)?\s*(?:으로|로)\s*(?:변경|연기|조정|옮)
PLACE     (?:장소|지점|위치|영업소|센터)\s*(?:가|이|를|은|는)?\s*['"“「]?([^'"”」\n]{2,30}?)['"”」]?\s*(?:으로|로)\s*(?:변경|바뀌|바꾸|이전|옮)
MULTI     가는\s*편.*오는\s*편|왕복|객실\s*[2-9]\s*(?:개|실)|예약\s*[2-9]\s*건      (줄바꿈 넘어 매칭)
SAID      바꿨|변경했|옮겼|미뤘|당겼|연장했|조정했|바꿔\s*놨|바꿔\s*뒀
HINT      렌터카: 렌터카|렌트카|렌트|렌카|차\s*(?:픽업|인수|반납)
          숙소:   숙소|호텔|펜션|게스트\s*하우스|체크인|스테이|리조트
          항공:   비행기|항공|탑승|공항\s*도착
```

## 부록 B. LLM에 맡길 때 주의

- 이 판정은 지금 **코드가 모델 없이** 한다. LLM에 맡기면 같은 입력에 같은 출력이 나오는지 `tests/test_booking_sync.py`의 테스트(65개)를 입력 JSON으로 바꿔 돌려 보고, 틀린 판정 수를 함께 보고한다.
- LLM이 낸 `action`이 merge가 아닌데 카드 없이 일정을 바꾸는 일은 없어야 한다. 적용은 8절(코드)만 한다.
- 받는 순서를 바꿔 같은 소식 묶음을 넣었을 때 최종 일정이 같아야 한다(F1·H2·H6·D4).
