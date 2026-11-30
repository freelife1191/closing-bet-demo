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
