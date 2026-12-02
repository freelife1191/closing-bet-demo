import { render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import DataStatusPage from './page';

// [INFRA-128] 전체 업데이트 중 한 단계가 끝나면 나머지 단계가 도는 동안에도 그 파일의 데이터 기준일을 다시 읽는다.
// 예전에는 전체 실행이 끝나야 다시 읽어서, Daily Prices 가 끝났는데도 카드가 전날 기준일을 보여 줬다.
const backend = vi.hoisted(() => ({
  pricesDone: false,
  dataStatusCalls: 0,
}));

vi.mock('@/lib/api', () => ({
  fetchAPI: vi.fn(async (path: string) => {
    if (path === '/api/system/update-status') {
      return {
        isRunning: true,
        startTime: '2026-12-02T16:03:24',
        currentItem: backend.pricesDone ? 'Institutional Trend' : 'Daily Prices',
        items: [
          { name: 'Daily Prices', status: backend.pricesDone ? 'done' : 'running' },
          { name: 'Institutional Trend', status: backend.pricesDone ? 'running' : 'pending' },
        ],
      };
    }
    if (path === '/api/system/data-status') {
      backend.dataStatusCalls += 1;
      return {
        files: [{
          name: 'Daily Prices', path: 'data/daily_prices.csv', exists: true, lastModified: '2026-12-02T16:03:48',
          size: '1 MB', rowCount: 10, link: '', menu: '',
          dataDate: backend.pricesDone ? '2026-12-02' : '2026-12-01', dataTimestamp: null,
        }],
        update_status: { isRunning: true, lastRun: '', progress: '' },
      };
    }
    return {};
  }),
}));

vi.mock('@/hooks/useAdmin', () => ({
  useAdmin: () => ({ isAdmin: true, isLoading: false }),
}));

const pause = (ms: number) => new Promise(r => setTimeout(r, ms));

describe('DataStatusPage 단계 완료 시 기준일 갱신 [INFRA-128]', () => {
  beforeEach(() => {
    backend.pricesDone = false;
    backend.dataStatusCalls = 0;
  });

  it('Daily Prices 가 끝나면 전체 실행이 끝나기 전에 데이터 기준일을 다시 읽는다', async () => {
    render(<DataStatusPage />);
    expect(await screen.findByText('2026-12-01')).toBeTruthy();
    const callsWhileRunning = backend.dataStatusCalls;

    // 끝난 단계가 없는 동안에는 폴링마다 파일 상태를 다시 읽지 않는다
    await pause(1200);
    expect(backend.dataStatusCalls).toBe(callsWhileRunning);

    backend.pricesDone = true;
    expect(await screen.findByText('2026-12-02', {}, { timeout: 3000 })).toBeTruthy();
    expect(screen.getByText('Institutional Trend 업데이트 중...')).toBeTruthy();

    // 같은 단계 완료로 한 번만 다시 읽는다
    const callsAfterStep = backend.dataStatusCalls;
    await pause(1200);
    await waitFor(() => expect(backend.dataStatusCalls).toBe(callsAfterStep));
    expect(callsAfterStep).toBe(callsWhileRunning + 1);
  });
});
