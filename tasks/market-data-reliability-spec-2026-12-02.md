# 시장 데이터 수집 신뢰성 설계 (수급·시세)

검토일 2026-12-02 KST. 12-01~12-02 수동·정기 업데이트가 수급 단계에서 연속 실패한 원인을 운영 로그와 `data/update_diagnostics.db`로 확정하고, 보유한 공급자 키로 같은 유형의 실패가 다시 생기지 않는 구조를 단계별로 정한다. 0단계는 `fix/supply-krx-ticker-backfill` 브랜치에 구현과 검증이 끝나 있고, 1단계 이후는 이 문서의 승인 뒤에 계획·구현한다.

적용 지침: agent-skills `debugging-and-error-recovery` → `spec-driven-development` → `source-driven-development`, pstack `architect`·`blast-radius`·`principle-fix-root-causes`·`principle-prove-it-works`, 저장소 ponytail 규칙.

## 1. 목표와 완료 조건

장 마감 뒤 수급·시세 수집이 공급자 한 곳의 장애나 게시 지연으로 멈추지 않고, 멈출 때는 화면에 실제 원인이 보이게 한다.

| 완료 조건 | 확인 방법 |
| --- | --- |
| KRX 수급이 확정된 날은 외부 보조 공급자 없이 수집 기준(대상의 90%)을 통과한다 | 운영 자료 사본으로 `supply_coverage` 재계산 |
| 확정 전 실행은 「미확정 대기」로 구분되고 확정 뒤 자동으로 다시 시도한다 | 스케줄러 테스트, 진단 DB의 `supply_pending` 이력 |
| 공급자가 죽으면 첫날에 화면에서 보인다 | 자료 상태 화면의 공급자 상태(5단계) |
| 근사·반올림 값이 정확값을 덮지 않는다 | `source` 열과 `approximate` 판정 테스트 |
| 결측과 실제 0 을 섞지 않는다 | 0 확정 경로마다 근거(KRX 무거래 행)를 남김 |

## 2. 확정한 원인

| # | 사실 | 근거 |
| --- | --- | --- |
| 1 | KRX 당일 수급은 장 마감 직후 미확정이다. 기관 행이 늦게 게시된다 | 12-01 기관 행: 19:28 에 2,097, 23:01 에 2,475. 12-02 16:04 에 1,988 |
| 2 | 정기 실행(17:00)과 재시도(10~60분 뒤 1회)는 모두 확정 전이다 | `closing_input_retry_due`, 12-01 17:00 실패 기록 |
| 3 | 일괄 조회는 그 투자자가 거래한 종목만 준다. 확정된 날도 매일 약 160종목이 빠져 5거래일 완전 종목이 1,759(기준 1,797)에 그친다 | 12-01 23:01 실행의 `supply_coverage` |
| 4 | 보조 수단인 Toss 비공식 API(`wts-info-api`)는 11-04부터 모든 요청을 `invalid-client-state`로 거부한다 | 로그 33,301회, 12-02 직접 호출, 쿠키 세션으로도 동일 |
| 5 | KIS 보강은 구현돼 있으나 꺼져 있다 | `.env` 의 `KIS_SUPPLY_MODE=off` |
| 6 | 5거래일 기준 자체는 12-01 22:42(`e17f2700`)에 도입됐다. 그 전 정기 실행은 5일 값이 약 1,490종목(74%)인 채로 분석했다 | 11-24~11-30 17시 로그 |

근본 원인은 셋이다. 자료의 확정 여부를 구분하는 상태가 없었고, 「목록에 없음」을 보강할 정확한 경로가 없었으며, 공급자가 한 달 동안 죽어 있어도 실패로 드러나지 않았다.

조사 중 함께 드러난 결함: `daily_prices.csv` 에 거래정지 종목의 잘못된 종가가 있다(000300 이 11-25·11-26 에 21,086,206, 실제 4,200). KRX 가 아닌 대체 공급자가 채운 행으로 보이며 4단계에서 다룬다.

## 3. 공급자 조사

보유 키는 이름과 설정 여부만 확인했다. 값은 읽지 않았다.

| 공급자 (키) | 수급 | 시세 | 정밀도 | 제약 | 맡길 역할 |
| --- | --- | --- | --- | --- | --- |
| KRX 정보데이터시스템 로그인 (`KRX_ID`·`KRX_PW`, pykrx) | 일괄 조회, 종목별 조회 | 일괄 조회 | 원 단위 정확값 | 공식 SLA·호출 한도 문서 없음, 세션 로그인 | 정본. 일괄 + 종목별 보강 |
| KIS Open API (`KIS_APP_KEY`) | 종목별 일별 (`FHPTJ04160001`) | 현재가 | 백만 원 반올림(12-02 대조로 확인) | 실행당 30요청으로 제한해 둠 | KRX 대조(shadow)와 KRX 장애 시 대체 |
| 키움 REST (`KIWOOM_APP_KEY`) | 종목별 `ka10059`, 투자자별 일괄 순위 `ka10058` | 있음 | 백만 원(블로그 인용, 공식 명세 미확인) | 조회 TR 초당 5회 안내, 당일 확정 여부 미기재 | 지금은 쓰지 않음. KIS 로 부족할 때 후보 |
| Toss 공식 Open API (`TOSS_CLIENT_ID`) | 종목별 `/api/v1/stocks/{symbol}/investor-trading`, **수량만** | `/api/v1/prices` 한 번에 200종목 | 금액 없음 | OAuth2, 허용 IP 등록 필수, 초당 10~15회 | 실시간 시세(모의투자 가격 동기화). 수급 금액에는 부적합 |
| KRX Open API (`KRX_API_KEY`) | 없음 | 일별매매정보 일괄 | 공식 | 키당 하루 10,000회, 서비스별 이용 승인, 비상업·제3자 제공 금지 약관 | 일별 시세 대조 후보. 공개 서비스 적용은 약관 확인 뒤 |
| Toss 비공식 (`wts-info-api`) | 수량×종가 근사 | 있음 | 근사 | 클라이언트 검증으로 거부 중 | 폐기 |
| OpenDART, FRED | 해당 없음 | 해당 없음 | | | 이 문제와 무관 |

확인하지 못한 것: KRX 수급 확정 시각의 공식 안내, KRX Open API 의 자료 제공 시각, 키움 `ka10058` 의 금액 단위와 공식 호출 한도. 공식 명세가 로그인 뒤에만 보이거나 문서에 없었다.

## 4. 구조 결정

두 가지 형태를 비교했다.

**A. 기존 수집 함수 안의 단계형 체인.** 공급자마다 `collect_x(directory, run_id, trade_date, tickers, existing, stopped) -> rows` 함수 하나와 종료 상태 하나를 둔다. 정밀도는 행의 `source` 값이 나른다. 상태의 주인은 수급 CSV 와 진단 DB 둘뿐이다. `services/kis_supply.py` 가 이미 이 모양이다.

**B. 데이터셋 레지스트리.** 공급자 인터페이스, 능력 등록부, 공급자별 차단기 저장소, (데이터셋, 거래일)별 상태 기계를 새로 만들고 수급·시세·실시간을 모두 그 위로 옮긴다.

A 를 택한다. 지금 필요한 공급자는 데이터 종류마다 두세 개이고 호출 방식이 서로 달라 공통 인터페이스가 줄여 주는 코드가 없다. B 에서 근본 원인에 직접 닿는 두 가지만 A 에 얹는다. 확정 상태를 실행 기록에 명시하는 것(0단계에 반영)과 공급자 상태를 화면에 드러내는 것(5단계)이다.

수급 체인의 순서와 규칙:

```
1. KRX 일괄 조회 (source=pykrx, 정확값)
2. 종가 판정      유효 종가가 기준 미만이면 중단 (supply_prices_missing)
3. 확정 판정      당일이고 기관 행 < 외국인 행 × 0.87 이면 중단 (supply_source_pending)
4. KRX 종목별     (source=krx_ticker 정확값, krx_no_trade 무거래 0 확정)
5. KIS            (source=kis_rounded 반올림값, 설정 시)
6. Toss 비공식    (3단계에서 제거)
```

- 정확값(`pykrx`, `krx_ticker`, `krx_no_trade`, `kis_exact`)만으로 채워진 날은 `approximate=false` 다. 반올림·근사 행이 든 날은 다음 실행이 KRX 로 다시 받는다(기존 `[INFRA-126]`).
- 보강은 기준을 채우면 멈춘다. 실행당 최대 120종목, 연속 3회 무응답이면 공급자 오류로 멈춘다.
- 0 은 두 근거가 모두 있을 때만 만든다. KRX 종목별 응답에 그 날짜 행이 없고, KRX 일별 시세가 무거래 행(시가·고가·저가·거래량 0, 종가 > 0)이다.

## 5. 단계

### 0단계 — 수급 실패 해소 `[INFRA-128]` (구현·검증 완료, 배포 승인 대기)

| 변경 | 위치 |
| --- | --- |
| KRX 종목별 조회 보강 | `services/krx_ticker_supply.py` (신규), `scripts/init_data.py` |
| 당일 미확정 판정 | `scripts/init_data.py`, `engine/constants_market_system.py` |
| 미확정 실패는 그날 안에서 30분 간격 재시도 | `services/scheduler_runtime_status_service.py`, `services/scheduler_jobs.py` |
| 단계가 끝날 때마다 데이터 기준일 다시 읽기, 미확정·KRX 보강 상태 표시 | `frontend/src/app/dashboard/data-status/page.tsx` |

검증 결과:

- 실제 KRX 응답 대조: 종목별 값과 일괄 값이 15종목 × 5일 = 75건 모두 일치.
- 운영 자료 사본으로 12-01 기준 실제 보강: 5거래일 완전 종목 1,759 → 1,797, KRX 요청 38회, 14.3초, 기준 통과.
- pytest: 변경 전후 실패 목록이 같다(기존 실패 23건, 새 실패 0건). 새 테스트 17건 통과.
- vitest 757건 통과(새 회귀 테스트 1건 포함), 타입 검사 통과. 회귀 테스트는 수정을 빼면 실패함을 확인.

영향 범위:

| 위험 | 가능성과 비용 | 대응 |
| --- | --- | --- |
| 미확정 판정 오탐(확정된 날을 미확정으로 봄) | 낮음. 확정 7일 표본은 0.914~0.943, 미확정 2건은 0.764·0.804. 오탐이면 그날 분석이 자정까지 보류 | 기준일이 지나면 판정을 적용하지 않으므로 다음 날 수동 실행으로 복구. 1단계에서 표본을 늘려 임계값 재확인 |
| 분석·알림 시각이 늦어짐 | 확실함. 확정 시각에 따라 19:30~23:00 사이 발송 | 운영 결정 필요(7절) |
| KRX 요청 증가 | 실행당 최대 120회(실측 38회) | 0.25초 간격, 기준 충족 시 중단 |
| 정규장 무거래 뒤 시간외에서만 거래된 종목이 0 으로 남음 | 매우 낮음. 선정 대상이 될 수 없는 거래량 | 코드에 `ponytail:` 주석으로 표시 |

### 1단계 — 확정 시각 실측

0단계의 재시도가 30분마다 `pykrx_supply`·`supply_pending` 이벤트를 남긴다. 3~5거래일 뒤 진단 DB 에서 날짜별로 기관 행 수가 확정 범위에 들어선 첫 시각을 표로 만든다. 그 결과로 `CLOSING_SCHEDULE_TIME` 과 재시도 간격, 임계값 0.87 을 다시 정한다. 코드 변경 없이 조회 스크립트 하나로 끝난다.

### 2단계 — KIS 로 독립 대조

`KIS_SUPPLY_MODE=shadow` 로 켜서 게시 없이 KRX 값과 날마다 비교한다. 불일치가 없으면 `backfill` 로 올려 KRX 종목별 조회가 공급자 오류로 멈춘 날의 대체 경로로 쓴다. `.env` 변경과 워커 재기동이 필요하다. 배율(`KIS_SUPPLY_KRW_MULTIPLIER`)은 `scripts/kis_supply_shadow.py` 로 다시 확인한 값만 넣는다.

### 3단계 — 비공식 Toss 폐기, 공식 Toss 로 실시간 시세 교체

- 수급 체인에서 Toss 비공식 백필을 제거한다. 한 달째 0행이고, 살아나도 근사값이라 정확값 체인에 설 자리가 없다.
- 모의투자 가격 동기화(`services/paper_trading_price_fetchers.py`)의 1순위를 공식 `/api/v1/prices`(한 번에 200종목)로 바꾼다. 지금은 매분 400 을 받고 Naver 로 넘어가 하루 약 2,760건의 경고가 쌓인다. **`[INFRA-129]`로 완료.** 서버 IP 는 이미 허용돼 있었고, 실제 응답으로 보유 12종목을 모두 받았다.
- 남은 것: `fetch_stock_price`(`engine/data_sources_stock_price.py`, `scripts/init_data.py`)와 `TossCollector`(종목 정보·재무·투자지표·수급)는 아직 비공식 API 를 부른다. 공식 API 에는 재무·투자지표가 없으므로 종가베팅 분석이 그 값을 어디서 받을지부터 정해야 한다.
- 알아 둘 차이: 공식 API 의 `lastPrice` 는 장 마감 뒤 시간외 체결을 반영한다. 12-02 17:17 대조에서 5종목 중 2종목이 Naver 값과 호가 한 단위 달랐다.

### 4단계 — 일별 시세 품질

대체 공급자가 채운 시세 행에 출처를 남기고, 거래정지 종목의 잘못된 종가처럼 KRX 값과 어긋나는 행을 다음 KRX 조회로 교정한다. KRX Open API 를 대조용으로 쓸지는 약관(비상업, 제3자 제공 금지)이 공개 서비스에 맞는지 확인한 뒤 정한다.

### 5단계 — 공급자 상태 가시화

진단 DB 의 공급자별 최근 성공 시각과 연속 실패 횟수를 자료 상태 화면에 표시하고, 연속 실패가 기준을 넘으면 관리자에게 알린다. 새 저장소 없이 기존 `update_events` 를 읽는다.

### 6단계 — 테스트 신호 복구

이 호스트에서 pytest 23건이 변경과 무관하게 실패한다(LLM·Codex 관련 테스트가 호스트 설정에 닿는 것으로 보임). 원인을 격리해 전체 통과를 완료 조건으로 쓸 수 있게 한다.

## 6. 경계

- 항상: 정확값 우선, 0 확정에 근거 남기기, 공급자 요청에 간격·상한·연속 실패 중단 두기, 키와 응답 본문을 기록하지 않기.
- 승인 뒤에만: `.env` 변경, 워커 재기동, 실제 KIS 호출, 운영 `data/` 쓰기, 정기 실행 시각 변경.
- 하지 않음: 수집 기준(90%) 낮추기, 비공식 API 의 클라이언트 검증 우회, 구현이 하나뿐인 공급자 인터페이스 도입.

## 7. 결정이 필요한 것

1. **분석·알림이 저녁으로 늦어지는 것을 받아들일지.** 대안은 17:00 에 미확정 자료로 먼저 분석하고 확정 뒤 갱신하는 것인데, 12-01 이전 방식(5일 값 74%)으로 돌아가는 셈이라 권하지 않는다.
2. **0단계 배포 시점.** develop 병합과 재기동이 필요하다. 진행 중인 정기 실행과 겹치지 않는 시각에 한다.
3. **2단계 KIS 활성화**(`.env` 변경과 재기동).
4. **3단계 Toss 공식 API 의 허용 IP 등록.**
5. **KRX Open API 를 공개 서비스에 써도 되는지**(약관 확인).

## 출처

- [Toss 증권 Open API 문서 색인](https://developers.tossinvest.com/llms.txt) · [OpenAPI 명세](https://openapi.tossinvest.com/openapi-docs/latest/openapi.json)
- [KRX Open API 서비스 목록](https://openapi.krx.co.kr/contents/OPP/INFO/service/OPPINFO004.cmd) · [이용 약관](https://openapi.krx.co.kr/contents/OPP/INFO/OPPINFO005.jsp)
- [키움 REST API 가이드](https://openapi.kiwoom.com/guide/apiguide) · [ka10059 정리(제3자)](https://algolab.co.kr/blog/kiwoom-rest-api-investor-ka10059-2026) · [ka10044 정리(제3자)](https://algolab.co.kr/blog/kiwoom-rest-api-daily-institution-trade-ka10044-2026) · [429 정리(제3자)](https://algolab.co.kr/blog/kiwoom-rest-api-429-rate-limit-2026)
- [KIS 공식 예제 저장소](https://github.com/koreainvestment/open-trading-api) · [KIS 수급 정리(제3자)](https://algolab.co.kr/blog/kis-api-investor-frgn-orgn-net-buy-2026)
