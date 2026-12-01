# AGENTS.md

**Smart Money Bot: AI 기반 종가 베팅 & VCP 시그널 시스템**

기관 수급 분석과 VCP(변동성 수축 패턴) 기술적 분석을 결합한 한국 주식 시장 분석
시스템이다. Flask 백엔드와 Next.js 대시보드로 이루어져 있고, 추론에는 Gemini 와
Z.ai 계열 모델을 함께 쓴다.

**라이브**: https://close.highvalue.kr/dashboard/kr

---

## 작업 시작

- 답변은 한국어로 작성하고, 시각은 Asia/Seoul을 기준으로 표시한다.
- 세션을 시작하면 `CLAUDE.md`에서 아키텍처와 운영 제약을 확인한다.

## 개발 작업의 필수 절차

기획·설계·트러블슈팅·구현·리뷰·테스트 요청을 시작할 때 [개발·검수 절차](.agents/references/engineering-workflow.md)를 읽고 요청 범위에 적용한다. 이 프로젝트 개발에는 vidIQ와 영상·음악 제작 전용 스킬을 사용하지 않는다.

1. **스킬 선택** — 사용자가 스킬을 지정하지 않아도 [스킬 선택 기준](.agents/references/engineering-workflow.md#스킬-선택)에 따라 요청의 단계와 영향 영역을 파악하고 `using-agent-skills`로 필요한 Agent Skills와 pstack 개별 스킬을 골라 실제 `SKILL.md`를 읽는다. 새 요청으로 범위나 단계가 달라지면 다시 고른다. 설계·구현·검수에는 Ponytail을 적용하며, `$poteto-mode`는 사용자가 메시지 맨 앞에 명시할 때 적용한다.
2. **기획·설계·트러블슈팅** — 목표·완료 조건·영향 범위·장애 재현을 확인한다. Ponytail과 [필수 점검표](.agents/references/engineering-workflow.md#기획설계트러블슈팅-점검표)로 공통화·컴포넌트화·리팩터링, 중복·미사용 코드와 변수, 캐시·성능, 불필요한 호출·호출빈도·차단 방지, DB 적용·설계·무결성·성능을 검토한다. 적용 방법과 주요 제외 사유는 근거를 남긴다.
3. **TDD 구현** — 새 동작과 버그 수정은 Red → Green → Refactor로 진행한다. 동작 보존 리팩터링은 변경 전 회귀 테스트로 기준을 고정한다. 환경 제약이 있으면 가장 가까운 재현·검증을 수행하고 확인하지 못한 범위를 남긴다.
4. **리뷰와 검수** — 기획·설계·코드·데이터·UI/UX를 완료 조건과 대조한다. 정상·경계·실패·복구·중복·동시 실행 중 관련 시나리오를 설계하고 실행한다. 발견한 결함을 수정한 뒤 재검증하고, 결과와 남은 개선 항목을 보고한다.

## 프로젝트 스킬

- Python 변경은 `.claude/skills/closing-bet-python/SKILL.md`, 프론트엔드 변경은 `.claude/skills/closing-bet-nextjs/SKILL.md`, 검증은 `.claude/skills/closing-bet-verify/SKILL.md`를 참고한다.
- UI/UX와 Next.js 변경은 [프론트엔드 스킬 선택표](.claude/skills/closing-bet-nextjs/SKILL.md#먼저-읽을-것)에 따라 `vendor/skills`의 Vercel·Next.js·UI SDK 스킬을 적용한다. 작업 범위에 맞는 성능·접근성·화면 상태 검수를 설계에 포함한다.

---

## 명령

```bash
./restart_all.sh                 # venv·의존성·포트 정리까지 하고 두 서비스를 띄운다
./stop_all.sh                    # 설정된 포트의 이 프로젝트 소유 서비스를 확인해 종료한다
```

검증은 세 가지를 쓴다. 세 명령의 실행 위치가 서로 다르므로 그대로 옮겨 쓴다.

```bash
source venv/bin/activate && pytest       # 저장소 루트에서 실행한다
(cd frontend && npx vitest run)          # npm test도 종료형 실행이며, 감시는 npm run test:watch
(cd frontend && npm run type-check)      # tsc --noEmit
```

`cd frontend` 를 서브셸로 감싸는 이유가 있다. 감싸지 않으면 셸의 작업 디렉터리가 바뀐 채
남아 뒤따르는 명령이 엉뚱한 위치에서 돈다. `npx vitest --root frontend` 도 쓰지 않는다.
설정 파일의 경로 해석이 어긋나 다수가 실패한다.

```bash
python run.py                    # 대화형 메뉴
python flask_app.py              # Flask 개발 서버 (5501)
cd frontend && npm run dev       # Next.js 개발 서버 (3500)

# 바인딩은 loopback 이다. 이유는 .env.example 의 FLASK_HOST 주석에 있다
gunicorn flask_app:app --bind 127.0.0.1:5501 --workers 2 --threads 8 --timeout 120 --keep-alive 0
```

**gunicorn 은 `--reload` 없이 돈다.** 변경 확인에는 격리 환경에서 새 워커를 띄운다.
운영 워커 재기동은 사용자가 요청한 운영 작업 범위에서 진행한다.

생존 확인 경로는 `/api/kr/market-gate` 다. `/api/health` 는 존재하지 않는다.

---

## 코드 스타일

### Python

파일 머리에 `#!/usr/bin/env python3` 와 `# -*- coding: utf-8 -*-` 를 둔다.

임포트는 표준 라이브러리 → 서드파티 → 로컬 순서로 쓰고 사이를 빈 줄로 나눈다.

```python
import logging
from dataclasses import dataclass, field
from typing import List, Dict, Optional

from engine.models import StockData
from engine.config import config
```

- 이름: 클래스 `PascalCase`, 함수와 변수 `snake_case`, 상수 `UPPER_SNAKE_CASE`
- 타입 힌트: 인자와 반환값에 모두 붙인다
- 데이터클래스: 가변 기본값에 `field(default_factory=list)` 를 쓴다
- Enum: 키는 영어, 값은 한국어를 섞어 쓴다. `class Grade(Enum): S = "S"  # 최고`
- 로깅: 모듈 수준에 `logger = logging.getLogger(__name__)`
- 예외: `continue` 나 `return` 이나 `raise` 앞에서 반드시 로그를 남긴다
- 숫자: 자릿수를 밑줄로 끊는다. `1_000_000_000`
- 비동기: LLM 호출과 I/O 에 `async`/`await` 를 쓰고 `asyncio.run()` 으로 실행한다

임계값과 상수는 `engine/constants.py` 에 모여 있다. 새 상수를 파일 안에 직접 쓰기 전에
그곳을 먼저 본다.

```python
from engine.constants import TRADING_VALUES, VCP_THRESHOLDS, SCORING, VOLUME, PRICE_CHANGE
```

### TypeScript / React

클라이언트 컴포넌트는 첫 줄에 `'use client';` 를 둔다. 임포트는 React·Next.js → 외부
라이브러리 → 로컬 컴포넌트 순서로 쓴다.

- 이름: 컴포넌트 `PascalCase`, 함수와 변수 `camelCase`, 상수 `UPPER_SNAKE_CASE`
- 모든 데이터 구조에 인터페이스를 정의한다. props 와 state 를 모두 포함한다
- 함수형 컴포넌트와 훅을 쓴다
- 스타일은 Tailwind 유틸리티 클래스로 준다

`frontend/src/app` 아래를 하나라도 고치면
`frontend/node_modules/next/dist/docs/01-app/` 에서 해당 주제의 문서를 읽는다.

`frontend/AGENTS.md` 와 `frontend/CLAUDE.md` 는 `next dev` 가 실행될 때마다 자동으로
만들고 되살리는 파일이다. 지우면 다음 실행에서 그대로 다시 생겨 작업 트리가 더러워지므로
지우지 않는다. 그 지침은 이 파일을 대체하지 않고 `frontend/` 아래 작업에 덧붙는다.

---

## 하지 않을 것

- **타입 억제**: `as any`, `@ts-ignore`, `@ts-expect-error` 를 쓰지 않는다
- **빈 except**: 로그 없는 `except:` 를 쓰지 않는다
- **테스트 손질**: 실패하는 테스트를 통과하도록 고쳐 넘기지 않는다
- **경로 하드코딩**: `os.path` 와 `__file__` 을 쓴다
- **패턴 혼용**: 주변 코드의 관례를 따른다

---

## 되돌릴 수 없는 조작

검증이나 실측을 하다가 아래를 실행하면 실제 비용이 발생하거나 데이터가 사라진다. 사용자가
그 자리에서 명시적으로 요청하지 않는 한 실행하지 않는다.

**이 절의 제약은 서브에이전트를 띄울 때 프롬프트에 함께 넣는다.** 서브에이전트는 이 파일을
자동으로 읽지 않으므로, 「읽기 전용으로 작업하라」는 지시만으로는 부족하다. 파일을 고치지
않아도 `curl` 로 돌고 있는 서버에 요청을 보내면 아래 조작이 그대로 실행된다. 실행 중인
서버를 건드릴 수 있는 에이전트에게는 **어느 포트에 무엇이 떠 있고 어떤 메서드를 보내면
안 되는지**를 명시한다. 2026-09-07 `[INFRA-025]` 사이클에서 보안 리뷰 에이전트가 실측 중
`DELETE /api/system/env` 를 보냈고, 그때 서버가 이미 새 코드여서 405 로 거부된 덕분에
파괴적 핸들러에 닿지 않았다. 옛 코드가 떠 있었다면 `.env` 의 자격 증명이 비워지고
`data/` 의 사용자 자료가 지워졌을 요청이다.

**같은 사이클에서 인과를 성급하게 단정한 일도 함께 남긴다.** `.env` 의 자격 증명 11개가
비워진 것을 발견하고 시각이 가깝다는 이유만으로 그 에이전트의 요청을 원인으로 지목해
사용자에게 보고했는데, `logs/user_activity.log` 와 `logs/critical_errors.log` 를 읽어 보니
그 요청은 405 였고 성공한 DELETE·POST 는 한 건도 없었다. **자료가 사라진 것을 발견하면
먼저 활동 로그와 오류 로그에서 실제 요청 기록을 확인한다.** `logs/backend.log` 는
당시 `restart_all.sh`가 `>`로 덮어써 재기동 이전 기록이 남지 않았다는 것도 함께 안다.
`[INFRA-074]`부터는 `>>`로 이어 쓰므로 새 재시작은 기존 로그를 보존한다.

**대신 대조로 확정할 수 있는 것은 대조한다.** 위 건은 지워진 키 집합을 옛
`FACTORY_RESET_SENSITIVE_KEYS` 와 맞춰 보아 `reset_sensitive_env_and_user_data` 가
실행되었음을 특정했다. 값이 있던 대상 11개가 전부, 그리고 그것만 비워져 있었다. 어느
요청이 그것을 불렀는지는 접근 기록이 없어 재구성할 수 없지만, 무엇이 실행되었는지는
자료의 모양만으로 좁혀진다. 「기록에 없음」과 「일어나지 않음」을 구분한다.

- **`.env` 계열 파일**: `.env` 가 실제 시크릿을 담는다. `.env.production` 과 `.env.vertex` 는
  그 파일을 두는 배포에만 있으며 있으면 그것도 비밀이다. 운영 서버에는 `.env` 하나뿐이다.
  `.gitignore` 가 `.env.*` 를 덮고 `.env.example` 만 예외다. 조사할 일이 생기면
  변수 이름과 값의 유무만 확인하고 값 자체는 어디에도 옮겨 적지 않는다. 변수의 정본
  목록은 `.env.example` 이며 변수를 추가하면 그 파일도 함께 갱신한다
- **설정 모달의 「저장」**: 프로필과 환경 변수와 관심종목을 한꺼번에 저장하며, 환경 변수
  저장은 `POST /api/system/env` 로 서버의 `.env` 를 덮어쓴다. `[INFRA-025]` 이후 이
  경로는 관리자 전용이고 대상은 화면이 쓰는 12개 키(`EDITABLE_ENV_KEYS`)로 제한된다.
  비관리자에게는 그 탭 자체가 보이지 않으므로 「저장」은 프로필과 관심종목만 바꾼다
- **AI 재분석 버튼**: 종가베팅 화면의 「스크리너 전체 업데이트」와 「GEMINI AI 재분석」,
  카드마다 있는 「이 종목만 재분석」, VCP 화면의 「실패 AI 재분석」과 「Refresh VCP」
- **「Refresh Market Gate Only」**: 7일치 수급을 재수집해 3.7MB CSV 와 JSON 을 덮어쓴다
- **챗봇 전송**: 「보내기」, 입력창의 Enter, 추천 질문 카드, 하단 빠른 조회 버튼, 슬래시
  명령이 모두 실제 LLM 호출과 무료 사용량 차감을 일으킨다
- **모의투자**: 「계정 초기화」, 「모의 매수」, 「전체 10주 매수」, 충전 팝오버의
  「충전하기」가 잔고 상태를 바꾼다
- **삭제 계열**: 대화 삭제, 메시지 삭제, 「새 대화 시작」, 챗봇의 `/clear all`. 확인
  모달이 뜨면 「취소」만 누른다
- **`data/` 아래 파일**: git 추적 대상이 아니다. 실측할 때는 읽기 전용으로만 연다

---

## 어디를 볼 것인가

| 대상 | 위치 |
|---|---|
| 설정 | `config.py`, `engine/config.py`, `.env`(정본 목록은 `.env.example`) |
| 진입점 | `run.py`, `flask_app.py` |
| 엔진 | `engine/` (screener, models, phases, constants, market_gate) |
| AI 통합 | `engine/llm_analyzer.py`, `engine/kr_ai_analyzer.py` |
| 챗봇 | `chatbot/` (`chatbot/core.py` 가 오케스트레이터) |
| 데이터 모델 | `engine/models.py` |
| Flask 라우트 | `app/routes/` (Blueprint), 팩토리는 `app/__init__.py` |
| 스케줄러 | `services/scheduler.py` 와 `scheduler_jobs.py`, `scheduler_loop.py` |
| 테스트 | `tests/` (pytest), `frontend/src` (vitest) |
| 프론트엔드 | `frontend/src/app/` (App Router) |
| 데이터 저장 | `data/` (CSV·JSON), `data/paper_trading.db` (SQLite) |
| 로그 | `logs/backend.log`, `logs/frontend.log` |

---

## 이 저장소의 특징

- **이중 AI**: Gemini 가 심층 추론을, GPT(실패 시 Z.ai)가 보조 검증을 맡는다
- **Market Gate**: 종목 분석에 앞서 시장 전체를 먼저 판정한다
- **데이터 소스 이중화**: 기간 데이터는 `DataSourceManager`(FDR → pykrx → yfinance),
  단일 종목 실시간 시세는 `fetch_stock_price`(Toss → Naver → yfinance)로 서로 다른
  폴백 사슬을 탄다
- **한영 혼용**: Enum 의 키는 영어, 값은 한국어
- **벡터 연산**: 집계와 지표 계산에 pandas 와 numpy 를 쓴다
- **테스트**: 백엔드 pytest, 프론트엔드 vitest. 테스트 파일에서는
  `sys.path.insert(0, os.path.dirname(__file__))` 로 프로젝트 모듈을 임포트한다
