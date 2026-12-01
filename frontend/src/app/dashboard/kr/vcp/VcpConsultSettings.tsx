'use client';

import { useEffect, useState } from 'react';

import { fetchAPI } from '@/lib/api';
import type { ChatbotModelsResponse } from '@/app/chatbot/useChatModels';
import { AI_SETTINGS_UPDATED_EVENT } from '@/app/components/settingsEnv';

export default function VcpConsultSettings() {
  const [settings, setSettings] = useState<ChatbotModelsResponse | null>();
  useEffect(() => {
    let revision = 0;
    const refresh = async () => {
      const request = ++revision;
      setSettings(undefined);
      try {
        const data = await fetchAPI<ChatbotModelsResponse>('/api/kr/chatbot/models?persona=vcp', { cache: 'no-store' });
        if (request === revision) setSettings(data.current ? data : null);
      } catch {
        if (request === revision) setSettings(null);
      }
    };
    void refresh();
    window.addEventListener(AI_SETTINGS_UPDATED_EVENT, refresh);
    return () => {
      revision++;
      window.removeEventListener(AI_SETTINGS_UPDATED_EVENT, refresh);
    };
  }, []);

  return (
    <span role="status" className="break-all text-xs text-gray-400">
      {settings === undefined ? '상담 모델 확인 중…' : settings === null ? '상담 모델 확인 불가' :
        `${settings.current === 'codex' ? 'Codex 기본 모델' : settings.current} · ${settings.effort ? `추론 ${settings.effort}` : '추론 강도 미지정'}`}
    </span>
  );
}
