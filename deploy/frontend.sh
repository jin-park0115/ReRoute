#!/usr/bin/env bash
# 화면을 빌드해 EC2의 Caddy 폴더(/srv/web)에 올린다. 사용법: deploy/README.md '화면 배포'
set -euo pipefail
: "${VITE_SUPABASE_URL:?}" "${VITE_SUPABASE_PUBLISHABLE_KEY:?}" "${SSH_KEY:?}"
# Git Bash는 윈도우 프로그램에 넘기는 /api를 C:/Program Files/Git/api로 바꾼다. 이 값은 그대로 넘긴다
export MSYS2_ENV_CONV_EXCL=VITE_API_URL
export VITE_API_URL=/api
cd "$(dirname "$0")/../frontend"
npm ci
npm run build
if grep -qE "[A-Za-z]:/[^\"'\`]*/api" dist/assets/*.js; then echo "서버 주소가 /api가 아니라 배포를 멈춤" >&2; exit 1; fi
# 새 폴더에 다 올린 뒤 이름을 바꾼다. 직전 화면은 /srv/web.old에 남는다
tar -C dist -czf - . | ssh -i "$SSH_KEY" ubuntu@rerroute.duckdns.org '
  set -e
  sudo rm -rf /srv/web.new
  sudo mkdir /srv/web.new
  sudo tar --no-same-owner -xzf - -C /srv/web.new
  sudo chmod -R a+rX /srv/web.new
  sudo test -s /srv/web.new/index.html
  sudo rm -rf /srv/web.old
  sudo mv /srv/web /srv/web.old
  sudo mv /srv/web.new /srv/web'
curl -fsS -o /dev/null https://rerroute.duckdns.org/
echo "배포 완료: https://rerroute.duckdns.org"
