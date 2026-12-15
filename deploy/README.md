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

`kis_supply.reason` 으로 다음 상태를 구분한다(`[INFRA-124]`). 비활성은 `disabled`(subject `off`), 설정 부족은 `configuration_required`, 인증 실패는 `authorization_error`, 쿼터 제한은 `rate_limited`(이번 실행에서 429·한도 코드 수신)와 `cooldown`(앞 실행의 대기 시간이 남아 요청하지 않음)이며, 대기 종료 시각은 별도 이벤트 `kis_cooldown`에 남는다. 유효 자료 없음은 `no_valid_rows`이다. 보완 성공은 `valid_rows`가 1 이상인 `coverage_met` 또는 `candidates_exhausted`이며, `valid_rows`는 결측 후보에서 얻은 행만 센다(shadow 대조용 sample 행은 제외). 그 밖의 주요 사유로 `request_limit`(실행당 30요청, 토큰 발급 1건 포함), `deadline`, `before_final_time`, `token_issuance_cooldown`, `no_missing_rows`, `collector_busy`, `transport_error`, `http_error`, `invalid_response`, `provider_error`, `user_stop`이 있다. `kst_time`은 기록 시각(KST)이다. 수급 판정 전에 기준일 유효 종가가 기준 수보다 적으면 KIS와 Toss를 부르지 않으므로 그 실행에는 `kis_supply` 기록이 없고, `supply_coverage.priced`로 원인을 확인한다.

#### shadow 검증 절차

실제 KIS 호출은 별도 승인 뒤에만 진행한다. 첫 검증은 운영 `.env`를 바꾸거나 재기동하지 않고 격리 실행기 `scripts/kis_supply_shadow.py`로 한다(`[INFRA-125]`). 실행기는 토큰 발급 시각을 사본 디렉터리에 기록하므로 운영 수집의 60초 발급 대기를 공유하지 않는다. 운영이 `backfill`이면 운영 수집 시각과 겹치지 않게 실행한다.

- 인자 없이 실행하면 `data/`의 종목 목록·일별 주가·수급 CSV를 읽기만 해 기준일 결측 목록을 다시 계산한다. 유효 종가가 있고 과거 하루만 빠진 종목 수를 결측일별로 보여 준다. KIS를 부르지 않는다.
- `--call-kis`를 주면 세 CSV를 임시 디렉터리로 복사하고, 그 사본과 사본 쪽의 격리된 `update_diagnostics.db`로 KIS 조회 경로(`collect_kis_supply`, shadow 고정)만 실행한다. 전체 업데이트, Toss 백필, AI, 알림은 실행하지 않는다. 운영 `.env`는 읽기만 하고 키는 그 프로세스 환경에만 둔다. 실행 전후 원본 CSV의 해시가 다르면 오류로 끝난다. 출력과 진단 DB에는 키·토큰·응답 본문·금액이 없고 건수와 날짜만 있다.

```bash
venv/bin/python scripts/kis_supply_shadow.py --data-dir data
```

```bash
venv/bin/python scripts/kis_supply_shadow.py --data-dir data --call-kis --multiplier 1
```

출력의 `shadow.checks`와 각 `kis_attempt`로 다음을 판정한다.

1. **금액 필드**: 공식 예제(`koreainvestment/open-trading-api`의 `investor_trade_by_stock_daily`, `FHPTJ04160001`)는 `frgn_ntby_tr_pbmn`을 외국인 순매수 거래 대금, `frgn_reg_ntby_pbmn`을 외국인 등록 순매수 대금, `orgn_ntby_tr_pbmn`을 기관계 순매수 거래 대금으로 정의한다. 단위와 반올림 규칙은 예제에 없다(2026-12-01 확인). 단위는 대조로 확정했다: 2026-12-02 로컬 pykrx 대조(24종목, 11/25~12/01, 107행)에서 100만 원 이상 근거 95행이 모두 백만 원 반올림과 정확히 맞았고 다른 배율은 0건이었다. 운영 shadow 세 번도 같은 결과다. `KIS_SUPPLY_KRW_MULTIPLIER=1000000`이다.
2. **대조 표본**: `role=sample`은 pykrx 값이 있는 종목·거래일과의 대조다. 외국인·기관 각각 절댓값 100만 원 이상인 양수(`*_pos`)와 음수(`*_neg`), 절댓값 100만 원 미만인 작은 금액·0(`*_small`)이 들어가도록 종목을 고른다. `checks.sample_cases`의 여섯 값이 모두 1 이상이어야 한다. 유형을 다 덮은 뒤 남은 자리(최대 3종목)는 100만 원 이상 금액이 많은 종목으로 채운다.
3. **배율**: `unit_fit`은 설정 배율과 무관하게 배율 후보(1·1000·10000·1000000)마다 KIS 원값이 pykrx 금액의 반올림 또는 0 방향 절사로 설명되는 행 수다. 0과 작은 금액은 여러 배율에 동시에 맞으므로 `|pykrx| ≥ 100만 원`인 금액이 있는 행(`unit_evidence`)만 센다. `unit_near_fit`은 같은 근거 행에서 반올림·절사 값과 1단위 이내인 행 수로, 매수·매도를 따로 반올림한 뒤 뺀 값처럼 1단위 어긋난 행도 설명한다. 투자자 분류나 자료 시점이 달라 크게 어긋난 행은 어느 쪽에도 맞지 않는다. `unit_evidence`가 10 이상이고 한 배율만 `unit_near_fit`이 `unit_evidence`와 같을 때 `checks.unit`이 정해지며, 1단위 어긋난 건수는 `notes`에 남는다. 투자자별 `foreign_fit`·`inst_fit`은 설정 배율에서 정확히 맞은 건수다.
   - **외국인 분류**: pykrx `외국인`은 기타외국인을 뺀 값이므로 외국인 금액은 등록 외국인 금액(`frgn_reg_ntby_pbmn`)을 저장한다. 같은 로컬 대조에서 등록 외국인 금액은 107/107행 맞았고, 외국인 합계(`frgn_ntby_tr_pbmn`)는 기타외국인이 거래한 날에 어긋나 59/107행만 맞았다. 기관 금액은 107/107행 맞았다. 기관은 모두 맞고 외국인만 어긋나면 `pending`에 배율 미확정이 아니라 외국인 금액 불일치로 남는다.
4. **부호**: `sign_mismatch`, `foreign_sign_mismatch`, `inst_sign_mismatch`가 0이어야 한다.
5. **0 처리**: `real_zero_kis_zero`는 pykrx 실제 0인 투자자 금액 중 KIS도 0인 건수다(배율과 무관). 모두 일치해야 한다. `rounded_zero`는 KIS가 0을 줬지만 같은 날 pykrx가 0이 아닌 표본 행으로, 단위 미만 금액이 감춰진 경우다. 비교할 pykrx가 없는 결측 후보의 KIS 0은 `rounded_zero`가 아니라 `unverified_zero`로 센다. `unverified_zero`는 설정 배율이 1이 아닐 때만 생기므로, 배율 1로 실행한 shadow에서는 `zero_amount_rows`(배율과 무관하게 금액 하나라도 0인 행)와 `checks.recovered_without_zero`(배율이 1이 아니어도 복구로 남는 후보 수)를 본다. 배율이 1이 아니면 KIS 금액 0은 그 투자자의 매수·매도 거래량(`frgn_shnu_vol`·`frgn_seln_vol`, `orgn_shnu_vol`·`orgn_seln_vol`, 주 단위 정수로 반올림되지 않음)이 모두 0일 때만 실제 0으로 확정한다. 거래량이 있으면 단위 미만 금액이므로 `[INFRA-132]`부터 순매수 수량×종가(`frgn_reg_ntby_qty`·`orgn_ntby_qty` × `stck_clpr`)로 추정해 `kis_rounded`로 저장한다. 추정값이 배율 이상이거나 수량·종가·거래량을 읽지 못하면 backfill에서도 저장하지 않고 5거래일 커버리지에 세지 않는다. 그 날짜는 결측으로 남는다. 추정을 버리면 KRX 없이 KIS만으로 채우는 날에 당일 기준을 채우지 못한다(2026-12-02 사본 실측: 추정 전 1,506/1,797, 추정 후 1,797/1,797). 같은 날 KRX 확정값 대조에서 수량이 같은 374건의 추정 오차 중앙값은 810원이었다. 거래량 0 규칙은 shadow에서 검증한다. 안전 조건은 `zero_volume_conflict`(거래량 0인데 pykrx 금액이 0이 아닌 건수)가 0인 것이고, `real_zero_volume_zero`(pykrx 실제 0 중 KIS 거래량도 0인 건수)가 3건 이상이어야 한다. 거래가 있었는데 순매수 수량이 0인 날은 추정값 0으로 저장된다(근사 표시). 로컬 대조에서 pykrx 실제 0 33건 중 30건이 거래량 0이었고 충돌은 0건이었다. pykrx 목록에서 빠진 종목·거래일 12건은 모두 KIS 기관 거래량이 0이었다. 운영의 5거래일 결측은 그날 기관 거래가 없어 pykrx 순매수 목록에서 빠진 경우로 보인다. 후보 쪽에서는 `zero_volume_confirmed`가 거래량으로 확정된 0 행 수, `estimated_small`이 수량×종가로 추정한 행 수다. 기존에 저장된 검증된 0은 요청 대상이 아니므로 그대로 보존된다. 배율이 1이 아닌 값과 추정값은 `source=kis_rounded`로 저장되고 선정 리포트의 `approximate`가 참이 되며, KRX가 열리면 다음 실행이 그 날짜를 다시 받는다. 배율이 1일 때만 `kis_exact`다.
6. **과거 결측일**: `role=candidate`마다 `base_date`(요청 기준일), `wanted_dates`(실제 필요한 날짜), `missing_dates`(복구하지 못한 날짜), `earliest_date`·`latest_date`·`returned_dates`(연속조회를 포함해 응답이 닿은 범위), `returned_wanted`, `unverified_zero`, `requests`, `outcome`을 남긴다. 실행기는 과거 날짜가 빠진 후보 중 그 날짜가 응답에 포함된 수(`past_date_returned`)와 실제로 복구된 수(`past_date_recovered`)를 나눠 보고한다. `outcome`은 다음과 같다.
   - `recovered`: 필요한 날짜를 모두 두 투자자 금액이 유효한 값으로 확보했다.
   - `not_returned`: 연속조회가 끝났는데 필요한 날짜가 응답에 없다. 다른 날짜만 돌아온 경우도 여기에 들어가며 복구로 세지 않는다.
   - `page_limit`: 종목당 2쪽 안에 필요한 날짜에 닿지 못했고 쪽이 더 남았다. 미확인이다.
   - `unconfirmed`: 요청 한도·마감 시간 등으로 그 종목 조회가 중간에 끊겼다. 미확인이다.
   - `unusable_amounts`: 필요한 날짜는 돌아왔지만 금액이 무효이거나 확인할 수 없는 0이다.
7. **표본 교체**: 실행기는 실행마다 새 임시 디렉터리를 쓰므로 시도 이력이 없어 같은 표본·후보를 다시 고른다. 다른 표본으로 근거를 늘리려면 앞 실행의 `work_dir`을 `--work-dir`로 넘긴다. CSV 사본은 새로 복사되고 진단 DB의 시도 이력은 이어진다.
8. **당일 자료 확정 시각**: 같은 거래일을 다른 시각에 다시 실행해 `kis_supply.kst_time`별 결과를 비교하고, 값이 확정되는 가장 이른 시각을 `KIS_SUPPLY_FINAL_AFTER_KST`로 정한다. 한 번의 실행으로는 판정할 수 없으므로 실행기는 항상 `backfill_ready: false`와 남은 확인 항목(`pending`)을 출력한다.

배율, 0 처리, 필요한 과거 거래일 반환, 당일 확정 시각이 모두 확인된 뒤에만 `backfill`로 바꾼다. 하나라도 부족하면 운영 모드는 `off`로 유지하고 `pending`에 적힌 표본을 더 확인한다. 예를 들어 `unit_evidence`가 10 미만이면 다른 거래일·종목으로 다시 실행하고, 과거 결측 후보가 모두 `page_limit`·`unconfirmed`이면 요청 한도 안에서 후보를 바꿔 다시 실행한다. 실행당 30요청이므로 부족 종목이 많으면 여러 실행에 걸쳐 결측 행만 누적되며, 두 기준(당일 수급과 유효 종가 5거래일 수급 90%)을 넘어야 후속 분석이 시작된다.

#### 후보 순서와 5거래일 부족 복구(`[INFRA-125]`)

KIS와 Toss는 `services/selection_input_quality.py`의 `supply_candidate_order`로 같은 순서를 쓴다. 기준일(당일) 수급과 유효 종가 종목의 5거래일 완전 수급 중 기준(90%)에 못 미친 쪽만 줄일 대상으로 본다.

- 당일 기준을 이미 넘었으면 유효 종가가 있는 종목만 요청하고, 빠진 거래일이 적은 종목부터 부른다. 유효 종가가 없는 종목은 어느 기준도 늘리지 못하므로 부르지 않는다.
- 당일 기준도 미달이면 유효 종가가 있고 당일 행이 빠진 종목(두 부족분을 함께 줄임)을 먼저 부른다.
- 같은 부족분을 줄이는 종목 중에서는 아직 시도하지 않은 종목을 빠진 거래일 수보다 먼저 본다. 이미 시도했는데 남은 종목(확정할 수 있는 값을 주지 않은 종목)은 시도하지 않은 종목이 다 끝난 뒤 오래전에 시도한 순서로 다시 부른다. 그래서 복구할 수 없는 하루 결측 종목이 매 실행 한도를 차지하지 않는다.
- 사용자가 중단해도 그때까지 받은 검증 행은 저장한다.
- 실행당 요청 한도(KIS 30, Toss 종목 한도), 요청 간격, 쿨다운, 수집 잠금, 사용자 중단은 그대로다. 한 실행에 부족분 전체를 채운다고 가정하지 않는다. 확보한 행은 기존 잠금 병합으로 누적되고, 5거래일이 채워진 종목은 다음 실행의 후보에서 빠진다.
- 과거 결측을 당일 값으로 대체하거나 0으로 채우지 않는다. 기존 정상 행과 `source`는 덮어쓰지 않는다.
- 근사 출처(`toss`, `kis_rounded`)가 든 창 안 날짜는 다음 실행에서 pykrx로 다시 받는다(`[INFRA-126]`). pykrx가 그 종목을 주면 정확값(`pykrx`)으로 바뀌고, 주지 않으면 근사 행이 그대로 남아 선정 리포트의 `approximate`가 참으로 유지된다. 비용은 날짜당 pykrx 2회다.

설정 부족(`configuration_required`)은 `missing`에 빠진 변수 이름만 남긴다. 화면과 VCP 실패 문구는 `당일 기준 충족, 5거래일 38종목 부족`처럼 실제로 막힌 조건을 공급자 중단 사유와 함께 표시한다.

#### 운영 적용 절차와 확인 지표

실제 KIS 호출, `.env` 변경, 재기동은 각각 별도 승인 뒤 진행한다. 장 중에는 진행하지 않는다.

1. 코드 배포 후 백엔드와 Next를 재기동한다. `KIS_SUPPLY_MODE`는 바꾸지 않는다(기본 `off`). 다음 수동 업데이트에서 `kis_supply` 기록이 `subject=off`, `reason=disabled`로 남는지 확인한다.
2. 위 shadow 검증 절차를 진행한다. 특히 실제 결측 후보(`role=candidate`)의 `outcome`과 `missing_dates`로 과거 결측일을 확보할 수 있는지 본다.
3. 단위·부호·실제 0·게시 시각이 확인되면 `backfill`로 바꾸고 재기동한다.
4. 장 마감 뒤 Institutional Trend를 실행하고, 같은 `run_id`에서 다음을 확인한다.
   - `supply_coverage`(`pykrx_merged`)와 `toss_backfill`의 `target_valid`, `window_complete`, `required`, `priced`
   - `kis_supply.reason`, `requests`, `valid_rows`. 한도로 끝났다면 `request_limit`이다
   - `kis_attempt`의 종목 순서. 당일 기준이 충족된 상태라면 과거 하루 결측 종목이 먼저 나와야 한다
5. `window_complete`가 `required`에 못 미치면 같은 거래일에 다시 실행해 값이 늘어나는지 본다. 쿨다운이 기록됐다면 `retry_at_epoch` 뒤에 실행한다.
6. 운영 복구 완료는 실제 자료로 `window_complete >= required`이고 `target_valid >= required`가 된 실행에서만 판단한다. 그 뒤에 후속 분석(VCP·종가베팅)이 시작되는지 확인한다.

```bash
sqlite3 -readonly data/update_diagnostics.db \
  "SELECT kind, subject, details FROM update_events WHERE run_id = '<run_id>' AND kind IN ('supply_coverage','kis_supply','kis_attempt','toss_backfill') ORDER BY id;"
```

#### Toss 수급 경로의 한계

현재 Toss 보강은 `wts-info-api.tossinvest.com/api/v1/stock-infos/trade/trend/trading-trend`를 쓴다. 이 호스트와 경로는 토스증권 공식 Open API 문서에 없다(2026-12-01 확인). 공식 문서의 투자자 동향은 `openapi.tossinvest.com`의 `GET /api/v1/stocks/{symbol}/investor-trading`이다. 이 경로는 OAuth 2.0 클라이언트 자격 증명과 허용 IP 등록이 필요하고, 거래량만 제공하며 금액은 제공하지 않는다. 운영에서 관측한 400 `invalid-client-state`도 공식 오류 코드 목록에 없다. 요청 형식이나 인증 방식을 바꿀 근거가 없으므로 코드는 바꾸지 않았다. 이 400은 `client_state_rejected`로 분류하며, 세 건이 연속되면 `supply_provider_client_state` 사유로 중단한다. 공식 경로로 옮기려면 자격 증명 발급, 약관상 사용 범위 검토, 별도 승인이 필요하다.

#### 가격 갱신 실패와 기존 기준일 가격(`[INFRA-127]`)

수동 업데이트의 Daily Prices 단계가 실패하면 실패 종류와 현재 요청 기준일의 기존 가격을 함께 판정한다. 갱신은 계속 실패(`error`)로 기록한다.

- `prices_refresh_failed_existing_usable`: 공급자 측 실패(yfinance 기준일 부족·시간 초과·빈 응답·오류)이고, 저장된 `daily_prices.csv`의 같은 기준일 유효 종가 종목이 선정 기준(대상의 90%, 올림)을 넘는다. 이때만 Institutional Trend가 실패하지 않았고(선택하지 않은 경우 포함) 선정 품질 검사(유효 종가·5거래일 수급)를 거쳐 후속 선정이 기존 가격을 쓴다. 수급이 실패하면 `blocked_supply`로 막힌다.
- `prices_refresh_failed`: 기존 가격도 기준에 미달하거나, 기준일을 확인하지 못했거나, 거래소 기준일과 선정 기준일이 다르다. 후속 단계는 `blocked_prices`다.
- `prices_save_failed`, `prices_stopped`: 저장 실패와 사용자 중단은 기존 가격이 충분해도 같은 경로로 넘기지 않는다.

진단 `daily_prices`(subject `refresh`)는 같은 `run_id`에 `force`, `trade_date`, `pykrx_fallback`(`pykrx_unavailable`·`pykrx_target_missing`·`pykrx_no_rows`·`pykrx_exception`), `pykrx_error_type`, `pykrx_target_valid`, `kis_reason`·`kis_target_valid`(KIS 일봉을 실제로 요청했을 때만), `yfinance_processed`, `yfinance_target_valid`, `yfinance_expected`, `failure`(`provider_shortfall`·`provider_timeout`·`provider_empty`·`provider_error`·`universe_missing`·`save_failed`·`stopped`·`setup_error`·`target_date_missing`), `error_type`(예외 클래스 이름만), `reason`, `expected_trade_date`, `selection_trade_date`, `existing_priced`·`existing_required`·`existing_expected`를 남긴다. 실시간 모드는 두 기준일 모두 16:00 KST 전이면 직전 거래일이 되어 서로 같다. 날짜를 오늘로 직접 지정하고 16:00 KST 전에 실행하면 거래소 기준일(직전 거래일)과 선정 기준일(오늘)이 달라 기존 가격 경로로 넘어가지 않는다(보수적 판정). 수집이 성공을 알렸는데 기준일 가격이 파일에 없으면 `failure`가 `target_date_missing`이고 같은 판정을 거친다. 강제 갱신에서 pykrx가 기준일만 주지 않으면 파일에 옛 기준일 행이 있어도 기준일만 대체 공급자로 다시 받는다. 2026-12-02 03:23 실행 당시에는 강제 갱신도 파일에 이미 있는 과거 평일을 pykrx에 묻지 않았다. 받은 자료가 없으니 yfinance로 넘어갔고, yfinance가 기준을 넘기면 구간 전체의 pykrx 값을 덮어쓸 수 있었다. 격리 재현에서 이 분기를 확인했지만, 운영 로그는 이 기록이 생기기 전이라 그 실행이 이 분기를 탔는지는 직접 확정하지 못했다. 이제 강제 갱신은 구간의 저장된 과거 거래일도 pykrx로 다시 받는다(구간 평일당 1회). 다시 받은 응답에서 종가가 0이거나 결측인 행은 저장된 유효 종가를 덮지 않으며, 그 수는 경고 로그에 남고, 갱신이 실패한 실행이면 진단의 `kept_existing_valid_rows`에도 남는다. pykrx가 빈 응답이나 오류를 줄 때만 대체 공급자로 넘어간다. `[INFRA-132]`부터 대체 순서는 KIS 일봉 → yfinance다. KIS 일봉은 KRX 일별 시세와 같은 값이라 구간의 저장 행을 바꾸고, 기준일 종목이 기준(90%)에 못 미치면 저장하지 않는다. yfinance는 지난 거래일의 저장 행을 덮지 않고 당일 행과 빠진 행만 채우며, 거래량 0 인데 직전 종가와 다른 행은 버린다. yfinance가 기준일 일부 종목만 주면 기존 파일을 바꾸지 않는다. 일반(비강제) 실행도 `[INFRA-132]`부터 저장된 마지막 거래일부터 다시 받는다.

수급 실패 상태의 `coverage`에는 `kis_mode`, `kis_reason`, `kis_valid_rows`가 함께 실린다. 화면은 「KIS 보강: 비활성」과 Toss 중단 사유, 「당일 기준 충족, 5거래일 38종목 부족」을 나눠 표시한다. 스케줄러의 장 마감 체인과 VCP 단독 실행은 이 판정을 쓰지 않으며, 종전처럼 가격 수집이 실패하면 멈춘다.

## 외부 접속 경로 (Cloudflare Tunnel)

2026-12-03 부터 `close.highvalue.kr`(와 같은 호스트의 `n8n`·`code`)는 Cloudflare Tunnel 로 들어온다.
브라우저 → Cloudflare → 터널(`cloudflared` 시스템 서비스, 설정 `/etc/cloudflared/config.yml`) → Caddy
(`https://localhost:443`) → Next(3500)·Flask(5501) 순이다. Caddy 의 보안 헤더·압축·접근 로그는 그대로다.

전환 이유: 공유기 포트 포워딩 경로에서 서버의 응답 패킷이 간헐적으로 사라져(Cloudflare 가 같은 연결 요청을 1초
간격으로 최대 4회 재전송) 공개 주소 요청의 약 3분의 1이 2~30초 지연되거나 실패했고, 화면이 로딩에 멈췄다.
서버 안에서는 모든 응답이 0.2초 안이었다. 터널은 서버가 바깥으로 연결을 열어 두므로 이 경로를 쓰지 않는다.
전환 뒤 30회 측정에서 지연·실패 0건(최장 0.41초).

- 접속이 느리거나 끊기면 먼저 `systemctl status cloudflared` 와 `sudo journalctl -u cloudflared` 를 본다.
- Caddy 의 인증서 자동 갱신은 외부 검증 요청이 더는 Caddy 로 오지 않아 실패할 수 있다. 터널은 loopback 에서
  인증서 검증을 하지 않으므로(`noTLSVerify`) 접속에는 영향이 없다.
- 되돌리는 방법과 원래 원본 IP 는 운영 서버의 `~/.cloudflared/rollback-origin-ip.txt`(0600)에 있다.
- `cloudflared` 의 apt 저장소(`/etc/apt/sources.list.d/cloudflared.list.disabled`)는 OS 업그레이드 때 꺼져
  `apt upgrade` 로 올라가지 않는다. GitHub 릴리스의 `cloudflared-linux-amd64.deb` 를 받아 릴리스에 적힌 SHA256 을
  대조한 뒤 `sudo dpkg -i` 하고 `sudo systemctl restart cloudflared` 한다. 2026-12-15 에 2026.3.0 → 2026.12.0
  으로 올렸고 이전 바이너리는 `/usr/local/lib/cloudflared-2026.3.0.bak` 에 있다.
- 2026-12-15 기준 `n8n.highvalue.kr` 의 DNS 기록은 없다. 설정 파일의 n8n 항목은 남아 있지만 요청이 오지 않는다.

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
