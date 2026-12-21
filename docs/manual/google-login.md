# 다른 기기에서 내 여행 이어보기

Google 로그인은 ReRoute의 여행 소유자를 확인한다. Gmail 메일 읽기와 Slack 연결은 각각 별도로 동의한다. 루티 캐릭터는 기기별로 고른다.

## 어떤 버튼을 누르면 될까?

| 현재 상황 | 선택 | 결과 |
| --- | --- | --- |
| 새 브라우저에서 기존 여행을 열 때 | Google로 로그인 | 이 계정에서 최근에 수정한 진행 중 여행을 연다. 예약을 다시 선택해야 하는 여행은 건너뛴다. |
| 로그인 없이 시작할 때 | 게스트로 시작하기 | 이 브라우저에서 쓸 익명 계정을 만든다. 사이트 데이터를 지우면 게스트 여행을 다시 찾을 수 없다. |
| 게스트 여행을 다른 기기에서 이어 볼 때 | 여행 설정 → 게스트로 이용 중 → Google 계정 연결 | 같은 사용자 ID를 유지하므로 여행·대화·공통 취향도 그대로 남는다. |
| 이미 다른 여행이 있는 Google 계정을 쓸 때 | 이미 쓰고 있는 계정으로 로그인 → Google로 로그인 | 게스트 여행과 합치지 않는다. 로그아웃한 뒤 같은 브라우저에서 **이 기기의 게스트 여행 열기**로 돌아갈 수 있다. |
| 공용 기기에서 이용을 마칠 때 | 여행 설정 → 계정 관리 및 로그아웃 → 이 기기에서 로그아웃 | 이 브라우저의 ReRoute 세션을 지우고 다른 탭도 계정 화면으로 전환한다. Google 자체 로그인과 별도로 보관한 게스트 여행은 유지된다. |

공용 PC에서는 게스트 여행이 다른 사람에게 보일 수 있다. 개인 브라우저 프로필을 사용한다. 첫 취향 설정 화면에서도 **내 계정**을 열 수 있다.

## 운영자 설정

[여행 저장 환경](trip-memory.md)의 프런트엔드와 서버가 같은 Supabase 프로젝트를 사용해야 한다. 새 테이블이나 관리자 키는 필요 없다. 아래는 배포 주소가 `https://reroute-demo.vercel.app`인 경우다. 다른 배포 환경은 해당 사이트 주소와 Supabase 프로젝트의 콜백을 확인한다.

### Google Cloud

1. [Google 인증 플랫폼](https://console.cloud.google.com/auth/overview)에서 ReRoute 프로젝트를 선택한다. 앱 이름은 ReRoute, 지원·연락처 이메일은 담당자 주소, 대상은 외부로 설정한다. 테스트 중에는 대상 메뉴에 테스트 계정을 등록한다.
2. 데이터 액세스에서 로그인용 `openid`, `userinfo.email`, `userinfo.profile`만 사용한다. Gmail 범위는 추가하지 않는다.
3. 클라이언트에서 웹 애플리케이션을 만든다. 승인된 JavaScript 원본에는 `https://reroute-demo.vercel.app`과 `http://localhost:5173`을 각각 추가한다.
4. 승인된 리디렉션 URI에는 Supabase의 Google 공급자 화면에 표시된 `https://<프로젝트 참조 ID>.supabase.co/auth/v1/callback`을 그대로 등록한다.

### Supabase

1. Authentication의 Google 공급자 설정에 위 웹 클라이언트 ID와 보안 비밀번호를 입력하고 활성화한다. 비밀번호를 Vite 환경변수, 저장소, 스크린샷에 넣지 않는다.
2. 익명 로그인을 유지한다. 게스트가 같은 계정에 Google을 연결하려면 [수동 계정 연결](https://supabase.com/docs/guides/auth/auth-identity-linking)도 활성화한다.
3. URL Configuration에서 Site URL을 `https://reroute-demo.vercel.app`으로 정하고 Redirect URLs에는 `https://reroute-demo.vercel.app/`과 `http://localhost:5173/`을 각각 등록한다. 미리보기에서 확인할 때는 해당 미리보기의 정확한 주소만 추가한다.
4. 앱은 로그인 요청 탭에 PKCE 검증값을 잠시 보관한다. 같은 탭으로 돌아오면 주소에서 인증 코드를 지우고 한 번만 교환한다. 사용자 전환 시 이전 탭의 여행 선택과 요청 버전을 지운다. Google 제공자 토큰은 보관하지 않는다.

[Google 동의 화면](https://developers.google.com/workspace/guides/configure-oauth-consent)과 [Supabase Google 로그인](https://supabase.com/docs/guides/auth/social-login/auth-google)에서 설정을 확인할 수 있다.

## 실제 계정으로 확인하기

1. 브라우저 A에서 게스트로 여행을 만들고 여행 이름과 예산을 정한다. Google 연결을 취소한 뒤 같은 여행이 남아 있는지 확인한다.
2. 아직 연결하지 않은 테스트 계정으로 연결한다. 브라우저 B에서 같은 Google 계정으로 로그인해 여행 이름·예산·대화가 복원되는지 확인한다. 동의 화면에 Gmail 읽기 권한이 없어야 한다.
3. A에 같은 사이트의 탭을 하나 더 열고 첫 탭에서 로그아웃한다. 두 탭에서 기존 여행이 사라지고 B는 계속 이용할 수 있어야 한다. A에서 다른 계정으로 로그인해 이전 사용자 여행이 보이지 않는지 확인한다.
4. 이미 연결된 Google 계정에 별도 게스트 여행을 연결해 본다. 실패해도 게스트 여행은 유지되어야 한다. 별도 로그인 후 로그아웃하고 게스트 여행을 다시 연다.
5. 로그인에 실패하면 Google의 콜백 URI와 Supabase의 앱 복귀 주소를 각각 확인한다. 앱은 로그인 요청을 시작한 탭에서 15분 동안 복귀를 기다린다. [Supabase 인증 코드](https://supabase.com/docs/guides/auth/sessions/pkce-flow)는 발급 후 5분 안에 한 번만 교환할 수 있다. 오류 공유 시 인증 코드·토큰·이메일은 가린다.

## 자동 검증과 시연

`frontend`에서 `npm test`와 `npm run build`를 실행한다. 테스트는 모의 인증 응답을 사용한다. Google 공급자가 꺼져 있으면 기존 게스트 시작 흐름이 유지된다. 프런트엔드와 서버의 Supabase 설정을 모두 생략한 단일 여행 시연에는 로그인 화면이 나타나지 않는다.
