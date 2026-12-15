# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

**Smart Money Bot: AI 기반 종가 베팅 & VCP 시그널 시스템**

AI-powered Korean stock market analysis system combining institutional flow analysis with VCP (Volatility Contraction Pattern) technical analysis. Uses hybrid AI approach (Gemini 3.7 Flash, GPT with Z.ai fallback) with Flask backend and Next.js dashboard.

**Live Demo**: https://close.highvalue.kr/dashboard/kr

---

## Development Commands

### Quick Start (All-in-One)
```bash
./restart_all.sh    # Automated setup: venv, deps, port cleanup, start both services
                    # .env 의 NEXT_MODE=prod 면 Next 를 빌드한 뒤 production 서버로 띄운다(운영). 기본은 dev
./stop_all.sh        # Verify and stop project-owned services on configured ports
```

### Python Backend
```bash
# Environment
python3.11 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

# Entry points
python run.py                    # Interactive menu (6 options)
python flask_app.py              # Flask server on port 5501

# Production
# 바인딩은 loopback 이다. 이유는 .env.example 의 FLASK_HOST 주석에 있다
gunicorn flask_app:app --bind 127.0.0.1:5501 --workers 2 --threads 8 --timeout 120 --keep-alive 0

# Testing
pytest                          # All tests
pytest tests/test_vcp.py        # Specific file
pytest -v                       # Verbose
```

### Next.js Frontend
```bash
cd frontend
npm install
npm run dev                     # Port 3500
npm run build                   # Production build
npm run lint                    # ESLint
npm run type-check              # TypeScript check (tsc --noEmit)
npm run test                    # Vitest tests (run once and exit)
npm run test:watch              # Vitest watch mode
npm run test:coverage           # Coverage report
```

---

## Architecture Overview

### System Flow
```
Data Layer → Engine Layer (Modular) → AI Core Layer → Service Layer
```

### Refactored Modular Structure (SOLID Principles)

**Core Refactored Modules** (use these patterns for new code):
- `engine/constants.py` - All magic numbers/thresholds centralized (dataclass)
- `engine/phases.py` - Signal generation 4-phase pipeline (SRP)
- `engine/data_sources.py` - Strategy pattern for data fetching
- `engine/error_handler.py` - Standardized error handling decorators
- `engine/exceptions.py` - Custom exception hierarchy
- `engine/pandas_utils.py` - DataFrame operations, NaN handling
- `engine/llm_utils.py` - LLM retry logic decorators

**Phase Pipeline** (phases.py):
```python
Phase1Analyzer: Base analysis & pre-screening
Phase2NewsCollector: News collection
Phase3LLMAnalyzer: AI batch analysis
Phase4SignalFinalizer: Signal generation
SignalGenerationPipeline: Orchestrator
```

### Design Patterns to Follow

1. **Strategy Pattern** (data_sources.py): Abstract data source with FDR/pykrx/yfinance implementations
2. **Single Responsibility**: Each Phase class has one job
3. **Decorator Pattern**: `@handle_data_error`, `@async_retry_with_backoff`
4. **Template Method**: `BasePhase` with `execute()` template

### Constants Usage (engine/constants.py)
```python
from engine.constants import TRADING_VALUES, VCP_THRESHOLDS, SCORING, VOLUME, PRICE_CHANGE

TRADING_VALUES.S_GRADE      # 1조
TRADING_VALUES.MINIMUM      # 500억
VCP_THRESHOLDS.CONTRACTION_RATIO  # 0.7
SCORING.MIN_S_GRADE         # 15점
VOLUME.RATIO_MIN            # 2.0
PRICE_CHANGE.MIN            # 5%
```

---

## Key Files

### Entry Points
- `flask_app.py` - Flask application entry (port 5501)
- `run.py` - Interactive CLI menu
- `chatbot/` - AI chatbot package (`chatbot/core.py` is the orchestrator)

### Configuration
- `.env` - Environment variables (API keys, ports). The production server runs on this one
  file alone, in production mode too. `.env.production` and `.env.vertex` exist only in
  deployments that keep them, and hold real secrets when they do; `.gitignore` covers `.env.*`
  with `.env.example` as the only exception.
- `.env.example` - The tracked reference for every variable. Update it when adding one.
- `config.py` - Main configuration (dataclass-based)
- `engine/config.py` - Engine-specific config

### Flask Routes (Blueprint-based)
- `app/__init__.py` - Application factory
- `app/routes/kr_market.py` - Korean market API
- `app/routes/common.py` - Common API routes

---

## Code Style

### Python
- File header: `#!/usr/bin/env python3` + `# -*- coding: utf-8 -*-`
- Imports: stdlib → third-party → local (blank line separated)
- Type hints: Always include `List`, `Dict`, `Optional`
- Dataclasses: Use `field(default_factory=list)` for mutable defaults
- Logging: `logger = logging.getLogger(__name__)` at module level
- Numeric: Use underscores: `1_000_000_000`

### TypeScript/React
- Client components: `'use client';` at top
- Functional components with hooks
- Define interfaces for all data structures

---

## Code Philosophy — ponytail

Code work, reviews, and tests in this repo default to ponytail rules. Where the
ponytail plugin is installed, its SessionStart hook injects the full ruleset
automatically (flag file: `~/.claude/.ponytail-active`), so this section carries
only the repo-specific reading of it — and keeps it available where the plugin
is not installed.

**The ladder** — stop at the first rung that holds, before writing new code:
1. Does this need to exist at all? (YAGNI)
2. Does this repo already have it? Check `engine/constants.py`,
   `engine/pandas_utils.py`, `engine/error_handler.py`, `engine/llm_utils.py`
   before writing a new helper.
3. Does stdlib or an already-installed dependency (pandas, pykrx) cover it?
4. Only then: the minimum code that works.

**Relation to "Design Patterns to Follow" above**: that list applies when
*modifying modules that already use those structures*, not as a mandate to
introduce them in new code. No interface with one implementation, no config for
a value that never changes, no scaffolding "for later". Items under "Remaining
Refactoring Tasks" start when a real problem is observed, not preemptively.

**Bug fixes hit root cause**: one guard in the shared function beats a guard in
every caller. `grep` the callers before editing.

**Tests**: any branch, loop, parser, or signal/scoring decision leaves one
runnable check behind. Follow the existing `tests/**/test_*_refactor.py`
pattern; do not add a new framework or fixture layer. Trivial one-liners need
no test.

**Deliberate shortcuts**: when leaving a known ceiling in place, mark it —
`# ponytail: global lock, per-account locks if throughput matters`.

---

## Environment Variables

Required for AI functionality:
```bash
GOOGLE_API_KEY=your_gemini_key
OPENAI_API_KEY=your_openai_key
ZAI_API_KEY=your_zai_key

# Models — see .env.example for the authoritative list
GEMINI_MODEL=gemini-3.7-flash            # chatbot / bulk pre-analysis
ANALYSIS_GEMINI_MODEL=gemini-3.7-flash   # Phase 3 synthesis
VCP_GEMINI_MODEL=gemini-3.7-flash        # VCP signal analysis
CHATBOT_AVAILABLE_MODELS=gemini-3.5-flash-lite,gemini-3.7-flash,gemini-3.6-flash
```

Ports and data source:
```bash
FLASK_PORT=5501
FRONTEND_PORT=3500
DATA_SOURCE=krx
SCHEDULER_ENABLED=true
```

`ADMIN_API_TOKEN` 은 `/api/system/env` 의 관리자 게이트가 쓰는 서버 전용 값입니다. Next.js
라우트 핸들러가 NextAuth 세션으로 관리자를 확인한 뒤 이 토큰을 붙여 Flask 로 넘기고, Flask 는
그 토큰만 확인합니다. **비어 있으면 그 경로는 모든 요청을 403 으로 막습니다.** 루트 `.env` 에
두며 `NEXT_PUBLIC_` 접두사를 붙이지 않습니다. 붙이면 브라우저 번들에 실려 게이트가
무의미해집니다.

**이 토큰은 만료도 폐기 목록도 없는 순수 소지 비밀입니다.** `ADMIN_EMAILS` 에서 어떤 관리자를
지워도 토큰 값을 아는 사람은 loopback 으로 Flask 에 직접 요청해 그대로 통과합니다.

**두 게이트의 차이는 폐기 수단이 하나인가 둘인가입니다.** `services/admin_helpers.py` 의
`is_admin_email` 은 「이 사람이 누구인가」를 보고 `verify_admin_api_token` 은 「이 값을
아는가」만 봅니다. 둘 다 매 요청 `os.environ` 을 읽지만, **그 `os.environ` 을 바꾸는 수단은
워커 재기동 하나뿐입니다.** `ADMIN_EMAILS` 와 `ADMIN_API_TOKEN` 은 둘 다
`services/common_env_service.py` 의 `EDITABLE_ENV_KEYS` **밖**이라 설정 화면으로 바꿀 수
없고(관리자가 화면에서 자기 자신을 잠그는 것을 막으려는 의도적 설계입니다), `.env` 파일을
손으로 고쳐도 돌고 있는 워커에는 반영되지 않습니다.

그런데 `ADMIN_EMAILS` 에는 **두 번째 폐기 수단이 있습니다.** 그 사람의 NextAuth 로그인을
끊으면 `frontend/src/proxy.ts` 가 매 요청 `getToken` 으로 세션을 확인하므로 **재기동 없이
즉시 듣습니다.** `ADMIN_API_TOKEN` 뒤에는 계정이 없어 그 길이 없고, 값을 바꾸고 모두
재기동하는 것 외에는 막을 방법이 없습니다. 그래서 관리자를 내보낼 때는 `ADMIN_EMAILS` 에서
지우는 것만으로 끝나지 않고 이 토큰도 함께 돌려야 합니다.

**`[INFRA-042]` 이후로는 `INTERNAL_IDENTITY_SECRET` 이 더 넓은 것을 지킵니다.** 관리자
전용으로 닫은 라우트 열둘의 판정이 그 키로 서명된 신원에 걸려 있으며, 그 안에 구독자에게
실제 메시지를 보내는 경로가 들어 있습니다. 이 키가 새면 서명을 위조해 그 전부를 통과할 수
있으므로, 회전 대상을 `ADMIN_API_TOKEN` 하나로 좁혀 생각하지 않습니다.

`frontend/src/lib/identity.ts` 의 `IDENTITY_TTL_SECONDS`(120 초)를 폐기 수단으로 오해하지
않습니다. 그것은 **서명의 신선도만 정하며 인가와 무관합니다.** 만료되면
`frontend/src/proxy.ts` 가 NextAuth 세션으로 다시 서명하는데, 그 경로는 `ADMIN_EMAILS` 를
보지 않습니다.

`[INFRA-062]`부터 신원 헤더는 `v2.<이메일 base64url>.<만료 시각>.<HMAC>` 형식입니다.
HMAC은 이 버전·이메일·만료와 실제 HTTP 메서드, 한 번 decode한 API pathname을 함께
검증합니다. Next proxy와 Flask가 각각 관측한 요청을 사용하므로 다른 경로나 메서드로
옮긴 서명은 인증되지 않습니다. 구형 3-part 서명은 허용하지 않습니다.

경로에는 `/api/`가 포함되고 query·본문은 포함되지 않습니다. 같은 메서드·경로의 재전송을
막는 nonce 저장소는 두지 않습니다. TTL과 내부 비밀 보호는 계속 필요합니다.
Next와 Flask는 같은 릴리스로 적용해야 합니다. 구형·신형 워커를 섞으면 정상 로그인 요청도
검증에 실패할 수 있으며, 호환성을 위해 구형 서명을 다시 허용하지 않습니다.


회전 절차입니다. 순서를 지키지 않으면 관리자 화면이 그 사이 동안 막힙니다.

1. 새 값을 만들어 루트 `.env` 의 `ADMIN_API_TOKEN` 을 바꿉니다.
   `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`
   고칠 파일은 이 하나입니다. Flask 의 `load_dotenv()` 는 `.env` 만 읽습니다. Next 의 실행기
   (`frontend/scripts/run-next.js`)는 `frontend/` 와 루트에서 각각 `.env.production.local` →
   `.env.local` → `.env.production` → `.env` 순으로 읽되 없는 파일은 건너뛰므로, 운영 서버처럼
   루트 `.env` 하나만 있으면 production 모드도 그 파일로 돕니다. 앞 순위 파일을 따로 두는
   배포에서만 그 파일의 값도 함께 바꿉니다. 그런 파일을 새로 만들어 비밀을 두 곳에 두지
   않습니다. 회전 지점만 늘어납니다.
2. **Flask 워커와 Next 를 모두 재기동합니다.** `verify_admin_api_token` 은 부를 때마다
   `os.environ` 을 읽지만, `.env` 파일을 고치는 것은 **이미 돌고 있는 워커의 `os.environ` 을
   바꾸지 않습니다.** 그 값을 채우는 것은 기동 시점의 `load_dotenv()` 한 번뿐입니다. 설정
   화면도 길이 아닙니다. `ADMIN_API_TOKEN` 은 `EDITABLE_ENV_KEYS` 밖이라 그 화면으로 바꿀 수
   없습니다. 재기동 외에 다른 수단이 없습니다. Next 도 같습니다. 라우트 핸들러는 `process.env`
   를 부를 때마다 읽지만 (`frontend/src/app/api/system/env/route.ts` 의 `resolveAdminToken`),
   그 `process.env` 를 루트 `.env` 에서 채우는 것은 기동 시점 한 번뿐입니다. `[INFRA-055]`의
   npm 실행기는 루트 설정을 자식 환경으로 전달하므로 dev/start 모두 루트 설정 변경 후
   재기동해야 합니다.

확인은 관리자 화면의 설정 모달을 열어 값이 읽히는지 보는 것입니다. 403 이 나면 2번이 덜 끝난
것입니다.

**`INTERNAL_IDENTITY_SECRET` 도 같은 두 단계로 돌리되 실패의 파급이 훨씬 큽니다.**
`ADMIN_API_TOKEN` 을 잘못 돌리면 관리자 설정 화면만 403 이 되지만, 이 키가 Flask 와 Next
사이에서 어긋나면 `verify_identity_header` 가 모든 요청에 `None` 을 돌려주므로 **모든
사용자의 신원이 익명으로 떨어집니다.** 관리자 화면만이 아니라 챗봇 소유자 판정과 쿼터 키도
함께 무너집니다. 두 값이 같은 `.env` 에 나란히 있으므로, 한쪽이 샜다고 판단해 회전에 들어가는
상황이면 다른 쪽도 샜다고 보고 함께 돌립니다.

**회전을 장 중에 하지 않습니다.** 예정 시각 전에 리더가 당일 예약 표식을 남겼다면,
재기동 후 실행 기록·당일 결과·수동 작업이 없는 경우에만 그날 장 마감 작업을 보충합니다.
작업이 시작됐다는 기록이 있으면 실패와 중단도 재실행을 막습니다.
보류 사유는 `scheduler_runtime_status.json`의 `closing_blocked`에 남습니다.
수동 작업 때문에 보류되면 당일 실행 조건을 분당 한 번 다시 확인합니다.
백그라운드 갱신이 도는 중에 재기동하면 그 작업이 종료될 수 있습니다.

설정 화면에서 자격 증명을 바꿔도 **요청을 처리한 워커의 `os.environ` 만 바뀝니다.**
종가베팅 리포트, VCP 분석, AI 채팅·VCP 상담은 예외입니다. 새 작업이나 채팅 턴을 시작할 때
저장된 공급자·모델·추론 강도와 OpenAI 키를 한 스냅샷에서 읽습니다.
`services/notifier.py` 와 `engine/messenger_config.py` 는 객체를 만들 때 `os.getenv` 로
값을 읽으므로, 워커가 둘 이상이면 나머지 워커는 재기동 전까지 옛 값을 계속 씁니다. 유출된
키를 이 화면으로 교체했다면 반드시 워커를 모두 재기동해야 실제로 바뀝니다.

`VCP_AI_PROVIDERS` 와 `VCP_SECOND_PROVIDER` 는 `VCPMultiAIAnalyzer` 가 만들어질 때 한 번
읽혀 두 번째 AI 프로바이더를 확정합니다. 두 번째 자리는 GPT 하나이며, `[VCP-046]` 이후
두 변수의 perplexity 값은 경고와 함께 GPT 로 바뀝니다. 확정한 값은 실행 경로와 재분석 캐시 판정이
함께 씁니다. 저장된 공급자·GPT 설정이 바뀌면 다음 작업부터 각 워커가 새 분석기를 사용합니다.

---

## Important Notes

1. **Ports**: Flask 5501, Next.js 3500
2. **Logs**: `logs/backend.log`, `logs/frontend.log`
3. **Data sources**: two separate fallback chains. Period data goes through `DataSourceManager` (FDR → pykrx → yfinance); single-ticker realtime quotes go through `fetch_stock_price` (Toss → Naver → yfinance)
   Toss 는 `[INFRA-130]`부터 모두 증권 공식 Open API(`openapi.tossinvest.com`, `TOSS_CLIENT_ID`·
   `TOSS_CLIENT_SECRET`)를 씁니다. 접근은 `engine/toss_openapi.py` 한 곳이 맡습니다. 클라이언트당 유효 토큰이
   하나뿐이라 토큰을 `data/toss_openapi_token.json`(0600)으로 워커·스크립트가 공유하고 발급은 파일 잠금 안에서
   합니다. 같은 클라이언트를 다른 프로그램에서 쓰면 서로의 토큰을 폐기합니다. 비공식 `wts-info-api` 는
   2026-11-04 부터 모든 요청이 거부되어 호출부를 없앴습니다.
   두 키가 비어 있으면 Toss 를 부르지 않고 각 체인의 다음 공급자(시세 Naver·yfinance, 수급 KRX·KIS)로 넘어갑니다.
   운영 서버는 2026-12-15 부터 같은 클라이언트를 다른 곳에서 쓰므로 `.env` 의 두 키를 주석 처리해 Toss 를 쓰지 않습니다.
   공식 API 가 주는 것은 현재가(한 번에 200종목), 일봉, 종목 기본 정보, 투자자별 순매수 **수량**입니다.
   투자지표(PER·PBR 등)·재무·안정성·업종·종목별 거래대금은 없습니다. `TossCollector` 는 그 값을 요청하지 않고
   비워 두며, 종목 상세 화면은 그 부분을 Naver 값으로 채웁니다. 묶음 시세(`get_prices_batch`)는 현재가만 주므로
   거래대금이 있어야 동작하는 종가베팅 Hybrid 동기화와 KRX 실패 시 Toss 대체 목록은 값을 바꾸지 않습니다.
   **Toss 의 거래량과 투자자별 수량은 KRX 와 넥스트레이드(NXT)를 합친 값**이라 NXT 지원 종목에서는 KRX 단독
   집계(pykrx)보다 큽니다(2026-12-02 대조에서 1.1~1.5배). 현재가도 장 마감 뒤 시간외 체결을 반영합니다.
   그래서 수급 CSV 의 Toss 행(`source=toss`)은 근사값으로 표시되고 다음 실행이 KRX 값으로 다시 받습니다.
   종목 상세 화면과 단건 재분석은 Toss 의 거래량·추정 거래대금 대신 같은 날 `daily_prices.csv` 의 KRX 값을 쓰고
   (`local_krx_volume_and_value`), 그 값이 없으면 화면은 거래대금을 비우고 재분석은 추정값임을 로그에 남깁니다.
   기관·외국인 수급(`create_institutional_trend`)은 별도 체인입니다. `[INFRA-131]`부터 KRX 일괄 조회 →
   KIS(`KIS_SUPPLY_MODE=backfill`) → Toss 순입니다.
   - KRX 순매수 목록은 그 투자자가 거래한 종목만 싣습니다. 한쪽 목록에만 있는 종목은 다른 쪽 순매수를 0 으로
     저장합니다. 두 목록 모두에 없는 종목(우선주처럼 목록에 실리지 않는 종목)은 0 으로 보지 않고 결측으로 둡니다.
   - 장 마감 직후의 당일 KRX 자료는 정규장 기준의 잠정치입니다(기관 행 수가 외국인 행 수의 87% 미만).
     기다리지 않고 쓰되 `source` 에 `_live` 를 붙이고, 다음 실행이 그 날짜를 다시 받아 확정값으로 바꿉니다.
   - 당일 KRX 조회가 비었거나 실패하면(미게시·장애·접속 제한) KIS 로 채웁니다. KIS 값은 백만 원 반올림이라
     `kis_rounded` 로 표시됩니다. KIS 로도 기준을 못 채우면 `supply_source_pending` 으로 실패합니다.
     단위 미만이라 0 으로 온 금액은, 그 투자자의 거래량이 0 이면 실제 0 으로, 거래가 있었으면 순매수 수량×종가로
     추정해 저장합니다(`[INFRA-132]`). 추정을 버리면 KRX 없이 채우는 날에 당일 기준을 채우지 못합니다
     (2026-12-02 실측: 1,506/1,797). 추정값이 백만 원 이상이면 그 응답을 쓰지 않습니다.
   - **KRX Data Marketplace(pykrx 가 쓰는 곳)는 자동화 수단의 대량 조회를 약관으로 금지하고 IP 를 1일 제한합니다.**
     2026-12-02 에 종목별 조회 139건을 56초에 보낸 뒤 실제로 제한됐습니다. 종목마다 KRX 를 조회하는 코드를
     만들지 않습니다. 종목별 자료가 필요하면 KIS 같은 공식 API 를 씁니다.
   일별 시세(`create_daily_prices`)의 체인은 `[INFRA-132]`부터 KRX 일괄 조회 → KIS 종목별 일봉 → yfinance 입니다.
   - 실행마다 **저장된 마지막 거래일부터** 기준일까지 다시 받습니다. KRX 일별 시세는 그날 저녁까지 계속 바뀌므로
     (12-02 삼성전자: 16:03 에 195,500, 19:28 에 192,500, 20:05 에 192,000) 당일에 받은 행은 잠정값이고, 뒷날 다시
     받아야 확정값이 됩니다. 종전에는 그 다음 날부터 받아 지난 날의 행이 받은 시각의 값으로 남았고(09-22~11-24 저장
     종가의 67% 가 확정 종가와 달랐습니다), 당일 행이 이미 있으면 정기 실행이 아무것도 받지 않았습니다.
     **정기 실행(`CLOSING_SCHEDULE_TIME`, 운영 16:10)이 쓰는 당일 시세는 그 시각의 값이며 확정 종가가 아닙니다.**
   - KRX 가 기준일을 주지 않으면(접속 제한·장애) KIS 일봉으로 구간을 채웁니다(`services/kis_market.py`, 종목당 요청
     1건, 약 2,000건·14분). 지난 거래일의 KIS 일봉(시장 구분 J, 원주가)은 KRX 일별 시세와 같은 값이라 저장된 행을 덮어씁니다.
     거래가 없던 날은 KRX 처럼 시가·고가·저가를 0 으로 맞춥니다. 지난 기준일의 시세가 이미 저장돼 있으면 대체 수집을
     돌리지 않고 저장분을 씁니다.
   - yfinance 는 마지막 수단입니다. 거래정지 종목에 엉뚱한 값을 주고(000300: 21,086,206, 실제 4,200) 거래량 0 인
     행의 가격도 틀리므로, 거래량 0 인데 직전 저장 종가와 다른 행은 버리고 지난 거래일의 저장 행은 덮지 않습니다.
   - KIS 는 `KIS_SUPPLY_MODE=backfill` 일 때만 씁니다. 수급과 일별 시세가 같은 스위치를 쓰고, 요청·토큰 처리는
     `services/kis_supply.py` 의 `KisClient` 한 곳에 있습니다(요청 간격 0.4초). 둘은 같은 잠금
     (`data/kis_supply.lock`)을 써서 함께 돌지 않습니다.
   **pykrx 의 종목별 일봉(`get_market_ohlcv_by_date`·`get_market_ohlcv(시작, 끝, 종목)`)은 기본값(수정주가)에서 KRX 가
   아니라 Naver 로 나갑니다.** Market Gate 의 섹터 ETF·KODEX 200 조회와 모의투자 시세 대체 경로가 여기에 해당하며
   KRX 접속 제한의 영향을 받지 않습니다. KRX 로 나가는 것은 날짜별 전 종목 조회, 지수 조회, 투자자별 조회, 종목명 조회
   (`get_market_ticker_name`)입니다.
   설계와 남은 단계는 `tasks/market-data-reliability-spec-2026-12-02.md` 에 있습니다.
4. **Market Gate GET은 저장 자료만 조회합니다.** `[INFRA-047]`부터 최신·과거 조회 모두
   외부 분석이나 백그라운드 갱신을 시작하지 않습니다. 날짜는 유효한 YYYY-MM-DD/
   YYYYMMDD만 허용하며 잘못된 값은 파일 조회 전에400으로 거부합니다. 유효 저장값·스냅샷 또는 데이터 없음
   응답을 반환합니다. 갱신은 관리자 `POST /api/kr/market-gate/update`와 스케줄러가 담당합니다.
   이전 GET 전용 쿨다운 코드도 제거했습니다. 기존 원본 잠금 파일을 삭제하지는 않습니다.
   포트폴리오 가격 동기화는 scheduler lock을 획득한 bootstrap에서 시작합니다.
   리더는 매분 가격 루프 시작을 재확인해 기동 실패나 종료 후 복구합니다.
   `SCHEDULER_ENABLED=false`이면 자동 가격 동기화도 시작하지 않습니다. 비리더 워커의
   포트폴리오 조회는 공유 SQLite 가격을 읽으며 외부 조회를 시작하지 않습니다.
   GET의 기존 계정 초기화·자산이력 기록은 유지하므로 완전한 DB 무쓰기 계약은 아닙니다.
   데이터 상태 화면의 항목별 결과는 수동 업데이트 기록(`data/update_status.json`)이고, 장 마감 자동 분석은 따로
   기록됩니다(`scheduler_runtime_status.json` 의 `closing_run`). `[INFRA-133]`부터 수동 업데이트가 실패한 뒤 **같은
   거래일의** 자동 분석이 성공으로 끝났고 그 분석이 항목의 자료 파일을 실제로 다시 썼으면(파일 수정 시각이 자동 분석
   시작 뒤), `/api/system/update-status` 응답이 그 항목(Daily Prices, Institutional Trend, VCP Signals, AI Analysis,
   AI Jongga V2 중)을 완료로 싣고 `superseded_by` 를 붙입니다. `[INFRA-135]`부터 수동 실행이 그때의 최신 거래일을
   대상으로 했다면 그 뒤 거래일의 자동 분석도 같은 조건(성공, 파일을 다시 씀)에서 그 실패를 대신합니다. 2026-12-03 에
   12-02 16:03 의 수동 실패가 12-03 자동 분석 뒤에도 남았던 문제입니다. 과거 날짜를 지정한 실행은 같은 거래일만
   대신합니다. 화면의 실패 안내에는 그 수동 실행의 시각을 붙입니다. `[INFRA-136]`부터 스케줄러 상태가 마지막 성공
   기록(`last_successful_closing_run`)을 따로 남기고, 지금 자동 분석이 진행 중이거나 실패했으면 그 기록으로
   판정합니다. 그 전에는 다음 실행이 시작되면 성공 기록이 덮여 실행 동안(2026-12-03 16:10~16:22) 지난 수동 실패가
   다시 보였습니다. 자동 분석은 AI 분석이 실패하거나 재시도에서 수급만
   다시 돌아도 성공으로 끝나므로 파일 수정 시각으로 확인합니다. 저장된 수동 실행 기록은 바꾸지 않으며, Market Gate 는
   자동 분석이 만들지 않으므로 그대로 둡니다. 수동 실행의 대상 거래일은 모든 수동 실행이 지나는
   `app/routes/common.py` 의 `run_background_update` 가 `tradeDate` 로 저장합니다(데이터 상태 화면,
   `/api/kr/init-data`, `/api/kr/refresh` 공통). `tradeDate` 가 없는 2026-12-02 이전 기록만 시작 시각의 실시간
   기준일로 봅니다. 파일을 누가 다시 썼는지는 가리지 않으므로 화면 문구는 출처를 단정하지 않습니다.
5. **Scheduler**: `services/scheduler.py`가 업무 잡 두 개와 분당 가격 동기화 복구 잡 하나를 등록합니다. Market Gate 동기화는 `MARKET_GATE_UPDATE_INTERVAL_MINUTES`(코드 기본값 30분) 간격으로 돌고, 장 마감 분석은 `CLOSING_SCHEDULE_TIME`(기본 17:00 KST) 에 하루 한 번 돌며 종가베팅은 그 체인 안에서 이어집니다. 수집 단계 실패는 10~60분 뒤 한 번 다시 시도하고, 당일 KRX 조회가 비었는데 보조 공급자로도 못 채워(`supply_source_pending`) 실패했으면 그날 안에서 30분 간격으로 다시 시도합니다(`[INFRA-128]`). 종가 AI 단계만 실패했으면 30분~2시간 안에 종가베팅만 한 번 다시 돌립니다. 수집과 VCP(AI)는 다시 돌지 않습니다(`[JONGGA-048]`). 관련 모듈: `scheduler_jobs.py`, `scheduler_loop.py`, `scheduler_runtime_status_service.py`
6. **Tests**: pytest (Python), vitest (TypeScript)
   `[INFRA-134]`부터 pytest 는 이 서버의 설정을 읽지 않습니다. `tests/conftest.py` 가 `load_dotenv()` 를 끄고
   (`PYTHON_DOTENV_DISABLED`), 셸에 export 된 AI 공급자·모델·키(`engine/openai_profiles._AI_RUNTIME_KEYS`)를
   테스트마다 지웁니다. 그 전에는 `load_dotenv()` 가 상위 디렉터리의 `.env` 를 찾아(worktree 포함) 운영에 저장된
   AI 설정이 테스트로 들어왔고, LLM 관련 24건이 이 호스트에서만 실패했으며 한 건은 실제 Codex CLI 를
   실행했습니다. 환경 변수나 `.env` 가 필요한 테스트는 `monkeypatch.setenv` 나 자기 임시 파일로 준비합니다.
   실제 `.env` 를 읽는 검사는 `tests/scripts/test_env_value_sh.py` 의 기동 키 대조 하나뿐입니다.
   **`tests/` 아래 `test_*.py` 는 pytest 가 수집할 때 import 됩니다. 모듈 최상단에서 요청을 보내거나 LLM 을 부르는
   수동 스크립트를 그 이름으로 두지 않습니다.** 2026-12-02 까지 `tests/manual/test_gemini_reanalyze2.py` 가 수집될
   때마다 운영 Flask(`localhost:5501`)로 POST 를 보냈습니다(대상 엔드포인트가 은퇴해 410 만 돌려줬습니다).
   외부 접속 가드는 loopback 을 허용하므로 이런 요청을 막지 못합니다.
7. **루트 `AGENTS.md`**: codex 처럼 `AGENTS.md` 만 자동으로 읽는 도구의 진입점입니다.
   그 도구들은 이 파일을 읽지 않으므로 `AGENTS.md` 가 첫 절에서 이 파일을 먼저 읽도록
   지시합니다. 규범과 아키텍처는 이 파일에만 두고 `AGENTS.md` 에는 진입 방법과 코드
   작성 규칙만 둡니다. 같은 내용을 양쪽에 적으면 반드시 어긋납니다.
8. **`frontend/AGENTS.md` 와 `frontend/CLAUDE.md`**: `next dev` 가 실행될 때마다
   자동으로 만들고 되살리는 파일입니다. Next.js 16.2 부터 생긴 동작이며 공식 문서가
   커밋을 권합니다. 지우면 다음 실행에서 그대로 다시 생겨 작업 트리가 더러워지므로
   지우지 않습니다. `frontend/CLAUDE.md` 는 `@AGENTS.md` 한 줄이며, 그 지침은 이 파일을
   대체하지 않고 `frontend/` 아래 작업에 덧붙습니다. 내용은 설치된 Next.js 버전에 맞는
   문서를 `node_modules/next/dist/docs/` 에서 읽으라는 안내입니다.

---

## 프로젝트 스킬

작업 유형별 Agent Skills, Ponytail, pstack 선택은
[`engineering-workflow.md`](.agents/references/engineering-workflow.md)를 따른다.
Python은 `closing-bet-python`, Next.js는 `closing-bet-nextjs`, 검증은 `closing-bet-verify`를
참고합니다. 독립 검토 역할은 `closing-bet-reviewer`입니다.

### Market Gate 주기 저장

`[INFRA-056]`부터 관리자 Market Gate 주기 변경은 공통 `resolve_env_path`가 정한
루트 `.env`에 `MARKET_GATE_UPDATE_INTERVAL_MINUTES`를 저장합니다. 일반 설정 저장과
동일한 `.env.lock`으로 읽기·원자적 교체·요청 워커 적용을 직렬화합니다. 파일이 없으면
주기 키만 가진0600 파일을 만들고, 다른 키·여러 줄 값·줄바꿈은 보존합니다. 대상 키의
중복은 한 줄로 정규화하며 파싱 오류·파일/잠금 링크는 거부합니다.

읽기·파싱·교체 실패 시 런타임을 바꾸지 않습니다. 교체 뒤 적용 콜백이 실패하면 파일은
새 값으로 남고 요청은 오류가 됩니다. 디스크 롤백은 하지 않습니다. 실제 스케줄러 갱신은
종전처럼 실패를 로그에 남기는 best-effort이며, 스케줄러를 소유한 워커에서만 적용됩니다.
다른 워커의 메모리까지 즉시 전파하지 않으며 다음 프로세스 기동은 저장한 값을 읽습니다.


### Next 실행 환경 분리 — INFRA-055

`frontend`에서 `npm run dev`, `npm run build`, `npm run start`를 사용합니다.
세 명령은 `scripts/run-next.js`를 거쳐 Next를 실행하며 `restart_all.sh`도 같은 경계를
사용합니다. `npx next`나 Next 바이너리 직접 실행은 이 필터를 거치지 않습니다.

실행기는 부모 환경의 애플리케이션 값을 우선하고, frontend의 활성 환경 파일, 루트의
활성 환경 파일 순으로 빠진 값을 채웁니다. 각 디렉터리 안에서는 Next의
`.env.<mode>.local` → `.env.local` → `.env.<mode>` → `.env` 순서입니다.
`dev`는 development, `build/start`는 production으로 `NODE_ENV`를 고정합니다.
루트 `.env.vertex`는 읽지 않습니다. 값은 셸 코드로 실행하지 않고 설치된 Next env 파서로
읽습니다. 별도의 비밀 복사 파일을 만들지 않습니다.

Google 로그인, NextAuth URL/secret, 관리자 목록·토큰, 내부 신원 secret, API URL처럼
실제 Next가 쓰는 키와 명시한 프로세스 실행 변수만 자식에게 전달합니다. 실행용 변수는
부모 프로세스에서만 받으며 루트 환경 파일에서 채우지 않습니다. 정확한 허용 목록은
실행기에 있습니다. `ADMIN_API_TOKEN`과 `INTERNAL_IDENTITY_SECRET`은 Next 서버에도
필요하며 공개 키가 아닙니다. SMTP·LLM·알림 등의 백엔드 전용 키는 부모 환경에 있어도
Next 자식으로 전달하지 않습니다. 임의의 `NEXT_PUBLIC_*`나 `NODE_OPTIONS`도 전달하지
않습니다. 이 필터는 Next 자식의 환경 경계이며 실행기 자체가 시작되기 전의 부모 Node
초기화 옵션까지 차단하는 기능은 아닙니다.

변수 확장 전 참조도 검사합니다. 애플리케이션 값은 허용된 애플리케이션 키만 참조할 수
있으며, `NEXT_PUBLIC_*` 값은 허용된 공개 키만 참조할 수 있습니다. 따라서 공개 값의
`$ADMIN_API_TOKEN` 참조나 애플리케이션 값의 `$SMTP_PASSWORD` 참조는 기동 전에
거부됩니다. 숫자로 시작하는 참조도 같은 기준을 적용합니다. `$$`나 이스케이프된 변수
참조처럼 재확장 때 다른 이름을 만들 수 있는 표현은 거부하고, 비참조 `$()` 같은 문자와
안전한 정적 참조만 허용합니다. 공개 변수에 비밀 문자열을 직접 붙여 넣은 경우까지
자동 식별하지는 않습니다.

기존 `frontend/.env -> ../.env` 링크만 사전 검사가 끝나면 제거합니다. 다른 링크나
일반 파일을 임의로 덮어쓰지 않습니다. 활성 frontend 환경 파일에 허용하지 않은 키가
있거나 환경 입력이 일반 파일이 아니면 Next를 시작하지 않습니다. 설정을 추가·변경할 때는
실행기를 다시 거쳐야 합니다. 실행 중 frontend 파일을 편집하는 동작을 지속 감시하는
보안 장치로 해석하지 않습니다.

`.next`는 no-follow로 연 디렉터리의 파일 디스크립터를 통해 권한을 `0700`으로 좁히고
기존 캐시를 보존합니다. `O_NOFOLLOW`·`O_DIRECTORY`를 지원하지 않는 플랫폼은
안전 플래그를 생략하지 않고 기동을 거부합니다.
필요한 Next 서버 인증키는 private compiler cache에 남을 수 있으므로 이 권한 보호는
계속 필요합니다. 예전에 생성된 캐시의 삭제나 실행 중 운영 프로세스 재시작은 이 라운드가
수행하지 않았습니다. 새 환경은 다음 명시적 실행부터 적용됩니다.

## 감사 IP와 지원 배포 경계

`[INFRA-045]`의 감사 IP는 Flask가 직접 관측한 연결 상대(`remote_addr`)입니다.
활동 로그·화면 이벤트 로그·챗봇 로그 모두 `X-Forwarded-For`를 신뢰하지 않습니다.
프록시 뒤에서는 프록시 주소일 수 있으며 실제 사용자 주소로 해석하지 않습니다.
`[INFRA-046]`에서 Flask만 공개하던 Procfile을 제거했습니다. 지원 운영은 Next와
loopback Flask 두 프로세스입니다. 별도 PaaS 구성을 만들거나 실제 배포를 변경하지 않습니다.
