'use client';

import { useState } from 'react';

import { fetchAPI } from '@/lib/api';

interface ProviderStatus {
  codex: 'connected' | 'disconnected' | 'unavailable' | 'unknown';
  claude: 'configured' | 'unconfigured';
  antigravity: 'unsupported';
}

interface AiProviderConnectionsProps {
  values: Record<string, string>;
  onChange: (key: string, value: string) => void;
}

const CODEX_ROLES = [
  ['ADMIN_CODEX_CHAT_ENABLED', '관리자 채팅·VCP 상담'],
  ['ADMIN_CODEX_REPORT_ENABLED', 'AI 리포트'],
  ['ADMIN_CODEX_VCP_ENABLED', 'VCP 상세 분석'],
] as const;

const CODEX_MODELS = [
  'gpt-6.2-sol', 'gpt-6.2-astra', 'gpt-6.1-terra', 'gpt-6.1-sol',
  'gpt-6-sol', 'gpt-6-astra', 'gpt-6-luna', 'gpt-5.6-sol', 'gpt-5.6-terra', 'gpt-5.6-luna', 'gpt-5.5',
];

const CODEX_STATUS_LABELS = {
  connected: 'ChatGPT 로그인 확인됨',
  disconnected: 'ChatGPT 로그인 필요',
  unavailable: 'Codex CLI 없음',
  unknown: '상태 확인 실패',
};

const CONTROL = 'rounded-md border border-white/15 bg-[#18181b] px-3 py-2 text-sm text-white';

export default function AiProviderConnections({ values, onChange }: AiProviderConnectionsProps) {
  const [status, setStatus] = useState<ProviderStatus>();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState('');
  const vcpModel = values.ADMIN_CODEX_VCP_MODEL || '';
  const needsVcpModel = values.ADMIN_CODEX_VCP_ENABLED === 'true' && !vcpModel;

  async function refreshStatus() {
    setPending(true);
    setError('');
    try {
      setStatus(await fetchAPI<ProviderStatus>('/api/kr/chatbot/provider-status', { cache: 'no-store' }));
    } catch (cause) {
      setStatus(undefined);
      setError(cause instanceof Error ? cause.message : '공급자 상태를 확인하지 못했습니다.');
    } finally {
      setPending(false);
    }
  }

  function detachClaude() {
    if (values.CHATBOT_AI_PROVIDER === 'claude') onChange('CHATBOT_AI_PROVIDER', 'gemini');
    if (values.AI_PROVIDER === 'claude') onChange('AI_PROVIDER', 'gemini');
    if (['claude', 'gemini,claude'].includes(values.VCP_AI_PROVIDERS)) onChange('VCP_AI_PROVIDERS', 'gemini');
  }

  return (
    <section aria-label="AI 공급자 연결" className="space-y-4 rounded-xl border border-white/10 bg-[#27272a] p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="font-semibold text-white">AI 공급자 연결</h3>
        <button type="button" className={CONTROL} disabled={pending} onClick={refreshStatus}>
          {pending ? '확인 중…' : '연결 상태 확인'}
        </button>
      </div>
      {error && <p role="alert" className="text-sm text-red-300">{error}</p>}
      <p className="text-sm text-gray-300">기능 배정과 설정은 상단 저장을 눌러 적용합니다.</p>
      <fieldset className="space-y-3 rounded-lg border border-white/10 p-3">
        <legend className="px-1 font-semibold text-white">Codex</legend>
        <p role="status" className="text-sm text-gray-300">
          {status ? CODEX_STATUS_LABELS[status.codex] : '연결 상태 미확인'}
        </p>
        <div className="flex flex-wrap gap-3">
          {CODEX_ROLES.map(([key, label]) => (
            <label key={key} className="inline-flex items-center gap-2 text-sm text-gray-200">
              <input type="checkbox" checked={values[key] === 'true'}
                onChange={event => onChange(key, String(event.target.checked))} />
              {label}
            </label>
          ))}
        </div>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="grid gap-1 text-sm text-gray-200">
            Codex 추론 강도
            <select className={CONTROL} value={values.ADMIN_CODEX_EFFORT || 'medium'}
              aria-describedby="codex-effort-help"
              onChange={event => onChange('ADMIN_CODEX_EFFORT', event.target.value)}>
              <option value="low">낮음 (low)</option>
              <option value="medium">보통 (medium)</option>
              <option value="high">높음 (high)</option>
            </select>
          </label>
          <label className="grid gap-1 text-sm text-gray-200">
            VCP Codex 모델
            <select className={CONTROL} value={vcpModel}
              aria-describedby={needsVcpModel ? 'vcp-codex-model-help' : undefined}
              onChange={event => onChange('ADMIN_CODEX_VCP_MODEL', event.target.value)}>
              <option value="">모델 선택</option>
              {vcpModel && !CODEX_MODELS.includes(vcpModel) && <option value={vcpModel}>{vcpModel}</option>}
              {CODEX_MODELS.map(model => <option key={model} value={model}>{model}</option>)}
            </select>
          </label>
          <label className="grid gap-1 text-sm text-gray-200">
            VCP 상담 Codex 모델
            <select className={CONTROL} value={values.ADMIN_CODEX_VCP_CONSULT_MODEL || 'gpt-6.2-sol'}
              onChange={event => onChange('ADMIN_CODEX_VCP_CONSULT_MODEL', event.target.value)}>
              {CODEX_MODELS.map(model => <option key={model} value={model}>{model}</option>)}
            </select>
          </label>
        </div>
        <p id="codex-effort-help" className="text-sm text-gray-300">
          Codex가 배정된 관리자 채팅, VCP 상담, AI 리포트, VCP 상세 분석에 공통 적용됩니다.
        </p>
        {needsVcpModel && (
          <p id="vcp-codex-model-help" className="text-sm text-amber-300">
            VCP 상세 분석을 켜려면 모델을 선택한 뒤 저장하세요.
          </p>
        )}
        <button type="button" className={CONTROL}
          onClick={() => CODEX_ROLES.forEach(([key]) => onChange(key, 'false'))}>Codex 배정 해제</button>
        <p className="text-sm text-gray-300">계정 로그인은 서버 서비스 계정의 Codex CLI에서 관리합니다.</p>
      </fieldset>
      <div className="space-y-2 rounded-lg border border-white/10 p-3">
        <h4 className="font-semibold text-white">Claude 프로젝트 API</h4>
        <p role="status" className="text-sm text-gray-300">
          {status ? (status.claude === 'configured' ? 'API 키 설정됨' : 'API 키 필요') : '연결 상태 미확인'}
        </p>
        <div className="flex flex-wrap gap-2">
          <button type="button" className={CONTROL} onClick={() => {
            onChange('ADMIN_CODEX_CHAT_ENABLED', 'false');
            onChange('CHATBOT_AI_PROVIDER', 'claude');
          }}>Claude 채팅 사용</button>
          <button type="button" className={CONTROL} onClick={detachClaude}>Claude 배정 해제</button>
        </div>
        <p className="text-sm text-gray-300">API 설정 탭에서 키를 등록하고, 아래에서 기능별 모델과 추론 강도를 선택합니다.</p>
      </div>
      <div className="rounded-lg border border-white/10 p-3">
        <h4 className="font-semibold text-white">Antigravity</h4>
        <p className="text-sm text-gray-300">이 프로젝트에서 아직 연결을 지원하지 않습니다.</p>
      </div>
    </section>
  );
}
