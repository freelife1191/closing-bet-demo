#!/usr/bin/env bash

set -e

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$PROJECT_ROOT/scripts/service_lifecycle.sh"
lifecycle_init

command -v node >/dev/null || {
  echo "❌ node를 찾을 수 없습니다. 운영 Node.js 환경을 확인하세요." >&2
  exit 1
}
lifecycle_acquire_lock
trap lifecycle_release_lock EXIT

# Next가 실행 중에 읽는 .next를 빌드가 덮어쓰므로 프런트엔드를 먼저 내린다.
systemctl --user stop closing-bet-frontend.service 9>&-
echo "🔨 Frontend production build... (logs/frontend.log)"
if (cd "$PROJECT_ROOT/frontend" && node scripts/run-next.js build) 9>&- >> "$LIFECYCLE_LOG_DIR/frontend.log" 2>&1; then
  systemctl --user restart closing-bet-backend.service closing-bet-frontend.service 9>&-
else
  status=$?
  echo "❌ 프런트엔드 빌드에 실패했습니다. logs/frontend.log를 확인한 뒤 다시 실행하세요." >&2
  exit "$status"
fi
