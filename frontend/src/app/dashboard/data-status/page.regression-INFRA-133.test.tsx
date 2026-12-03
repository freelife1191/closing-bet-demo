import { render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';

import DataStatusPage from './page';

// [INFRA-133] 수동 업데이트가 실패한 뒤 장 마감 자동 분석이 성공했는데도 카드와 상단 안내에 실패 이력이 남았다.
// 서버가 그 항목을 완료(superseded_by)로 주면 카드는 완료와 갱신 출처를 보여 주고, 실패 안내에서 뺀다.
const file = (name: string) => ({
  name, path: `data/${name}.csv`, exists: true, lastModified: '2026-12-02T18:46:42', size: '1 MB', rowCount: 10,
  link: '', menu: '', dataDate: '2026-12-02', dataTimestamp: null,
});

vi.mock('@/lib/api', () => ({
  fetchAPI: vi.fn(async (path: string) => {
    if (path === '/api/system/update-status') {
      return {
        isRunning: false, startTime: '2026-12-02T16:03:24',
        items: [
          { name: 'Institutional Trend', status: 'done', superseded_by: 'closing_run' },
          { name: 'Market Gate', status: 'error', reason: 'market_gate_failed' },
        ],
        closing_run: { trade_date: '2026-12-02', status: 'success', stage: 'complete' },
      };
    }
    if (path === '/api/system/data-status') {
      return {
        files: [file('Institutional Trend'), file('Market Gate')],
        update_status: { isRunning: false, lastRun: '2026-12-02T16:03:24', progress: '' },
        closing_run: { trade_date: '2026-12-02', status: 'success', stage: 'complete' },
      };
    }
    return {};
  }),
}));
vi.mock('@/hooks/useAdmin', () => ({ useAdmin: () => ({ isAdmin: false, isLoading: false }) }));

it('자동 분석이 다시 만든 항목은 완료로 보이고 실패 안내에는 남은 항목만 나온다', async () => {
  render(<DataStatusPage />);

  expect(await screen.findByText('수동 업데이트 실패 뒤 장 마감 자동 분석 이후로 갱신됐습니다.')).toBeInTheDocument();
  expect(screen.getAllByText('업데이트 완료')).toHaveLength(1);
  expect(screen.getAllByText('업데이트 실패')).toHaveLength(1);
  const notice = screen.getByText(/최근 수동 업데이트.*실패 항목/);
  expect(notice.textContent).toContain('(2026-12-02 16:03)');  // [INFRA-135] 언제의 실행인지 보인다
  expect(notice.textContent).toContain('Market Gate');
  expect(notice.textContent).not.toContain('Institutional Trend');
});
