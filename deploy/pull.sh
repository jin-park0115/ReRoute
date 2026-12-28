#!/usr/bin/env bash
# EC2에서 1분마다 돈다(reroute-deploy.timer). CI를 통과한 main만 refs/deploy/web에 올라오고, 서버가 그것을 가져온다.
# refs/deploy/web 커밋: 내용은 빌드된 화면, 부모는 그 화면을 만든 main 커밋
set -euo pipefail

APP=${APP:-$HOME/ReRoute}
WEB=${WEB:-/srv/web}
STATE=${STATE:-$HOME/.reroute-deployed}
HEALTH_TRIES=${HEALTH_TRIES:-30}

healthy() {
  for _ in $(seq "$HEALTH_TRIES"); do
    if curl -fsS -m 5 -o /dev/null http://127.0.0.1:8000/openapi.json 2>/dev/null; then return 0; fi
    sleep 2
  done
  return 1
}

restart_with() { # $1: 직전에 설치된 커밋, $2: 켤 커밋. if 안에서 불려 set -e가 꺼지므로 실패를 직접 돌려준다
  if ! git diff --quiet "$1" "$2" -- requirements.txt .python-version; then
    "$HOME/.local/bin/uv" pip install -q --python .venv/bin/python -r requirements.txt || return 1
  fi
  sudo systemctl restart reroute || return 1
  healthy
}

main() { # 실행 중 이 파일이 바뀌어도 안전하게 함수로 다 읽고 시작한다
  cd "$APP"
  git fetch -q origin main +refs/deploy/web:refs/deploy/web
  local web src done_web="" old
  web=$(git rev-parse refs/deploy/web)
  src=$(git rev-parse "$web^")
  old=$(git rev-parse HEAD)
  if [ -f "$STATE" ]; then read -r done_web old < "$STATE"; fi
  if [ "$web" = "$done_web" ]; then return 0; fi

  echo "배포 시작: ${old:0:7} -> ${src:0:7}"
  git merge -q --ff-only "$src"
  # 화면·문서만 바뀌면 서버를 다시 켜지 않는다(재시작하면 메모리의 Slack 감지 연결이 끊긴다)
  if ! git diff --quiet "$old" "$src" -- . ':!frontend' ':!docs' ':!tests' ':!deploy' ':!.github' ':!supabase' ':!*.md'; then
    if ! restart_with "$old" "$src"; then
      echo "새 서버가 켜지지 않아 ${old:0:7}(으)로 되돌림" >&2
      git reset -q --keep "$old"
      restart_with "$src" "$old" || echo "되돌린 서버도 응답하지 않음" >&2
      echo "$web $old" > "$STATE" # 같은 커밋을 1분마다 다시 시도하지 않는다
      return 1
    fi
  fi

  sudo rm -rf "$WEB.new"
  sudo mkdir "$WEB.new"
  git archive "$web" | sudo tar --no-same-owner -xf - -C "$WEB.new"
  sudo chmod -R a+rX "$WEB.new"
  sudo test -s "$WEB.new/index.html"
  sudo rm -rf "$WEB.old"
  sudo mv "$WEB" "$WEB.old"
  sudo mv "$WEB.new" "$WEB"
  echo "$web $src" > "$STATE"
  echo "배포 완료: ${src:0:7}"
}

main "$@"
