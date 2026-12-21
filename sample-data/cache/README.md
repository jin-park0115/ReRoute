# 저장된 모델 응답 (cached 모드용 예제)

키 없이 새로 클론한 환경에서 `python -m reroute replay S1 --mode cached`가 S1~S5를 재생할 수 있도록,
사람이 검토한 모델 응답을 넣어 두는 폴더입니다(#11).

**현재 녹화:** 2026-12-15, 모델 `gpt-6-luna`, 개발 시나리오 S1~S6 응답 24건(S7은 녹화 당시 #28 미구현으로 빠짐. #28 구현 후 S7 첫 항공 메일 응답은 다음 재녹화 때 추가할 예정이라, 그 전까지 cached `--all`에서 S7만 실패). 개발용 원문 본문 보완(#25)·마감 미확인 지식(#23)·결정 검증(#96) 반영 후 녹화.
녹화 실행 결과는 이벤트 13건 모두 `expected` 결정과 일치했다. `.env`가 없으면 `RECORDED_MODEL`(reroute/agent/config.py) 이름으로 재생한다.

## 들어 있는 것
- 파일 하나 = 모델 응답 하나(`<해시>.json`). 해시는 모델 설정 + 정리한 프롬프트로 만든다.
- 응답만 저장한다. 프롬프트(여행 상태·메시지 원문)는 파일에 들어가지 않는다.
- 들어가면 안 되는 것: API 키, `.env` 값, 개인 원문, `events.json`의 `expected`(평가 정답). `export_cache`가 옮기기 전에 검사하고, 하나라도 있으면 아무것도 옮기지 않는다.

## 재생 순서
cached 모드는 `runs/cache/`(내 컴퓨터 녹화, Git 제외) → 이 폴더 순서로 찾는다.
둘 다 없으면 `CacheMiss`로 멈추고 유료 호출을 하지 않는다. 입력·여행 상태·모델 이름·프롬프트 중 하나라도 녹화 때와 다르면 해시가 달라져 `CacheMiss`가 난다.
replay·live(실측)는 이 폴더와 `runs/cache/`를 읽지 않고 기록만 한다(#267). 그래서 실측의 `llm_calls`·평가 호출 수는 캐시 유무와 상관없이 실제 요청 수다. cached의 `llm_calls`는 녹화 재생 단계 수이고, 평가 `manifest.json`에는 `paid_llm_calls: 0`·`replayed_calls`로 따로 적는다.
cached는 `.env`와 상관없이 `RECORDED_MODEL`(reroute/agent/config.py, `gpt-6-luna`) 이름으로 재생한다. 녹화 키에 모델 이름이 들어가므로, 녹화도 쉬운·애매한 판단 모두 이 모델로 한다(12/20 결정: 루나로 통일).

## 다시 녹화하기 (유료 호출 1회분)
```powershell
Remove-Item -Recurse -Force runs/cache   # 다른 실험 기록이 섞이지 않게 비운다
$env:LLM_MODEL_LARGE = ''   # 애매한 판단도 녹화 모델(루나)로. .env 파일은 그대로 둔다
python -m reroute replay --all --mode replay   # 키 필요, 비용 발생
python -c "from reroute.agent.cache import export_cache; print(len(export_cache()))"
```
옮긴 파일을 열어 내용을 확인한 뒤 커밋한다. 프롬프트나 도구가 바뀌면 해시가 바뀌므로 다시 녹화한다(이전 파일은 지운다).

## 왜 재생임을 표시하나
저장된 답을 돌려주는 것이라 모델이 지금 판단한 결과가 아니다. 하드코딩으로 오해받지 않고 실측(#26)과 섞이지 않도록,
실행 기록(`runs/*.jsonl`)의 `mode`와 화면에 `cached`를 남긴다.
