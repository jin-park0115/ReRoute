# 키 관리와 비용 보호 (#40)

저장소가 공개라서 키가 한 번만 올라가도 바로 도용될 수 있고, 실제 모델 호출은 돈이 든다. 이 문서는 키를 어디에 두는지, 코드가 유료 호출을 어떻게 막는지, 사람이 직접 해야 할 일을 정리한다.

## 키 관리 원칙

- 키는 각자 컴퓨터의 `.env`에만 둔다. `.env.example`을 복사해 값을 채운다. `.env.example`에는 **이름만** 있고 값은 비어 있다.
- `.env`는 `.gitignore`에 있어 Git에 올라가지 않는다. 키를 이슈·PR·커밋·단톡방·실행 기록에 붙여 넣지 않는다.
- CI는 키 없이 돈다(가짜 모델·녹화 재생). GitHub Secrets에 모델 키를 넣지 않는다.
- 공개 데모는 `cached`(녹화 재생) 또는 비식별 정적 기록만 쓴다. 실제 모델을 부르는 `replay`는 키를 가진 팀원 컴퓨터에서만 돈다.
- 심사가 끝나면 키를 폐기하고 필요하면 재발급한다(아래 체크리스트).

## 배포 범위

- 지금 공개된 것은 Vercel 정적 화면뿐이다. 서버를 거치지 않고 저장소에 들어 있는 기록 파일만 읽으므로 모델 호출이 없다.
- 서버(#110)는 localhost 전용이다. 서버 공개 배포와 그 환경변수·GitHub Secrets 설정은 **하지 않았다**.
- 서버를 공개 배포할 때는 서버 환경변수에 `REROUTE_PUBLIC=1`을 넣는다(Render는 자동으로 들어가는 `RENDER_EXTERNAL_URL`로도 공개 서버로 본다). 그러면 기본은 `cached`(실제 모델 0회)이고, 요청 헤더 `X-Demo-Key`가 서버의 `REROUTE_DEMO_KEY`와 같을 때만 실제 모델을 부른다. `REROUTE_DEMO_KEY`를 비우면 실제 호출은 아예 안 된다. 모드는 요청마다 다시 정한다: 암호로 초기화해도 암호 없는 다음 요청은 `cached`다.
- 실제 모델 호출은 서버 하나당 하루(UTC) 100회까지다. 이벤트마다 호출 전에 확인해 넘으면 429로 멈추고(넘쳐도 이벤트 하나, 최대 12회까지), 암호 없는 녹화 재생은 계속 된다. 서버를 재시작하면 횟수가 0으로 돌아간다.
- 저장소가 공개라 서버 주소를 숨기는 것은 보호가 아니다. 시연 암호는 화면 코드에 넣지 않는다(공개 저장소에 그대로 보임).

## 코드가 막는 것 (확인한 테스트)

| 보호 | 위치 | 테스트 |
| --- | --- | --- |
| 키가 없으면 `replay`를 `cached`로 자동 전환 | `reroute/config.py` `resolve_mode` | `tests/test_config.py::test_no_key_falls_back_to_cached` |
| `live`는 실행 불가 | `reroute/config.py` `resolve_mode` | `tests/test_config.py::test_live_and_unknown_stop` |
| `cached`에서 녹화가 없으면 `CacheMiss`로 멈춤, 모델 호출 0회 | `reroute/agent/cache.py` `FileLLMCache` | `tests/test_limits.py::test_cached_replays_without_calling_model`, `tests/test_cost_guard.py::test_real_cached_model_stops_on_miss_without_network` |
| 이벤트당 모델 호출 상한(`MAX_LLM_CALLS_PER_EVENT`) 넘으면 hold로 끝 | `reroute/agent/agent.py` `build_agent` | `tests/test_limits.py::test_call_limit_1_ends_in_hold` |
| 이벤트당 입력 토큰 상한(`MAX_INPUT_TOKENS_PER_EVENT`) 넘으면 hold로 끝 | `reroute/agent/agent.py` `input_token_limit` | `tests/test_cost_guard.py::test_input_token_limit_ends_in_hold` |
| 녹화를 저장소로 옮길 때 키 모양·`.env` 값이 있으면 거부 | `reroute/agent/cache.py` `export_cache` | `tests/test_cache.py::test_export_refuses_key_pattern`, `test_export_refuses_env_value` |
| 공개 서버(`REROUTE_PUBLIC=1` 또는 Render)는 요청마다 시연 암호가 맞을 때만 실제 모델, 아니면 `cached` | `reroute/api.py` `_mode` | `tests/test_api.py::test_public_defaults_to_cached`, `test_public_paid_only_with_demo_key`, `test_public_without_demo_key_env_never_paid`, `test_render_is_public_even_without_flag`, `test_mode_is_checked_per_request` |
| 서버의 하루 실제 모델 호출 상한(`DAILY_LLM_CALLS` 100회) 넘으면 429 | `reroute/api.py` `_process` | `tests/test_api.py::test_daily_limit_stops_paid_calls`, `test_daily_limit_checked_per_event` |
| PR마다 키 유출 검사 | `.github/workflows/ci.yml` `secrets` 작업(gitleaks) | CI |

gitleaks 허용 목록은 `deploy/gitleaks.toml`에 있다. 녹화 캐시(`sample-data/cache`)의 base64 블롭과 키 차단 테스트의 가짜 키만 뺀다. 녹화 캐시는 `export_cache`가 따로 검사한다.

## 사람이 직접 해야 할 일

Claude는 계정 설정을 대신하지 않는다. 담당자가 직접 한다.

- [ ] OpenAI 대시보드에서 프로젝트 사용량 한도(월 예산·알림) 설정. LLM 비용은 AWS 크레딧과 별개다.
- [ ] GitHub 저장소 Settings → Code security에서 Secret scanning과 Push protection 켜기(저장소 관리자 권한 필요).
- [ ] LangSmith 키도 공유 키라 같은 기준으로 관리. 팀원이 바뀌면 재발급.
- [ ] 심사가 끝나면 OpenAI·LangSmith 키 폐기, 계속 쓰면 재발급해 각자 `.env`만 바꾼다.
- [ ] 키가 유출됐다고 의심되면: 즉시 폐기 → 재발급 → 사용량 확인. 커밋 기록에서 지워도 이미 복제됐을 수 있으니 폐기가 먼저다.
