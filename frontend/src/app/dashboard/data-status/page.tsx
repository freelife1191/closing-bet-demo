'use client';

import { useEffect, useState, useCallback, useRef } from 'react';
import Modal from '@/app/components/Modal';
import { fetchAPI } from '@/lib/api';
import { useAdmin } from '@/hooks/useAdmin';
import Tooltip from '@/app/components/Tooltip';

// 진행 폴링이 이 횟수만큼 연속 실패하면 멈춘다([INFRA-103])
const POLL_FAILURE_LIMIT = 3;

// 이미 실행 중이면 /api/system/start-update 가 409 를 돌려준다(개별·전체 업데이트 공용)
const DUPLICATE_UPDATE_MODAL = {
  isOpen: true,
  type: 'default' as const,
  title: '업데이트 중복',
  content: '⚠️ 이미 다른 업데이트가 진행 중입니다. 잠시 후 다시 시도해주세요.',
  showCancel: false,
};

interface FileStatus {
  name: string;
  path: string;
  exists: boolean;
  lastModified: string;
  size: string;
  rowCount: number | null;
  dataDate?: string | null;
  dataTimestamp?: string | null;
  link: string;
  menu: string;
}

interface DataStatusResponse {
  files: FileStatus[];
  scheduler_status_error?: boolean;
  update_status: {
    isRunning: boolean;
    lastRun: string | null;
    progress: string;
  };
  closing_run?: {
    trade_date?: string | null;
    status?: 'running' | 'success' | 'failed' | 'interrupted';
    stage?: string | null;
    attempt?: number;
    finished_at?: string;
    failed_steps?: string[];
    supply_reason?: string;
    input_quality?: {
      expected_count: number;
      price_count: number;
      supply_count: number;
      supply_sources?: string[];
    };
  } | null;
}

const closingStatusLabels: Record<string, string> = {
  running: '진행 중', success: '완료', failed: '실패', interrupted: '중단',
};
const CLOSING_STAGE_LABELS: Record<string, string> = {
  prices: '가격 수집', supply: '수급 수집', quality: '입력 품질 검사',
  vcp: 'VCP 분석', jongga: '종가베팅 분석', notification: '알림', complete: '완료',
};

interface UpdateItem {
  name: string;
  status: 'pending' | 'running' | 'done' | 'error' | 'cancelled';
  reason?: string;
  coverage?: SupplyCoverage;
}

// 수급 항목은 당일·5거래일 수급과 KIS 상태를, 일별 주가(Daily Prices) 항목은 기존 기준일 유효 종가(priced)만 싣는다
interface SupplyCoverage {
  target_valid?: number;
  window_complete?: number;
  required: number;
  expected: number;
  priced?: number;
  kis_mode?: string;
  kis_reason?: string;
  kis_valid_rows?: number;
  krx_reason?: string;
  krx_valid_rows?: number;
  foreign_rows?: number;
  institution_rows?: number;
}

// KRX 종목별 조회 보강의 종료 사유(services/krx_ticker_supply.py)
const KRX_REASONS: Record<string, string> = {
  coverage_met: '기준 충족',
  candidate_exhausted: '후보 소진',
  request_limit: '실행당 요청 한도 도달',
  provider_errors: 'KRX 응답 없음 연속 발생',
  user_stop: '사용자 중단',
  not_trading_day: '거래일 아님',
};

function krxStatusText(coverage: SupplyCoverage): string | null {
  if (typeof coverage.institution_rows === 'number' && typeof coverage.foreign_rows === 'number') {
    return `KRX 당일 게시: 기관 ${formatCount(coverage.institution_rows)}행 / 외국인 ${formatCount(coverage.foreign_rows)}행`;
  }
  if (!coverage.krx_reason) return null;
  const rows = typeof coverage.krx_valid_rows === 'number' && coverage.krx_valid_rows > 0
    ? `, 보강 행 ${formatCount(coverage.krx_valid_rows)}` : '';
  return `KRX 종목별 보강: ${KRX_REASONS[coverage.krx_reason] ?? coverage.krx_reason}${rows}`;
}

const KIS_REASONS: Record<string, string> = {
  disabled: '비활성',
  configuration_required: '설정 부족',
  authorization_error: '인증 실패',
  rate_limited: '요청 제한',
  cooldown: '요청 제한 대기 중',
  request_limit: '실행당 요청 한도 도달',
  before_final_time: '당일 자료 확정 시각 전',
  no_valid_rows: '사용 가능한 행 없음',
  no_missing_rows: '보강할 결측 없음',
  candidates_exhausted: '후보 소진',
  coverage_met: '기준 충족',
  token_issuance_cooldown: '토큰 발급 대기 중',
  transport_error: '연결 오류',
  http_error: 'HTTP 오류',
  invalid_response: '응답 형식 오류',
  provider_error: '공급자 오류',
  deadline: '실행 시간 한도 도달',
  user_stop: '사용자 중단',
  not_trading_day: '거래일 아님',
  future_trade_date: '미래 기준일',
  collector_busy: '다른 수집 진행 중',
  collector_lock_error: '수집 잠금 오류',
};

function kisStatusText(coverage: SupplyCoverage): string | null {
  if (!coverage.kis_reason) return null;
  const reason = KIS_REASONS[coverage.kis_reason] ?? coverage.kis_reason;
  const mode = coverage.kis_mode === 'shadow' ? ' (비교 모드, 게시하지 않음)' : '';
  const rows = typeof coverage.kis_valid_rows === 'number' && coverage.kis_valid_rows > 0
    ? `, 검증 행 ${formatCount(coverage.kis_valid_rows)}` : '';
  return `KIS 보강: ${reason}${mode}${rows}`;
}

function formatCount(value?: number): string {
  return typeof value === 'number' ? value.toLocaleString('ko-KR') : '-';
}

// 실제로 막힌 조건. 예: 「당일 기준 충족, 5거래일 38종목 부족」 (Python supply_shortfall_text 와 같은 문구)
function supplyShortfallText(coverage: SupplyCoverage & { target_valid: number; window_complete: number }): string {
  return ([['당일', coverage.target_valid], ['5거래일', coverage.window_complete]] as const)
    .map(([label, count]) => (count >= coverage.required
      ? `${label} 기준 충족`
      : `${label} ${formatCount(coverage.required - count)}종목 부족`))
    .join(', ');
}

const UPDATE_REASONS: Record<string, string> = {
  prices_refresh_failed_existing_usable: '이번 가격 갱신은 실패했지만 같은 기준일의 기존 가격이 품질 기준을 충족합니다. 수급과 선정 기준까지 충족해야 후속 분석에 사용합니다.',
  prices_refresh_failed: '가격 갱신에 실패했고 같은 기준일의 기존 가격도 품질 기준에 미달하거나 확인할 수 없습니다.',
  prices_save_failed: '가격 파일 저장에 실패해 기존 파일을 유지했습니다.',
  prices_stopped: '사용자 요청으로 가격 갱신이 중단되었습니다.',
  prices_collection_failed: '가격 수집 중 오류가 발생했거나 기준일 가격이 없습니다.',
  supply_coverage_shortfall: '기준일 수급 또는 유효 종가 종목의 5거래일 수급이 수집 기준에 미달했습니다.',
  supply_source_pending: 'KRX 당일 수급이 아직 확정되지 않았거나 확정 여부를 확인하지 못했습니다. 확정된 뒤 다시 실행하세요. 장 마감 자동 분석은 30분 간격으로 다시 시도합니다.',
  supply_provider_cooldown: '공급자 요청 제한으로 보완 수집을 중단했고 기준일 또는 5거래일 수급이 부족합니다.',
  supply_provider_client_state: '공급자가 요청 클라이언트 상태를 거부해 보완 수집을 중단했습니다. 종목 자료 없음과 다른 공급자 측 거부입니다.',
  supply_provider_errors: '공급자 오류가 연속 발생해 보완 수집을 중단했습니다.',
  supply_universe_empty: '대상 종목 목록이 비어 있어 수급 기준을 판정할 수 없습니다. 종목 목록을 먼저 수집하세요.',
  supply_prices_missing: '기준일 유효 종가 종목이 부족해 5거래일 수급 기준을 충족할 수 없습니다. 일별 주가의 기준일 자료를 확인하세요.',
  supply_stopped: '사용자 요청으로 수급 수집이 중단되었습니다.',
  supply_collection_error: '수급 수집 또는 저장 중 오류가 발생했습니다.',
  supply_collection_failed: '기준일 유효 수급을 충분히 확보하지 못했거나 수급 수집 중 오류가 발생했습니다.',
  blocked_supply: '기관·외국인 수급 수집 실패로 실행하지 않았습니다.',
  blocked_prices: '일별 주가 수집 실패로 실행하지 않았습니다.',
  blocked_selection_quality: '유효 종가와 최근 5거래일 수급의 선정 기준을 충족하지 못했습니다.',
  blocked_vcp: 'VCP 시그널 단계가 완료되지 않아 실행하지 않았습니다.',
};

function isUpdateBlocked(item: UpdateItem): boolean {
  return item.status === 'error' && item.reason?.startsWith('blocked_') === true;
}

function UpdateOutcome({ item }: { item?: UpdateItem }) {
  if (!item) return null;
  const blocked = isUpdateBlocked(item);
  const succeeded = item.status === 'done';
  if (!succeeded && item.status !== 'error' && item.status !== 'cancelled') return null;
  const label = succeeded ? '업데이트 완료' : blocked ? '실행 보류' : item.status === 'cancelled' ? '업데이트 취소' : '업데이트 실패';
  const tone = succeeded ? 'text-emerald-400' : blocked || item.status === 'cancelled' ? 'text-amber-400' : 'text-red-400';
  const icon = succeeded ? 'fa-check' : blocked || item.status === 'cancelled' ? 'fa-pause' : 'fa-times';
  const reason = item.reason && UPDATE_REASONS[item.reason];

  return (
    <div className={`mb-4 text-sm ${tone}`}>
      <span><i aria-hidden="true" className={`fas ${icon} mr-1.5`} />{label}</span>
      {reason && <p className="mt-1 text-xs">{reason}</p>}
      {item.coverage && item.name === 'Daily Prices' && (
        <ul className="mt-1 text-xs">
          <li>기존 기준일 유효 종가 {formatCount(item.coverage.priced)}/{formatCount(item.coverage.expected)}</li>
          <li>기준 {formatCount(item.coverage.required)}</li>
        </ul>
      )}
      {item.coverage && item.name !== 'Daily Prices' && (
        <ul className="mt-1 text-xs">
          {typeof item.coverage.target_valid === 'number' && typeof item.coverage.window_complete === 'number'
            && typeof item.coverage.required === 'number' && (
            <li className="font-semibold">
              {supplyShortfallText({
                ...item.coverage,
                target_valid: item.coverage.target_valid,
                window_complete: item.coverage.window_complete,
              })}
            </li>
          )}
          <li>당일 수급 {formatCount(item.coverage.target_valid)}/{formatCount(item.coverage.expected)}</li>
          <li>유효 종가 5거래일 수급 {formatCount(item.coverage.window_complete)}/{formatCount(item.coverage.expected)}</li>
          {item.coverage.priced !== undefined && <li>유효 종가 종목 {formatCount(item.coverage.priced)}</li>}
          <li>기준 {formatCount(item.coverage.required)}</li>
          {krxStatusText(item.coverage) && <li>{krxStatusText(item.coverage)}</li>}
          {kisStatusText(item.coverage) && <li>{kisStatusText(item.coverage)}</li>}
        </ul>
      )}
    </div>
  );
}

interface UpdateStatusResponse {
  isRunning: boolean;
  startTime: string | null;
  currentItem: string | null;
  items: UpdateItem[];
  closing_run?: DataStatusResponse['closing_run'];
  scheduler_status_error?: boolean;
}

// getLastBusinessDay helper function
function getLastBusinessDay(): string {
  const today = new Date();
  let date = new Date(today);
  date.setDate(date.getDate() - 1);

  // 주말 건너뛰기
  while (date.getDay() === 0 || date.getDay() === 6) {
    date.setDate(date.getDate() - 1);
  }
  return date.toISOString().split('T')[0];
}

export default function DataStatusPage() {
  const fileDescriptions: Record<string, string> = {
    'Daily Prices': 'KOSPI, KOSDAQ 전 종목의 최근 60일간 일별 시세(OHLCV) 데이터입니다.',
    'Institutional Trend': '전 종목의 최근 30일간 외국인/기관 순매수 수급 동향 데이터입니다.',
    'VCP Signals': '가격 변동성 축소(VCP)와 수급 패턴을 분석하여 포착된 급등 예상 종목 리스트입니다.',
    'AI Analysis': 'VCP 시그널을 실제 AI 엔진으로 분석합니다. VCP Signals와 함께 실행하면 저장된 분석을 재사용합니다.',
    'AI Jongga V2': '실시간 Toss 증권 데이터, 뉴스, 재무제표를 Gemini가 심층 분석한 종가베팅 추천 종목입니다.',
    'Market Gate': 'KOSPI, KOSDAQ 지수 및 주요 섹터별 등락률을 포함한 시장 전체 현황 데이터입니다.' // 표시용만 유지, 수집 대상 X
  };

  const [data, setData] = useState<DataStatusResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [updating, setUpdating] = useState(false);
  const [updateItems, setUpdateItems] = useState<UpdateItem[]>([]);
  const [updateProgress, setUpdateProgress] = useState<string>('');
  const pollingRef = useRef<NodeJS.Timeout | null>(null);
  const pollInFlightRef = useRef(false);
  const pollFailuresRef = useRef(0);
  const pollPausedRef = useRef(false);
  const fileSnapshotRef = useRef<{ closingFinishedAt?: string } | null>(null);
  // 실행 중 끝난 단계 수. 늘어나면 그 단계가 쓴 파일의 기준일·행 수를 전체 완료 전에 다시 읽는다
  const finishedItemsRef = useRef(0);
  // 단계 완료 때의 조회가 전체 완료 뒤의 조회보다 늦게 도착하면 옛 파일 상태로 덮지 않게 한다
  const loadSeqRef = useRef(0);
  const latestClosingRef = useRef<{ value: DataStatusResponse['closing_run']; error?: boolean; version: number } | null>(null);
  // startPolling 과 전체 업데이트 클릭이 올린다. 이전 세션에 보낸 조회의 응답은 반영하지 않는다([INFRA-110])
  const pollSessionRef = useRef(0);

  // ADMIN 권한 체크
  const { isAdmin, isLoading: isAdminLoading } = useAdmin();

  // 날짜 선택 state (기본값: 오늘 - 실시간)
  const [targetDate, setTargetDate] = useState<string>('');
  const [useTodayMode, setUseTodayMode] = useState(true);

  // 데이터 로드 (전체)
  const loadData = useCallback(async () => {
    const closingVersion = latestClosingRef.current?.version ?? 0;
    const seq = ++loadSeqRef.current;
    // Safety Force Stop
    const timer = setTimeout(() => {
      setLoading(prev => prev ? false : prev);
    }, 10000);

    try {
      const data: DataStatusResponse = await fetchAPI('/api/system/data-status', { timeout: 30000 });
      if (seq !== loadSeqRef.current) return;
      fileSnapshotRef.current = { closingFinishedAt: data.closing_run?.finished_at };
      const latestClosing = latestClosingRef.current;
      setData(latestClosing && latestClosing.version !== closingVersion
        ? { ...data, closing_run: latestClosing.value, scheduler_status_error: latestClosing.error }
        : data);
    } catch (error) {
      console.error('Failed to load data status:', error);
    } finally {
      clearTimeout(timer);
    }
  }, []);

  // 업데이트 상태만 폴링 (가벼움)
  const pollUpdateStatus = useCallback(async () => {
    // 앞선 조회가 끝나지 않았으면 겹쳐 보내지 않는다([INFRA-103])
    if (pollInFlightRef.current) return;
    pollInFlightRef.current = true;
    const session = pollSessionRef.current;
    try {
      const status: UpdateStatusResponse = await fetchAPI('/api/system/update-status', { timeout: 30000 });
      if (session !== pollSessionRef.current) return;
      pollFailuresRef.current = 0;
      if ('closing_run' in status) {
        latestClosingRef.current = { value: status.closing_run, error: status.scheduler_status_error, version: (latestClosingRef.current?.version ?? 0) + 1 };
        setData(previous => previous ? { ...previous, closing_run: status.closing_run, scheduler_status_error: status.scheduler_status_error } : previous);
      }

      setUpdating(status.isRunning);

      if (status.isRunning) {
        if (status.items && status.items.length > 0) {
          setUpdateItems(status.items);
          const finished = status.items.filter(item => item.status === 'done' || item.status === 'error').length;
          if (finished !== finishedItemsRef.current) {
            finishedItemsRef.current = finished;
            if (finished > 0) void loadData();
          }
        }
        if (status.currentItem) {
          const currentItemText = String(status.currentItem);
          if (currentItemText.includes('스케쥴링')) {
            setUpdateProgress(currentItemText);
          } else {
            setUpdateProgress(`${currentItemText} 업데이트 중...`);
          }
        } else {
          setUpdateProgress('');
        }
      } else {
        finishedItemsRef.current = 0;
        setUpdateItems(status.items ?? []);
        setUpdateProgress('');
      }

      // 완료되면 폴링 중지 및 데이터 새로고침
      if (!status.isRunning && pollingRef.current) {
        clearInterval(pollingRef.current);
        pollingRef.current = null;

        setUpdatingItem(null);
        await loadData();
      } else if (!status.isRunning && status.closing_run?.finished_at && fileSnapshotRef.current &&
        fileSnapshotRef.current.closingFinishedAt !== status.closing_run.finished_at) {
        await loadData();
      } else if (status.isRunning && !pollingRef.current) {
        // 실행 중인데 폴링이 없으면 시작 (페이지 마운트 대응)
        startPolling();
      }

    } catch (error) {
      console.error('Failed to poll update status:', error);
      if (session !== pollSessionRef.current) return;
      // 연속 실패가 이어지면 폴링을 멈추고 알린다. 실행이 아직 돌고 있으면 재시작이 409 로 막히고 폴링이 다시 붙는다([INFRA-103])
      pollFailuresRef.current += 1;
      if (pollFailuresRef.current >= POLL_FAILURE_LIMIT && pollingRef.current) {
        clearInterval(pollingRef.current);
        pollingRef.current = null;
        pollPausedRef.current = true;
        setUpdating(false);
        setUpdateItems([]);
        setUpdateProgress('');
        setModal({
          isOpen: true,
          type: 'danger',
          title: '업데이트 오류',
          content: '진행 상황을 확인하지 못해 자동 확인을 멈췄습니다. 페이지를 새로고침하면 다시 확인합니다.',
          showCancel: false
        });
      }
    } finally {
      pollInFlightRef.current = false;
    }
  }, [loadData]);

  // 폴링 시작
  const startPolling = useCallback(() => {
    if (pollingRef.current) return;
    pollSessionRef.current += 1;
    pollFailuresRef.current = 0;
    pollPausedRef.current = false;
    pollingRef.current = setInterval(() => {
      if (document.visibilityState === 'visible') void pollUpdateStatus();
    }, 500);
  }, [pollUpdateStatus]);

  useEffect(() => {
    setLoading(true);
    loadData().finally(() => setLoading(false));

    // 페이지 로드 시 업데이트 상태 확인
    pollUpdateStatus();

    return () => {
      if (pollingRef.current) {
        clearInterval(pollingRef.current);
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []); // 마운트 시 한 번만 실행 (의존성 배열 비움)

  useEffect(() => {
    const check = () => {
      if (document.visibilityState === 'visible' && !pollingRef.current && !pollPausedRef.current) void pollUpdateStatus();
    };
    const interval = setInterval(check, 30000);
    document.addEventListener('visibilitychange', check);
    return () => {
      clearInterval(interval);
      document.removeEventListener('visibilitychange', check);
    };
    // 폴링 콜백은 기존 마운트 시점 계약을 따른다.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const [modal, setModal] = useState<{
    isOpen: boolean;
    type: 'default' | 'danger' | 'success';
    title: string;
    content: string;
    onConfirm?: () => void;
    showCancel?: boolean;
  }>({
    isOpen: false, // Start closed
    type: 'default',
    title: '',
    content: '',
    showCancel: false
  });

  const [updatingItem, setUpdatingItem] = useState<string | null>(null);

  // 페이지 로드 시 진행 중인 백그라운드 작업 확인
  useEffect(() => {
    const checkRunningStatus = async () => {
      try {
        const data: any = await fetchAPI('/api/kr/jongga-v2/status', { timeout: 30000 });

        // 백엔드에서 실행 중이면 스피너 복구 및 폴링 시작
        if (data.isRunning) {
          setUpdatingItem('AI Jongga V2');

          // 폴링 재개 로직
          const poll = async () => {
            let completed = false;
            while (!completed) {
              await new Promise(r => setTimeout(r, 2000));
              try {
                const statusData: any = await fetchAPI('/api/kr/jongga-v2/status', { timeout: 30000 });
                if (!statusData.isRunning) {
                  completed = true;
                  setUpdatingItem(null);
                  await loadData();
                }
              } catch (e) { console.error("Poll fail", e); completed = true; }
            }
          };
          poll();
        }

      } catch (e) {
        console.error("Failed to check running status:", e);
      }
    };

    checkRunningStatus();
  }, [loadData]);

  // VCP Status Check added to checkRunningStatus logic (merged for better readability if needed, but separate is fine)
  useEffect(() => {
    const checkVcpStatus = async () => {
      try {
        const status: any = await fetchAPI('/api/kr/signals/status', { timeout: 30000 });
        if (status.running) {
          setUpdatingItem('VCP Signals');

          // Poll VCP
          const poll = async () => {
            let running = true;
            while (running) {
              await new Promise(r => setTimeout(r, 2000));
              try {
                const newStatus: any = await fetchAPI('/api/kr/signals/status', { timeout: 30000 });
                if (!newStatus.running) {
                  running = false;
                  setUpdatingItem(null);
                  await loadData();
                }
              } catch (e) {
                console.error("Poll VCP fail", e);
                running = false;
              }
            }
          };
          poll();
        }
      } catch (e) {
        console.error("Failed to check VCP status:", e);
      }
    };

    // Only run if not already updating something
    if (!updatingItem) {
      checkVcpStatus();
    }
  }, []); // Run once on mount

  // 현재 선택된 날짜 (실시간 모드면 빈 문자열, 아니면 선택된 날짜)
  const updateItemsByName = new Map(updateItems.map(item => [item.name, item]));
  const failedItems = updateItems.filter(item => item.status === 'error' && !isUpdateBlocked(item));

  const getEffectiveTargetDate = () => {
    return useTodayMode ? null : targetDate;
  };

  // 개별 업데이트 로직 분리 (재사용 위해)
  const performUpdate = async (fileName: string, effectiveDate: string | null) => {
    // Single item update using global system (Unified Async Update)
    await fetchAPI('/api/system/start-update', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ items: [fileName], target_date: effectiveDate, force: true })
    });

    // Trigger polling immediately to catch the 'running' status
    startPolling();
  };

  // 시작 실패를 화면에 알린다(개별·전체 공용). 409 는 이미 도는 실행이 있다는 뜻이라
  // 다른 세션이 시작한 실행이어도 진행 상황이 보이도록 폴링을 시작한다
  const showStartUpdateError = (error: any, fallback: string) => {
    if (error.status === 409) {
      setModal(DUPLICATE_UPDATE_MODAL);
      startPolling();
      return;
    }
    setModal({
      isOpen: true,
      type: 'danger',
      title: '업데이트 오류',
      content: error.message || fallback,
      showCancel: false
    });
  };

  const handleUpdate = async (fileName: string) => {
    if (updatingItem) return;

    // ADMIN 권한 체크
    if (!isAdmin) {
      setModal({
        isOpen: true,
        type: 'danger',
        title: '권한 없음',
        content: '관리자만 데이터 업데이트를 수행할 수 있습니다.\n\n관리자 계정으로 로그인해 주세요.',
        showCancel: false
      });
      return;
    }

    setUpdatingItem(fileName);
    const effectiveDate = getEffectiveTargetDate();

    try {
      await performUpdate(fileName, effectiveDate);
    } catch (error) {
      console.error(`Update failed for ${fileName}:`, error);
      showStartUpdateError(error, '업데이트 시작 중 오류가 발생했습니다.');
    } finally {
      setUpdatingItem(null);
    }
  };

  const handleUpdateAll = async () => {
    if (updating) return;

    // ADMIN 권한 체크
    if (!isAdmin) {
      setModal({
        isOpen: true,
        type: 'danger',
        title: '권한 없음',
        content: '관리자만 데이터 업데이트를 수행할 수 있습니다.\n\n관리자 계정으로 로그인해 주세요.',
        showCancel: false
      });
      return;
    }

    const effectiveDate = getEffectiveTargetDate();
    const itemsToUpdate = ['Daily Prices', 'Institutional Trend', 'VCP Signals', 'AI Analysis', 'AI Jongga V2', 'Market Gate'];

    // 시작 응답을 기다리는 동안 도착하는 이전 조회도 버린다([INFRA-110])
    pollSessionRef.current += 1;
    setUpdating(true);
    setUpdateItems([]);

    try {
      // 순차적으로 업데이트 실행 (Backend Orchestration)
      await fetchAPI('/api/system/start-update', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ items: itemsToUpdate, target_date: effectiveDate, force: true })
      });

      setUpdateProgress('업데이트 시작 요청 완료...');
      // Polling start immediately
      startPolling();

    } catch (error: any) {
      console.error('Update All failed:', error);
      showStartUpdateError(error, '전체 업데이트 시작 중 오류가 발생했습니다.');
      setUpdating(false); // Only reset on error, otherwise let poll handle it
    }
  };


  const formatTimeAgo = (isoString: string) => {
    if (!isoString) return '-';
    const date = new Date(isoString);
    const now = new Date();
    const diffMs = now.getTime() - date.getTime();
    const diffMins = Math.floor(diffMs / 60000);
    const diffHours = Math.floor(diffMins / 60);
    const diffDays = Math.floor(diffHours / 24);

    if (diffDays > 0) return `${diffDays}일 전`;
    if (diffHours > 0) return `${diffHours}시간 ${diffMins % 60}분 전`;
    if (diffMins > 0) return `${diffMins}분 전`;
    if (diffMins > 0) return `${diffMins}분 전`;
    return '방금 전';
  };

  const handleStopUpdate = async () => {
    try {
      await fetchAPI('/api/system/stop-update', { method: 'POST' });
    } catch (e) {
      console.error("Failed to stop update:", e);
    }
  };

  const handleSendMessage = (fileName: string) => {
    if (fileName !== 'AI Jongga V2') return;

    const effectiveDate = getEffectiveTargetDate();
    const confirmMsg = effectiveDate
      ? `${effectiveDate} 기준 종가베팅 메시지를 발송하시겠습니까?`
      : '최신 종가베팅 메시지를 발송하시겠습니까?';

    setModal({
      isOpen: true,
      type: 'default',
      title: '메시지 발송 확인',
      content: confirmMsg,
      showCancel: true,
      onConfirm: () => performSendMessage(effectiveDate)
    });
  };

  const performSendMessage = async (date: string | null) => {
    setModal(prev => ({ ...prev, isOpen: false }));

    try {
      const resData: any = await fetchAPI('/api/kr/jongga-v2/message', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ target_date: date })
      });

      setModal({
        isOpen: true,
        type: 'success',
        title: '발송 성공',
        content: resData.message || '메시지 발송 성공',
        showCancel: false
      });

    } catch (e: any) {
      console.error("Failed to send message:", e);
      setModal({
        isOpen: true,
        type: 'danger',
        title: '발송 실패',
        content: `오류: ${e.message || e.data?.message || '알 수 없는 오류'}`,
        showCancel: false
      });
    }
  };

  const isItemRunning = (name: string) => {
    return (
      updatingItem === name ||
      updateItems.some(item => item.name === name && (item.status === 'running' || item.status === 'pending'))
    );
  };

  return (
    <div className="space-y-8">
      {/* Header */}
      <div className="flex items-center justify-between flex-wrap gap-4">
        <div>
          <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full border border-emerald-500/20 bg-emerald-500/5 text-xs text-emerald-400 font-medium mb-4">
            <span className="w-1.5 h-1.5 rounded-full bg-emerald-500 animate-pulse"></span>
            시스템 상태
          </div>
          <h2 className="text-2xl md:text-3xl font-bold tracking-tighter text-white leading-tight mb-2">
            데이터 상태
          </h2>
          <p className="text-gray-400 text-lg">데이터 파일 상태 및 업데이트 현황</p>
        </div>

        <div className="flex flex-col items-end gap-3">
          {/* Update Items Progress */}
          {(updating || !!updatingItem) && updateItems.length > 0 && (
            <div className="flex flex-wrap gap-2 justify-end">
              {updateItems.map((item) => (
                <div
                  key={item.name}
                  className={`flex items-center gap-1.5 px-2 py-1 rounded-lg text-[10px] font-medium border ${item.status === 'done' ? 'bg-emerald-500/10 text-emerald-400 border-emerald-500/20' :
                    item.status === 'running' ? 'bg-blue-500/10 text-blue-400 border-blue-500/20' :
                      isUpdateBlocked(item) ? 'bg-amber-500/10 text-amber-400 border-amber-500/20' :
                      item.status === 'error' ? 'bg-red-500/10 text-red-400 border-red-500/20' :
                        'bg-gray-500/10 text-gray-400 border-gray-500/20'
                    }`}
                >
                  {item.status === 'running' && <i className="fas fa-spinner animate-spin text-[8px]"></i>}
                  {item.status === 'done' && <i className="fas fa-check text-[8px]"></i>}
                  {item.status === 'error' && <i aria-hidden="true" className={`fas ${isUpdateBlocked(item) ? 'fa-pause' : 'fa-times'} text-[8px]`} />}
                  {item.status === 'pending' && <i className="fas fa-clock text-[8px]"></i>}
                  {item.name}
                </div>
              ))}
            </div>
          )}

          {(updateProgress || updatingItem) && (
            <div className="text-xs text-emerald-400 animate-pulse">
              <i className="fas fa-spinner animate-spin mr-2"></i>
              {updateProgress || `${updatingItem} 업데이트 중...`}
            </div>
          )}

          {/* Date Selector + Update Button */}
          <div className="flex items-center gap-3">
            {/* Date Mode Toggle */}
            <div className="flex items-center bg-[#1c1c1e] rounded-xl border border-white/10 overflow-hidden">
              <button
                onClick={() => setUseTodayMode(true)}
                className={`px-3 py-2 text-xs md:text-sm font-medium transition-all whitespace-nowrap ${useTodayMode
                  ? 'bg-emerald-500 text-white'
                  : 'text-gray-400 hover:text-white'
                  }`}
              >
                <i className="fas fa-clock mr-2"></i>
                실시간
              </button>
              <button
                onClick={() => {
                  setUseTodayMode(false);
                  if (!targetDate) setTargetDate(getLastBusinessDay());
                }}
                className={`px-3 py-2 text-xs md:text-sm font-medium transition-all whitespace-nowrap ${!useTodayMode
                  ? 'bg-purple-500 text-white'
                  : 'text-gray-400 hover:text-white'
                  }`}
              >
                <i className="fas fa-calendar-alt mr-2"></i>
                날짜 지정
              </button>
            </div>

            {/* Date Picker (only visible when not in today mode) */}
            {!useTodayMode && (
              <input
                type="date"
                aria-label="수집 기준 날짜"
                value={targetDate}
                onChange={(e) => setTargetDate(e.target.value)}
                className="px-4 py-2 bg-[#1c1c1e] border border-purple-500/30 rounded-xl text-white font-mono text-sm focus:outline-none focus:border-purple-500"
              />
            )}

            {/* ADMIN만 전체 업데이트 버튼 표시 */}
            {!isAdminLoading && isAdmin && (
              <button
                onClick={handleUpdateAll}
                disabled={updating || !!updatingItem}
                className="flex items-center gap-2 px-4 py-2 bg-emerald-500 hover:bg-emerald-600 disabled:bg-emerald-500/50 text-white text-xs md:text-sm font-bold rounded-xl transition-all shadow-lg hover:shadow-emerald-500/25 whitespace-nowrap"
              >
                <i className={`fas fa-sync-alt ${updating ? 'animate-spin' : ''}`}></i>
                {updating ? '업데이트 중...' : '전체 데이터 업데이트'}
              </button>
            )}
            {!isAdminLoading && !isAdmin && (
              <span className="text-xs text-amber-400 bg-amber-500/10 px-3 py-2 rounded-xl border border-amber-500/20">
                <i className="fas fa-lock mr-1.5"></i>
                관리자 전용
              </span>
            )}

            {/* `[INFRA-042]` 가 /api/system/stop-update 에 관리자 게이트를 세웠다.
                updating 은 :110 의 setUpdating(status.isRunning) 으로 모든 방문자에게
                세워지므로, isAdmin 을 함께 보지 않으면 비관리자에게 이 버튼이 보이고
                눌러도 403 만 돌아온다. 아래 catch 가 console.error 뿐이라 화면에는
                아무 반응도 없다. 진행 상황은 계속 보이고 중지 버튼만 사라진다. */}
            {updating && !isAdminLoading && isAdmin && (
              <button
                onClick={handleStopUpdate}
                className="flex items-center gap-2 px-5 py-2.5 bg-red-500 hover:bg-red-600 text-white font-bold rounded-xl transition-all shadow-lg hover:shadow-red-500/25"
              >
                <i className="fas fa-stop"></i>
                중지
              </button>
            )}
          </div>

          {/* Date indicator */}
          {!useTodayMode && targetDate && (
            <div className="text-xs text-purple-400">
              <i className="fas fa-calendar-check mr-1"></i>
              {targetDate} 기준 데이터 수집
            </div>
          )}
        </div>
      </div>

      {data && (
        <div className="rounded-xl border border-white/10 bg-white/5 p-4 text-sm text-gray-300">
          {data.scheduler_status_error
            ? <p role="status">장 마감 자동 분석 상태를 확인할 수 없습니다.</p>
            : <p>장 마감 자동 분석 · {closingStatusLabels[data.closing_run?.status || ''] || '실행 기록 없음'}</p>}
          {data.closing_run?.trade_date && <p>기준일 {data.closing_run.trade_date}</p>}
          {(data.closing_run?.attempt ?? 1) > 1 && <p>수집 실패 후 재시도 ({data.closing_run?.attempt}회차)</p>}
          {data.closing_run?.status === 'failed' && data.closing_run.supply_reason === 'supply_source_pending'
            && data.closing_run.trade_date === new Date().toLocaleDateString('sv-SE', { timeZone: 'Asia/Seoul' }) && (
            <p>KRX 당일 수급 확정 대기 중 · 30분 간격으로 자동 재시도</p>
          )}
          {data.closing_run?.stage && <p>단계 {CLOSING_STAGE_LABELS[data.closing_run.stage] || data.closing_run.stage}</p>}
          {!!data.closing_run?.failed_steps?.length && (
            <p>실패 단계 {data.closing_run.failed_steps.map(step => CLOSING_STAGE_LABELS[step] || step).join(', ')}</p>
          )}
          {!!data.closing_run?.input_quality?.supply_sources?.length && (
            <p>채택한 수급 출처 {data.closing_run.input_quality.supply_sources.join(', ')}</p>
          )}
          {data.closing_run?.input_quality && (
            <p>유효 종가 {data.closing_run.input_quality.price_count}/{data.closing_run.input_quality.expected_count}
              {' · '}5거래일 수급 충족 {data.closing_run.input_quality.supply_count}/{data.closing_run.input_quality.expected_count}</p>
          )}
        </div>
      )}

      {!updating && failedItems.length > 0 && (
        <p role="status" className="rounded-xl border border-red-500/25 bg-red-500/10 p-4 text-sm text-red-200">
          최근 수동 업데이트 실패 항목 {failedItems.map(item => item.name).join(', ')}
        </p>
      )}

      {/* Data Files Grid */}
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
        {loading ? (
          Array.from({ length: 6 }).map((_, i) => (
            <div key={i} className="p-6 rounded-2xl bg-[#1c1c1e] border border-white/10 animate-pulse">
              <div className="h-6 w-32 bg-white/10 rounded mb-4"></div>
              <div className="h-4 w-48 bg-white/10 rounded mb-2"></div>
              <div className="h-4 w-24 bg-white/10 rounded"></div>
            </div>
          ))
        ) : (
          data?.files.map((file) => (
            <div
              key={file.name}
              className="p-6 rounded-2xl bg-[#1c1c1e] border border-white/10 hover:border-emerald-500/30 transition-all group"
            >
              <div className="flex items-start justify-between mb-4">
                <div className="flex items-start gap-3 min-w-0 flex-1">
                  <div className="w-10 h-10 rounded-xl bg-emerald-500/10 flex items-center justify-center flex-shrink-0">
                    <i className="fas fa-file-alt text-emerald-400"></i>
                  </div>
                  <div className="min-w-0 flex-1">
                    <h3 className="text-lg font-bold text-white truncate">{file.name}</h3>
                    <p className="text-xs text-gray-500 mt-1 truncate">{file.path}</p>
                  </div>
                </div>
                <div className={`px-2 py-1 rounded text-[10px] font-bold ${file.exists
                  ? 'bg-emerald-500/10 text-emerald-400 border border-emerald-500/20'
                  : 'bg-red-500/10 text-red-400 border border-red-500/20'
                  }`}>
                  {file.exists ? '생성됨' : '미생성'}
                </div>
              </div>

              <UpdateOutcome item={updateItemsByName.get(file.name)} />
              <div className="space-y-3 mb-6">
                <div className="flex justify-between text-sm">
                  <span className="text-gray-500">크기</span>
                  <span className="text-gray-300 font-mono">{file.size}</span>
                </div>
                <div className="flex justify-between text-sm">
                  <span className="text-gray-500">행 수</span>
                  <span className="text-gray-300 font-mono">
                    {file.rowCount !== null ? `${file.rowCount.toLocaleString()} lines` : '-'}
                  </span>
                </div>
                <div className="flex justify-between text-sm">
                  <span className="text-gray-500">최근 수정</span>
                  <div className="text-right">
                    <div className="text-gray-300">{formatTimeAgo(file.lastModified)}</div>
                    <div className="text-[10px] text-gray-600">{file.lastModified || '-'}</div>
                  </div>
                </div>
                <div className="flex justify-between text-sm">
                  <span className="text-gray-500">데이터 기준일</span>
                  <div className="text-right">
                    <div className="text-gray-300">{file.dataDate || '-'}</div>
                    <div className="text-[10px] text-gray-600">{file.dataTimestamp || '-'}</div>
                  </div>
                </div>
              </div>

              <div className="flex items-center gap-2 pt-4 border-t border-white/5">
                {!isAdminLoading && isAdmin && (
                  <button
                    onClick={() => handleUpdate(file.name)}
                    disabled={updating || !!updatingItem}
                    className="flex-1 flex items-center justify-center gap-2 px-3 py-2 bg-[#2c2c2e] hover:bg-[#3c3c3e] disabled:opacity-50 text-xs text-gray-300 font-medium rounded-lg transition-colors"
                  >
                    <i className={`fas fa-sync-alt ${isItemRunning(file.name) ? 'animate-spin' : ''}`}></i>
                    {isItemRunning(file.name) ? '업데이트 중...' : '업데이트'}
                  </button>
                )}
                {file.name === 'AI Jongga V2' && isAdmin && (
                  <button
                    onClick={() => handleSendMessage(file.name)}
                    disabled={updating || !!updatingItem || !file.exists}
                    aria-label={`${file.name} 메시지 발송`}
                    className="flex-none w-10 h-9 flex items-center justify-center bg-blue-500/10 hover:bg-blue-500/20 text-blue-400 rounded-lg transition-colors disabled:opacity-30"
                    title="메시지 발송"
                  >
                    <i className="fas fa-paper-plane"></i>
                  </button>
                )}
              </div>

              <Tooltip content={fileDescriptions[file.name] || '데이터 설명이 없습니다.'} className="mt-3 w-full">
                <div className="w-full text-center text-[10px] text-gray-600 hover:text-gray-400 transition-colors cursor-help">
                  <i className="fas fa-info-circle mr-1"></i>
                  데이터 설명 보기
                </div>
              </Tooltip>
            </div>
          ))
        )}
      </div>

      {/* Modal */}
      <Modal
        isOpen={modal.isOpen}
        onClose={() => setModal({ ...modal, isOpen: false })}
        title={modal.title}
        type={modal.type}
        footer={
          /* Footer Content Construction */
          (modal.showCancel || modal.onConfirm) ? (
            <>
              {modal.showCancel && (
                <button
                  onClick={() => setModal({ ...modal, isOpen: false })}
                  className="px-4 py-2 text-sm text-gray-400 hover:text-white transition-colors rounded-lg hover:bg-white/5"
                >
                  취소
                </button>
              )}
              {modal.onConfirm && (
                <button
                  onClick={modal.onConfirm}
                  className="px-4 py-2 bg-emerald-500 hover:bg-emerald-600 text-white text-sm font-bold rounded-lg transition-colors shadow-lg hover:shadow-emerald-500/25"
                >
                  확인
                </button>
              )}
            </>
          ) : (
            <button
              onClick={() => setModal({ ...modal, isOpen: false })}
              className="px-4 py-2 bg-[#2c2c2e] hover:bg-[#3c3c3e] text-white text-sm font-bold rounded-lg transition-colors border border-white/5"
            >
              확인
            </button>
          )
        }
      >
        <div className="whitespace-pre-wrap">{modal.content}</div>
      </Modal>
    </div>
  );
}
