import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import JonggaV2Page from './page';

const api = vi.hoisted(() => ({ fetchAPI: vi.fn() }));
vi.mock('@/lib/api', () => ({ fetchAPI: api.fetchAPI }));
vi.mock('@/hooks/useAdmin', () => ({ useAdmin: () => ({ isAdmin: false, isLoading: false }) }));
vi.mock('@/app/components/BuyStockModal', () => ({ default: () => null }));
vi.mock('@/app/components/ClosingBetCriteriaModal', () => ({ default: () => null }));

const report = {
  date: '2026-09-18', total_candidates: 1, filtered_count: 0, signals: [], updated_at: '2026-09-18',
  input_quality: { trade_date: '2026-09-18', supply_sources: ['KRX', 'fallback'], approximate: true },
  local_recovery: { data_source: 'local CSV', prices_source: 'local prices', recovery_not_production: true },
};

beforeEach(() => {
  api.fetchAPI.mockReset();
  api.fetchAPI.mockImplementation(async (path: string) => {
    if (path.endsWith('/dates')) return ['2026-09-17'];
    if (path.endsWith('/latest')) return report;
    return {};
  });
});

describe('리포트 출처와 조회 실패', () => {
  it('저장된 입력 품질과 복구 원천을 표시한다', async () => {
    render(<JonggaV2Page />);
    expect(await screen.findByText(/수급 원천.*KRX.*fallback/)).toBeTruthy();
    expect(screen.getByText(/거래일.*2026-09-18/)).toBeTruthy();
    expect(screen.getByText(/근사/)).toBeTruthy();
    expect(screen.getByText(/local CSV.*local prices/)).toBeTruthy();
    expect(screen.getByText(/운영.*아닌/)).toBeTruthy();
  });

  it('다른 날짜의 404에는 이전 리포트를 표시하지 않고 재시도하지 않는다', async () => {
    api.fetchAPI.mockImplementation(async (path: string) => {
      if (path.endsWith('/dates')) return ['2026-09-17'];
      if (path.endsWith('/latest')) return report;
      if (path.includes('/history/')) throw Object.assign(new Error('missing'), { status: 404 });
      return {};
    });
    render(<JonggaV2Page />);
    await screen.findByText(/수급 원천/);
    fireEvent.change(screen.getByLabelText('리포트 날짜'), { target: { value: '2026-09-17' } });
    expect(await screen.findByText(/선택한 날짜의 리포트가 없습니다/)).toBeTruthy();
    expect(screen.queryByText(/수급 원천/)).toBeNull();
    expect(api.fetchAPI.mock.calls.filter(([path]) => String(path).includes('/history/'))).toHaveLength(1);
  });

  it('일시 실패를 제한적으로 재시도하고 기존 리포트와 수동 재시도를 제공한다', async () => {
    render(<JonggaV2Page />);
    await screen.findByText(/수급 원천/);
    api.fetchAPI.mockImplementation(async (path: string) => {
      if (path.endsWith('/latest')) throw new Error('offline');
      return {};
    });
    fireEvent.click(screen.getByRole('button', { name: '선택한 날짜의 리포트 다시 불러오기' }));
    expect(await screen.findByRole('status')).toBeTruthy();
    await waitFor(() => expect(screen.getByText(/불러오지 못했습니다/)).toBeTruthy(), { timeout: 8000 });
    expect(screen.getByText(/수급 원천/)).toBeTruthy();
    expect(screen.getByRole('button', { name: '다시 시도' })).toBeTruthy();
    expect(api.fetchAPI.mock.calls.filter(([path]) => path === '/api/kr/jongga-v2/latest')).toHaveLength(4);
    api.fetchAPI.mockImplementation(async (path: string) => path.endsWith('/latest') ? report : {});
    fireEvent.click(screen.getByRole('button', { name: '다시 시도' }));
    await waitFor(() => expect(screen.queryByText(/불러오지 못했습니다/)).toBeNull());
  }, 10000);

  it('늦게 도착한 이전 날짜 응답을 무시한다', async () => {
    let resolveLatest: (value: unknown) => void = () => {};
    let latestCalls = 0;
    api.fetchAPI.mockImplementation((path: string) => {
      if (path.endsWith('/dates')) return Promise.resolve(['2026-09-17']);
      if (path.endsWith('/latest')) {
        latestCalls += 1;
        return latestCalls === 1 ? Promise.resolve(report) : new Promise(resolve => { resolveLatest = resolve; });
      }
      if (path.includes('/history/')) return Promise.resolve({ ...report, input_quality: { ...report.input_quality, supply_sources: ['HISTORY'] } });
      return Promise.resolve({});
    });
    render(<JonggaV2Page />);
    await screen.findByText(/수급 원천/);
    fireEvent.click(screen.getByRole('button', { name: '선택한 날짜의 리포트 다시 불러오기' }));
    fireEvent.change(screen.getByLabelText('리포트 날짜'), { target: { value: '2026-09-17' } });
    await screen.findByText(/수급 원천.*HISTORY/);
    await act(async () => { resolveLatest(report); });
    expect(screen.queryByText(/수급 원천.*KRX/)).toBeNull();
  });

  it('출처 메타데이터가 없는 기존 저장본도 표시한다', async () => {
    api.fetchAPI.mockImplementation(async (path: string) => {
      if (path.endsWith('/dates')) return [];
      if (path.endsWith('/latest')) return { date: report.date, signals: [], total_candidates: 1, filtered_count: 0, updated_at: report.updated_at };
      return {};
    });
    render(<JonggaV2Page />);
    await screen.findByLabelText('리포트 날짜');
    expect(screen.queryByRole('region', { name: '데이터 출처' })).toBeNull();
  });
});
