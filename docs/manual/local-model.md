# 로컬 모델 Gemma 쓰기 (선택)

로컬 모델은 내 컴퓨터에서 도는 Gemma 4 E4B다. API 키가 필요 없고 호출 비용이 0원이며, 대화 원문이 컴퓨터 밖으로 나가지 않는다. 서버·pytest·CI는 로컬 모델 없이 그대로 돈다.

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
