# 로컬 모델 Gemma 쓰기 (선택)

로컬 모델은 내 컴퓨터에서 도는 Gemma 4 E4B다. API 키가 필요 없고 호출 비용이 0원이며, 대화 원문이 컴퓨터 밖으로 나가지 않는다(슬랙 2차 판정을 우리가 운영하는 다른 서버의 Ollama로 돌리면 그 서버까지 간다 — 아래 '단톡방 2차 판정 켜기'). 서버·pytest·CI는 로컬 모델 없이 그대로 돈다.

## 어디에 쓰나

| 처리 | 맡는 일 |
|---|---|
| 코드 | 시각 계산, 연쇄 지연, 예약 충돌, 정해진 양식 메일, 중복·민감 대화 거르기 |
| 로컬 (Gemma) | 슬랙 메시지 종류 분류(제안·확정·단서), 처음 보는 메일이 예약 메일인지 가리기, 챗봇 의도 분류 |
| 작은 모델 (`LLM_MODEL`) | 처음 보는 메일에서 값 뽑기, 애매하지 않은 판단, 업체 문구 초안 |
| 상위 모델 (`LLM_MODEL_LARGE`) | 충돌 해결 조언, 애매한 판단, 실내 대안 추천 |

Gemma에는 **이름표만** 맡긴다. 시각·항목·취소 같은 값은 규칙이 더 정확하다. 규칙과 Gemma의 판단이 다르면 다음 단계(사용자 확인 또는 상위 모델)로 넘긴다. 모델이 스스로 말하는 확신도는 쓰지 않는다.

## 준비 (한 번만)

필요한 것: GPU 메모리 약 5GB(없으면 CPU로 돌지만 훨씬 느리다), 디스크 약 6GB.

1. [Ollama](https://ollama.com/download)를 설치한다. 설치하면 백그라운드에서 서버(`127.0.0.1:11434`)가 뜬다. 안 떠 있으면 터미널에서 `ollama serve`.
2. 모델을 받는다.
   ```
   ollama pull gemma4:e4b-it-qat
   ```
3. 파이썬 패키지를 설치한다. `requirements.txt` 맨 아래의 선택 패키지다.
   ```
   pip install -r requirements.txt
   ```
4. 서버와 모델을 확인한다.
   ```
   curl http://127.0.0.1:11434/api/version
   ollama list        # gemma4:e4b-it-qat 가 보이면 끝
   ```

## 코드에서 부르기

```python
from typing import Literal
from pydantic import BaseModel
from langchain_ollama import ChatOllama

class Verdict(BaseModel):
    decision: Literal["confirmed", "proposed", "clue", "none"]
    quote: str  # 판단 근거가 된 원문 구간

llm = ChatOllama(model="gemma4:e4b-it-qat", temperature=0, seed=1, reasoning=False)
judge = llm.with_structured_output(Verdict, method="json_schema")
judge.invoke([
    ("system", "여행 단톡방 메시지가 우리 일정 변화인지 판정한다. "
               "confirmed=정해짐, proposed=제안, clue=확인 필요, none=아님. JSON만."),
    ("user", "저녁 약속 9시로 미루자"),
])
# → decision='proposed' quote='저녁 약속 9시로 미루자'
```

- `reasoning=False`: 생각 모드를 끈다. 끄면 메시지당 약 0.9초, 켜면 약 9초다.
- `temperature=0, seed=1`: 같은 입력에 같은 답이 나오게 한다.
- `method="json_schema"`: 정해진 값(`Literal`) 밖의 답이 나오지 않게 한다.
- 첫 호출은 모델을 GPU에 올리느라 15초 안팎 걸린다.
- `quote`가 원문에 그대로 있는지 코드로 확인하고, 없으면 그 답은 근거 없음으로 버린다.

## 지켜야 할 것

- **선택 사항으로 만든다.** Ollama가 없으면 규칙만으로 같은 형식의 결과를 낸다. pytest·CI는 Ollama 없이 통과해야 한다.
- **배포 서버(Render)에는 GPU가 없다.** 로컬 모델은 시연 노트북에서 직접 돌리거나 기록 재생(`cached`)으로 보여 준다.
- 실행 기록에는 어느 단계가 왜 판단했는지 남긴다. 예: `tier: rule|local|small|large`, `why: disagree`.

## 실측 (슬랙 예문 60개, 규칙을 보지 않고 쓴 문장)

| 방식 | 맞은 수 |
|---|---|
| 규칙만 | 50 |
| Gemma가 종류, 규칙이 시각 | 51 |
| Gemma 혼자 | 49 |

정확도는 +1 정도다. Gemma를 쓰는 이유는 개인 대화를 밖으로 보내지 않는다는 점과 비용 0원이다.

## 단톡방 2차 판정 켜기 (12/18)

`.env`에 `REROUTE_LOCAL_SLACK=1`을 넣으면 단톡방 메시지를 규칙으로 본 뒤 Gemma가 종류(확정·제안·단서·무관)를 한 번 더 본다(`reroute/gates/local_slack.py`).
CI·공개 서버·Render에서는 값과 상관없이 꺼진다. Ollama가 꺼져 있으면 규칙 결과를 그대로 쓴다.

| 변수 | 비우면 | 뜻 |
|---|---|---|
| `REROUTE_LOCAL_SLACK` | 꺼짐 | `1`이면 켠다 |
| `REROUTE_LOCAL_SLACK_MODEL` | `gemma4:e4b-it-qat` | Ollama 모델 이름 |
| `REROUTE_LOCAL_SLACK_URL` | `http://127.0.0.1:11434` | Ollama 주소. 앞 경로도 된다(`https://…/ollama`) |

챗봇용 `LOCAL_MODEL`·`LOCAL_MODEL_URL`(OpenAI 호환 `/v1` 주소)과는 따로다. 슬랙 판정은 Ollama 고유 주소(`/api/chat`)로 JSON 스키마를 강제하고 생각 모드를 끈다.

**다른 서버의 Ollama를 쓸 때**: 대화 원문이 그 서버까지 간다. 우리가 운영하는 서버만 쓴다.
Ollama에는 인증이 없으므로 인터넷에 그대로 열지 말고 사설망(같은 내부망·Tailscale)이나 https 인증 프록시 뒤에 둔다.
원문이 평문으로 인터넷을 지나지 않게, 코드는 http 주소를 이 컴퓨터·사설망·Tailscale(100.64.0.0/10) **IP**만 받고 그 밖은 https만 받는다.
주소에 계정·쿼리를 넣거나 받을 수 없는 주소면 2차 판정을 끄고(규칙만) 서버 로그에 이유를 한 번 남긴다.

- 같으면 그대로, 규칙 확정 + Gemma 제안이면 제안, 그 밖에 엇갈리면 사람 확인(clue).
- 규칙이 못 읽었거나 단서로 둔 말은 Gemma가 시각 있는 제안이라 할 때만 제안으로 올리고, 나머지는 사람 확인. Gemma 혼자 확정하지 않는다. 항공편은 늘 사람 확인.
- 처음 보는 말투 80문장(규칙·프롬프트를 안 본 사람이 쓴 문장): 정답 36 → 37, **잘못된 확정 2 → 0, 놓친 변화 9 → 6**.
- 병원·아픈 사정 같은 개인 사유가 든 말과 민감 정보는 Gemma에 보내지 않는다(규칙만 본다).
- Gemma가 **3초** 안에 답하지 않으면 규칙 결과를 그대로 쓴다. 메시지마다 기다려 슬랙 처리가 밀리지 않게 하려는 것이다.
- 모델은 한 번 올리면 메모리에 남겨 둔다(`keep_alive: -1`, GPU 약 3GB). Ollama는 요청이 끊기면 모델 올리기도 멈추므로, 3초를 넘기면 모델 올리기만 하는 요청을 뒤에서 따로 보낸다.
  그동안 온 메시지는 규칙 결과를 쓴다(12/20 RTX 5060 노트북: 처음 메시지 뒤 약 11초 만에 올라오고, 그다음부터 메시지당 0.5~0.9초). 미리 올려 두려면(다른 서버면 주소를 바꾼다):
  ```powershell
  Invoke-RestMethod http://127.0.0.1:11434/api/generate -Method Post -Body '{"model":"gemma4:e4b-it-qat","keep_alive":-1}'
  ```
  모델 서버가 멀면 3초 안에 답이 오는지 먼저 확인한다(넘기면 늘 규칙 결과만 쓴다).
- Gemma가 결과를 바꾸거나 규칙이 놓친 말을 새로 읽으면 감지 기록(`changes(state)`)에 `tier: "local"`과 규칙이 본 상태(`rule_status`, 못 읽었으면 `null`)를 남긴다. 규칙 결과 그대로면 `tier: "rule"`이다.
  Slack 알림 라벨과 판정 사유에는 "규칙과 로컬 모델 판단 다름" 또는 "로컬 모델이 읽음"이 붙는다. Gemma가 읽은 제안에 동행자가 동의해 확정된 경우도 "로컬 모델이 읽음"으로 남는다(항목·시각은 Gemma가 읽은 값이라서).

### E4B와 12B 비교

같은 프롬프트를 두 모델 모두 다듬은 뒤 처음 보는 80문장에서 한 번만 비교했다(Gemma 종류 + 규칙 시각).

| | E4B | 12B |
|---|---|---|
| 맞은 수 | 58 | 61 |
| 잘못된 확정 | 1 | 4 |
| 메시지당 시간(중앙) | 0.8초 | 2.3초 |

차이는 유의하지 않다(갈린 문장 11개 중 E4B 4 · 12B 7, p≈0.55). 모델 크기보다 프롬프트가 더 컸다(기존 → 개선 프롬프트로 E4B 51 → 58). 그래서 E4B를 쓴다.
