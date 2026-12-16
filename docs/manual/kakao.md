# 카카오톡에서 합의한 약속 확인하기

이 기능은 사용자가 선택한 대화에서 여행 약속을 찾는다. 카톡에서 정한 시각과 앱의 시각을 나란히 보여 주고, 사용자가 카드를 확인할 때만 앱의 개인 약속을 변경한다. 업체 예약을 조작하거나 카카오톡 메시지를 보내지 않는다.

## 루티에서 카톡방 지정하기

Windows PC 한 대에서 카카오톡과 ReRoute 서버, 브라우저를 함께 실행한다. 공개 데모에서는 사용할 수 없다. 자동 감지에만 선택 패키지 `agent-kakao==1.7.0`이 필요하다. 아래 명령은 저장소 루트에서 PowerShell 창 두 개로 실행한다.

첫 번째 창에서 로컬 서버를 실행한다. 시연은 녹화 응답을 사용한다.

```powershell
$env:PYTHON_DOTENV_DISABLED = "1"
$env:REROUTE_MODE = "cached"
$env:LANGSMITH_TRACING = "false"
uv run --no-project --python 3.14 --with-requirements requirements.txt --with agent-kakao==1.7.0 python -m uvicorn reroute.api:app --host 127.0.0.1 --port 8000
```

두 번째 창에서 화면을 실행하고 [로컬 ReRoute](http://127.0.0.1:5173/)를 연다.

```powershell
Set-Location frontend
npm.cmd ci
$env:VITE_API_URL = "http://127.0.0.1:8000"
npm.cmd run dev -- --host 127.0.0.1 --port 5173 --strictPort
```

1. PC 카톡에서 읽을 방을 별도 창으로 열어 둔다. 같은 제목의 창은 하나만 열고, 기존 메시지가 한 개 이상 보이는지 확인한다.
2. **루티 → 방 지정**에서 정확한 창 제목을 입력하고 **확인 요청**을 누른다. 대화창에 `카톡 "제주 여행" 읽어줘`라고 입력해도 된다.
3. 방 이름과 안내를 확인한 뒤 **감지 시작**을 누른다. 처음 읽은 대화는 새 메시지를 구별하는 기준으로만 쓴다. 이후 서버가 약 8초마다 같은 창을 읽는다. 방 지정, 상태 확인, 중지, 새 약속 감지에는 모델을 호출하지 않는다.
4. 시작 후 방에 `오늘 저녁 8시로 확정이야`라는 메시지가 오면 루티가 기존 일정과 비교한다. 시연에서 ‘오늘’은 시작 카드에 표시한 예제 여행 날짜로 맞춘다. **바꾸기**를 눌러야 앱 일정이 바뀐다.
5. `지금 어떤 채팅방 읽고 있어?`로 확인하고 **감지 중지** 또는 `카톡 읽지 마`로 멈춘다. 같은 방은 `자동 감지 시작` 후 다시 확인한다. 다른 방은 중지 후 새로 지정한다.

**브라우저 탭을 닫아도 서버는 계속 읽는다.** 루티 화면은 감지 중에 약 3초마다 서버에서 새 알림을 가져온다. 중지하면 다음 조회부터 읽지 않으며 이미 표시된 대화와 제안은 남는다. 여행 초기화 또는 서버 종료 시 감지도 종료된다. PC가 잠기거나 창이 바뀌거나 이전 메시지를 찾을 수 없으면 자동으로 중단한다. 중지 중에 온 메시지는 다시 시작할 때 소급해서 처리하지 않는다.

이 기능은 PC 클립보드를 사용한다. 카톡 읽음 상태나 클립보드 기록에 영향을 줄 수 있다. 비공식 도구의 계정 제한 위험을 고려해 동의받은 테스트 방에서만 사용한다. 본인이 보낸 메시지도 감지 대상이다.

## 예제로 읽어 보기

저장소 루트에서 가상 대화를 읽는다. 첫 명령은 PC 내보내기 파일을, 둘째 명령은 agent-kakao의 가상 응답을 사용한다.

```powershell
python -m reroute.pipeline.kakao --trip TRIP-JEJU-01 --room jeju --file sample-data/chats/kakao/pc.txt --ask "저녁 몇 시로 정했어?"
python -m reroute.pipeline.kakao --trip TRIP-JEJU-01 --room jeju --agent-kakao --file sample-data/chats/kakao/agent-read.json --ask "저녁 몇 시로 정했어?"
```

CLI는 기본 제주 여행에 대해 한 번만 미리 본다. 예제에서는 카톡의 20시 합의와 기본 일정의 20시 45분이 다르다. 파일을 생략하면 표준 입력을 읽는다. 내보내기 파일은 UTF-8이며 날짜와 작성 시각이 있어야 한다. 날짜가 없는 캡처나 메시지 한 줄에 오늘 날짜를 임의로 붙이지 않는다.

## 챗봇과 확인 카드

로컬 서버를 띄우고 별도 터미널에서 아래 순서로 실행한다. /reset은 기존 시연 세션 전체를 초기화하므로 새 시연을 시작할 때만 사용한다. S22에는 앱 약속 19시와 카톡 합의 20시가 이미 들어 있다. 추가로 모바일 예제를 가져오면 다음 날 공항 카페 일정도 질문할 수 있다.

```powershell
python -m uvicorn reroute.api:app --host 127.0.0.1 --port 8000
```

```powershell
$api = "http://127.0.0.1:8000"
function Invoke-ReRouteDemo($path, $payload) {
    $json = $payload | ConvertTo-Json -Depth 8 -Compress
    Invoke-RestMethod -Method Post -Uri "$api/$path" -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($json))
}
$trip = Invoke-ReRouteDemo "reset" @{scenario_id="S22"}
$result = Invoke-ReRouteDemo "kakao/import" @{
    trip_id="TRIP-JEJU-01"
    room="jeju"
    via="file"
    text=(Get-Content -LiteralPath "sample-data/chats/kakao/mobile.txt" -Raw -Encoding UTF8)
}
$result.facts
$answer = Invoke-ReRouteDemo "chat" @{text="저녁 몇 시로 정했어?"}
$answer.reply
$answer.card
```

카드를 읽고 승인하려면 아래 명령을 실행한다. 거절은 `ok=$false`로 보낸다. 이미 사용했거나 정정으로 무효가 된 카드는 적용되지 않는다.

```powershell
Invoke-ReRouteDemo "chat/confirm" @{card_id=$answer.card.card_id; ok=$true}
(Invoke-ReRouteDemo "chat" @{text="카톡 저녁 몇 시야?"}).reply
```

## 입력과 보관 범위

- `POST /kakao/import`의 `via`는 `file`, `paste`, `agent-kakao` 중 하나다. `text`에는 파일 내용, 날짜가 포함된 대화 또는 read 응답 JSON 문자열을 전달한다. 서버는 클라이언트의 파일 경로를 열지 않는다.
- 입력은 최대 100만 자다. 사진·시스템 알림·민감한 메시지와 300자를 넘는 메시지는 건너뛴다. 지원하는 한국어 날짜와 오전·오후 표기는 예제 파일에서 확인할 수 있다.
- `last_read`는 입력으로 확인한 가장 최근 메시지 시각이다. 그 이후의 대화는 알 수 없다. 자동 감지 중에는 파일을 가져올 수 없다. 다른 방의 감지를 시작하면 이전 방의 일정 근거와 미처리 변경 카드를 비운다. 파일 가져오기에서 다른 방으로 전환하려면 여행을 다시 연다. 중복 판별용 지문과 가명, 짧은 인용, 감지 결과는 이 세션 메모리에만 둔다. 재시작하거나 여행을 다시 열면 지워진다. CLI 실행 간에는 이어지지 않는다.
- [카카오 공식 답변](https://devtalk.kakao.com/t/topic/141667)에 따르면 개인 대화 조회 API는 제공하지 않는다. [agent-kakao 안내](https://github.com/seunggabi/agent-kakao)에 따르면 이 비공식 도구는 따로 로컬 로그를 저장하며 계정 제한 위험이 있다. ReRoute는 선택한 창 읽기와 메시지 해석만 사용한다. 기본 로그를 쓰는 동기화 기능과 메시지 전송 기능은 호출하지 않는다.
- 실제 대화는 공개 데모 서버에 올리지 않는다. 서버는 공개 모드에서 가져오기를 거부한다. 현재 로컬 서버는 한 프로세스에 여행 하나를 둔다. 원문을 저장소나 시나리오 파일에 넣지 않는다.

## 앱 연결 전 PC 카카오톡 수신 시험 (2026-12-16)

Windows에서 사용자가 지정해 열어 둔 개인 대화방 한 곳을 [agent-kakao 1.7.0의 watch](https://github.com/seunggabi/agent-kakao)로 시험했다. 첫 조회는 기준점으로 삼고 8초 간격으로 창을 다시 읽었다. 카카오 서버가 보내는 푸시 알림과는 동작 방식이 다르다.

- 전송과 자동 방 열기, 대화 로그 파일 기록을 끈 별도 시험 코드에서 새 메시지를 감지했다. 지정된 시험 문장만 메모리에서 기존 read JSON 형식으로 변환해 FastAPI TestClient로 로컬 `/kakao/import`와 `/chat`에 전달했다. 예제 여행의 저녁 약속 날짜는 시험 당일로 맞췄다.
- 첫 조회 포함 5회, 총 33.3초 동안 새 메시지 1건을 감지하고 변경 1건을 추출했다. 같은 이벤트를 다시 넣었을 때 추가 변경은 0건이었다. 총 시험 시간에는 메시지를 보내기 전 대기 시간도 포함된다.
- 챗봇은 앱의 19시와 대화에서 확정한 20시를 구분해 확인 카드를 만들었다. 승인 전 앱 일정은 19시를 유지했다. 유료 모델 호출과 자동 메시지 발송은 없었다.
- 창을 찾지 못하면 수신이 중단된다. 도구가 본인 발신자를 알고 있으면 해당 메시지를 제외할 수 있다. 다른 참여자의 새 메시지 수신, 장시간 감시, 재시작 후 누락 복구는 검증하지 않았다. 기본 도구는 원문을 보관할 수 있으므로 시험 조건과 구분해야 한다.

## 루티에서 확인한 자동 감지 결과 (2026-12-16)

앱 연결 후에는 가상 채팅창과 agent-kakao 1.7.0으로 방 지정부터 일정 승인과 중지까지 검증했다. 이어 실제 Windows PC 카카오톡의 개인 방 한 곳에서 루티에 방을 지정하고 감지를 시작했다.

| 방 지정 예시 · 가상 방 | 실제 PC 수신 결과 · 승인 전 |
| --- | --- |
| <img src="./images/kakao-select.png" width="320" alt="루티에서 제주 여행 방을 지정하고 감지 시작을 확인하는 예시"> | <img src="./images/kakao-result.png" width="320" alt="실제 수신으로 저녁 20시 변경 제안과 지각 경고가 생기고 감지가 중지된 화면"> |

실제 수신 시험에서는 S1의 기존 저녁 약속 20:45와 새로 합의한 20:00을 구분해 변경 카드 한 장을 만들었다. 약속이 공항 출발 예정 시각 20:50보다 50분 이르므로 지각 위험을 표시했다. 승인하지 않아 앱 일정은 그대로였고, 감지를 중지한 다음 마지막 확인 시각이 더 이상 바뀌지 않았다. 이 경로의 모델 호출과 자동 발송은 모두 0건이었다.

화면에서 12월 16일은 메시지를 받은 날이고, 5월 24일은 예제 여행의 날짜다. 실제 방 이름과 전체 대화는 캡처에 포함하지 않았다. 다른 참여자가 보낸 메시지와 장시간 연속 사용은 별도로 시험하지 않았다.

## 지원 범위와 검증

저녁 약속, 공항 카페·카페·식당 같은 제한된 장소와 명시적인 날짜·시각·변경 표현을 지원한다. 일정 여러 개가 한 문장에 섞이거나 합의가 불분명하면 직접 확인해야 한다. 시각은 여행 시간대를 따른다. 여행 밖의 약속이나 다른 사람의 대화를 모두 판별하는 범용 분류기는 아니다.

#119 감지기가 있는 환경에서는 공통 감지 결과도 대조한다. 같은 변경을 다른 채널과 묶으려면 같은 여행 세션에 Slack 확정 결과 또는 발신자가 검증된 구조화 메일 이벤트(`appointment_changed`, `item_id`, `after`)가 들어와야 한다. 실제 메일 원문에서 개인 약속을 추출하는 기능은 이 범위에 포함되지 않는다.

```powershell
python -m pytest tests/test_kakao.py tests/test_kakao_watch.py -q
python -m eval.check_scenarios
```

S22·S23과 E39~E41의 재생은 감지 결과와 인용을 검사한다. 승인·거절·정정·다른 방 차단은 API 테스트로 별도 확인한다. 자동화 테스트는 가상 예제만 사용하고 유료 모델을 호출하지 않는다.
