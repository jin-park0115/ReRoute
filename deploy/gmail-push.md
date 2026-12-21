# Gmail 푸시 연결

서버가 Gmail 변경 알림을 받아 기존 여행 판단에 반영한다. 브라우저는 화면 표시를 위해 서버의 결과를 계속 조회한다. 푸시를 끄면 기존 Gmail 조회 방식으로 동작한다.

## Google Cloud 설정

1. Gmail OAuth 클라이언트가 속한 프로젝트에서 Gmail API와 Pub/Sub API를 활성화한다. 해당 프로젝트에 Pub/Sub 토픽을 만든다. 토픽에 `gmail-api-push@system.gserviceaccount.com`의 Pub/Sub Publisher 권한을 부여한다.
2. 푸시 인증용 서비스 계정을 만들고 Pub/Sub 서비스 에이전트에 해당 계정의 Service Account Token Creator 권한을 부여한다. 구독을 만드는 운영자에게는 서비스 계정 사용 권한도 필요하다.
3. 공개 HTTPS 서버의 `/gmail/push`를 대상으로 인증된 push subscription을 만든다. 인증 서비스 계정과 audience를 지정한다. audience는 아래 환경변수와 정확히 같아야 한다. localhost는 공개 HTTPS 주소가 필요하다.
4. 시연 계정으로 기존 `python -m reroute.pipeline.gmail --gmail` 인증을 완료한다. 토큰과 발신자 파일을 서버의 비밀 파일로 배치한다.

## Supabase 개인 여행에서 자동 감지하기 (#313)

위 Google Cloud 설정의 1~3단계를 사용한다. 토픽은 **Supabase Google 로그인에 사용하는 OAuth 클라이언트와 같은 프로젝트**에 만든다. 기존 시연용 계정의 토큰 파일은 사용하지 않는다. 인증된 구독 하나가 기존 `/gmail/push`로 알림을 보낸다.

서버 설정은 다음과 같다. 비밀값은 프론트엔드, 저장소, 채팅, 요청 로그에 넣지 않는다.

- 기존 `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`와 `GMAIL_PERSONAL_PUSH_ENABLED=1`을 사용한다. 개인 감지 기본값은 꺼짐이다.
- `GMAIL_PUSH_TOPIC`, `GMAIL_PUSH_SUBSCRIPTION`, `GMAIL_PUSH_AUDIENCE`, `GMAIL_PUSH_SERVICE_ACCOUNT`는 아래와 같은 형식으로 지정한다.
- `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`은 해당 OAuth 웹 클라이언트의 서버 전용 설정이다. 노출된 비밀값은 먼저 교체한다.
- 기존 Supabase에 `20261221075244_personal_gmail_watch.sql`을 적용한다. #199의 여행 테이블과 Cron이 필요하다. 프로젝트 관리자가 SQL Editor에서 `select token from reroute_gmail.config` 결과를 서버 전용 `GMAIL_WATCH_DB_TOKEN`으로 설정한다. 관리자 키는 사용하지 않는다. `GMAIL_WATCH_KEY`는 서버 비밀 저장소에서 관리하는 Fernet 키다. 재시작해도 같은 키를 사용한다. 키를 바꾸기 전 감지를 해제하고 재동의를 받아야 한다.
- 실제 항공사 발신자를 기존 `GMAIL_SENDERS_FILE`에 등록한다. 발신자 확인과 DKIM 또는 DMARC 통과가 모두 필요하다. 프록시와 모니터링에서 Authorization, X-Gmail-Refresh, X-Gmail-Access와 토큰 교환 요청 및 응답을 기록하지 않는다.

### 지연·결항 대응 순서

서버에서 `REROUTE_GMAIL_LIVE=1`과 실제 모델을 함께 설정하면 탭과 감지 워커에서 같은 판단을 사용한다. 기본값은 규칙으로만 처리한다. 프로세스의 하루 100회 한도 안에서 변경 한 건에 최대 5회를 배정한다. 최근 감지 결과를 복원할 때는 다시 호출하지 않는다.

- 서명·발신자, 같은 여행의 항공편과 날짜, 중복과 정정 여부를 먼저 확인한다. Python이 해당 항공편과 연결된 당일 일정 중 새 도착 시각 전에 시작하거나 마감되는 후보를 계산한다. 결항은 후속 예약의 재확인이 필요하다고 본다.
- 다른 날의 귀국편은 당일 후보에 영향을 주지 않는다. 같은 날 여러 편이면 이동 구간으로 연결된 일정만 확인하고 다음 항공편에서 멈춘다. 구간이 없어 어느 편에 속하는지 불분명한 일정은 임의로 연결하지 않는다.
- 기존 판단이 같은 소식에 승인 카드를 만들면 그 카드만 안내한다. 앱이 닫혀 있을 때 이미 만든 우선순위 문장도 함께 표시하지 않는다. 조정할 후보 없이 추가 확인만 필요하면 모델을 호출하지 않고 수하물 여부나 결항 상황에 맞춰 안내한다.
- Deep Agents는 `read_email`, `get_trip_state`, `check_options`로 변경 근거와 일정 종류·시각·필수 여부, 수하물·여유 시간, 조정 후보를 읽고 한 건을 고르거나 보류한다. 도구 실행, 근거 일치, 후보 번호를 검사한다. 이 판단은 녹화 캐시와 LangSmith 추적을 끈다.
- 도구나 근거가 없거나 예산을 소진하면 제안을 보류한다. 일정이 달라지면 예전 판단을 적용하지 않는다. 분류한 변경 자체는 유지한다. 자동 예약 변경과 외부 전송은 실행하지 않는다.

### 동작과 검증

1. Google 로그인 후 사용자가 Gmail에서 항공 예약을 골라 여행을 만든다. 일반 읽기만 허용한 경우 탭의 기존 55분 정책을 유지한다.
2. 루티 화면 왼쪽 위 Gmail 토글을 켜고(‘앱을 닫아도 지연·결항 확인하기’) 별도 동의한다. 토글을 끄면 감지를 멈추고 저장한 권한을 지운다. Supabase PKCE 응답의 Google 갱신 토큰만 이 여행의 서버에 전달한다. 서버는 새 접근 토큰으로 확인한 Gmail 주소와 로그인 주소가 일치해야 등록한다.
3. 브라우저를 닫고 테스트 발신자의 지연 메일을 보낸다. 서버는 서명·구독을 검증한 Push로 변경 이력을 읽고, 받은편지함의 변경 검색 결과만 8통씩 처리한다. 최초 연결·커서 만료·누락 복구 때는 최근 30일 검색 결과 중 최신 8통을 확인한다. 마지막 복구 검색 시각을 별도로 저장해 일반 Push가 계속 도착해도 5분 주기로 복구한다.
4. 서버가 여행별로 지연·결항을 판정한다. 화면은 열려 있을 때 15초마다 서버의 상태만 확인하고, 변경되면 여행을 다시 읽어 기존 관문과 영향 계산을 실행한다. 탭이 닫힌 동안 휴대폰으로 푸시 알림을 보내지 않는다. 항공편 이외의 예약·업체 소식은 기존 탭 연결 범위에서만 확인한다.
5. 다른 계정과 다른 여행으로 결과가 섞이지 않는지 확인한다. 한 여행을 중지해도 같은 메일함의 다른 감지는 유지한다. 마지막 여행을 중지하면 DB의 권한을 먼저 삭제하고 Google watch 중지를 시도한다. Google 계정의 앱 권한 전체를 철회하지 않는다.
6. 감지는 동의 후 최대 7일이며 갱신 권한이 먼저 만료될 수 있다. DB가 매분 만료·종료 행을 정리하고 여행 삭제 시 함께 삭제한다. 저장소에는 메일함 해시, 여행 ID, 여행별 키, 커서, 작업 시각과 상태를 두고 갱신 권한·편명·시각·판정 등은 암호화한다. 최근 판정 64건을 유지한다.

**운영 제약** 개인 감지 기록은 Supabase에 저장되며 Render 재시작 후에도 같은 키로 복원한다. 같은 메일함의 등록과 원격 해제가 겹치지 않도록 서버는 단일 프로세스로 운영한다. 서버가 잠든 동안은 다음 시작까지 복구 작업이 지연된다. 서버 설정과 DB 권한을 확인한 뒤 개인 감지를 켠다.

참고 문서는 [Google 변경 이력](https://developers.google.com/workspace/gmail/api/reference/rest/v1/users/history/list)과 [Supabase Google OAuth](https://supabase.com/docs/guides/auth/social-login/auth-google)다.

## 시연 단일 계정 서버 환경변수

```dotenv
GMAIL_PUSH_ENABLED=1
GMAIL_PUSH_TOPIC=projects/PROJECT_ID/topics/TOPIC
GMAIL_PUSH_SUBSCRIPTION=projects/PROJECT_ID/subscriptions/SUBSCRIPTION
GMAIL_PUSH_AUDIENCE=https://SERVER/gmail/push
GMAIL_PUSH_SERVICE_ACCOUNT=push-account@PROJECT_ID.iam.gserviceaccount.com
GMAIL_PUSH_EMAIL=demo@gmail.com
GMAIL_PUSH_DB=/persistent/gmail/push.sqlite3
GMAIL_TOKEN_FILE=/secrets/token.json
GMAIL_SENDERS_FILE=/secrets/senders.json
REROUTE_GMAIL_TRIP=1
```

Supabase 서버에서 두 감지를 함께 쓰려면 시연 계정의 토큰 파일과 위 설정에 더해 `GMAIL_PERSONAL_PUSH_ENABLED=1`과 개인 감지 설정을 갖춘다. 같은 구독에서 개인 감지 신호를 접수하고 `GMAIL_PUSH_EMAIL`과 일치하는 주소만 시연 동기화도 실행한다. 개인 감지만 쓸 때는 `GMAIL_PUSH_ENABLED`를 끈다.

서버 시작 시 `watch`를 등록하고 저장된 history ID부터 읽는다. 서버는 5분마다 누락을 확인하고 만료가 가까운 watch를 갱신한다. Pub/Sub가 실패한 요청을 재전송하며, history ID가 만료되면 받은편지함을 다시 조회한다. 최초 연결은 최근 7일 최대 20건을 가져온다.

현재 시연 서버는 **단일 프로세스**로 실행하고 SQLite 경로에 영속 디스크를 연결해야 한다. 무료 Render 서비스의 임시 디스크와 절전은 이 조건을 충족하지 않는다. DB에는 확인된 발신자의 파싱된 메일이 저장되므로 접근을 제한하고 보관 정책에 따라 삭제한다. 받은 메일은 여행 화면을 열 때 같은 여행의 관문·에이전트로 들어간다.

서버를 시작한 뒤 등록된 발신자로 메일을 보내고 루티 화면을 다시 열어 결과를 확인한다. watch 오류는 서버 로그, 푸시 오류는 Pub/Sub 구독의 전달 지표에서 확인한다.

공식 문서: [Gmail push](https://developers.google.com/workspace/gmail/api/guides/push), [Pub/Sub 인증](https://cloud.google.com/pubsub/docs/authenticate-push-subscriptions).

항공편 교차 검증과 감시 작업 설정은 [한국공항공사 운항정보](kac-monitor.md)를 참고한다.
