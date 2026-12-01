#!/usr/bin/env bash

set -e

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_ROOT"
source "$PROJECT_ROOT/scripts/env_value.sh"
source "$PROJECT_ROOT/scripts/service_lifecycle.sh"
lifecycle_init

backend_unit=closing-bet-backend.service
frontend_unit=closing-bet-frontend.service
backend_port=$(env_port FLASK_PORT 5501)
frontend_port=$(env_port FRONTEND_PORT 3500)
probe_host=$(env_value FLASK_HOST)
probe_host=${probe_host:-${FLASK_HOST:-127.0.0.1}}
case "$probe_host" in 0.0.0.0|::) probe_host=127.0.0.1 ;; esac
backend_url="http://$probe_host:$backend_port/api/kr/market-gate"
frontend_url="http://127.0.0.1:$frontend_port/"

wait_for_unit_http() {
  local service=$1 unit=$2 url=$3 deadline
  deadline=$((SECONDS + LIFECYCLE_READY_WAIT_SECONDS))
  while [ "$SECONDS" -lt "$deadline" ]; do
    if lifecycle_http_ok "$service" "$url" 9>&- &&
      systemctl --user is-active --quiet "$unit" 9>&-; then
      return 0
    fi
    systemctl --user is-active --quiet "$unit" 9>&- || break
    sleep 1
  done
  echo "❌ $unit 준비 확인 실패. journalctl --user -u $unit 로그를 확인하세요." >&2
  return 1
}

for command in node npm; do
  command -v "$command" >/dev/null || {
    echo "❌ $command 실행 파일을 찾을 수 없습니다." >&2
    exit 1
  }
done
lifecycle_acquire_lock
trap lifecycle_release_lock EXIT
chmod 700 "$LIFECYCLE_LOG_DIR"

# 의존성 갱신은 두 서비스가 공유하는 venv와 node_modules를 변경한다.
systemctl --user stop "$frontend_unit" "$backend_unit" 9>&-
if bash "$PROJECT_ROOT/scripts/sync_dependencies.sh" 9>&-; then
  echo "🔨 Frontend production build... (logs/frontend.log)"
else
  status=$?
  echo "❌ 의존성 준비에 실패했습니다. 서비스를 시작하지 않았습니다." >&2
  exit "$status"
fi
if (cd "$PROJECT_ROOT/frontend" && node scripts/run-next.js build) 9>&- >> "$LIFECYCLE_LOG_DIR/frontend.log" 2>&1; then
  systemctl --user start "$backend_unit" 9>&-
  wait_for_unit_http backend "$backend_unit" "$backend_url"
  systemctl --user start "$frontend_unit" 9>&-
  wait_for_unit_http frontend "$frontend_unit" "$frontend_url"
  wait_for_unit_http backend "$backend_unit" "$backend_url"
  echo "✅ 백엔드·프런트엔드 준비 확인 완료"
else
  status=$?
  echo "❌ 프런트엔드 빌드에 실패했습니다. logs/frontend.log를 확인한 뒤 다시 실행하세요." >&2
  exit "$status"
fi
