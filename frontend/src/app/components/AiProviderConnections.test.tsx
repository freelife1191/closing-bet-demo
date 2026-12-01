import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import AiProviderConnections from './AiProviderConnections';

const { fetchAPI } = vi.hoisted(() => ({ fetchAPI: vi.fn() }));
vi.mock('@/lib/api', () => ({ fetchAPI }));

describe('AI 공급자 연결', () => {
  it('요청할 때만 로그인 상태를 확인하고 설정 변경을 부모로 전달한다', async () => {
    fetchAPI.mockResolvedValue({ codex: 'connected', claude: 'configured', antigravity: 'unsupported' });
    const change = vi.fn();
    render(<AiProviderConnections values={{ ADMIN_CODEX_CHAT_ENABLED: 'true' }} onChange={change} />);
    expect(fetchAPI).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: '연결 상태 확인' }));
    expect(await screen.findByText('ChatGPT 로그인 확인됨')).toBeTruthy();
    fireEvent.change(screen.getByLabelText('Codex 추론 강도'), { target: { value: 'high' } });
    expect(change).toHaveBeenCalledWith('ADMIN_CODEX_EFFORT', 'high');
    fireEvent.click(screen.getByRole('button', { name: 'Codex 배정 해제' }));
    expect(change).toHaveBeenCalledWith('ADMIN_CODEX_CHAT_ENABLED', 'false');
    fireEvent.click(screen.getByRole('button', { name: 'Claude 채팅 사용' }));
    expect(change).toHaveBeenCalledWith('CHATBOT_AI_PROVIDER', 'claude');
  });
});
