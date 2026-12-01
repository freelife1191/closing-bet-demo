# AI 채팅·리포트 공급자 연동 설계

개인 ChatGPT 플랜의 후속 설계는 [개인 ChatGPT 구독 연결 설계](personal-chatgpt-chat-design-2026-12-01.md)를 따른다. 개인 플랜의 적용 범위는 채팅·위젯·VCP 상담이며 종가 리포트와 VCP 종목 분석은 서버 자격으로 운영한다. 아래 개인 리포트 미리보기 제안은 이 후속 범위에서 제외한다.

검토일 2026-12-01 KST. `closing-bet-demo`의 Flask·Next.js 운영 구조와 `vibe-trading`의 `47cc45c`를 읽기 전용으로 대조했다. 운영 앱은 복수 사용자가 접근하고, 종가·VCP 정기 작업은 사용자 접속 없이 실행된다고 가정했다. 개인 계정의 요금제와 공식 연동 자격은 구현 전 소유자가 확인한다.

## 1. 권장 범위

운영 채팅과 배치는 프로젝트 자격으로 공식 API를 호출한다. 지급 대상 구독에서 받은 API 크레딧은 연결된 OpenAI 또는 Claude 프로젝트가 사용한다. 개인 ChatGPT 구독 한도를 쓰는 기능은 공식 **Sign in with ChatGPT**로 해당 배포 형태의 이용 자격을 확인한 뒤, 본인만 쓰는 채팅에서 먼저 검증한다. 이 두 경로를 설정 화면에서도 `프로젝트 API`와 `내 ChatGPT 플랜`으로 구분한다.

| 요청한 연동 | 확인한 범위 | 적용 결정 |
| --- | --- | --- |
| ChatGPT | 적격 Pro·Business는 소유 API 조직을 연결해 프로젝트 API 키로 지급 크레딧을 사용한다. 별도의 Sign in with ChatGPT 플랜 사용은 사용자 동의가 필요하며, 오픈소스·로컬 및 자격 있는 자가 호스팅 경로와 제한된 상용·원격 참여 경로가 있다. | 크레딧 경로를 먼저 확인한다. 개인 플랜은 배포 자격과 실제 계정 권한을 확인한 뒤 opt-in한다. NextAuth 서비스 로그인은 유지한다. [API 크레딧](https://developers.openai.com/api/docs/guides/chatgpt-api-credits) · [Sign in with ChatGPT](https://developers.openai.com/siwc/quickstart) · [자가 호스팅](https://developers.openai.com/siwc/token-sharing-open-source/self-hosted-vms) |
| Claude | Claude Code의 본인 로그인과 제3자 앱의 쿼터 대리 사용은 다른 계약이다. Anthropic은 이 앱처럼 자체 기능으로 응답을 제공하는 연동에는 Console 키 또는 지원 클라우드 자격을 안내한다. 적격 Max·Ultra·Team의 Console 크레딧은 계정·조직의 실제 지급 여부를 확인한다. | Claude Messages API를 추가한다. 연결된 조직에 지급된 크레딧이 있으면 프로젝트 키로 사용한다. 제품 내 Claude.ai 로그인과 구독 세션 중계는 제외한다. [Claude Code 연동 조건](https://code.claude.com/docs/en/legal-and-compliance) · [요금제와 API 크레딧](https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan) |
| Antigravity | 소비자 플랜의 CLI 헤드리스는 직접 스크립팅과 CI용이며 제3자 앱이 CLI를 감싸는 방식을 Google이 지원하지 않는다. 공식 Python SDK의 프로그램 인증 안내는 Gemini API 키, Gemini Enterprise·Vertex 또는 로컬 모델을 제시한다. | 기존 Gemini·Vertex 경로를 재사용한다. 이 연결은 화면에 `Gemini / Vertex AI`로 표시한다. 에이전트 기능 요구가 생기면 공식 Antigravity Agent API를 기능·가격 기준으로 별도 검토한다. [Antigravity FAQ](https://antigravity.google/docs/faq) · [SDK 인증](https://antigravity.google/docs/install/#programmatic-authentication) · [Gemini API 가격](https://ai.google.dev/gemini-api/docs/pricing) |

크레딧 잔액, 추가 결제 설정, 모델 접근과 지역은 계정에 따라 달라진다. 크레딧이나 플랜 한도가 끝나면 요인과 재시도 가능 시각을 표시하고, 다른 계정·공급자·결제 경로는 사용자가 다시 선택하거나 운영자가 사전에 승인한 배치 정책에 따라서만 사용한다.

Google Cloud 크레딧을 보유했다면 Gemini API 또는 Vertex 사용에 적용되는지 해당 과금 계정에서 별도로 확인한다. Gemini API 선불 방식은 적격 Cloud 크레딧을 사용하기 전에도 활성 선불 잔액이 필요하다. [Gemini API 과금](https://aistudio.google.com/docs/billing#cloud-credits-prepay)

## 2. 두 프로젝트에서 확인한 연결 지점

| 위치 | 확인한 구조와 적용 방식 |
| --- | --- |
| `vibe-trading` 채팅 | [AI 설정](/Users/freelife/ai/trading/vibe-trading/streamlit_namuh/ai_search_settings.py:38)은 공급자·모델·추론 강도를 선택하고 로컬 사용 여부를 확인한다. [검색 연결](/Users/freelife/ai/trading/vibe-trading/scripts/ai_search.py:507)은 로그인 상태와 실제 호출 성공을 계정·모델 단위로 확인한다. 두 상태를 구별하는 화면과 검증 결과의 유효기간을 차용한다. |
| `vibe-trading` 실행 | [채팅 공급자](/Users/freelife/ai/trading/vibe-trading/agent-harness/cli_anything/omni_trading/core/chat_providers.py:185)는 벤더별 CLI, 임시 작업 디렉터리, 도구 제한, JSON 검증을 사용한다. [프로세스 어댑터](/Users/freelife/ai/trading/vibe-trading/agent-harness/cli_anything/omni_trading/core/chat_process.py:40)는 시간·출력·메모리 한도를 둔다. 시간·입력·출력 한도와 응답 검증을 차용한다. CLI·ACP 실행기와 [비공개 Codex 백엔드 호출](/Users/freelife/ai/trading/vibe-trading/agent/src/providers/openai_codex.py:395)은 공급자 인증 차이와 운영 위험 때문에 이식 범위에서 제외한다. |
| `vibe-trading` 리포트 | [Antigravity 리포트](/Users/freelife/ai/trading/vibe-trading/scripts/schedule_antigravity_report.py:55)는 준비된 사실만 모델에 전달하고, [리포트 검증](/Users/freelife/ai/trading/vibe-trading/scripts/longterm_report.py:466)은 검증된 결과만 게시한다. 이 프로젝트에서도 거래일·종목·점수·수급 수치는 기존 수집과 산식에서 고정하고 AI는 설명을 생성한다. |
| 이 프로젝트 채팅 | [Flask 채팅 라우트](/Users/freelife/vibe/lecture/hodu/closing-bet-demo/app/routes/kr_market_chatbot_http_routes.py:115)가 서명된 신원을 확인하고 비용이 발생하는 요청에 쿼터를 적용한다. [공급자 호출](/Users/freelife/vibe/lecture/hodu/closing-bet-demo/chatbot/chat_handlers.py:161)은 일반 채팅과 VCP 상담을 구분한다. 같은 라우트·이력·SSE 계약을 유지하고 공급자 선택을 호출 경계에 추가한다. |
| 이 프로젝트 리포트·VCP | [리포트 설정 스냅샷](/Users/freelife/vibe/lecture/hodu/closing-bet-demo/engine/config.py:19)과 [기능별 모델 프로파일](/Users/freelife/vibe/lecture/hodu/closing-bet-demo/engine/openai_profiles.py:18)을 확장한다. 기존 [VCP 분석기](/Users/freelife/vibe/lecture/hodu/closing-bet-demo/engine/vcp_ai_analyzer.py:100)의 배치·선정 관계와 [결과 게시 트랜잭션](/Users/freelife/vibe/lecture/hodu/closing-bet-demo/services/result_publication.py:142)을 유지한다. |

## 3. 연결 방식과 요청 흐름

### 대안 비교

| 방식 | 얻는 것 | 비용과 제약 |
| --- | --- | --- |
| 모든 AI 요청을 로그인된 벤더 CLI로 실행 | `vibe-trading` 로컬 실행 형태에 가깝다. | 소비자 자격의 앱 중계 제한이 있고 프로세스·도구 격리, 출력 규약, 키링과 작업자 운영이 추가된다. 운영 채택 대상에서 제외한다. |
| 기존 서버의 프로젝트 API에 공급자 추가 | 현재 인증·SSE·정기 배치·저장소를 사용한다. 적격 지급 크레딧은 앱 수정 없이 적용할 수 있다. | 프로젝트별 모델·예산과 서비스 정책을 관리한다. 개인 사용량 동의 UI는 제공하지 않는다. |
| 프로젝트 API에 개인 ChatGPT 플랜을 선택적으로 추가 | 지원 대상인 경우 내 플랜으로 채팅하고, 정기 배치는 독립 실행한다. | 동의·토큰 저장·만료·철회·배포 자격을 별도 검증한다. 프로젝트 API 경로 위에 단계적으로 적용한다. |

### 공통 계약

- 실행 전에 기능, 공급자, 인증 유형, 모델, 추론 강도, 설정 버전, 가용 기능을 한 스냅샷으로 확정한다. 일반 채팅과 VCP 상담은 검증된 본인 연결만 선택할 수 있다. 공개 리포트와 정규 배치는 관리자가 저장한 프로젝트 프로파일만 선택한다. 개인 요청의 수동 리포트는 별도 개인 미리보기이며 공개 게시와 분리한다.
- 호출 경계는 `stream_chat`과 검증된 구조 데이터를 받는 `generate_analysis` 두 작업만 둔다. 어댑터는 공급자 요청과 오류·종료 신호 변환을 맡는다. 채팅 명령·문맥·이력과 리포트 프롬프트·스코어링·게시를 공통 모듈로 이동하지 않는다.
- 웹 로그인과 AI 연결은 별도 동의다. ChatGPT 플랜 자격이 확인된 배포에서는 공식 SDK/플로우, OAuth state·PKCE·신원 검증, 승인된 스코프, 호스트 ID, 사용자·워크스페이스 소유권을 적용한다. 액세스·갱신 토큰은 해당 런타임의 보호 저장소에 보관한다. 웹 토큰·CLI 세션 복사, 브라우저에 토큰 노출, 공용 `.env`나 채팅 SQLite에 개인 토큰 저장은 제외한다. 워커 간 동시 갱신은 연결 단위로 직렬화하고 세션 철회 시 공급자 가용 목록과 요청 권한을 즉시 폐기한다. [등록과 로그인](https://developers.openai.com/siwc/token-sharing-open-source/sign-in) · [계정과 세션](https://developers.openai.com/siwc/token-sharing-open-source/profiles-and-sessions)
- ChatGPT 플랜 어댑터는 공개 Responses API에서 `store:false`, `stream:true`로 완료 이벤트를 확인한다. 기존 이력을 필요한 만큼 입력에 포함하고 지원되지 않는 `background`, `previous_response_id`, `max_output_tokens` 등은 별도 요청 빌더에서 제외한다. 텍스트 채팅부터 검증하고 첨부·구조화 결과·추론 설정은 해당 계정과 모델에서 실증한 뒤 노출한다. 입력 크기·이력 깊이·시간·로컬 출력 바이트 제한을 적용하되, 로컬 취소가 공급자 청구량까지 제한한다고 간주하지 않는다. [모델 조회와 추론](https://developers.openai.com/siwc/token-sharing-open-source/models-and-inference) · [프리뷰 제약](https://developers.openai.com/siwc/token-sharing-open-source/preview-limitations)
- 기본값은 제공된 CSV·시그널·채팅 컨텍스트의 읽기 전용 분석이다. 시장 수치·거래일·단위를 서버에서 검증하고 주문, 셸, MCP, 파일 임의 접근은 호출 계약에 넣지 않는다. 뉴스 등 외부 자료는 데이터로 구분하고 출처가 필요한 기능은 기존 출처 조회를 사용한다. 계좌 식별자·비밀·불필요한 사용자 정보를 프롬프트에서 제거한다.

### 화면에 제공할 선택

기존 설정 모달에 관리자용 `프로젝트 AI 설정`과 로그인 사용자용 `내 AI 연결`을 둔다. 관리자 영역은 기능별 모델·추론 강도·예산 정책을 고르고, 개인 영역은 이용 가능한 연결만 표시하며 동의 상태와 최근 확인 시각을 보여준다. 채팅·위젯·VCP 상담에서 공통 선택기를 쓰고 리포트에는 실제 생성에 사용한 모델과 기준 거래일을 표시한다. 배포 자격과 사용자 동의가 확인되기 전까지 개인 플랜 선택은 비활성화한다. Claude를 채팅에 추가하기 전에는 개인정보 안내의 처리 업체, 전송 항목, 목적, 보존 기준을 해당 계약과 대조해 갱신한다. [현재 AI 처리 안내](</Users/freelife/vibe/lecture/hodu/closing-bet-demo/frontend/src/app/(legal)/privacy/page.tsx:198>)

### 기능별 초기 비교 후보

| 기능 | OpenAI 프로젝트 API 후보 | Claude 프로젝트 API 후보 | Gemini·Vertex 기준 |
| --- | --- | --- | --- |
| AI 채팅·위젯 | GPT-6 Luna `low` | Sonnet 5.5 `low` | 현행 Flash 계열의 가용 모델 |
| VCP AI 상담 | GPT-6.2 Sol `medium` | Sonnet 5.5 `medium` | 현행 가용 모델에서 중간 수준 추론 |
| VCP 분석·재분석 | GPT-6.2 Sol `low` | Sonnet 5.5 `low` | 구조화 출력을 지원하는 가용 Flash 계열 |
| 종가 AI 리포트 | GPT-6.2 Sol `medium`을 기준으로 Astra `high` 비교 | Sonnet 5.5 `medium`을 기준으로 Opus 5.5 `medium` 비교 | 현행 리포트 모델을 비교 기준으로 유지 |

위 값은 1차 비교 설정이다. 모델은 관리자 허용 목록과 실제 프로젝트·계정 목록의 교집합에서 선택한다. 추론 강도는 공급자 모델별 지원 값으로 변환하며, 지원하지 않는 조합은 관리자 저장 단계에서 검증한다. 정기 배치는 시작 시 고정한 프로파일을 사용하고 상향 호출은 품질 차이가 확인된 경우에만 정한다. [OpenAI 모델 선택](https://developers.openai.com/api/docs/guides/model-selection) · [Claude 모델](https://platform.claude.com/docs/en/models/overview) · [Claude 추론 강도](https://platform.claude.com/docs/en/build-with-claude/effort)

## 4. 캐시·DB·성능·운영 계약

- **캐시** — 모델 목록과 연결 확인만 짧게 캐시한다. 연결 ID와 설정 버전으로 키를 나누고 재연결·철회·변경에서 무효화한다. 채팅 답변은 기존 사용자별 이력에 남긴다. 개인 결과의 공유 캐시는 두지 않는다. 배치 결과 재사용은 거래일, 입력 지문, 공급자, 모델, 추론 강도, 프롬프트 스키마 버전이 모두 같을 때만 허용한다.
- **호출량** — 연결 화면을 열 때마다 모델 추론을 실행하지 않는다. 모델 목록은 필요할 때 조회하고 ‘연결 테스트’는 별도 명시 동작으로 둔다. 채팅 중복 전송과 정규·수동 재분석은 요청 ID와 기존 다중 워커 제어로 합친다. 넓은 재시도 대신 `Retry-After`와 실행 기한 내 제한 재시도를 두며, 부분 스트림 뒤 자동 재호출은 하지 않는다. 프로젝트·공급자·개인별 상한은 분리해 기존 무료 쿼터 예약을 보존한다.
- **DB와 무결성** — 기존 SQLite 채팅 이력과 결과 CSV·JSON을 유지한다. 개인 연결이 도입될 때만 소유자·공급자·연결 상태·자격 참조·갱신 버전의 최소 메타데이터를 저장한다. 본문과 비밀을 복제하지 않고 네트워크 호출 중에는 SQLite 쓰기 잠금이나 게시 잠금을 잡지 않는다. 동일 거래일 가격·점수·AI 서술이 바뀌면 기존 입력 지문과 게시 트랜잭션으로 오래된 응답을 배제한다. Redis·새 DB·상시 브로커는 실측에서 기존 구조의 한계가 확인될 때 재평가한다.
- **실패와 복구** — 사용자 연결 실패는 연결 필요·동의 철회·한도 소진을 구분한다. 공급자 완료 신호와 검증된 결과가 있어야 성공으로 기록한다. 중단된 응답은 재시도 가능 상태로 표시하고 성공 차감과 섞지 않는다. 앱 쿼터와 공급자 청구의 보장은 별개다. 정기 AI 실패 시 선정 결과를 보존하고 AI 상태를 실패 또는 이전 정상 결과로 표시한다. 잘못된 JSON, 누락 수치, 오래된 입력으로 공개 결과를 교체하지 않는다.
- **호환과 관측** — 로그에는 요청 ID, 기능, 실제 공급자·모델, 인증 유형, 첫 응답과 전체 지연, 종료 결과, 확인 가능한 토큰 사용량만 남긴다. 프롬프트·토큰·쿠키·첨부 원문은 제외한다. 기존 모델 대비 첫 응답·완료 p50/p95, 배치 창 내 완료, 조회·재시도 횟수, 429 및 결과 정확도를 같은 입력으로 비교한다. 연결 상태 조회는 자격 증명을 반환하지 않는다.

## 5. 작업 순서와 통과 조건

- [ ] **P0 · 계정·배포 자격 확인.** OpenAI·Claude 구독의 연결 조직, 현재 크레딧·초과 결제 정책, Gemini 프로젝트·지역·가용 모델을 확인한다. ChatGPT 플랜은 로컬·자가 호스팅·공용 운영 중 해당 유형의 공식 권한을 확인한다. 프로젝트 API 경로는 P0의 개인 플랜 결과와 독립적으로 진행할 수 있다.
- [ ] **P1 · 프로젝트 API 채팅 한 경로.** 기존 OpenAI·Gemini를 그대로 두고 공급자 계약과 Claude Messages를 일반 채팅의 기존 SSE에 연결한다. 필요 파라미터와 옵션 조합을 검증한다. 익명/로그인 쿼터, 시작·중단·이력 저장, 완료 없는 스트림을 기존 테스트와 대조한다.
- [ ] **P2 · 위젯·VCP 상담.** 동일 공급자 목록과 오류 UI를 재사용하고, 상담에 거래일·종목 정본과 별도 프로파일을 전달한다. 상담 중 연결 변경 시 새 요청부터 적용하며 다른 사용자 연결은 선택할 수 없어야 한다.
- [ ] **P3 · 종가 리포트·VCP 배치.** 리포트와 재분석을 각각 기능 플래그 뒤에서 추가한다. 동일 종목·점수 변경, 휴장·0건·외부 장애, 두 워커 동시 실행, 게시 중 재시작을 검증한다. 원복은 기능별 플래그와 기존 프로파일로 수행한다.
- [ ] **P4 · 개인 ChatGPT 파일럿.** P0 자격이 확인된 런타임의 본인 세션에서 연결·재연결·해제와 텍스트 채팅을 검증한다. 지원되는 경우 VCP 상담, 사용자 전용 리포트 미리보기 순으로 넓힌다. 공개 배치는 프로젝트 키로 운영한다.
- [ ] **P5 · 평가와 운영 판단.** 같은 사례에서 키가 되는 수치·날짜·종목의 일치, 누락 표시, 출처 일치, 스키마 통과, 지연·사용량을 측정한다. 기존 대비 수치·권한·저장 회귀가 없어야 하고, 두 거래일의 장마감 창과 예상 사용량을 기준으로 기능별 기본값을 결정한다. 모델·결제 경로별 데이터 전송 범위를 설정 화면과 운영 문서에 표시한다.

## 6. 격리 검증 시나리오

| 검증 | 대역 및 입력 | 기대 결과 |
| --- | --- | --- |
| 인증과 철회 | 동의 거절, 잘못된 콜백, 계정 전환, 토큰 만료, 두 워커 동시 갱신, 철회 | 다른 소유자의 연결 접근 불가. 갱신 1회. 철회 후 새 공급자 호출 0회. 상태 API·로그에 비밀 없음. |
| 채팅과 사용량 | 기존 명령, 분할 SSE, 정상 완료, 종료 이벤트 누락, 취소, 중복 요청, 공급자 401·429 | 무료 쿼터와 개인 연결의 기록을 분리한다. 완료 요청만 앱의 성공 사용량에 반영하고 부분 응답은 실패 상태로 남긴다. 429 뒤 무단 결제 전환 0회. |
| 모델·첨부·문맥 | 실제 연결과 불일치하는 모델, 미지원 추론 값, 지원/미지원 첨부, 다른 사용자의 대화, 과거 VCP 거래일 | 추론 요청 전에 거절하거나 허용 선택지를 갱신한다. 타인 문맥과 현재 시세를 과거 자료로 섞지 않는다. |
| 배치와 게시 | 휴장, 정상 0건, 불완전 수급, 점수만 변경, 필수 키 누락 JSON, 차단, 수동·정기 중복, 게시 중 종료 | 수집·선정 기준은 그대로 유지하고 검증된 현재 지문만 게시한다. 이전 정상 자료와 실패 상태를 구별하고 복구 후 중복 게시·알림이 없다. |
| 화면과 회귀 | Flask·공급자 대역과 Next.js의 실제 화면, 네트워크 지연·오류 | 선택한 공급자와 실제 응답 모델·비용 출처가 일치한다. 프로필 변경, 취소, 새로고침에서 이전 응답이 다음 채팅을 덮지 않는다. pytest·Vitest·타입·빌드 및 격리 브라우저 확인. |

이 제안에서는 두 저장소 코드와 공급자 공식 문서를 확인했다. 실계정 자격·잔액 확인, 유료 호출, 공급자별 모델 품질 실측은 실행 단계의 검증으로 남는다.

## 7. 프로젝트 API 구현 및 격리 검수

`test-driven-development`와 `incremental-implementation`으로 Claude Messages 종료 신호를 먼저 검증했다. `closing-bet-python`과 `closing-bet-nextjs`의 인증·저장 경계와 Ponytail을 적용해 기존 채팅·상담·배치 진입점과 관리자 설정을 확장했다. `closing-bet-verify`와 격리 브라우저로 모의 공급자 호출과 화면을 확인했다. API 계약은 [Claude Messages](https://platform.claude.com/docs/en/api/messages), [API 버전](https://platform.claude.com/docs/en/api/versioning), [구조화 출력](https://platform.claude.com/docs/en/build-with-claude/structured-outputs)을 기준으로 했다.

| 점검 | 구현과 증거 |
| --- | --- |
| 프로젝트 설정·호출 | `ANTHROPIC_API_KEY`, 기능별 모델·추론 강도, 채팅·리포트·VCP 공급자 선택을 기존 관리자 설정에 추가했다. 기존 키 마스킹을 양쪽 프로젝트 키에 적용한다. 저장과 무세션 차단을 각각 테스트했다. |
| 공통화·UI | 고정 호스트 Messages 전송과 공급자 오류 처리를 공유한다. 설정의 비밀 필드와 모델 선택 양식을 재사용한다. Claude 채팅은 첨부를 전송 전에 거부하고 채팅 화면에 텍스트 전용을 표시한다. 브라우저에서 잘려 보이던 모델명을 전체 모델명으로 고쳤다. |
| DB·캐시 | 기존 SQLite 이력과 VCP 게시 트랜잭션을 재사용한다. VCP 보조 슬롯은 호환 필드명을 유지하고 실제 공급자와 모델을 기록한다. 모델·추론 강도가 다른 캐시는 재사용하지 않는다. 별도 DB·모델별 HTTP 상태 폴링을 추가할 근거는 확인되지 않았다. |
| 호출량과 실패 | Claude 자동 재시도 0회, 429 `Retry-After` 동안 같은 키의 같은 워커 요청을 보류한다. 채팅은 정상 종료·비어 있지 않은 텍스트를, VCP는 올바른 JSON·판정·확신도를 검증한다. 배치는 기존 동시성 제한을 공유한다. 워커 간 통합 대기와 실제 프로젝트 처리량은 별도 검증 범위다. |

격리 pytest의 전체 회귀는 3,093개 통과, 3개 건너뜀이다. Vitest는 734개 통과했고 Next 빌드·타입 검사는 3개 통과했다. 격리 Next와 Flask에서 Claude 모의 채팅 응답, 텍스트 전용 표시, 관리자 모의 키·상담 추론 강도 저장 HTTP 200을 확인했다. 초기 실패에서 VCP 스냅샷 누락과 보조 공급자 조회의 구형 호출 호환을 보완했다.

개인 ChatGPT 플랜은 배포·계정 자격 확인 전으로 남아 있다. Antigravity 소비자 세션의 앱 중계는 제외하고 기존 Gemini·Vertex를 사용한다. 실제 프로젝트 크레딧과 모델 접근, 두 거래일 배치 품질·지연은 운영자 확인 범위다.

## 8. 구현 후 품질 검토와 보완

2026-12-01 KST, `feb87a82` 위의 미커밋 변경을 격리 사본에서 검토했다. `code-review-and-quality`, `ponytail-review`, `performance-optimization`, `test-driven-development`, 프로젝트 검증 스킬을 적용했다. 호출 경계, 리포트·VCP, 화면 항목을 읽기 전용 독립 검토와 대조했다.

| 영역 | 재현 및 보완 |
| --- | --- |
| 호출량·동시 실행 | 첫 프로세스가 429를 받은 뒤 두 번째 프로세스가 공급자 대역을 호출했다. 같은 서버의 채팅·배치가 프로젝트 키 지문별로 호출 시작 간격 0.5초와 429 대기 시각을 공유한다. 다른 키는 독립적으로 처리하고 대기 만료 시 호출을 재개한다. 대기 중에는 파일 잠금을 풀며, async 배치는 파일 입출력을 이벤트 루프 밖에서 처리한다. |
| 종가 리포트 | Claude 응답 검증 실패가 두 번째 유료 호출로 이어지는 경로를 제거했다. 수동 재분석에서도 분석 전용 배치 크기·동시성·간격을 적용하고, 실패 시 미완료 청크를 정리한 후 HTTP 클라이언트를 닫는다. |
| VCP 캐시·공통화 | 날짜별 파일이라도 내장 거래일이 다르면 제외한다. Claude는 모델·추론 강도와 실제 프롬프트 지문이 일치하고 판정·확신도가 유효할 때만 재사용한다. 과거 날짜에는 진입가를 쓴다. 지문 검사를 제거한 격리 변이에서 점수 변경 회귀 테스트가 실패하는 것을 확인했다. 수집 직후 검수에서는 추가 모델 호출이 없다. |
| 네트워크·자원 | VCP 배치에서 두 종목이 서로 다른 HTTP 클라이언트를 쓰던 것을 배치 전체에서 하나를 공유하도록 바꿨다. 배치 종료 후 클라이언트가 닫힌다. Claude 모델 목록 조회와 첨부 거절은 챗봇 초기화 없이 처리한다. |
| 화면·접근성 | 공급자 설정 저장 직후 모델을 한 번 다시 조회한다. 화면 복귀는 마지막 조회에서 30초 지난 경우에만 갱신하고 타이머 폴링은 두지 않는다. 첨부 정책을 확인하기 전에는 첨부 버튼을 잠그고, 텍스트 전용 이유를 입력창에 표시한다. 열린 화면에서 공급자가 바뀌어도 기존 첨부를 자동 삭제하지 않는다. |
| 저장소·성능 | 기존 SQLite 이력과 결과 원자 게시 형식을 유지한다. 임시 DB에서 세션 ID 조회와 메시지 정렬 조회가 기존 인덱스를 사용함을 `EXPLAIN QUERY PLAN`으로 확인했다. 공유 호출 상태는 SQLite 쿼리나 캐시 무효화 없이 작은 파일로 처리한다. 격리 로컬 파일에서 100회 상태 기록 중앙값은 0.368ms, 100회 대기 조회 중앙값은 0.070ms였다. 운영 지연의 실측값은 아니다. |

격리 실제 화면에서 관리자 저장 HTTP 200, 화면 새로고침 없는 모델·첨부 상태 전환, 너비 390px의 안내, Claude 대역 응답을 확인했다. Next `get_errors`에는 설정·세션 오류가 없었다. 이번 변경의 공유 호출 제어 범위는 같은 서버의 프로세스이며, 다른 서버나 동일 공급자 조직 내 별도 프로젝트 키의 상위 한도는 공유하지 않는다. 실제 계정 자격·잔액, 운영 공급자와 장 마감 배치는 확인하지 않았다.

최종 격리 검증은 pytest 3,103개 통과·3개 건너뜀, Vitest 735개 통과, Next 빌드·타입 검사 3개 통과다. 최종 소스·테스트·예시 설정 파일 34개가 격리 검증 사본과 일치했고 `git diff --check`를 통과했다.

## 9. ChatGPT 구독과 Codex 검증

공식 CLI의 `codex login status`에서 ChatGPT 로그인을 확인했다. `python3 scripts/codex_ai_subscription_smoke.py`는 API 키·워크로드 인증 환경 변수를 전달하지 않고, 빈 작업 폴더에서 읽기 전용 Codex를 사용해 가상 시나리오 4개를 한 요청으로 검증한다. 로컬 Codex CLI 0.171.0에서 실제 실행해 네 가지 기대값이 모두 일치했다. 이 검사는 Codex 계정의 현재 사용 가능 여부와 가상 판단 규칙을 검증한다. 운영 앱을 연결하려면 앱 명의의 동의와 권한을 별도로 확인한다. [Codex 인증](https://learn.chatgpt.com/docs/auth) · [Sign in with ChatGPT 이용 범위](https://developers.openai.com/cookbook/articles/sign-in-with-chatgpt#usage-policy-and-terms)

| 시나리오 | 기대 결과와 확인 범위 |
| --- | --- |
| 일반 채팅 | 모의 가격 질문은 가상 가격 100을 반환한다. 앱 테스트에서 OpenAI SSE 완료 전에는 성공으로 처리하지 않으며, 429의 크레딧 소진 사유를 노출하되 공급자 원문은 반환하지 않는다. |
| VCP 상담 | 과거 시그널 판단은 당시 진입가를 기준으로 한다. 앱 테스트에서 일반 채팅과 독립된 상담 모델·추론 강도를 사용한다. |
| VCP 시그널 분석 | 가상 결측 시그널은 QA 규칙에 따라 HOLD를 반환한다. 앱은 OpenAI Responses 상태가 미완료이면 JSON처럼 보이는 결과도 배제하며, API 크레딧 소진 시 이어지는 호출과 다른 결제 경로로의 폴백을 중단한다. |
| 종가 리포트 | 가상 정상 무후보를 실패와 구분한다. 앱 대역에서는 기능별 OpenAI 프로젝트 모델과 기존 검증·이전 결과 보존 경계를 확인했다. |
| 앱 자체의 개인 플랜 동의 | 대상 배포의 공식 자격 확인 후 사용자 동의, 동의 거부, 다른 사용자 토큰 분리, 만료·철회, 플랜 한도, 중단 시 저장 방지를 테스트한다. Codex app-server를 연결하려면 그 앱에 별도로 승인된 액세스 토큰과 완료된 turn 이벤트가 필요하다. [공식 app-server 연동](https://developers.openai.com/siwc/token-sharing-open-source/codex-app-server) |

적격 Pro·Business의 API 크레딧은 본인 소유 API 조직과 구독을 연결한 후 그 조직의 프로젝트 키를 관리자 설정의 `OPENAI_API_KEY`에 저장해 사용한다. 일반 채팅·상담과 리포트는 OpenAI, VCP는 GPT가 포함된 구성을 선택한다. 이 결제는 Codex 로그인 한도와 별도다. 구매 잔액이나 자동 충전은 조직에서 관리한다. 현재 조직의 적격성·잔액·결제는 확인하지 않았다. [ChatGPT API 크레딧](https://developers.openai.com/api/docs/guides/chatgpt-api-credits)
