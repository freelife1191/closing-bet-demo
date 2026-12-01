import '@testing-library/jest-dom/vitest';

import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import SettingsModal from './SettingsModal';

vi.mock('next-auth/react', () => ({
  useSession: () => ({ data: null, status: 'unauthenticated' }),
  signIn: vi.fn(),
  signOut: vi.fn(),
}));

vi.mock('next/navigation', () => ({
  useRouter: () => ({ refresh: vi.fn(), push: vi.fn() }),
}));

vi.mock('@/hooks/useAdmin', () => ({
  useAdmin: () => ({ isAdmin: true, isLoading: false, userEmail: 'admin@example.com' }),
}));

vi.mock('@/lib/session', () => ({
  getBrowserSessionId: () => 'anon_env_fields_test',
}));

const STORED_HINT = '저장되어 있습니다. 바꾸려면 새 값을 입력하세요';
const MASKED_ENV = {
  OPENAI_API_KEY: 'sk-1***************abcd',
  PERPLEXITY_API_KEY: 'pplx****************wxyz',
  TELEGRAM_BOT_TOKEN: '1234****************token',
  TELEGRAM_CHAT_ID: '-100**********7890',
  DISCORD_WEBHOOK_URL: 'http****************hook',
  SMTP_HOST: 'smtp**********test',
  SMTP_PORT: '587',
  SMTP_USER: 'user**********test',
  SMTP_PASSWORD: 'pass********word',
  EMAIL_RECIPIENTS: 'mail**********test',
  GOOGLE_SEARCH_ENGINE_ID: 'engi**********neid',
  AI_PROVIDER: 'gemini',
};

const MASKED_NOTIFICATION_LABELS = [
  'TELEGRAM_BOT_TOKEN',
  'TELEGRAM_CHAT_ID',
  'DISCORD_WEBHOOK_URL',
  'SMTP Host',
  'SMTP User (Email)',
  'SMTP Password (App Password)',
  '수신 이메일 (콤마로 구분)',
];

let fetchMock: ReturnType<typeof vi.fn>;

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    if (String(input).startsWith('/api/system/env') && init?.method !== 'POST') {
      return Response.json(MASKED_ENV);
    }
    if (String(input) === '/api/system/env' && init?.method === 'POST') {
      return Response.json({ status: 'ok' });
    }
    return Response.json({ usage: 0, limit: 10, remaining: 10 });
  });
  global.fetch = fetchMock as unknown as typeof fetch;
});

function renderModal() {
  render(
    <SettingsModal
      isOpen
      onClose={() => {}}
      profile={{ name: '테스터', email: 'tester@example.com', persona: '' }}
      onSave={async () => {}}
    />
  );
}

async function openNotificationTab() {
  renderModal();
  fireEvent.click(screen.getByText('알림 센터'));
  await waitFor(() => {
    expect(screen.getByLabelText('TELEGRAM_BOT_TOKEN')).toHaveAttribute('placeholder', STORED_HINT);
  });
}

function savedEnvPayload(): Record<string, string> {
  const call = fetchMock.mock.calls.find(([input, init]) =>
    String(input) === '/api/system/env' && (init as RequestInit | undefined)?.method === 'POST'
  );
  expect(call).toBeTruthy();
  const init = call?.[1] as RequestInit | undefined;
  return JSON.parse(String(init?.body)) as Record<string, string>;
}

describe('SettingsModal 저장 환경값 입력', () => {
  it('Claude로 전환하면 채팅의 Codex 배정도 해제해 저장한다', async () => {
    fetchMock.mockResolvedValueOnce(Response.json({ ...MASKED_ENV, ADMIN_CODEX_CHAT_ENABLED: 'true' }));
    renderModal();
    fireEvent.click(screen.getByText('시스템'));
    await waitFor(() => expect(screen.getByLabelText('관리자 채팅·VCP 상담')).toBeChecked());
    fireEvent.change(screen.getByLabelText('AI 채팅·VCP AI 상담 공급자'), { target: { value: 'claude' } });
    fireEvent.click(screen.getByRole('button', { name: '저장' }));
    await waitFor(() => expect(savedEnvPayload()).toEqual({
      CHATBOT_AI_PROVIDER: 'claude', ADMIN_CODEX_CHAT_ENABLED: 'false',
    }));
  });

  it('일부 설정만 저장되면 재시도에서 이미 반영된 키를 생략한다', async () => {
    const posted: Array<Record<string, string>> = [];
    fetchMock.mockImplementation(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (String(input).startsWith('/api/system/env') && init?.method !== 'POST') return Response.json(MASKED_ENV);
      if (String(input) === '/api/system/env' && init?.method === 'POST') {
        posted.push(JSON.parse(String(init.body)));
        if (posted.length === 1) {
          return Response.json({ applied: ['ADMIN_CODEX_EFFORT'], rejected: { ADMIN_CODEX_VCP_MODEL: 'invalid_value' } },
                               { status: 400 });
        }
      }
      return Response.json({});
    });
    renderModal();
    fireEvent.click(screen.getByText('시스템'));
    fireEvent.change(await screen.findByLabelText('Codex 추론 강도'), { target: { value: 'high' } });
    fireEvent.change(screen.getByLabelText('VCP Codex 모델'), { target: { value: 'wrong model' } });
    fireEvent.click(screen.getByRole('button', { name: '저장' }));
    await screen.findByText('일부 저장 실패');
    fireEvent.change(screen.getByLabelText('VCP Codex 모델'), { target: { value: 'fixture-model' } });
    fireEvent.click(screen.getByRole('button', { name: '저장' }));
    await waitFor(() => expect(posted[1]).toEqual({ ADMIN_CODEX_VCP_MODEL: 'fixture-model' }));
  });

  it('종가베팅 리포트 공급자를 OpenAI로 바꾸고 저장한다', async () => {
    renderModal();
    fireEvent.click(screen.getByText('시스템'));

    const gemini = await screen.findByRole('button', { name: 'Google Gemini' });
    const openai = screen.getByRole('button', { name: 'OpenAI GPT' });
    expect(gemini).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(openai);
    expect(openai).toHaveAttribute('aria-pressed', 'true');
    expect(gemini).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(screen.getByRole('button', { name: '저장' }));

    await waitFor(() => expect(savedEnvPayload().AI_PROVIDER).toBe('openai'));
  });

  it('마스킹된 알림 값을 입력값 대신 고정 안내로 보여 준다', async () => {
    await openNotificationTab();

    for (const label of MASKED_NOTIFICATION_LABELS) {
      expect(screen.getByLabelText(label)).toHaveValue('');
      expect(screen.getByLabelText(label)).toHaveAttribute('placeholder', STORED_HINT);
    }
    expect(screen.getByLabelText('SMTP Port')).toHaveValue('587');
  });

  it('VCP 상담 모델과 추론 강도를 독립적으로 저장한다', async () => {
    renderModal();
    fireEvent.click(screen.getByText('시스템'));
    fireEvent.change(await screen.findByLabelText('VCP AI 상담 모델'), { target: { value: 'gpt-6.1-terra' } });
    fireEvent.change(screen.getByLabelText('VCP AI 상담 추론 강도'), { target: { value: 'high' } });
    fireEvent.click(screen.getByRole('button', { name: '저장' }));
    await waitFor(() => expect(savedEnvPayload()).toMatchObject({
      VCP_CONSULT_OPENAI_MODEL: 'gpt-6.1-terra',
      VCP_CONSULT_OPENAI_REASONING_EFFORT: 'high',
    }));
  });

  it('Claude 채팅 설정을 종가 리포트 공급자와 독립적으로 저장한다', async () => {
    renderModal();
    fireEvent.click(screen.getByText('시스템'));
    fireEvent.change(await screen.findByLabelText('AI 채팅·VCP AI 상담 공급자'), { target: { value: 'claude' } });
    fireEvent.change(screen.getByLabelText('VCP AI 상담 · Claude 추론 강도'), { target: { value: 'high' } });
    fireEvent.click(screen.getByRole('button', { name: '저장' }));

    await waitFor(() => expect(savedEnvPayload()).toMatchObject({
      CHATBOT_AI_PROVIDER: 'claude', VCP_CONSULT_CLAUDE_EFFORT: 'high',
    }));
    expect(savedEnvPayload()).not.toHaveProperty('AI_PROVIDER');
  });

  it('검색 엔진 ID도 마스킹 문자열을 입력값으로 노출하지 않는다', async () => {
    renderModal();
    fireEvent.click(screen.getByText('시스템'));

    const input = await screen.findByLabelText('Google Custom Search Engine ID');
    expect(input).toHaveValue('');
    expect(input).toHaveAttribute('placeholder', STORED_HINT);
  });

  it('새로 입력한 값만 보내고 손대지 않은 환경값은 저장 요청에서 생략한다', async () => {
    await openNotificationTab();
    fireEvent.change(screen.getByLabelText('TELEGRAM_BOT_TOKEN'), {
      target: { value: 'new-telegram-token' },
    });
    fireEvent.click(screen.getByRole('button', { name: '저장' }));

    await waitFor(() => {
      expect(fetchMock.mock.calls.some(([, init]) => init?.method === 'POST')).toBe(true);
    });
    expect(savedEnvPayload()).toEqual({ TELEGRAM_BOT_TOKEN: 'new-telegram-token' });
  });
});
