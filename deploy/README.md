# 키 관리와 비용 보호 (#40)

저장소가 공개라서 키가 한 번만 올라가도 바로 도용될 수 있고, 실제 모델 호출은 돈이 든다. 이 문서는 키를 어디에 두는지, 코드가 유료 호출을 어떻게 막는지, 사람이 직접 해야 할 일을 정리한다.

## 키 관리 원칙

- 키는 각자 컴퓨터의 `.env`에만 둔다. `.env.example`을 복사해 값을 채운다. `.env.example`에는 **이름만** 있고 값은 비어 있다.
- `.env`는 `.gitignore`에 있어 Git에 올라가지 않는다. 키를 이슈·PR·커밋·단톡방·실행 기록에 붙여 넣지 않는다.
- CI는 키 없이 돈다(가짜 모델·녹화 재생). GitHub Secrets에 모델 키를 넣지 않는다.
- 공개 데모는 `cached`(녹화 재생) 또는 비식별 정적 기록만 쓴다. 실제 모델을 부르는 `replay`는 키를 가진 팀원 컴퓨터에서만 돈다.
- 심사가 끝나면 키를 폐기하고 필요하면 재발급한다(아래 체크리스트).

## 배포 범위

- 화면은 Vercel 정적 배포다. 저장소의 기록 파일을 읽고, 서버 주소가 있으면 승인·거절만 서버가 처리한다.
- 서버(#110)는 Render에 올린다(#125). 설정은 저장소 맨 위 `render.yaml` 하나다.
- 서버를 공개 배포할 때는 서버 환경변수에 `REROUTE_PUBLIC=1`을 넣는다(`render.yaml`에 고정값으로 들어 있다)(Render는 자동으로 들어가는 `RENDER_EXTERNAL_URL`로도 공개 서버로 본다). 아래 채팅 예외를 제외하면 기본은 `cached`(실제 모델 0회)이고, 요청 헤더 `X-Demo-Key`가 서버의 `REROUTE_DEMO_KEY`와 같을 때만 실제 모델을 부른다. `REROUTE_DEMO_KEY`를 비우면 실제 호출은 아예 안 된다. 모드는 요청마다 다시 정한다: 암호로 초기화해도 암호 없는 다음 요청은 `cached`다.
- Render의 `REROUTE_CHAT_LIVE=1`은 Supabase에서 소유권을 확인한 여행의 `POST /chat` 의도 해석만 예외로 허용한다. 익명 로그인도 포함된다. 기존 서비스는 Blueprint 동기화 후 이 값과 `LLM_MODEL`, 모델별 API 키를 확인한다. `REROUTE_MODE=cached`이면 호출하지 않는다. 끄려면 `REROUTE_CHAT_LIVE=0`으로 바꾼다. 프런트에 키를 넣지 않는다.
- 응답의 `by`와 `llm_calls`로 해석 경로를 확인한다. `trip.mode`는 후속 이벤트용으로 계속 `cached`일 수 있다. 이 예외는 서버 메모리 한도와 함께 Supabase의 하루(UTC) 100회 카운터(`supabase/migrations/20261218060000_chat_llm_budget.sql`, SQL Editor에서 한 번 실행)를 통과해야 모델을 부른다. 서버가 잠들거나 재시작해도 유지된다. 마이그레이션 전이거나 한도에 닿았거나 제공자 요청이 실패·15초 초과면 규칙으로 답한다(실패한 요청도 1회로 센다). 금액 상한은 제공자 콘솔에서 따로 건다.
- 사용량 확인: SQL Editor에서 `select * from public.chat_llm_budget order by day desc limit 2;`
- 실제 모델 호출은 서버 하나당 하루(UTC) 100회까지다. 이벤트마다 호출 전에 확인해 넘으면 429로 멈추고(넘쳐도 이벤트 하나, 최대 12회까지), 암호 없는 녹화 재생은 계속 된다. 서버를 재시작하면 횟수가 0으로 돌아간다.
- 저장소가 공개라 서버 주소를 숨기는 것은 보호가 아니다. 시연 암호는 화면 코드에 넣지 않는다(공개 저장소에 그대로 보임).

## 화면 배포 (AWS EC2)

서버와 같은 EC2의 Caddy가 https://rerroute.duckdns.org 에서 화면(`/srv/web`)과 서버(`/api`)를 함께 제공한다.

### 자동 배포

main에 병합하면 CI가 모두 통과한 뒤 화면을 빌드해 `refs/deploy/web`에 올린다. EC2의 `reroute-deploy.timer`가 1분마다 확인해 서버 코드와 화면을 함께 바꾼다. GitHub에 서버 접속 키를 두지 않고 22번 포트도 더 열지 않는다.

- 결과: GitHub Actions의 `deploy` 작업이 초록색이면 실제 사이트까지 바뀐 것이다. 지금 버전은 https://rerroute.duckdns.org/version.txt 에 있다.
- 화면·문서만 바뀌면 서버를 다시 켜지 않는다. 서버 코드가 바뀌면 다시 켜며 Slack 감지 연결이 끊긴다.
- 새 서버가 켜지지 않으면 이전 코드로 되돌리고 `deploy` 작업이 실패한다. 잘못 병합한 변경은 PR을 Revert하면 다시 배포된다.
- 서버 로그: `journalctl -u reroute-deploy -n 50`. 잠시 멈추기: `sudo systemctl stop reroute-deploy.timer`, 다시 켜기: `sudo systemctl start reroute-deploy.timer`
- Supabase 마이그레이션과 서버 `.env`는 자동으로 바꾸지 않는다. 필요한 변경은 병합 전에 직접 적용한다.
- 처음 한 번 설치: 저장소 변수 `VITE_SUPABASE_URL`, `VITE_SUPABASE_PUBLISHABLE_KEY`(공개 값)를 넣고, 서버에서 `sudo cp ~/ReRoute/deploy/reroute-deploy.{service,timer} /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now reroute-deploy.timer`

### 직접 올리기

자동 배포가 안 될 때만 쓴다. Git Bash에서 아래처럼 올린다. Supabase 두 값은 Vercel과 같은 공개 값이다.

```bash
VITE_SUPABASE_URL=... VITE_SUPABASE_PUBLISHABLE_KEY=... SSH_KEY=~/Downloads/reroute-key.pem bash deploy/frontend.sh
```

- 되돌리기: 서버에서 `sudo mv /srv/web /srv/web.bad && sudo mv /srv/web.old /srv/web`
- 새 주소를 쓰려면 Supabase Redirect URLs에 `https://rerroute.duckdns.org/`, Slack 앱 Redirect URLs에 `https://rerroute.duckdns.org/slack-callback.html`을 추가한다.

## 이전 서버 배포 순서 (#125, Render. 지금은 EC2로 옮겨 중지)

1. Render 가입 → New → Blueprint → 이 저장소를 고른다. `render.yaml`대로 `reroute-api`(싱가포르, 무료)가 만들어진다.
2. Render 화면에서 비밀값을 넣는다: `LLM_MODEL`(예: `gpt-…` 또는 `claude-…`), 그 회사 키(`OPENAI_API_KEY` 또는 `ANTHROPIC_API_KEY`), `REROUTE_DEMO_KEY`. 이미 넣은 `OPENAI_MODEL`도 그대로 동작한다. 팀 구성(12/16)은 애매한 판단만 Claude라 `LLM_MODEL_LARGE=claude-sonnet-5-5`와 `ANTHROPIC_API_KEY`도 넣는다. 녹화를 재생하려면 두 모델 이름이 녹화 때와 같아야 한다. 비워 두면 녹화 재생만 된다. 값은 채팅·이슈에 붙이지 않는다.
3. 배포가 끝나면 `https://<서비스>.onrender.com/openapi.json`이 열리는지 본다.
4. Vercel 프로젝트(`reroute-demo`) 환경변수에 `VITE_API_URL=https://<서비스>.onrender.com`을 넣고 다시 배포한다. 비밀값이 아니다(화면 코드에 그대로 보인다).
5. 화면 주소에 `?demo`를 붙여 시연 패널의 서버 상자에서 [깨우기] → "깨어 있음"을 확인한다.

화면과 서버의 관계:

- 화면은 지금처럼 기록을 재생한다. 승인·거절을 누를 때만 서버에 `/reset`(같은 시나리오) → `/approve`·`/reject`를 보내고, 서버가 처리한 결과를 보여 준다.
- 서버 상태가 화면 기록과 다르거나(예산·옵션을 바꾼 기록 등), 서버가 꺼져 있거나 15초 안에 답이 없으면 기록으로 이어 간다. 그래서 서버가 꺼져도 화면은 그대로 돈다.
- 화면은 `X-Demo-Key`를 보내지 않는다. 화면에서 부르는 서버는 항상 녹화 재생(`cached`)이라 AI 비용이 없다.
- Supabase 설정이 없으면 한 서버에서 여행 하나를 공유한다. 여러 사용자가 접속하는 환경에는 [사용자별 여행과 선호 기억](../docs/manual/trip-memory.md)을 먼저 설정한다. Gmail 전용 시연 계정은 별도로 관리한다.
- 무료 요금제는 15분 동안 요청이 없으면 잠든다. 촬영 전에 시연 패널에서 깨운다(첫 요청 30초~1분).
- 로컬 확인 때 주의: 서버를 저장소 폴더에서 띄우면 로컬 녹화(`runs/cache`)가 공유 녹화(`sample-data/cache`)보다 먼저 읽혀, 오래된 로컬 녹화 때문에 녹화 없음(500)이 날 수 있다. 빈 폴더에서 `PYTHONPATH`로 띄우면 Render와 같아진다.

## 코드가 막는 것 (확인한 테스트)

| 보호 | 위치 | 테스트 |
| --- | --- | --- |
| 키가 없으면 `replay`를 `cached`로 자동 전환 | `reroute/config.py` `resolve_mode` | `tests/test_config.py::test_no_key_falls_back_to_cached` |
| `live`는 실행 불가 | `reroute/config.py` `resolve_mode` | `tests/test_config.py::test_live_and_unknown_stop` |
| `cached`에서 녹화가 없으면 `CacheMiss`로 멈춤, 모델 호출 0회 | `reroute/agent/cache.py` `FileLLMCache` | `tests/test_limits.py::test_cached_replays_without_calling_model`, `tests/test_cost_guard.py::test_real_cached_model_stops_on_miss_without_network` |
| 이벤트당 모델 호출 상한(`MAX_LLM_CALLS_PER_EVENT`) 넘으면 hold로 끝 | `reroute/agent/agent.py` `build_agent` | `tests/test_limits.py::test_call_limit_1_ends_in_hold` |
| 이벤트당 입력 토큰 상한(`MAX_INPUT_TOKENS_PER_EVENT`) 넘으면 hold로 끝 | `reroute/agent/agent.py` `input_token_limit` | `tests/test_cost_guard.py::test_input_token_limit_ends_in_hold` |
| 녹화를 저장소로 옮길 때 키 모양·`.env` 값이 있으면 거부 | `reroute/agent/cache.py` `export_cache` | `tests/test_cache.py::test_export_refuses_key_pattern`, `test_export_refuses_env_value` |
| 채팅 예외를 제외한 공개 서버(`REROUTE_PUBLIC=1` 또는 Render)는 요청마다 시연 암호가 맞을 때만 실제 모델, 아니면 `cached` | `reroute/api.py` `_mode` | `tests/test_api.py::test_public_defaults_to_cached`, `test_public_paid_only_with_demo_key`, `test_public_without_demo_key_env_never_paid`, `test_render_is_public_even_without_flag`, `test_mode_is_checked_per_request` |
| 서버의 하루 실제 모델 호출 상한(`DAILY_LLM_CALLS` 100회) 넘으면 429 | `reroute/api.py` `_process` | `tests/test_api.py::test_daily_limit_stops_paid_calls`, `test_daily_limit_checked_per_event` |
| PR마다 키 유출 검사 | `.github/workflows/ci.yml` `secrets` 작업(gitleaks) | CI |

gitleaks 허용 목록은 `deploy/gitleaks.toml`에 있다. 녹화 캐시(`sample-data/cache`)의 base64 블롭과 키 차단 테스트의 가짜 키만 뺀다. 녹화 캐시는 `export_cache`가 따로 검사한다.

## 사람이 직접 해야 할 일

Claude는 계정 설정을 대신하지 않는다. 담당자가 직접 한다.

- [x] OpenAI 대시보드에서 프로젝트 사용량 한도(월 예산·알림) 설정. LLM 비용은 AWS 크레딧과 별개다. (12/15 완료)
- [x] GitHub 저장소 Settings → Code security에서 Secret scanning 켜기(저장소 관리자 권한 필요). (12/15 완료)
- [x] 같은 화면의 Push protection 켜기(키가 든 푸시를 미리 막는다). (12/15 완료)
- [ ] LangSmith 키도 공유 키라 같은 기준으로 관리. 팀원이 바뀌면 재발급.
- [ ] 심사가 끝나면 OpenAI·LangSmith 키 폐기, 계속 쓰면 재발급해 각자 `.env`만 바꾼다.
- [ ] 키가 유출됐다고 의심되면: 즉시 폐기 → 재발급 → 사용량 확인. 커밋 기록에서 지워도 이미 복제됐을 수 있으니 폐기가 먼저다.
