#!/usr/bin/env bash
# CI에서만 쓴다. frontend/dist를 refs/deploy/web 커밋으로 올린다. 브랜치가 아니라서 Vercel이 배포하지 않는다.
set -euo pipefail
src=$(git rev-parse HEAD)
root=$(git rev-parse --show-toplevel)
printf '%s\n' "$src" > "$root/frontend/dist/version.txt"
GIT_DIR=$(git rev-parse --absolute-git-dir)
GIT_INDEX_FILE=$(mktemp -u)
export GIT_DIR GIT_INDEX_FILE
cd "$root/frontend/dist"
git --work-tree=. add -Af .
tree=$(git write-tree)
commit=$(git -c user.name=reroute-deploy -c user.email=deploy@users.noreply.github.com commit-tree "$tree" -p "$src" -m "web: $src")
git push -q origin "+$commit:refs/deploy/web"
echo "올림: $commit (main $src)"
