import { act, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';

import DataStatusPage from './page';

const api = vi.hoisted(() => ({ fetchAPI: vi.fn() }));
vi.mock('@/lib/api', () => ({ fetchAPI: api.fetchAPI }));
vi.mock('@/hooks/useAdmin', () => ({ useAdmin: () => ({ isAdmin: false, isLoading: false }) }));

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
});

it('열린 화면에서 장 마감 상태가 바뀌면 갱신하고 숨긴 탭에서는 조회를 멈춘다', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let visibility = 'visible';
  vi.spyOn(document, 'visibilityState', 'get').mockImplementation(() => visibility as DocumentVisibilityState);
  let stage = 'prices';
  api.fetchAPI.mockImplementation(async (path: string) => {
    if (path === '/api/system/data-status') return {
      files: [], update_status: { isRunning: false },
      closing_run: { trade_date: '2026-11-30', status: 'success', stage: 'complete' },
    };
    if (path === '/api/system/update-status') return {
      isRunning: false, items: [], closing_run: { trade_date: '2026-12-01', status: 'running', stage },
    };
    return {};
  });
  render(<DataStatusPage />);
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  stage = 'vcp';
  await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
  expect(screen.getByText('단계 VCP 분석')).toBeInTheDocument();
  const count = api.fetchAPI.mock.calls.filter(([path]) => path === '/api/system/update-status').length;
  visibility = 'hidden';
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
  expect(api.fetchAPI.mock.calls.filter(([path]) => path === '/api/system/update-status')).toHaveLength(count);
  visibility = 'visible';
  stage = 'jongga';
  await act(async () => { document.dispatchEvent(new Event('visibilitychange')); });
  expect(screen.getByText('단계 종가베팅 분석')).toBeInTheDocument();
});

it('전체 데이터 조회가 늦게 끝나도 이후에 확인한 장 마감 단계를 유지한다', async () => {
  let resolveData: (value: unknown) => void = () => {};
  const pending = new Promise(resolve => { resolveData = resolve; });
  api.fetchAPI.mockImplementation(async (path: string) => {
    if (path === '/api/system/data-status') return pending;
    if (path === '/api/system/update-status') return {
      isRunning: false, items: [], closing_run: { trade_date: '2026-12-01', status: 'running', stage: 'vcp' },
    };
    return {};
  });
  render(<DataStatusPage />);
  await act(async () => { await Promise.resolve(); });
  await act(async () => {
    resolveData({ files: [], update_status: { isRunning: false }, closing_run: { trade_date: '2026-11-30', status: 'success', stage: 'complete' } });
    await pending;
  });
  expect(screen.getByText('단계 VCP 분석')).toBeInTheDocument();
  expect(screen.getByText('기준일 2026-12-01')).toBeInTheDocument();
});

it('진행 조회가 세 번 실패하면 유휴 폴링이 진행 폴링을 다시 시작하지 않는다', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  let calls = 0;
  api.fetchAPI.mockImplementation(async (path: string) => {
    if (path === '/api/system/data-status') return { files: [], update_status: { isRunning: false } };
    if (path === '/api/system/update-status') {
      calls += 1;
      if (calls <= 1 || calls > 4) return { isRunning: true, items: [], currentItem: 'Daily Prices' };
      throw new Error('상태 조회 실패');
    }
    return {};
  });
  render(<DataStatusPage />);
  await act(async () => { await vi.advanceTimersByTimeAsync(2000); });
  expect(screen.getByText('업데이트 오류')).toBeInTheDocument();
  expect(calls).toBe(4);
  await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
  expect(calls).toBe(4);
});

it('스케줄러 상태를 읽지 못하면 오류를 알리고 데이터 파일은 표시한다', async () => {
  api.fetchAPI.mockImplementation(async (path: string) => {
    if (path === '/api/system/data-status') return {
      files: [{ name: 'Daily Prices', path: 'data/daily_prices.csv', exists: true, size: '1 KB', rowCount: 1 }],
      update_status: { isRunning: false }, scheduler_status_error: true, closing_run: null,
    };
    if (path === '/api/system/update-status') return { isRunning: false, items: [], scheduler_status_error: true, closing_run: null };
    return {};
  });
  render(<DataStatusPage />);
  expect(await screen.findByText('장 마감 자동 분석 상태를 확인할 수 없습니다.')).toBeInTheDocument();
  expect(screen.getByText('Daily Prices')).toBeInTheDocument();
});

it('유휴 폴링 사이에 정기 작업이 끝나면 파일 정보를 한 번만 갱신한다', async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
  api.fetchAPI.mockClear();
  let day = '2026-11-30';
  api.fetchAPI.mockImplementation(async (path: string) => {
    const closing_run = { trade_date: day, status: 'success', finished_at: day + 'T17:00:21+09:00' };
    if (path === '/api/system/data-status') return {
      files: [{ name: 'Daily Prices', path: 'data/daily_prices.csv', exists: true, dataDate: day, rowCount: 1, lastModified: day }],
      update_status: { isRunning: false }, closing_run,
    };
    return { isRunning: false, items: [], closing_run };
  });

  render(<DataStatusPage />);
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  day = '2026-12-01';
  await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
  expect(screen.queryAllByText('2026-11-30', { exact: true })).toHaveLength(0);
  expect(screen.getAllByText('2026-12-01', { exact: true })).toHaveLength(2);
  await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
  expect(api.fetchAPI.mock.calls.filter(([path]) => path === '/api/system/data-status')).toHaveLength(2);
});

it('진행 중인 작업이 끝나면 다음 상태 조회에서 바로 파일 정보를 갱신한다', async () => {
  vi.useFakeTimers();
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('visible');
  api.fetchAPI.mockClear();
  let running = true;
  api.fetchAPI.mockImplementation(async (path: string) => path === '/api/system/data-status'
    ? { files: [], update_status: { isRunning: running } }
    : { isRunning: running, items: [] });

  render(<DataStatusPage />);
  await act(async () => { await vi.advanceTimersByTimeAsync(0); });
  running = false;
  await act(async () => { await vi.advanceTimersByTimeAsync(500); });
  expect(api.fetchAPI.mock.calls.filter(([path]) => path === '/api/system/data-status')).toHaveLength(2);
});

it('최근 수동 실행의 성공, 직접 실패, 보류를 카드에 각각 표시한다', async () => {
  const names = ['Daily Prices', 'Institutional Trend', 'VCP Signals'];
  api.fetchAPI.mockImplementation(async (path: string) => path === '/api/system/data-status'
    ? { files: names.map(name => ({ name, path: name, exists: true, size: '1 KB', rowCount: 1 })),
        update_status: { isRunning: false } }
    : { isRunning: false, items: [
      { name: names[0], status: 'done' },
      { name: names[1], status: 'error', reason: 'supply_provider_errors',
        coverage: { target_valid: 1706, window_complete: 1664, required: 1797, expected: 1996, priced: 1990 } },
      { name: names[2], status: 'error', reason: 'blocked_supply' },
    ] });

  render(<DataStatusPage />);
  const done = await screen.findByText('업데이트 완료');
  expect(done.querySelector('.fa-check')).not.toBeNull();
  expect(done.closest('.text-emerald-400')).not.toBeNull();
  expect(screen.getByText('업데이트 실패')).toBeInTheDocument();
  expect(screen.getByText('공급자 오류가 연속 발생해 보완 수집을 중단했습니다.')).toBeInTheDocument();
  expect(screen.getByText('당일 수급 1,706/1,996')).toBeInTheDocument();
  expect(screen.getByText('유효 종가 5거래일 수급 1,664/1,996')).toBeInTheDocument();
  expect(screen.getByText('기준 1,797')).toBeInTheDocument();
  expect(screen.getByText('유효 종가 종목 1,990')).toBeInTheDocument();
  expect(screen.getByText('당일 91종목 부족, 5거래일 133종목 부족')).toBeInTheDocument();
  expect(screen.getByText('실행 보류')).toBeInTheDocument();
  expect(screen.getByText('기관·외국인 수급 수집 실패로 실행하지 않았습니다.')).toBeInTheDocument();
});

it('수급 수치 일부가 빠진 상태 파일도 화면을 깨뜨리지 않고 빈 값을 표시한다', async () => {
  api.fetchAPI.mockImplementation(async (path: string) => path === '/api/system/data-status'
    ? { files: [{ name: 'Institutional Trend', path: 'x', exists: true, size: '1 KB', rowCount: 1 }],
        update_status: { isRunning: false } }
    : { isRunning: false, items: [
      { name: 'Institutional Trend', status: 'error', reason: 'supply_universe_empty', coverage: { required: 0 } },
    ] });

  render(<DataStatusPage />);
  expect(await screen.findByText('대상 종목 목록이 비어 있어 수급 기준을 판정할 수 없습니다. 종목 목록을 먼저 수집하세요.'))
    .toBeInTheDocument();
  expect(screen.getByText('당일 수급 -/-')).toBeInTheDocument();
  expect(screen.getByText('유효 종가 5거래일 수급 -/-')).toBeInTheDocument();
  expect(screen.getByText('기준 0')).toBeInTheDocument();
  expect(screen.queryByText(/유효 종가 종목/)).toBeNull();
  expect(screen.queryByText(/부족|충족/)).toBeNull();
});

it('[INFRA-125] 당일 기준을 넘고 5거래일만 부족하면 그 조건과 공급자 중단 사유를 함께 표시한다', async () => {
  api.fetchAPI.mockImplementation(async (path: string) => path === '/api/system/data-status'
    ? { files: [{ name: 'Institutional Trend', path: 'x', exists: true, size: '1 KB', rowCount: 1 }],
        update_status: { isRunning: false } }
    : { isRunning: false, items: [
      { name: 'Institutional Trend', status: 'error', reason: 'supply_provider_client_state',
        coverage: { target_valid: 1836, window_complete: 1759, required: 1797, expected: 1996, priced: 1970 } },
    ] });

  render(<DataStatusPage />);
  expect(await screen.findByText('당일 기준 충족, 5거래일 38종목 부족')).toBeInTheDocument();
  expect(screen.getByText(/요청 클라이언트 상태를 거부해 보완 수집을 중단/)).toBeInTheDocument();
});

it('수급 기준 수가 빠진 수치는 NaN 문구 없이 표시한다', async () => {
  api.fetchAPI.mockImplementation(async (path: string) => path === '/api/system/data-status'
    ? { files: [{ name: 'Institutional Trend', path: 'x', exists: true, size: '1 KB', rowCount: 1 }],
        update_status: { isRunning: false } }
    : { isRunning: false, items: [
      { name: 'Institutional Trend', status: 'error', reason: 'supply_provider_errors',
        coverage: { target_valid: 1836, window_complete: 1759, expected: 1996 } },
    ] });

  render(<DataStatusPage />);
  expect(await screen.findByText('기준 -')).toBeInTheDocument();
  expect(document.body.textContent).not.toContain('NaN');
});

it('[INFRA-127] 가격 갱신 실패와 기존 기준일 가격 사용 가능, KIS 비활성·Toss 거부·5거래일 부족을 구분해 표시한다', async () => {
  api.fetchAPI.mockImplementation(async (path: string) => path === '/api/system/data-status'
    ? { files: ['Daily Prices', 'Institutional Trend'].map(name => (
        { name, path: name, exists: true, size: '1 KB', rowCount: 1 })),
        update_status: { isRunning: false } }
    : { isRunning: false, items: [
      { name: 'Daily Prices', status: 'error', reason: 'prices_refresh_failed_existing_usable',
        coverage: { priced: 1970, required: 1797, expected: 1996 } },
      { name: 'Institutional Trend', status: 'error', reason: 'supply_provider_client_state',
        coverage: { target_valid: 1836, window_complete: 1759, required: 1797, expected: 1996, priced: 1970,
                    kis_mode: 'off', kis_reason: 'disabled', kis_valid_rows: 0 } },
    ] });

  render(<DataStatusPage />);
  expect(await screen.findByText(/이번 가격 갱신은 실패했지만 같은 기준일의 기존 가격이 품질 기준을 충족합니다/))
    .toBeInTheDocument();
  expect(screen.getAllByText('업데이트 실패')).toHaveLength(2);
  expect(screen.getByText('기존 기준일 유효 종가 1,970/1,996')).toBeInTheDocument();
  expect(screen.queryByText('당일 수급 -/1,996')).toBeNull();
  expect(screen.getByText('당일 기준 충족, 5거래일 38종목 부족')).toBeInTheDocument();
  expect(screen.getByText(/요청 클라이언트 상태를 거부해 보완 수집을 중단/)).toBeInTheDocument();
  expect(screen.getByText('KIS 보강: 비활성')).toBeInTheDocument();
});
