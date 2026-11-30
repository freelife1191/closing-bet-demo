# 종가베팅·VCP 운영 흐름 검토 및 개선 계획

검토 기준은 2026-12-01 05:58 KST, 저장소 `develop`의 `70096323`이다. 운영 서비스는 단일 호스트, Flask 다중 워커, Next.js 기준으로 검토했다. 작업 순서와 완료 기준은 [실행 체크리스트](todo.md)에 있다.

## 1. 오늘 운영 데이터 상태

| 항목 | 읽기 전용 조회 결과 | 판정 |
| --- | --- | --- |
| 가격·기관/외인 수급 | 각각 11월 30일. 전체 파일 행 수 602,081 / 372,883 | 지난 거래일 행 존재. 당일 고유 종목 수·5거래일 완전성·공급자는 이 응답에서 확인 불가 |
| Market Gate | 데이터 기준일 11월 30일, 산출 시각 12월 1일 05:55:50 | 자료 기준일과 산출 시각을 함께 표시해야 함 |
| VCP | 11월 30일 조회 HTTP 200, 당일 고유 종목 10개. API의 스캔 표시 1,996. 12월 1일 조회는 `source=no_data` | 11월 30일 결과 게시 확인. 오늘 장 마감 작업은 아직 예정 시각 전 |
| 종가베팅 | 최신 파일·날짜 목록의 최종 기준일 11월 23일. 11월 30일과 12월 1일 이력 모두 HTTP 404. 조회 시점 작업 유휴 | 11월 30일 이력 누락. 12월 1일은 예정 시각 전 |
| 전체 업데이트 | `startTime=11-30 18:59:46`, `currentItem=Daily Prices`, `isRunning=false`, 상세 항목 0개 | 유휴 응답만으로는 마지막 완료 단계나 첫 실패 위치를 판단하기 어려움 |

[운영 데이터 상태](https://close.highvalue.kr/api/system/data-status) · [Market Gate](https://close.highvalue.kr/api/kr/market-gate) · [11월 30일 VCP](https://close.highvalue.kr/api/kr/signals?date=2026-11-30) · [11월 30일 종가 이력](https://close.highvalue.kr/api/kr/jongga-v2/history/2026-11-30) · [종가 날짜 목록](https://close.highvalue.kr/api/kr/jongga-v2/dates) · [업데이트 상태](https://close.highvalue.kr/api/system/update-status)

[11월 30일 운영 기록](../.agents/references/ai-report-and-closing-data-2026-11-30.md)에도 16:35 전체 업데이트의 종가 단계 오류와 당일 이력 404가 남아 있다. 현재 API에서 운영 배포 SHA, 스케줄러 리더, 17:00 실제 실행, 첫 오류는 확인할 수 없다. 로컬 파일은 9월 자료여서 운영 적재나 장애 원인의 근거로 쓰지 않았다. KRX 정규장은 일반적으로 09:00~15:30 KST이고 프로젝트의 장 마감 분석은 기본 17:00 KST다. [KRX 거래시간·휴장일](https://global.krx.co.kr/contents/GLB/06/0602/0602010201/GLB0602010201T1.jsp)

**12월 1일 완료 판정.** 운영 실설정의 장 마감 시각 이후 리더와 실행 ID, 기준 거래일, 가격 고유 종목 수, 5거래일 수급 교집합·출처, 두 분석 단계의 저장 결과를 한 실행에서 대조한다. 두 화면과 API의 기준일이 12월 1일이고 정상 0건과 분석 실패가 구별되어야 한다. 한 단계라도 미확인인 경우 그 단계만 보류로 기록한다.

## 2. 주요 처리 흐름과 확인된 위험

| 흐름 | 현재 동작 | 우선 보완 |
| --- | --- | --- |
| 시작·달력 | Gunicorn 리더가 Market Gate, 기본 17:00 장 마감 분석, 가격 동기화 재확인을 예약. 장 마감 잡은 같은 스케줄러 스레드에서 동기 실행 | P0 운영 실행 증거 확보. P1 정각 중단·리더 교체 시 누락 복구, 실행 지연 계측, 2027년 휴장일 검증. [스케줄러](../services/scheduler.py#L202) · [거래일](../engine/market_schedule.py#L264) · [운영 기동](../deploy/README.md) |
| 가격·수급 수집 | pykrx 기준일 확인 후 필요한 날짜를 가격 폴백으로 보완. 수급은 pykrx와 Toss 근삿값을 구분하고 최근 구멍 복구 시도. CSV 잠금 안에서 재읽기·병합·원자 교체 | P1 유니버스 차이, 과거 공백, 긴 연휴와 5거래일 창, 확정값으로 갱신될 때의 우선순위 검증. [가격·수급 적재](../scripts/init_data.py#L911) · [수급 복구](../scripts/init_data.py#L1284) · [기존 조사 INFRA-088](../docs/dev-cycle/TODO.md#infra-088-일별-가격-수집이-yfinance-폴백의-부분-결과를-성공으로-저장하고-그-날짜를-다시-채우지-않는다) |
| 공통 품질 검사 | 기준일 종가가 유효하고 최근 5거래일 외인·기관 수급이 둘 다 있는 종목 교집합이 유니버스의 90% 이상이어야 함. 중복 행 제외, 실제 0은 유효 | P1 출처 미상 행을 pykrx로 분류하는 기본값 변경 검증. 상태 API에 분모·유효 종가·교집합·출처 표시. VCP의 추가 OHLCV 요건과 실제 검사·제외 수 별도 집계. [공통 품질 검사](../services/selection_input_quality.py#L80) · [상태 API](../services/common_data_status_service.py#L115) |
| Market Gate | 별도 주기 갱신. GET은 저장 자료 조회. Gate Closed는 분석 문맥 및 경고로 전달되고 신호 선정은 계속 | P1 17:00 잡과 갱신이 겹칠 때 지연·기준일 표시 검증. 기존 신호 정책을 고정해 회귀 검사. [스케줄러 작업](../services/scheduler_jobs.py#L216) · [조회 라우트](../app/routes/kr_market_system_http_routes.py#L59) · [스크리너](../engine/screener.py#L198) |
| VCP 후보·AI·게시 | 기본 상한 600종목을 5일 수급 순으로 선별해 가격 이력·패턴을 검사하고 기본 상한 20개를 점수순으로 저장. AI는 후속 분석. CSV·latest JSON은 별도 쓰기 | P1 기술 선정·AI 성공을 독립 기록. 저장본의 기준일·실제 검사 수·산출 시각 제공. 기존 API는 조회 시각을 `generated_at`에 담고 스캔 수를 현재 목록으로 계산할 수 있음. 과거 분석의 현재 뉴스·지수 사용과 저장 중 중단을 검증. [스크리너](../engine/screener.py#L204) · [VCP 저장](../scripts/init_data.py#L1555) · [조회 데이터](../services/kr_market_vcp_payload_service.py#L42) |
| 종가베팅·알림 | 공통 품질 → 선정 → AI 리포트 → 일자 파일·latest → 알림. 정기 VCP가 명시적으로 실패해도 종가 작업은 진행. 가격·수급 실패 또는 품질 미달이면 후속 보류 | P0 11월 30일 종가만 조사. P1 일자 저장 뒤 latest 교체 실패·재시작, 정상 0건 이력, 재실행 알림 중복, 정기·수동·전체 업데이트 완료 의미의 일치 검증. [장 마감 체인](../services/scheduler_jobs.py#L147) · [결과 저장](../engine/generator_result_storage.py#L52) · [전체 업데이트](../services/common_update_pipeline_steps.py) |
| 사용자 화면 | 데이터 상태, KR 대시보드, 종가베팅, VCP가 각자 조회·폴링·갱신. 종가 화면에 날짜·출처 표시가 일부 구현됨 | P1 KR 전체 조회 실패에도 갱신 시각이 바뀌는 경로, VCP 오류가 빈 결과/작업 완료로 보이는 경로, 만들기 전인 오늘 결과 표기 보완. 실제 일정과 대시보드 15:40 고정 문구 대조. [KR 대시보드](../frontend/src/app/dashboard/kr/page.tsx#L405) · [VCP 화면](../frontend/src/app/dashboard/kr/vcp/page.tsx#L689) · [데이터 상태](../frontend/src/app/dashboard/data-status/page.tsx#L104) |

### P0 운영 확인과 복구 기준

1. 접근 가능한 운영 로그에서 11월 30일 16:35, 17:00 전후, 18:59의 실행을 구분한다. 각 실행의 진입점, 배포 SHA, 마지막 성공 단계, 첫 예외 종류, 분석 결과 파일과 상태를 확인한다. 후보 0건, 품질 보류, AI 실패, 저장 실패, 미실행을 각각 분리한다.
2. 11월 30일 입력과 당시 시장 문맥을 검증하고 격리 재현을 만든다. 복구가 필요하면 대상 거래일과 단계가 정확히 일치하는 종가 경로에서 결과를 한번 재생성하는 절차를 검증한다. 과거 뉴스·장세를 재현할 수 없으면 그 범위를 기록한다. 운영 반영과 알림 재발송은 별개 작업으로 판단한다.
3. 12월 1일 정기 실행을 같은 기준으로 대조한다. 기존 정상 결과를 보존한 채 실패 단계의 복구 가능 여부를 확인한다. 출시 판정에는 최소 2개 연속 거래일의 운영 증거를 제안한다. 초기 판정 기준은 실제 배치 시간 측정 후 보정한다.

## 3. 기능별 GPT 전환 계획

2026-12-01 공식 OpenAI API 문서에 공개된 모델을 기준으로 한 **검증 시작값**이다. 운영 프로젝트의 모델 권한·쿼터·실제 품질은 배포 전에 확인해야 한다. `Core AI`는 별도 제품 엔드포인트를 찾지 못해 현재 챗봇 코어의 모델 생성과 일반 응답 경로로 해석했다.

| 기능 | 현재 상태와 수정 경계 | 권장 시작 모델·추론 강도 |
| --- | --- | --- |
| 종가베팅 AI 리포트 | `AI_PROVIDER=openai`와 `OPENAI_MODEL`을 기존 Responses 경로가 읽음. 정기·전체·단건 재분석이 같은 설정 스냅샷과 명시적 effort를 쓰는지 검증. 'Gemini'로 고정된 UI 문구를 실제 역할·모델 표시로 변경 | **GPT-6.2 Sol · `medium`**. 다종목 상충 근거의 심층 리포트에서만 **GPT-6.2 Astra · `high`**를 비교 |
| VCP 자동 분석·실패 재분석 | GPT 슬롯은 존재. 모델 접두사 `gpt-5`만 Responses로 호출하고 `minimal`을 보냄. GPT-6.2는 현재 분기에서 Chat Completions 및 `temperature` 적용을 시도. 설정된 활성 공급자만 실행·필수 결과·캐시 판정에 사용하고 GPT 단독과 Gemini+GPT 선택을 지원 | **GPT-6.2 Sol · `low`**. 애매한 시그널에서 `medium` 비교. 단순 대량 평가의 **GPT-6 Luna · `low`**는 품질 검증 후에만 채택 |
| 일반 AI 채팅·전역 위젯 | Vertex Gemini 중심으로 실행. 페이지와 위젯은 모델을 요청에 포함. 서버 허용 목록, OpenAI 스트리밍 어댑터, 첨부 변환, GPT만 구성한 환경의 쿼터 가용성 판정을 추가 | **GPT-6 Luna · `low`**. 다단계 질문은 **GPT-6.2 Sol · `medium`**, 실제 차트 이미지의 판독은 **GPT-6.1 Terra · `medium`** 비교 |
| VCP AI 상담 | 종목·날짜 문맥을 같은 챗봇 API로 넘기지만 모델을 보내지 않아 서버 기본값 사용. 서버가 VCP 상담 역할을 명시적으로 해석하고 그 역할의 설정을 적용하도록 연결 | **GPT-6.2 Sol · `medium`**. 표·차트 이미지가 실제 첨부된 경우 **GPT-6.1 Terra · `medium`** 비교 |
| Core AI 공통 호출 | 챗봇 코어의 Gemini 클라이언트 초기화와 Gemini 전용 history/stream 호출을 공급자 경계에서 분리. 기존 로컬 명령·이력·메모리·도구 경로는 그대로 검증 | 일반 텍스트 기본 **GPT-6 Luna · `low`**. 역할을 알고 있는 요청은 해당 역할 모델 사용. LLM이 필요한 경우에만 호출 |

종가 설정 및 전송 [설정 읽기](../engine/config.py#L19) · [리포트 Responses 전략](../engine/llm_analyzer_retry.py#L210) · [단건/일괄 재분석](../services/kr_market_jongga_reanalyze_service.py#L212). VCP [호출 분기](../engine/vcp_ai_analyzer.py#L193) · [활성 공급자 병렬 실행](../engine/vcp_ai_orchestration_helpers.py#L45) · [재분석 필수 슬롯](../services/kr_market_vcp_reanalysis_service.py#L576). 채팅 [VCP 상담 진입점](../frontend/src/app/dashboard/kr/vcp/page.tsx#L1181) · [Core AI](../chatbot/core.py#L130) · [스트리밍 폴백](../chatbot/response_flow_fallback.py#L27) · [쿼터 가드](../app/routes/kr_market_chatbot_http_routes.py#L157).

OpenAI 6.2 계열의 시작값은 일반 `medium`, 지연 우선 `low`다. Astra/Sol은 `none`을 거부한다. 마이그레이션 시 `temperature` 등 미지원 인자를 제외하고 Responses의 `reasoning.effort`를 명시한다. 표준 텍스트 입력/출력 100만 토큰 단가는 Luna $0.10/$0.50, Terra $1/$5, Sol $2/$10, Astra $8/$40이며 긴 입력·캐시·처리 등급의 요율은 별도다. [GPT-6.2 가이드](https://developers.openai.com/api/docs/guides/latest-model) · [Luna](https://developers.openai.com/api/docs/models/gpt-6-luna) · [Terra](https://developers.openai.com/api/docs/models/gpt-6.1-terra) · [Sol](https://developers.openai.com/api/docs/models/gpt-6.2-sol) · [Astra](https://developers.openai.com/api/docs/models/gpt-6.2-astra)

### AI 설정·전환·평가

- 기존 관리자 설정과 `.env.example`을 확장한다. 기능별 공급자·모델·추론 강도와 필요한 폴백만 허용 목록으로 검증한다. 키는 서버에서 공용으로 읽는다. 작업·대화 턴 시작 때 설정을 고정하고 두 워커에서 같은 값이 적용되는지 검증한다. 당장 동적 전환이 필요하면 리포트의 설정 스냅샷 계약을 먼저 재사용한다. 재기동이 필요한 경로는 화면에 적용 시점을 표시한다. 임의의 사용자 입력으로 서버 모델·effort·비용 상한을 우회할 수 없게 한다.
- OpenAI Responses의 모델 매핑과 오류 분류는 공유하고, 배치 JSON과 스트리밍 응답의 변환은 해당 기능에서 담당한다. GPT 단독 모드에서 숨은 Gemini/Z.ai 호출 및 누락 슬롯 재분석이 0회인지 확인한다. 429·일시 오류의 대기·재시도는 총 예산 안에 둔다. 설정 오류·권한 오류·스키마 오류를 같은 자동 폴백으로 처리하지 않는다.
- VCP AI 결과는 거래일·종목·실제 공급자·모델·effort·프롬프트/입력 버전을 식별할 수 있어야 한다. 설정 변경은 해당 역할의 캐시만 무효화한다. 이전 결과는 원래 메타데이터로 읽고 명시적 재분석으로 새 값을 붙인다. 기본 배치는 모델별 유효 응답·폴백·실패 및 전체 작업의 상태를 기록한다.
- 채팅은 현재 대화 이력과 SSE 계약(`chunk`, `clear`, 종료·사용량)을 유지한다. OpenAI의 텍스트 델타·완료·실패·중단을 기존 이벤트로 변환한다. 공개 가능한 요약만 별도로 다루고 내부 추론은 전달하지 않는다. 텍스트·이미지·PDF·CSV·XLS(X)·TXT 각각의 입력 변환/제한과 취소를 검증한다. 대화·첨부의 전송 범위와 보관 정책, 서비스 고지의 공급자 표시를 검토하고 계정·내부 식별자나 이력 전체를 불필요하게 전송하지 않는다. [스트리밍](https://developers.openai.com/api/docs/guides/streaming-responses) · [파일 입력](https://developers.openai.com/api/docs/guides/file-inputs) · [OpenAI 데이터 관리](https://developers.openai.com/api/docs/guides/your-data)
- 골든 입력을 고정해 현 모델, 제안 기본값, 상향 후보를 비교한다. 종가·VCP는 구조화 필드 적합률, 숫자·날짜·종목 일치, 상충 근거와 결측 처리, 비교 가능한 추천 및 실패율을 검증한다. 채팅은 사실 오류, 한글 품질, 이미지 판독, 첫 응답(p50/p95)과 완료 시간, 취소, 비용/성공 건을 비교한다. 기존 [AI 품질 하네스](../scripts/llm_quality_harness.py)는 실행 전 외부 경계를 확인하여 입력과 검증 규칙을 재사용한다. 모델 접근·요금은 운영 OpenAI 프로젝트에서 승인된 최소 호출로 확인한 뒤 기능별로 전환한다.

## 4. 캐시·성능·DB·리팩터링 결정

| 점검 | 우선 추진 | 제외 또는 재검토 기준 |
| --- | --- | --- |
| 호출 수·차단 | 공급자·프로젝트 단위로 시도/성공/429/타임아웃과 백오프 누적 시간을 계측. 배치 분할·동시성·SDK 재시도를 함께 셈. 네이버 기존 요청 헬퍼의 `Retry-After`(초/HTTP 날짜)와 지터·총 상한을 검증. Toss 객체별 차단 상태는 중복 인스턴스·2워커 재현으로 경합 여부 확인. [네이버](../engine/collectors/naver_request_mixin.py#L20) · [Toss](../engine/toss_collector.py#L46) | 공급자마다 신호와 제한이 달라 일괄 재시도 정책은 보류. 공유 쿼터 조정은 워커 간 동일 제한 위반 재현 시 검토 |
| 캐시·신선도 | 기존 파일 서명 LRU, SQLite 파생 캐시, 수급 조회 병합을 재사용. 거래일·원천·데이터 버전·사용자 경계를 키에 적용. 요청 시각과 기준일 분리. 만료·원본 교체·동시 미스·오류/빈 응답·장중/장외 전환 측정. [데이터 캐시](../services/kr_market_data_cache_core.py) · [수급 조회](../services/investor_trend_5day_service.py#L822) | 장중 TTL 일괄 증가, Redis/새 캐시, 전체 분석 결과 캐싱은 호출·지연 또는 신선도 근거가 생길 때 재검토. OpenAI 프롬프트 캐시는 공개 자료의 안정적인 접두사와 실제 적중률·쓰기 비용으로 평가. [프롬프트 캐싱](https://developers.openai.com/api/docs/guides/prompt-caching) |
| 응답·UI 성능 | 데이터 상태에서 행 수 캐시와 별도로 날짜 컬럼을 반복 읽는 비용, VCP 페이지의 1분 시세 조회·다중 탭, 서버에서 반영하는 현재가와 중복 여부를 먼저 계측. 병목이 있으면 기존 파일 서명으로 상태 메타데이터를 재사용하거나 화면의 동일 요청을 병합하고 숨김·과거 탭 조회를 줄임. [날짜 스캔](../services/common_data_status_service.py#L53) · [VCP 폴링](../frontend/src/app/dashboard/kr/vcp/page.tsx#L725) | 파일 행 수는 규모 기준이다. 정량 실측 전 속도 개선률이나 과도한 호출 여부는 보류 |
| 파일·SQLite 정합성 | 기존 CSV/JSON을 정본으로 두고 게시 순서·실행 식별자·재실행 복구를 먼저 검증. 일자 키와 종목 ID 중복, 원자 교체, 부분 저장, 캐시 재구축을 시험. SQLite는 익명화한 사본의 복합 PK/인덱스, WAL, `busy_timeout`, 경쟁 시 재시도, 트랜잭션 롤백, `EXPLAIN QUERY PLAN`을 확인. [SQLite 유틸](../services/sqlite_utils.py#L31) · [종가 파생 캐시 스키마](../services/kr_market_jongga_payload_helpers.py#L205) | 새 DB·샤딩·인덱스의 우선순위는 낮다. 인덱스는 반복 스캔을 재현하고 읽기 이득과 쓰기·WAL 비용을 비교한 경우에만 제안. 분석 캐시와 모의투자·사용자 이력 원본은 별도 복구 계약 적용 |
| 공통화·정리 | 날짜 규칙은 서버 거래일, 입력 채택은 기존 품질 검사, 상태는 실제 실행 기록, OpenAI 요청은 기존 클라이언트·오류 판정에서 재사용. UI의 날짜/오류 메시지는 계약 일치 후 공유. 사용처는 CLI·설정·동적 호출·테스트까지 검색한 뒤 삭제 후보를 확정 | 과거 Perplexity 이력, `/results` 호환 API, 이전 환경 키는 호출자·과거 파일 계약이 있음. 현재 확인된 미사용 코드로 분류할 근거가 없어 제거 보류. 점수·등급 변경과 전면 리팩터링은 별도 실증 필요 |

**측정 방법.** 운영 규모에 가까운 2천 종목·수십만 행 자료와 동일한 골든 날짜를 쓴다. 대역의 지연/429 패턴, 워커 수, 입력·부하, 콜드/웜 상태를 통일한다. 기준/변경을 5회 이상 번갈아 실행해 배치 단계별 벽시계 시간, 외부 호출·토큰, 오류·유효 결과, API p50/p95·바이트, SQLite 쿼리·busy 대기·WAL 크기, CPU/RSS 및 브라우저 네트워크를 남긴다. 결과 내용과 날짜가 같고 지연 개선이 변동폭보다 커야 채택한다. 미실행·오류 응답·캐시로 건너뛴 작업은 별도로 센다.

## 5. 테스트 시나리오

pytest/Vitest의 [기존 검증 절차](../.agents/skills/closing-bet-verify/SKILL.md)를 사용한다. 테스트에서 거래일·시계를 고정하고 실제 파일/SQLite를 격리 사본에서 사용한다. 외부 공급자·시장 뉴스·LLM·알림만 대역으로 두며 원본 데이터·환경변수·사용자 상태를 보호한다. 기존 회귀를 먼저 활용하고 아래 공백은 Red → Green → Refactor 순서로 추가한다.

| ID | 선행 상태와 실행 | 기대 결과와 부작용 | 검증 |
| --- | --- | --- | --- |
| T01 | 정상 거래일, 확정 가격·수급과 Market Gate fixture. 정기 잡부터 Flask·Next 화면까지 실행 | 기준일·종목 ID·건수·출처가 끝까지 일치. 점수와 순서 고정. 조건에 맞을 때만 알림 대역 1회 | pytest 통합 + 격리 E2E |
| T02 | 장 전/중/후, KST 자정, 연휴·휴장·연말·2027년, 외부 달력 실패 | 정기 실행/표시/최근 5거래일 창의 날짜 동일. 휴장에 마감 분석 비용 0. 이전 거래일은 실제 날짜 표시 | pytest 시계 고정 + Vitest |
| T03 | pykrx 정상/이전 날짜만/부분 응답, yfinance 초과 날짜·청크 누락, 상장·거래정지·시장별 유니버스 | 목표 날짜만 채택. 부족할 때 이전 정상본 보존 및 후속 선정·알림 0. 기존 과거 구멍은 정한 요청 예산 안에서 보완 | pytest 수집 회귀 |
| T04 | 수급 5일의 실제 0·결측·중복·미래 행, Toss 근삿값→pykrx 확정, 출처 없는 구형 자료, 89%/90%/91% | 종가·수급 교집합 기준 적용, 결측 0 대체 금지, 확인 가능한 출처 표시. 확정값만 근삿값을 대체. 구형 이력 조회 가능 | pytest 품질·적재 회귀 |
| T05 | Gate Open/Closed/저장 없음, 장 마감 중 Market Gate 주기 겹침, 수동 Gate 갱신 | GET 수집 0회. Gate 문맥이 선정 근거에 전달. 주기 지연과 기준일 노출, 수동·정기 중복 확인 | pytest + 네트워크 관찰 |
| T06 | VCP 패턴/수급 경계와 상위 600 후보, OHLCV 부족 일부/전부, 기술 후보 0, 과거 날짜 | 실제 검사/제외/게시 수와 점수 순서 일치. 정상 0·미실행·실패를 분리. 과거 문맥에 미래 데이터 유입 0 | pytest + API + 화면 |
| T07 | 종가 정상/조건 미달 0건/리포트 실패, 정기·전체·수동/CLI·단건 재분석 | 결과의 기준일·등급·추천 provenance와 완료 상태 일치. 결과 부재와 정상 0건 구별. 실행 권한과 검증 처리 일치 | pytest Flask/서비스 + Vitest |
| T08 | 2워커, 같은 거래일의 수동·정기 겹침, 예정 시각 리더 종료·재기동·복구 | 작업 실행권 1개, 정체 감지. 자기만의 실행권으로 복구하고 성공 단계 재호출·알림 중복 0. 날짜 누락을 남김 | 격리 2프로세스 |
| T09 | 가격·수급 교체 전후·종가 일자/latest 사이·VCP CSV/AI/latest 사이에서 쓰기 실패, 실제 프로세스 종료, 디스크 부족 | 이전 정상본 또는 동일 실행의 완전한 새 결과만 게시되도록 복구. 최신 결과가 과거 실행으로 역전되지 않음. 재실행 후 정합성 | 격리 저장/프로세스 통합 |
| T10 | 공급자 429 `Retry-After` 초/HTTP 날짜, 503, 응답 지연·권한 오류, 2워커 동시 미스 | 공지된 대기 전 재요청 0, 총 상한 준수, 오류별 폴백·회복. 비용성 호출 누적 횟수 확인 | pytest 대역 + 호출 카운터 |
| T11 | 콜드/웜, TTL 직전/정각/만료, 파일 교체, 거래일/공급자/모델 변경, 동시 미스, SQLite busy·캐시 손상 | 맞는 상태·출처 단위로 무효화. 오래된 값의 날짜 표시. 캐시 실패에서 원본 복구, 개인정보 교차 0, 파생 데이터 중복 0 | pytest + 실행 계획·부하 비교 |
| T12 | 브라우저 390px와 데스크톱, 빠른 날짜 전환·언마운트·느린 구 응답, 초기/전체 실패·빈 결과·정상 0건·오래된 결과 | 최신 사용자 선택만 반영. 기준일/기존 정상본/오류·재시도 구별. 접근 가능한 초점·단위·진행 알림. 숨김·이탈 후 폴링 확인 | Vitest + 격리 Next 브라우저/DevTools |
| T13 | 정기·수동·단건 리포트와 VCP의 GPT 단독/Gemini+GPT, 키 없음/잘못된 모델·effort, 429/불완전 JSON | 지원 모델·effort의 실제 요청 확인. GPT 단독에서 Gemini 0회, 성공 슬롯 재호출 0, 잘못된 설정 명시. 스키마 실패가 성공으로 저장되지 않음 | pytest 대역 + Vitest 관리자 UI |
| T14 | 채팅 페이지·위젯·VCP 상담, 텍스트·첨부, 스트림 중단 후 실패/폴백, 무료 사용량 초과/동시성, 두 사용자 | 역할별 모델 적용. 부분 응답 정리 이벤트·실패 상태·세션 분리·차감 횟수 일치. GPT만 설정한 서버의 정상 가용성 확인 | pytest SSE + Vitest + 격리 브라우저 |
| T15 | 행별 기준일이 명시된 과거·현재 GPT 평가 자료와 상충·결측 입력 | 문맥 밖 숫자/종목/날짜 오류 및 비공개 입력 누출 0, 필수 스키마 통과, 기본·상향 모델의 정확성·비용·지연 기록 | 오프라인 고정 입력 + 승인된 소량 평가 |
| T16 | 익명·일반·관리자, 감지된 cross-origin, 설정 저장·취소, 사용자 두 명, 조회 전후 DB 비교 | 필요한 권한만 적용. 키 마스킹, 2워커 설정 일치, 기존 세션·이력 호환. 운영 쓰기 0, 테스트 계정 격리 | pytest 보안·스토리지 회귀 + Vitest |
| T17 | 종목검색·상세/차트·관심종목·백테스트/누적 성과·모의투자·알림·로그인 | 공유 날짜·가격·호출 유틸 변경 후 기존 경로 회귀 없음. 비용·쓰기 동작은 테스트 계정과 대역 사용 | 기존 단위/통합 + 영향받는 화면 스모크 |

기존 테스트 출발점 [수집·VCP](../tests/scripts/test_init_data_vcp_scheduler.py) · [품질](../tests/services/test_selection_input_quality.py) · [정기 실행](../tests/services/test_scheduler_jobs_refactor.py) · [종가 날짜·저장](../tests/engine/test_generator_dates_provenance.py) · [종가 화면](../frontend/src/app/dashboard/kr/closing-bet/page.provenance-retry.test.tsx) · [VCP 상담](../frontend/src/app/dashboard/kr/vcp/page.regression-chat-020.test.tsx) · [채팅 스트림](../frontend/src/app/chatbot/useChatStream.test.ts).

## 6. 검증 범위와 배포 기준

- 격리 사본의 기존 회귀는 Python 2,932개 통과·3개 건너뜀(실제 Gemini 수동 테스트 2개, 비밀을 제외한 사본의 `.env` 의존 테스트 1개), Vitest 106개 파일의 720개 테스트 통과, TypeScript 검사 통과였다. 프론트 테스트에는 Node 26의 `--no-webstorage`를 적용했다.
- 외부 네트워크를 차단하고 대역으로 두 동작을 재현했다. VCP에 `gpt-6.2-sol`을 주면 `reasoning` 없이 `temperature`를 담은 Chat Completions 요청을 만든다. 출처가 없는 유효한 수급 행은 `pykrx`·`approximate=false`로 분류된다. 운영 공급자 장애나 운영 입력의 출처를 이 결과로 판정할 수는 없다.
- 후속 배포에서 코어 변경 전후의 회귀 세트, 실제 진입점의 격리 E2E, 활성 공급자별 요청 대역, 2워커 복구, 운영 읽기 대조를 모두 기록한다. 별도 무인 배치의 실패·재시도·첫 실패 단계·다음 실행 시각을 관측한다.
- 저장소에서 추적하는 CI 워크플로 파일은 확인되지 않았다. 우선 기존 `pytest`, `npm test`, `npm run type-check`를 격리 환경에서 실행하고 결과를 남긴다. 현재 운영하는 외부 CI가 있으면 같은 세 검사를 연결하고, 스케줄러·공급자 대역과 브라우저 검증은 영향 범위에 맞춰 추가한다.
- 잘못된 거래일, 과거 이력 또는 정상 결과 손실, 중복 알림/과금, 상태와 실제 게시 불일치가 하나라도 나타나면 진행을 중단한다. 이전 버전·설정으로 복구하고 데이터 사본의 일관성을 검증한 후 재개한다. 모델 기능은 역할별로 되돌릴 수 있게 배포한다.
- 이번 검토 범위는 계획 작성까지다. 12월 1일 정기 실행 결과, 운영 로그·배포 SHA, 실제 OpenAI 조직의 모델 호출, 성능 수치와 브라우저 E2E는 후속 검증 대상이다.
