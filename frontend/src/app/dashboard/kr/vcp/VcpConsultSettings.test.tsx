import { render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';

import { fetchAPI } from '@/lib/api';
import VcpConsultSettings from './VcpConsultSettings';

vi.mock('@/lib/api', () => ({ fetchAPI: vi.fn() }));

it('상담 전용 모델과 추론 강도를 표시한다', async () => {
  vi.mocked(fetchAPI).mockResolvedValueOnce({ current: 'gpt-6.2-sol', effort: 'high' });
  render(<VcpConsultSettings />);
  expect(await screen.findByText('gpt-6.2-sol · 추론 high')).toBeTruthy();
  expect(fetchAPI).toHaveBeenCalledWith('/api/kr/chatbot/models?persona=vcp', { cache: 'no-store' });
});

it('Codex 모델 식별자가 없거나 조회에 실패하면 확인 불가로 표시한다', async () => {
  vi.mocked(fetchAPI).mockResolvedValueOnce({ current: 'codex', effort: 'medium' });
  const { unmount } = render(<VcpConsultSettings />);
  expect(await screen.findByText('상담 모델 확인 불가')).toBeTruthy();
  unmount();
  vi.mocked(fetchAPI).mockRejectedValueOnce(new Error('offline'));
  render(<VcpConsultSettings />);
  expect(await screen.findByText('상담 모델 확인 불가')).toBeTruthy();
});

it('상담을 열어 둔 상태에서 설정을 저장하면 표시를 갱신한다', async () => {
  vi.mocked(fetchAPI)
    .mockResolvedValueOnce({ current: 'gpt-6.1-terra', effort: 'medium' })
    .mockResolvedValueOnce({ current: 'gpt-6.2-sol', effort: 'high' });
  render(<VcpConsultSettings />);
  await screen.findByText('gpt-6.1-terra · 추론 medium');
  window.dispatchEvent(new Event('ai-settings-updated'));
  expect(await screen.findByText('gpt-6.2-sol · 추론 high')).toBeTruthy();
});
