# 내 여행의 설정과 선호 기억

같은 S5를 두 사람이 열어도 각자의 예산, 거절 횟수와 추천은 독립적이다. 이번 여행에서 비용 때문에 택시를 거절하고 리무진을 고르면 한 번은 원래 추천을 유지한다. 두 번째부터는 리무진이 현재 예산과 일정에 맞을 때 먼저 추천한다.

## 어디까지 복원되나

| 위치 | 저장하는 내용 | 복원 범위 |
| --- | --- | --- |
| Supabase Postgres | 여행 소유자, 여행별 UUID, 시나리오, 명시한 옵션, 제안별 거절 사유·선택·시각, 지운 제안 ID와 버전 | 서버를 재시작해도 같은 계정과 여행에서 조회 |
| FastAPI 메모리 | 진행 단계, 대화, 승인 상태, 카드, 일정 편집, 읽은 원문 | 한 프로세스에서 최근 여행 64개까지 유지. 재시작하거나 시연을 초기화하면 예제 소식부터 다시 처리 |
| 브라우저 | 익명 인증 세션, 사용자와 시나리오에 연결된 여행 UUID | 같은 브라우저에서 이어서 이용. 사이트 데이터를 지우거나 다른 기기로 옮기면 기존 익명 계정 복원 불가 |

시연 초기화는 설정과 선호를 유지한다. **여행 설정 → 선호 기억 삭제 → 기억 지우기**는 이번 여행의 거절 이력만 지운다. 이미 승인한 일정과 직접 지정한 예산은 유지한다. 삭제한 제안은 식별자만 남겨 과거의 거절 요청이 다시 도착해도 기억을 복구하지 않는다.

## 연결 방법

1. 전용 Supabase 프로젝트에서 [익명 로그인](https://supabase.com/docs/guides/auth/auth-anonymous)을 활성화한다. 익명으로 로그인한 사람도 DB 역할은 `authenticated`다. 공개 운영 전 로그인 남용 방지와 익명 계정 정리 정책을 정한다.
2. [마이그레이션](../../supabase/migrations/202612160001_trip_memory.sql)을 해당 프로젝트의 SQL Editor에서 한 번 적용한다. [행 수준 보안](https://supabase.com/docs/guides/database/postgres/row-level-security)이 로그인한 소유자에게만 조회·생성·수정을 허용한다. PostgREST의 public 스키마 접근이 필요하다.
3. 아래 설정을 각 환경의 변수 관리 화면에 넣고 API 서버를 재시작한 뒤 프런트엔드를 다시 빌드한다. 프런트와 서버에 같은 프로젝트의 [공개 키](https://supabase.com/docs/guides/api/api-keys)를 사용한다. 관리자 키와 DB 비밀번호는 사용하지 않는다.

| 환경 | 이름 | 값 |
| --- | --- | --- |
| FastAPI / Render | `SUPABASE_URL` | 프로젝트 HTTPS 주소 |
| FastAPI / Render | `SUPABASE_PUBLISHABLE_KEY` | `sb_publishable_`로 시작하는 공개 키 |
| Vite / Vercel | `VITE_API_URL` | ReRoute API 주소. 로컬 기본값은 http://127.0.0.1:8000 |
| Vite / Vercel | `VITE_SUPABASE_URL` | 같은 프로젝트 HTTPS 주소 |
| Vite / Vercel | `VITE_SUPABASE_PUBLISHABLE_KEY` | 같은 공개 키 |

4. 로컬 시연은 `REROUTE_MODE=cached` 환경에서 `python -m uvicorn reroute.api:app --port 8000`과 `frontend`의 `npm run dev`를 실행한다. 브라우저에서 http://localhost:5173 을 연다. 인증에 실패하면 기존 세션을 다른 사용자로 대체하지 않는다.

양쪽 Supabase 변수를 모두 생략하면 기존 단일 여행 시연이 유지된다. 이 모드는 여러 사용자의 개인 데이터를 받는 서비스에 쓰지 않는다. CLI 재생과 CI에는 Supabase가 필요 없다. 공개 배포에서는 두 환경의 설정을 함께 확인한다.

## 요청이 처리되는 순서

- 브라우저가 발급받은 접근 토큰을 `Authorization: Bearer …`로 보낸다. FastAPI는 매 요청마다 Supabase Auth의 사용자 조회로 소유자를 확인하고 같은 토큰으로 DB를 호출한다. 사용자 ID를 본문에서 받지 않는다.
- `POST /reset`에 `scenario_id`를 보내면 새 여행을 생성한다. 이후에는 응답의 `instance_id`를 `X-Trip-Id`로 보낸다. 예제의 `trip_id`와 `S5`는 공유될 수 있다. 브라우저는 시나리오당 마지막 한 여행을 연다.
- 기존 ID로 `POST /reset`하면 같은 여행을 다시 시작한다. 서버 재시작 후에는 `GET /trip`이 설정과 거절 기록을 먼저 적용하고 제안을 새로 만든다. 이전 제안·카드 ID로 승인을 시도하면 거절한다.
- `POST /options`는 예산·환승 등 설정을 한 번에 검사한다. `POST /reject`와 `POST /approve`는 현재 제안의 실제 `proposal_id`를 사용한다. `DELETE /memory`는 선호만 지운다. 수정은 직전 버전과 일치할 때만 저장하며, 충돌은 412, 저장소 오류는 503으로 알린다.
- 입력이 바뀌어 녹화와 일치하지 않는 지상 교통 추천은 기존 파이썬 계산과 근거 검증을 다시 사용한다. 모델을 새로 호출하지 않는다. 대체 항공편은 별도의 검증 절차를 따른다. 개인 여행의 대화·원문은 DB에 넣지 않으며 해당 요청의 LangSmith 추적과 로컬 트레이스를 끈다.

## 재현

- `python -m pytest -q tests/test_trip_memory.py`는 Auth와 DB 응답을 모의 처리한다. `frontend`의 `npm test`는 계정 전환, 세션 갱신과 화면의 추천 반영을 검증한다.
- [SQL 테스트](../../tests/trip_memory_rls.sql)는 테스트 역할과 Auth 스키마가 없는 **빈 로컬 PostgreSQL**에서만 `psql -v ON_ERROR_STOP=1 -f tests/trip_memory_rls.sql`로 실행한다. 두 소유자와 미인증 사용자를 구분하며 마지막에 전체 트랜잭션을 롤백한다.
- 실서비스 확인은 독립된 브라우저 프로필 두 개로 같은 S5를 연다. A의 예산을 45,000원으로 저장하고 택시 대신 리무진을 선택한다. 같은 여행을 초기화해 다시 한 번 거절한다. 재시작 뒤 A의 추천은 리무진, B의 추천은 택시여야 한다. A의 선호 기억을 지우고 다시 열면 예산은 45,000원이고 추천은 택시다. 실계정 토큰과 개인 원문은 결과에 첨부하지 않는다.

Gmail 시연 계정과 SQLite 수신 기록, 모델 응답 캐시는 기존 경로를 유지한다. 다중 서버 간 대화와 승인 진행 상태를 동기화하는 기능은 포함하지 않는다.
