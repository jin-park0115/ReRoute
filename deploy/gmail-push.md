# Gmail 푸시 연결

서버가 Gmail 변경 알림을 받아 기존 여행 판단에 반영한다. 브라우저는 화면 표시를 위해 서버의 결과를 계속 조회한다. 푸시를 끄면 기존 Gmail 조회 방식으로 동작한다.

## Google Cloud 설정

1. Gmail OAuth 클라이언트가 속한 프로젝트에서 Gmail API와 Pub/Sub API를 활성화한다. 해당 프로젝트에 Pub/Sub 토픽을 만든다. 토픽에 `gmail-api-push@system.gserviceaccount.com`의 Pub/Sub Publisher 권한을 부여한다.
2. 푸시 인증용 서비스 계정을 만들고 Pub/Sub 서비스 에이전트에 해당 계정의 Service Account Token Creator 권한을 부여한다. 구독을 만드는 운영자에게는 서비스 계정 사용 권한도 필요하다.
3. 공개 HTTPS 서버의 `/gmail/push`를 대상으로 인증된 push subscription을 만든다. 인증 서비스 계정과 audience를 지정한다. audience는 아래 환경변수와 정확히 같아야 한다. localhost는 공개 HTTPS 주소가 필요하다.
4. 시연 계정으로 기존 `python -m reroute.pipeline.gmail --gmail` 인증을 완료한다. 토큰과 발신자 파일을 서버의 비밀 파일로 배치한다.

## 서버 환경변수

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
REROUTE_GMAIL_KEY=SERVER_ONLY_DEMO_KEY
```

서버 시작 시 `watch`를 등록하고 저장된 history ID부터 읽는다. 서버는 5분마다 누락을 확인하고 만료가 가까운 watch를 갱신한다. Pub/Sub가 실패한 요청을 재전송하며, history ID가 만료되면 받은편지함을 다시 조회한다. 최초 연결은 최근 7일 최대 20건을 가져온다.

현재 시연 서버는 **단일 프로세스**로 실행하고 SQLite 경로에 영속 디스크를 연결해야 한다. 무료 Render 서비스의 임시 디스크와 절전은 이 조건을 충족하지 않는다. DB에는 확인된 발신자의 파싱된 메일이 저장되므로 접근을 제한하고 보관 정책에 따라 삭제한다. 승인과 가상 발송 상태는 기존 서버 메모리에 남아 재시작 시 사라진다.

서버를 시작한 뒤 등록된 발신자로 메일을 보내고 `/gmail` 화면에서 새로고침해 결과를 확인한다. watch 오류는 서버 로그, 푸시 오류는 Pub/Sub 구독의 전달 지표에서 확인한다.

공식 문서: [Gmail push](https://developers.google.com/workspace/gmail/api/guides/push), [Pub/Sub 인증](https://cloud.google.com/pubsub/docs/authenticate-push-subscriptions).

항공편 교차 검증과 감시 작업 설정은 [한국공항공사 운항정보](kac-monitor.md)를 참고한다.
