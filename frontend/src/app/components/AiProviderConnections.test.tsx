import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import AiProviderConnections from './AiProviderConnections';

const { fetchAPI } = vi.hoisted(() => ({ fetchAPI: vi.fn() }));
vi.mock('@/lib/api', () => ({ fetchAPI }));

describe('AI 공급자 연결', () => {
  it('추가 GPT 모델을 제공하고 공통 추론 강도의 적용 범위를 안내한다', () => {
    render(<AiProviderConnections values={{}} onChange={vi.fn()} />);
    const picker = within(screen.getByRole('combobox', { name: 'VCP Codex 모델' }));
    for (const model of ['gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6.1-terra', 'gpt-6.1-sol']) {
      expect(picker.getByRole('option', { name: model })).toBeTruthy();
    }
    expect(screen.getByLabelText('Codex 추론 강도')).toHaveAccessibleDescription(
      'Codex가 배정된 관리자 채팅, VCP 상담, AI 리포트, VCP 상세 분석에 공통 적용됩니다.',
    );
  });

  it('VCP 상담 Codex 모델을 상세 분석 모델과 별도로 편집한다', () => {
    const change = vi.fn();
    render(<AiProviderConnections values={{ ADMIN_CODEX_VCP_MODEL: 'gpt-6.2-astra' }} onChange={change} />);
    const picker = screen.getByRole('combobox', { name: 'VCP 상담 Codex 모델' });
    expect(picker).toHaveValue('gpt-6.2-sol');
    fireEvent.change(picker, { target: { value: 'gpt-6.1-terra' } });
    expect(change).toHaveBeenCalledExactlyOnceWith('ADMIN_CODEX_VCP_CONSULT_MODEL', 'gpt-6.1-terra');
  });

  it('VCP Codex 모델을 선택하고 목록에 없는 기존 설정도 표시한다', () => {
    const change = vi.fn();
    const { rerender } = render(<AiProviderConnections values={{}} onChange={change} />);
    const picker = screen.getByRole<HTMLSelectElement>('combobox', { name: 'VCP Codex 모델' });
    expect(picker.value).toBe('');
    fireEvent.change(picker, { target: { value: 'gpt-6-sol' } });
    expect(change).toHaveBeenCalledWith('ADMIN_CODEX_VCP_MODEL', 'gpt-6-sol');
    rerender(<AiProviderConnections values={{ ADMIN_CODEX_VCP_MODEL: 'existing-model' }} onChange={change} />);
    expect(picker.value).toBe('existing-model');
  });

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
