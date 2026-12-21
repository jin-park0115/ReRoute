# Google 로그인으로 다른 기기에서 여행 이어보기

ReRoute 운영 앱은 Google 로그인 후 이용할 수 있다. Gmail 메일 읽기와 Slack 연결은 각각 별도로 동의한다. 루티 캐릭터는 기기별로 고른다.

## 내 여행과 계정

- **Google로 로그인**을 누르고 계정을 고른다. 새 브라우저에서는 최근에 수정한 진행 중 여행을 연다. 예약을 다시 선택해야 하는 여행은 건너뛴다.
- 여행 목록 조회가 실패하면 연결을 확인한 뒤 다시 시도한다. 조회 오류로 빈 여행이 생성되지는 않는다.
- 첫 취향 화면의 **내 계정** 또는 **여행 설정 → 계정 관리 및 로그아웃**에서 **이 기기에서 로그아웃**을 고른다. 같은 브라우저의 다른 탭도 로그인 화면으로 돌아간다. Google 자체 로그인과 다른 기기의 ReRoute 세션은 유지된다.
- 예전 게스트 여행은 Google 계정과 소유자 ID가 다르다. 자동으로 합치거나 삭제하지 않으며 새 로그인 화면에서는 열 수 없다.

## 운영자 설정

[여행 저장 환경](trip-memory.md)의 프런트엔드와 서버가 같은 Supabase 프로젝트를 사용해야 한다. 새 테이블이나 관리자 키는 필요 없다. 아래는 배포 주소가 `https://reroute-demo.vercel.app`인 경우다. 다른 배포 환경은 해당 사이트 주소와 Supabase 프로젝트의 콜백을 확인한다.

### Google Cloud

1. [Google 인증 플랫폼](https://console.cloud.google.com/auth/overview)에서 ReRoute 프로젝트를 선택한다. 앱 이름은 ReRoute, 지원·연락처 이메일은 담당자 주소, 대상은 외부로 설정한다. 테스트 중에는 대상 메뉴에 테스트 계정을 등록한다.
2. 데이터 액세스에서 로그인용 `openid`, `userinfo.email`, `userinfo.profile`만 사용한다. Gmail 범위는 추가하지 않는다.
3. 클라이언트에서 웹 애플리케이션을 만든다. 승인된 JavaScript 원본에는 `https://reroute-demo.vercel.app`과 `http://localhost:5173`을 각각 추가한다.
4. 승인된 리디렉션 URI에는 Supabase의 Google 공급자 화면에 표시된 `https://<프로젝트 참조 ID>.supabase.co/auth/v1/callback`을 그대로 등록한다.

### Supabase

1. Authentication의 Google 공급자 설정에 위 웹 클라이언트 ID와 보안 비밀번호를 입력하고 활성화한다. 비밀번호를 Vite 환경변수, 저장소, 스크린샷에 넣지 않는다.
2. 수동 계정 연결은 필요 없다. 공항 감시 전용 계정은 별도로 관리한다. 여행 API는 Supabase 사용자 조회 결과에서 익명 여부와 Google 공급자를 확인한다.
3. URL Configuration에서 Site URL을 `https://reroute-demo.vercel.app`으로 정하고 Redirect URLs에는 `https://reroute-demo.vercel.app/`과 `http://localhost:5173/`을 각각 등록한다. 허용하지 않은 PR 미리보기 주소에서는 로그인 완료를 검증할 수 없다.
4. 앱은 로그인 요청 탭에 PKCE 검증값을 잠시 보관한다. 같은 탭으로 돌아오면 주소에서 인증 코드를 지우고 한 번만 교환한다. 사용자 전환 시 이전 탭의 여행 선택과 요청 버전을 지운다. Google 제공자 토큰은 보관하지 않는다.

[Google 동의 화면](https://developers.google.com/workspace/guides/configure-oauth-consent)과 [Supabase Google 로그인](https://supabase.com/docs/guides/auth/social-login/auth-google)에서 설정을 확인할 수 있다.

## 실제 계정으로 확인하기

1. 로그아웃 상태에서 일반 주소와 `?demo`, `?view=onboarding`을 각각 연다. 모두 로그인 화면을 보여야 한다. Google 동의를 취소하면 여행을 만들지 않는다.
2. 브라우저 A에서 테스트용 Google 계정으로 로그인하고 여행 이름과 예산을 정한다. 동의 화면에 Gmail 읽기 권한이 없어야 한다.
3. 브라우저 B에서 같은 계정으로 로그인해 여행 이름·예산·대화를 확인한다. A의 한 탭에서 로그아웃한 뒤 A의 다른 탭에서 이전 여행이 사라지고 B에서는 계속 이용할 수 있는지 확인한다.
4. A에서 다른 Google 계정으로 로그인해 이전 사용자 여행이 보이지 않는지 확인한다.
5. 로그인에 실패하면 Google의 콜백 URI와 Supabase의 앱 복귀 주소를 각각 확인한다. 앱은 로그인 요청을 시작한 탭에서 15분 동안 복귀를 기다린다. [Supabase 인증 코드](https://supabase.com/docs/guides/auth/sessions/pkce-flow)는 발급 후 5분 안에 한 번만 교환할 수 있다. 오류 공유 시 인증 코드·토큰·이메일은 가린다.

## 자동 검증과 시연

`frontend`에서 `npm test`와 `npm run build`를 실행한다. 테스트는 모의 인증 응답을 사용한다. 운영 배포에서 Supabase 설정이 없으면 앱을 열지 않는다. Supabase를 사용하지 않는 로컬 예제 재생에만 로그인 화면을 생략한다.
