---
name: closing-bet-nextjs
description: 이 저장소의 Next.js 대시보드(frontend/)를 고치거나 검토할 때 먼저 읽는다. frontend/src/app 의 화면·컴포넌트·훅, lib/api.ts, proxy.ts, next.config.js, scripts/run-next.js, vitest 테스트를 하나라도 건드리면 파일 수와 무관하게 해당한다. 「화면 고쳐줘」「배지 문구 바꿔」「버튼 추가」「모달 손봐」처럼 frontend 나 Next.js 라는 말이 없어도 결과가 브라우저에 보이면 이 스킬이다. App Router 경계, 서명된 신원 헤더, 환경 변수 허용 목록, 고정 vendor 스킬을 경로로 읽는 규칙, 검증 명령을 담는다.
---

# Next.js 경계 (closing-bet-demo)

이 저장소의 화면은 `frontend/src/app` 아래 App Router 위에 있다. Next 16.3.5, React 19.2.8,
Tailwind 3, vitest 4 이며 `next dev`·`build`·`start` 는 `frontend/scripts/run-next.js` 를 거친다.
Cache Components 는 켜져 있지 않다.

## 먼저 읽을 것

1. `CLAUDE.md` 와 `AGENTS.md` 의 「TypeScript / React」「하지 않을 것」「되돌릴 수 없는 조작」.
2. `frontend/node_modules/next/dist/docs/01-app/` 아래에서 이번에 건드리는 주제의 문서.
   관련 문서를 변경 주제에 맞춰 고른다.
3. 고정 vendor 스킬. **전역 카탈로그의 같은 이름을 부르지 말고 아래 경로를 직접 읽는다.**
   Claude Code 는 같은 이름이면 개인 스킬을 프로젝트 스킬보다 우선하므로, 이름으로 부르면
   어느 사본이 읽혔는지 알 수 없다. 이 경로는 커밋에 고정되어 있고 해시는
   `vendor/skills/sources.lock.json` 에 있다.

   | 건드리는 코드 | 읽을 경로 |
   |---|---|
   | `useEffect`·`useMemo` 로 렌더링을 제어하는 코드, 폴링·구독·타이머, `dynamic()`·번들 분할 | `vendor/skills/vercel-react-best-practices/AGENTS.md` 와 해당 `rules/` |
   | 프롭이 여덟 개를 넘거나 불리언 프롭이 셋을 넘는 컴포넌트, 같은 UI 를 두 곳 이상에서 쓰려고 경계를 다시 긋는 일 | `vendor/skills/vercel-composition-patterns/AGENTS.md` 와 해당 `rules/` |
   | 보이는 UI를 설계·구현·리뷰할 때 | `vendor/skills/web-design-guidelines/SKILL.md`로 로딩·빈 상태·오류·폼·키보드·초점·반응형 동작을 점검한다. 외부 규칙을 조회한 시각과 원문 해시를 기록한다. 네트워크 오류는 외부 규칙 검토 결과에 남긴다 |
   | 화면 문구·필드명·버튼·오류 메시지를 쓰거나 편집할 때 | `vendor/skills/writing-guidelines/SKILL.md`와 프로젝트 한국어 문구 관례. 스킬이 조회하는 외부 문구 규칙에는 조회 시각과 원문 해시를 남긴다. 조회에 실패하면 프로젝트 문구 검수와 외부 규칙 검수의 결과를 각각 기록한다 |
   | 새 입력·팝업·선택 인터랙션 또는 기존 동작 보완 | `vendor/skills/ui-sdk/references/testing.md`의 키보드·초점·ARIA 검수 항목을 기존 컴포넌트와 테스트 도구에 적용한다. UI SDK를 사용하는 작업은 `vendor/skills/ui-sdk/SKILL.md`의 구현 절차도 적용한다 |
   | 경로 이동이나 상태 전환에 애니메이션을 붙일 때 | `vendor/skills/vercel-react-view-transitions/SKILL.md`. 설치 버전의 기능 지원과 모션 감소 설정을 확인한다 |
   | 초기 화면·클라이언트 번들·중복 다운로드가 느릴 때 | `vendor/skills/next-bundle-optimizer/SKILL.md`의 절차에 필요한 CLI 명령과 스키마를 먼저 확인한다. `next analyze`가 없는 Next.js 16.3.5에서는 설치 문서의 `next experimental-analyze`로 지원되는 항목을 측정하고 실행할 수 없는 분석은 그 근거를 기록한다 |
   | Cache Components 도입 또는 이미 도입한 경로의 첫 화면·캐시 개선 | `vendor/skills/next-cache-components-adoption/SKILL.md` 또는 `vendor/skills/next-cache-components-optimizer/SKILL.md` |
   | Partial Prefetching 도입 또는 이미 도입한 경로의 탐색 성능 개선 | `vendor/skills/next-partial-prefetching-adoption/SKILL.md` 또는 `vendor/skills/next-partial-prefetching-optimizer/SKILL.md` |
   | 실제 Vercel 배포의 지연·사용량·비용 검토 | 대상 배포와 지표에 접근할 수 있을 때 `vendor/skills/vercel-optimize/SKILL.md` |

   변경하는 사용자 흐름에 해당하는 행을 모두 고른다. 보이는 UI는 기획 단계에서 로딩·빈 상태·오류·모바일·키보드 검증을 설계하고, 구현 후 격리 브라우저에서 확인한다. 버전과 기능 플래그의 정본은 설치된 Next.js 문서와 프로젝트 설정이다. `canary` 스킬은 참고 자료이며, Cache Components와 Partial Prefetching 활성화나 Next.js 업그레이드는 해당 도입 작업에서 결정한다. 스킬 내부가 다른 스킬의 최신 설치를 안내하면 이미 고정한 프로젝트 사본을 먼저 사용한다.

## 구현 경계

- **API 는 Flask 가 맡는다.** `/api/*` 요청은 `next.config.js` 의 rewrite 가 Flask(5501)로
  중계한다. 라우트 핸들러는 `api/auth/[...nextauth]` 와 `api/system/env` 둘뿐이며, 각각 NextAuth
  와 관리자 설정 저장을 위해 세션을 확인해야 해서 있다. 일반 API 를 라우트 핸들러로 옮기거나
  Flask 의 업무 로직을 Next 로 가져오지 않는다.
- **호출은 `frontend/src/lib/api.ts` 의 `fetchAPI` 를 재사용한다.** 시간 제한과 백엔드 오류 문구
  추출(`message`·`error`)이 거기 한 곳에 있다. 화면마다 사유를 꺼내는 코드를 다시 쓰지 않는다.
  남아 있는 맨 `fetch(` 호출은 기존 코드이며 새 코드에서 늘리지 않는다.
- **신원은 NextAuth에서 서명해 전달한다.** `frontend/src/proxy.ts`가 브라우저의 `x-user-email`,
  `x-auth-identity`, `x-chat-plan-identity`를 지운다. NextAuth 세션의 이메일을 `INTERNAL_IDENTITY_SECRET`으로
  서명한 `v2.` 헤더를 Flask로 넘긴다. 채팅 전송·개인 이력 관리·계정 데이터 삭제는
  검증된 Google 주체를 `v3.`로 따로 서명한다.
  공급자가 기록되지 않은 기존 세션은 개인 플랜 사용 전에 다시 로그인한다.
  익명 사용자는 `lib/session.ts` 의 `X-Session-Id` 로 센다.
  관리자 여부는 `hooks/useAdmin.ts` 가 `/api/admin/check` 로 묻는다. 클라이언트가 가진 값으로
  신원이나 권한을 판정하는 코드를 만들지 않는다. 「Refresh VCP」처럼 모두에게 보이는 버튼은
  클릭 핸들러가 비관리자를 권한 모달로 막고 서버가 403 으로 거부하는 이중 구조다.
- **환경 변수는 허용 목록을 통과해야 자식 프로세스에 닿는다.** `frontend/scripts/run-next.js` 의
  `APPLICATION_KEYS`·`RUNTIME_KEYS`·`PUBLIC_APPLICATION_KEYS` 밖의 키는 Next 에 전달되지 않는다.
  새 키는 그 목록과 루트 `.env.example` 을 함께 고친다. `NEXT_PUBLIC_` 접두사는 브라우저 번들에
  실리므로 비밀을 그 이름으로 만들지 않는다. `.env` 값은 어디에도 옮겨 적지 않는다.
- **상태를 구분해 그린다.** 로딩, 데이터 없음, 오류, 비관리자를 서로 다른 화면으로 둔다. 결측을
  0 으로 표시하지 않고, 「오늘 데이터가 없음」과 「최신 저장분을 대신 표시함」을 같은 배너로
  합치지 않는다(`[JONGGA-039]`).
- **코드 규칙은 `AGENTS.md` 가 정본이다.** 클라이언트 컴포넌트는 첫 줄 `'use client';`, 임포트는
  React·Next → 외부 → 로컬, 모든 데이터 구조에 인터페이스, Tailwind 유틸리티. `as any`·
  `@ts-ignore`·`@ts-expect-error` 를 쓰지 않는다.
- `frontend/AGENTS.md` 와 `frontend/CLAUDE.md` 는 `next dev` 가 매번 다시 만드는 파일이다.
  지우지 않는다.
- 되돌릴 수 없는 조작 버튼(설정 저장, AI 재분석, Refresh, 챗봇 전송, 모의투자, 삭제)의 목록은
  `AGENTS.md` 에 있다. 원본 3500/5501 이나 live 주소에서 누르지 않는다.

## 검증

정적 검사 세 가지를 서브셸로 돌린다. 감싸지 않으면 셸의 작업 디렉터리가 `frontend/` 에 남아
뒤따르는 명령이 엉뚱한 곳에서 돌고, 저장소 루트에서 `npx vitest` 를 돌리면 루트에
`node_modules/.vite` 가 생긴다.

    (cd frontend && npx vitest run)          # 전체. 변경 범위만은 경로를 붙인다
    (cd frontend && npm run type-check)      # tsc --noEmit. vitest 는 타입 오류를 잡지 못한다
    (cd frontend && npm run lint)            # 기존 경고와 새 경고를 구분해 기록한다

테스트는 대상 파일 옆에 `*.test.tsx` 로 두고, 회귀 검사는 `page.regression-<항목>.test.tsx`
처럼 항목 ID 를 이름에 남긴다. 분기·조건부 렌더링·문구 판정에는 검사 하나를 남기고, 문구
한 줄 변경에는 만들지 않는다.

화면 동작은 격리 환경에서 브라우저 관점과 프레임워크 관점(`/_next/mcp`) 두 가지로 읽는다.
환경을 세우는 요령과 증거 기록은 `closing-bet-verify` 스킬에 있다.
`vendor/skills/next-dev-loop/SKILL.md` 는 그 두 관점을 묶은 upstream 절차인데 Next 16.3 이상과
Turbopack, agent-browser 0.31.1 이상을 요구한다. 이 기기의 agent-browser 는 0.31.1 로 하한만
충족한다. 조건을 같은 세션에서 확인했을 때만 그 절차를 쓰고, 아니면 인접한
[격리 검증 스킬](../closing-bet-verify/SKILL.md)의 브라우저·프레임워크 절차를 따른다. 두 관점의 결과를 기록한다.
