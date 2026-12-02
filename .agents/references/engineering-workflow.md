# 개발·장애 대응·검수 절차

## 스킬 선택

작업을 시작할 때 [using-agent-skills](../skills/using-agent-skills/SKILL.md)를 읽고 요청한 산출물에 맞는 기본 스킬과 영향 영역에 필요한 스킬을 고른다. Agent Skills는 [설치 기록](../addyosmani-agent-skills.json)에 고정된 `.agents/skills` 사본을 사용한다. Ponytail과 pstack은 호스트에 등록된 플러그인의 `SKILL.md`를 사용한다. 카탈로그에 표시되지 않으면 로컬 플러그인 설치 경로에서 확인하고, 파일이 없으면 지침에 적힌 점검을 직접 수행한다.

스킬을 명시한 요청은 해당 스킬을 적용하고, 나머지 영향 영역도 확인한다. 복합 작업에서는 표를 영역별로 대조해 적용한 핵심 스킬과 설계·검증에 반영한 결정을 산출물에 짧게 남긴다. 각 행은 후보이며 실제 적용은 요청 범위에 맞춘다. 기획·설계 요청에서는 현재 코드와 데이터 흐름을 확인하고 설계·검증 계획을 작성한다. 구현이나 실제 브라우저 검증을 요청받으면 해당 단계의 스킬을 추가로 고른다.

| 작업 | Agent Skills | pstack |
| --- | --- | --- |
| 기획·요구사항 | `interview-me`, `idea-refine`, `spec-driven-development`, `planning-and-task-breakdown` | `sharpen`, `in-your-own-words` |
| API·모듈·데이터 계약 설계 | `api-and-interface-design`, `deprecation-and-migration` | `architect`, `blast-radius` |
| 외부 공급자·인증·결제 | `source-driven-development`, `security-and-hardening` | `blast-radius` |
| 장애 진단 | `debugging-and-error-recovery`, `observability-and-instrumentation` | `how`, `tdd`, `principle-fix-root-causes` |
| 코드 정리·공통화·컴포넌트화 | `code-simplification`, `frontend-ui-engineering`(화면) | `blast-radius` |
| 성능·캐시·호출량·DB 경합 | `performance-optimization` | `benchmark-checklist`, `principle-explain-the-number` |
| 화면 설계·접근성 | `frontend-ui-engineering`, `accessibility-engineering` | `principle-prove-it-works` |
| 구현·동작 변경 | `test-driven-development`, `incremental-implementation` | `principle-test-behavior-not-implementation`, `principle-make-operations-idempotent` |
| 코드 리뷰·브라우저 검증 | `code-review-and-quality`, `browser-testing-with-devtools`(브라우저) | `principle-prove-it-works` |

예를 들어 AI 채팅·리포트 개편 설계는 `spec-driven-development`로 기능과 완료 조건을 정하고 `planning-and-task-breakdown`으로 구현 순서를 정리한다. 공급자 연동은 공식 문서·API 계약·인증 스킬을 함께 적용한다. 기존 채팅·배치·저장·화면 흐름을 대조하고, 코드 공통화·캐시·DB·호출량·UI/UX는 아래 점검표에 따라 설계에 반영한다.

설계·구현은 `ponytail`, 변경 리뷰는 `ponytail-review`, 저장소 전체 감사 요청은 `ponytail-audit`를 적용한다. 아래의 모든 점검 항목이 변경에 해당하는지 확인한 뒤, 기존 로직을 재사용해 사용자 흐름과 검증까지 충족하는 가장 작은 변경을 선택한다. 검증·데이터 무결성·접근성·운영 보호도 변경의 완료 조건에 포함한다.

사용자 메시지 맨 앞의 `$poteto-mode` 또는 `$pstack-for-codex:poteto-mode`로 해당 모드를 적용한다. 신뢰된 활성화 기록이 있으면 같은 채팅에서 이어서 적용하고, 없으면 명시한 턴에 적용한다. `disable $poteto-mode`로 해제한다.

## 기획·설계·트러블슈팅 점검표

1. **계약과 영향 범위** — 목표, 완료 조건, 정상·실패 동작, 기존 호출자와 데이터 흐름을 확인한다. 변경에 필요한 복구·롤백 조건을 정한다. 장애는 로그·시각·재현 입력으로 증상과 최초 실패 지점을 구분한다.
2. **공통화와 정리** — 기존 함수·API·컴포넌트·설정·저장소부터 찾는다. 같은 규칙과 오류 처리에 한해 공유하고 책임 경계를 유지한다. 중복과 미사용 변수·분기·호출·설정은 사용처와 호환 경로를 확인한 뒤 변경 범위에서 정리한다.
3. **외부 연동·호출량·재시도** — 공급자 공식 문서에서 지원 인증·응답 형식·과금·한도를 확인한다. 인증과 과금의 책임 주체, 자격 증명 저장·철회, 외부 전송 범위를 점검한다. 폴링·배치·동시 실행·재시도를 포함해 호출량을 센다. 불필요한 호출 제거, 중복 요청 병합, 묶음 조회를 검토한 뒤 공급자·프로젝트·키의 쿼터 범위에 맞춰 최소 호출 간격, 동시성, 타임아웃, 총 재시도 상한을 정한다. 429 응답에는 `Retry-After`, 백오프·지터와 반복 차단 시 중단·복구를 검토한다. 부작용 있는 요청은 재실행 전에 이전 처리 결과를 확인한다.
4. **캐시와 신선도** — 읽기 비용과 허용 지연으로 캐시가 필요한지 판단한다. 사용자·공급자·거래일에 따라 키를 구분하고 출처·기준 시각·TTL·무효화·동시 미스·오류 응답을 점검한다. 오래된 결과를 표시할 때는 기준 시각과 갱신 상태를 확인할 수 있게 한다.
5. **데이터와 DB** — 기존 CSV·JSON·SQLite 저장소의 재사용을 먼저 검토한다. 스키마·키·제약·트랜잭션·기존 데이터 호환과 복구를 확인한다. 배치·스케줄러·저장 경로는 중복 실행과 부분 저장을 검증한다. 쿼리 병목은 실제와 비슷한 데이터의 실행 계획·응답 시간으로 확인하고 SQLite 쓰기 잠금과 읽기·쓰기 경합도 점검한다.
6. **성능과 UI/UX** — 동일한 입력·부하·캐시 조건에서 호출 수·지연·쿼리 수 또는 화면 응답을 비교한다. 화면은 로딩·빈 데이터·오류·오래된 결과, 작은 화면, 키보드와 초점을 점검한다. 표시 값은 원본과 출처·기준 시각·단위를 대조한다.

기획·설계에서 해당 항목의 적용 근거와 중요한 제외 사유를 짧게 기록하고, 구현·리뷰에서 증거와 대조한다. 최적화는 재현 가능한 병목이나 명확한 호출 예산·신선도 요구에 근거한다.

## TDD 구현

1. **Red** — 관찰 가능한 동작을 테스트에 적고 코드 변경 전에 의도한 이유로 실패하는지 확인한다. 동작 보존 리팩터링은 먼저 통과하는 회귀 테스트로 기준을 고정한다.
2. **Green → Refactor** — 최소 구현 후 같은 테스트를 실행한다. 구조를 정리한 뒤 영향받은 기존 테스트를 다시 돌린다. 환경 제약으로 실행할 수 없는 경우 가능한 범위에서 대체 검증을 하고 공백을 기록한다. 단순 문서·설정 변경은 링크·값·적용 경로를 확인한다.

## 리뷰와 검증

- 검증 시나리오에는 입력, 선행 상태, 실행 경로, 기대 결과와 부작용을 적는다. 정상·경계·실패·복구·중복·동시 실행 중 해당 항목을 골라 실행한다. API·캐시는 시간 초과, 429, TTL 경계와 무효화를 확인한다. 저장 경로는 누락과 실제 0, 중복과 부분 결과, 실패 뒤 재실행과 롤백을 확인한다.
- 기획·설계·구현·데이터·UI/UX를 완료 조건과 대조한다. 재현된 결함은 회귀 테스트로 고정해 수정하고 관련 검증을 다시 실행한다.
- Flask는 pytest, Next.js는 vitest와 타입 검사를 사용한다. 사용자 진입 흐름은 필요한 경우 격리 환경에서 확인한다. 성능을 주장할 때는 같은 입력·부하·캐시 조건으로 변경 전후를 비교한다.
- [AGENTS.md의 운영 보호 규정](../../AGENTS.md#되돌릴-수-없는-조작)과 격리 검증 스킬을 따른다. 유료 LLM, 알림 발송, 사용자 자료 변경을 검증할 때는 대역과 테스트 데이터를 사용한다. 키와 토큰은 로그나 문서에 기록하지 않는다.
- 완료 보고에는 실행한 검증과 결과, 실행하지 못한 검증과 이유를 적는다.
- 후속 개선은 재현 근거, 사용자 영향, 우선순위, 다음 확인 방법을 정리한다.

출처 [Agent Skills](https://github.com/addyosmani/agent-skills) · [Ponytail](https://github.com/dietrichgebert/ponytail) · [pstack for Codex](https://github.com/Aqua-123/pstack-for-codex) · [pstack (Claude Code 플러그인)](https://github.com/cursor/plugins/tree/main/pstack)
