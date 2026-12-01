# 운영 서버의 실행 관리

## 비공개 운영자 Codex 채팅

신뢰할 수 있는 운영자만 접근하는 환경에서 루트 `.env`에 `ADMIN_CODEX_CHAT_ENABLED=true`를 설정하면, `ADMIN_EMAILS`에 등록된 Google 로그인 계정의 AI 채팅과 VCP AI 상담이 서버의 Codex CLI를 사용합니다. Flask 서비스와 같은 OS 계정·`HOME`에서 `codex login status`가 ChatGPT 로그인을 표시해야 하고, 서비스의 `PATH`에서 `codex`를 찾을 수 있어야 합니다. 설정을 끄면 기존 서버 공급자로 돌아갑니다.

Codex 응답은 생성이 끝난 뒤 기존 대화 스트림으로 전달됩니다. 텍스트 전용이며, 같은 서버 계정에서 한 번에 한 요청만 실행합니다. `ADMIN_CODEX_REPORT_ENABLED=true`와 `ADMIN_CODEX_VCP_ENABLED=true`는 각각 AI 리포트와 VCP 종목 상세 분석을 Codex로 전환합니다. 이 두 설정은 해당 서버의 예약 실행에도 적용되므로 운영자가 관리하는 비공개 환경에서만 켭니다. VCP 분석에는 구독에서 사용 가능한 모델 슬러그를 `ADMIN_CODEX_VCP_MODEL`에 지정합니다. 추천은 기존 슬롯에 저장하고 공급자 `codex`, 요청 모델, 입력 지문으로 재사용을 검증합니다. 사용량 제한이 감지되면 세 경로가 60초 대기 상태를 공유합니다.

예약 배치와 채팅 실행이 겹치면 뒤에 시작한 작업은 경합 오류를 반환합니다. 예약 작업의 시각을 분리하는 것이 좋습니다. 브라우저 연결 종료는 실행 중인 CLI에 전달되지 않으므로, CLI가 응답하거나 타임아웃으로 끝날 때 잠금이 해제됩니다.

관리자 설정의 **AI 공급자 연결**에서 서버 Codex 로그인 상태와 Claude 프로젝트 키 설정 여부를 확인하고 Codex 배정·추론 강도·VCP 모델을 저장할 수 있습니다. 배정 해제는 해당 기능의 사용 경로를 바꿉니다. CLI 로그인·로그아웃은 서버 서비스 계정에서 관리합니다.

## 수급·업데이트 진단 이력

서버는 `data/update_diagnostics.db`에 최근 30일간 구조화된 수급·업데이트 이벤트를 보관합니다. DB는 첫 이벤트에 자동 생성됩니다. 수동 실행은 업데이트 상태의 `startTime`, 정기 실행은 `closing_run.started_at`을 실행 ID로 사용합니다. 기록에는 단계 상태, pykrx 날짜별 응답·교집합·유효 행 수, Toss 시도 결과와 중단 사유, 수집·선정 충족 수가 남습니다. 조회 가능한 진단 정보만 저장하며 공급자 응답 원문, 인증 정보, 자유 형식 예외 메시지는 저장하지 않습니다.

운영 서버의 서비스 작업 디렉터리에서 다음 읽기 전용 명령으로 최근 이벤트를 확인할 수 있습니다.

```bash
sqlite3 -readonly data/update_diagnostics.db \
  'SELECT run_id, trade_date, kind, subject, details FROM update_events ORDER BY id DESC LIMIT 50;'
```

`toss_backfill`의 `target_shortfall`은 기준일 수급 부족 수이고, `window_shortfall`은 수급만으로 본 5거래일 부족 수입니다. 실제 선정 허용 여부는 유효 종가와 5거래일 수급을 함께 비교합니다. `manual_step.status_saved=0`이면 단계 결과가 진단 DB에는 남았지만 화면용 상태 파일에 반영되지 않았습니다. SQLite 진단 쓰기에 실패하면 애플리케이션 로그에 기록하며 분석 데이터의 저장 경로는 계속 동작합니다.

### KIS 수급 비교 및 백필

`KIS_SUPPLY_MODE=off`가 기본이다. `shadow`는 비교·호출 집계만 SQLite에 남긴다. `backfill`은 기존 수급의 결측만 채우며, 키 권한·금액 단위·게시 시각·데이터 사용 범위가 확인된 뒤 활성화한다. `KIS_SUPPLY_ENV`, `KIS_APP_KEY`, `KIS_APP_SECRET`, `KIS_SUPPLY_KRW_MULTIPLIER`를 설정하고, 활성화 시 당일 확정 자료를 요청할 수 있는 `KIS_SUPPLY_FINAL_AFTER_KST`도 확인한다. 조회 데이터는 KRX 시장으로 제한한다. 인증·조회 이외의 엔드포인트는 연결하지 않는다. 공급자 기능과 운영 전환 조건은 [금융 API 연동 설계](../docs/superpowers/specs/2026-12-01-financial-api-resilience-design.md)를 참고한다.

진단 종류 `kis_supply`는 종료 사유와 실제 요청 수, `kis_attempt`는 후보 및 값 비교 건수, `kis_cooldown`은 공급자 대기 시간을 기록한다. 토큰은 워커 메모리에만 보관한다. 같은 저장소의 수집 잠금으로 동시 KIS 수집을 막고, 다른 워커가 최근 발급했다면 발급 대기 상태를 기록한다.

## systemd 사용자 서비스로 운영하는 경우

두 사용자 유닛이 사용하는 체크아웃에 최신 소스를 반영한 뒤 `./restart_prod.sh`를 실행합니다. 두 서비스를 중지하고 `scripts/sync_dependencies.sh`로 Python 가상환경과 Python·Node 의존성을 준비한 뒤 Next.js 운영 빌드를 생성합니다. 백엔드를 먼저 시작해 `/api/kr/market-gate` 응답을 확인한 뒤 프런트엔드를 시작합니다. 준비 확인에 쓰는 포트는 루트 `.env`의 `FLASK_PORT`, `FRONTEND_PORT`와 유닛 설정을 일치시켜야 합니다.

systemd 유닛의 `ExecStart`는 해당 체크아웃의 `venv/bin/gunicorn flask_app:app`과 `node scripts/run-next.js start`를 사용해야 합니다. 백엔드 실행 옵션은 `restart_all.sh`의 Gunicorn 명령을 참고합니다. 의존성 설치 또는 빌드가 실패하면 두 서비스는 중지된 상태로 남습니다. 빌드 오류는 `logs/frontend.log`, 기동 오류는 `journalctl --user -u <서비스명>`에서 확인한 뒤 다시 실행합니다.

Codex 연동 시에는 백엔드 사용자 유닛을 관리하는 OS 계정으로, `command -v codex`와 `codex login status`가 성공하는 셸에서 실행합니다. 스크립트는 백엔드 전용 `60-project-codex.conf`를 `${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/closing-bet-backend.service.d/`에 생성하고, CLI를 찾은 `PATH`와 `CODEX_HOME`(기본값 `$HOME/.codex`)을 전달합니다. 인증 파일은 기존 위치에서 사용합니다. 유닛의 `EnvironmentFile` 또는 다른 설정에서 같은 변수를 지정했다면 값이 일치하는지 확인합니다. 재시작 후 **설정 → 시스템 → AI 공급자 연결 → 연결 상태 확인**에서 확인할 수 있습니다.

## 저장소 스크립트로 직접 운영하는 경우

`./restart_all.sh`와 `./stop_all.sh`로 두 서비스를 관리합니다.
앞단의 Caddy 가 `localhost:3500` 으로 리버스 프록시합니다. macOS 개발 머신과 같은 경로이며,
스크립트에는 플랫폼을 가르는 분기가 없습니다. 갈리는 것은 `.env` 의 `NEXT_MODE` 하나입니다(아래
「Next 를 production 으로 돌리기」).

`restart_all.sh` 가 띄운 프로세스는 `lifecycle_exec_detached` 가 새 세션으로 분리하므로 ssh
로그아웃에는 살아남습니다. 단, 이것은 로그아웃할 때 그 사용자의 프로세스를 모두 정리하지 않는
호스트를 전제합니다. Ubuntu 의 기본 로그인 설정이 그렇고, 그 설정을 바꾼 호스트에서는 로그아웃과
함께 서비스가 내려갑니다. **재부팅 뒤에는 아무것도 자동으로 뜨지 않고, 프로세스가 죽어도 되살리는
것이 없습니다.** 재부팅 뒤에는 손으로 `./restart_all.sh` 를 실행합니다.

**다른 실행 관리자와 병행하지 않습니다.** 스크립트는 종료 대기 중이거나 종료 직후에 포트를 다시
잡은 프로세스만 잡아내고 비영점으로 끝납니다. 되살리는 지연이 그보다 긴 관리자는 잡지 못하므로,
같은 서비스를 되살리는 관리자가 있으면 두 경로가 포트를 두고 번갈아 재시작합니다.

## 환경 드리프트

운영 서버의 `.env` 는 2026-09-22 에 `FLASK_HOST=127.0.0.1` 로 바꾸어 저장소의 `.env.example` 과
같아졌습니다. `.env` 는 git 이 추적하지 않으므로 코드로 강제하지 않으며, 스크립트로 운영하는 지금은
이 값이 loopback 계약의 방어선입니다. `0.0.0.0` 이 실제로 무엇을 여는지는 `.env.example` 의
`FLASK_HOST` 주석에 있습니다.

운영 `.env` 에는 `CLOSING_SCHEDULE_TIME`, `SLACK_WEBHOOK_URL`, `VCP_GPT_FALLBACK_MODEL`,
`VCP_ZAI_API_TIMEOUT` 이 없지만 조치할 것이 없습니다. 네 키 모두 코드에 기본값이
있습니다. `services/scheduler.py` 의 `_resolve_daily_schedule_time` 호출이
17:00 을, `services/notifier.py` 의 `__init__` 이 빈 웹훅 주소를, `engine/config.py` 의 같은
이름 프로퍼티 둘이 나머지를 채웁니다. Z.ai 타임아웃은 `ANALYSIS_LLM_API_TIMEOUT` 을 먼저 보고
그것도 없으면 180초입니다(2026-09-22 서버 감사, 실제 로그로 확인). `VCP_PERPLEXITY_API_TIMEOUT`
은 `[VCP-046]` 에서 Perplexity 와 함께 제거되었습니다. 다음 사람이
다시 조사하지 않도록 적어 둡니다.

## Next 를 production 으로 돌리기

`[INFRA-076]` 이전에는 운영도 `run-next.js dev` 로 떠 있었습니다. Next 16 의 dev 서버는 Origin 이
`localhost` 가 아닌 `/_next/hmr` 웹소켓을 403 으로 막고(`allowedDevOrigins`), 그 연결이 없으면
클라이언트가 API 호출을 시작하지 않습니다. 그래서 대시보드가 틀만 그려지고 값이 전부 `--` 였고,
서버 안의 `http://localhost:3500` 만 정상이었습니다. 그 사이 Caddy 에 `/_next/hmr` 요청의 `Origin` 을
`http://localhost:3500` 으로 바꿔 넘기는 `@hmr` 블록을 두어 화면을 살려 두었습니다.

`.env` 에 `NEXT_MODE=prod` 를 두면 같은 `./restart_all.sh` 가 다음 순서로 돕니다. 중지 → 의존성 동기화 →
`node scripts/run-next.js build`(전경, 출력은 `logs/frontend.log` 에 이어 쓰고 실패하면 마지막 15줄을 화면에
보여 줍니다) → gunicorn → `node scripts/run-next.js start`.
빌드가 실패하면 비영점으로 끝나며 아무 서비스도 시작하지 않습니다. 그 시점에는 이전 서비스가 이미
내려가 있으므로, **다운타임은 빌드 시간과 기동 시간의 합입니다.** 빌드가 실행 중인 서버가 읽는
`frontend/.next` 에 쓰고, 빌드에 필요한 의존성 동기화가 서비스를 내린 뒤에만 돌도록 계약되어 있어
빌드 후 교체 방식은 채택하지 않았습니다. `next.config.js` 의 rewrites 대상(`API_URL`)은 빌드 때
고정되므로 `.env` 를 바꾸면 반드시 `./restart_all.sh` 로 다시 빌드합니다. 빌드는 타입 검사를 포함합니다.

### 적용 절차 (Ubuntu)

```bash
# 1. 모드 지정. 따옴표 없이 적는다. 이미 줄이 있으면 그 줄을 고친다. 값을 비워 두면 dev 로 뜬다.
grep -q '^NEXT_MODE=' .env && sed -i 's/^NEXT_MODE=.*/NEXT_MODE=prod/' .env || printf 'NEXT_MODE=prod\n' >> .env

# 2. 재기동. 「🔨 Frontend production build...」 뒤 빌드가 logs/frontend.log 에 기록되고 끝에 「🎉 Ready!」가 나와야 한다.
#    비영점으로 끝나면(빌드 실패 포함) 서비스는 내려간 상태다. 원인은 그 로그에 있고, 바로 아래 「되돌리기」로 간다.
./restart_all.sh

# 3. 프로세스 확인. 기록 PID 는 run-next.js start 래퍼이고 포트는 next-server 가 쥔다.
ps -o pid,pgid,command -p "$(cut -d'|' -f1 logs/frontend.pid)"
ss -ltnp 'sport = :3500'
```

`./restart_all.sh` 나 `./stop_all.sh` 가 「frontend PID … 의 종료를 확인하지 못했습니다」로 끝나면
`ss -ltnp 'sport = :3500'` 으로 포트를 봅니다. 비어 있으면 종료는 된 것이고 보고만 거짓 음성입니다.
`[INFRA-077]` 전에는 `lifecycle_pid_alive` 가 `ps` 가 빈 값을 주는 순간을 「살아 있음」으로 읽고 이어지는
시작 시각 대조가 메시지 없이 실패하는 경합이 있었고, 그 경로는 SIGTERM 뒤 8초 안에 내려가지 않아 KILL 로
넘어간 뒤에만 닿았습니다. 지금은 그 순간을 종료로 판정하고, KILL 로 올릴 때 `⚠️ … KILL 로 올립니다` 한 줄을
stderr 에 남깁니다. `ps -o stat=` 과 바로 다음 `ps -o lstart=` 사이에 프로세스가 사라지는 더 좁은 창은 남아
있으며, 그때도 같은 ❌ 한 줄로 끝납니다. macOS 의 prod 사이클 여섯 번 가운데 첫 번째가 그렇게 끝났고, 8초를
넘긴 이유는 재현되지 않았습니다(연결 없이, 그리고 keep-alive 1개를 쥔 채 잰 그룹 소멸은 0.04초 이내). 다음에
같은 일이 생기면 ⚠️ 줄의 유무로 8초 초과 여부를 가릴 수 있습니다. 포트가 비었으면 `./restart_all.sh` 를 다시
실행하면 됩니다.

브라우저에서 `NEXTAUTH_URL` 의 호스트로 `/dashboard/kr` 을 엽니다. 확인할 것은 넷입니다. 콘솔에
`/_next/hmr` 오류가 없어야 하고, 네트워크 탭에 `/api/kr/*` 호출이 생겨야 하며, 대시보드에 값이
표시되어야 하고, Google 로그인이 `NEXTAUTH_URL` 로 돌아와야 합니다. 마지막 항목은 `next start` 가
`run-next.js` 의 production 환경 필터로 같은 키를 받는지를 실제로 확인하는 것입니다.

```bash
# 4. Caddy 의 땜질 제거. @hmr 블록만 지운다. 저장소의 deploy/caddy/Caddyfile 에는 원래 없다.
sudo cp /etc/caddy/Caddyfile /etc/caddy/Caddyfile.bak
sudoedit /etc/caddy/Caddyfile
sudo -u caddy caddy validate --config /etc/caddy/Caddyfile
sudo systemctl reload caddy

# 5. 재확인. 강력 새로고침 뒤 3 의 브라우저 확인을 반복한다.
```

### 되돌리기

```bash
sed -i 's/^NEXT_MODE=.*/NEXT_MODE=dev/' .env   # 줄을 지워도 같다. 기본값이 dev 다
./restart_all.sh
```

dev 로 돌아간 뒤에는 4 에서 지운 `@hmr` 블록이 없으므로 대시보드가 다시 비어 보입니다. 백업에서
블록을 되살리거나, dev 서버를 운영에 계속 쓰기로 결정한 경우에만 `next.config.js` 에
`allowedDevOrigins: process.env.NEXTAUTH_URL ? [new URL(process.env.NEXTAUTH_URL).hostname] : []`
를 둡니다. 도메인 리터럴은 어느 쪽에도 넣지 않습니다. 공개 URL 의 출처는 `.env` 의 `NEXTAUTH_URL`
하나입니다.

dev 는 `.next/dev` 아래에 쓰므로 prod 빌드 산출물과 섞이지 않습니다.
