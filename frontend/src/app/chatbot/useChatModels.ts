'use client';

import { useCallback, useEffect, useRef, useState } from 'react';

import { fetchAPI } from '@/lib/api';
import { getStoredModel, setStoredModel } from '../components/chatHelpers';
import { AI_SETTINGS_UPDATED_EVENT } from '../components/settingsEnv';

export interface ChatbotModelsResponse {
  models?: string[];
  current?: string;
  supports_attachments?: boolean;
  provider?: 'codex' | 'openai' | 'claude' | 'gemini';
  effort?: string | null;
  efforts?: string[];
}

type AttachmentMode = 'loading' | 'available' | 'text-only' | 'unavailable';

export function useChatModels() {
  const [models, setModels] = useState<string[]>([]);
  const [currentModel, setCurrentModel] = useState('');
  const [attachmentMode, setAttachmentMode] = useState<AttachmentMode>('loading');
  const [codexSettings, setCodexSettings] = useState<ChatbotModelsResponse | null>(null);
  const [selectedEffort, selectEffort] = useState('');
  const pending = useRef<Promise<ChatbotModelsResponse> | null>(null);
  const selectModel = useCallback((model: string) => {
    setCurrentModel(model);
    setStoredModel(model);
  }, []);

  useEffect(() => {
    let active = true;
    let lastChecked = 0;

    const refresh = async (force = false) => {
      if (force || !pending.current) {
        pending.current = fetchAPI<ChatbotModelsResponse>('/api/kr/chatbot/models', { cache: 'no-store' });
      }
      const request = pending.current;
      lastChecked = Date.now();
      try {
        const data = await request;
        if (!active || pending.current !== request) return;
        const available = data.models ?? [];
        if (!available.length) {
          setAttachmentMode('unavailable');
          return;
        }
        setAttachmentMode(data.supports_attachments === false ? 'text-only' : 'available');
        setModels(available);
        setCodexSettings(data.provider === 'codex' ? data : null);
        const saved = getStoredModel();
        selectModel(saved && available.includes(saved) ? saved : data.current || available[0]);
      } catch {
        if (active && pending.current === request) setAttachmentMode('unavailable');
      } finally {
        if (active && pending.current === request) pending.current = null;
      }
    };
    const onSettingsChanged = () => { void refresh(true); };
    const onVisibilityChanged = () => {
      if (document.visibilityState === 'visible' && Date.now() - lastChecked >= 30_000) void refresh();
    };

    void refresh();
    window.addEventListener(AI_SETTINGS_UPDATED_EVENT, onSettingsChanged);
    document.addEventListener('visibilitychange', onVisibilityChanged);
    return () => {
      active = false;
      window.removeEventListener(AI_SETTINGS_UPDATED_EVENT, onSettingsChanged);
      document.removeEventListener('visibilitychange', onVisibilityChanged);
    };
  }, [selectModel]);

  const efforts = codexSettings?.efforts ?? [];
  const codexEffort = efforts.includes(selectedEffort) ? selectedEffort : codexSettings?.effort ?? undefined;
  return { models, currentModel, selectModel, attachmentMode, isCodex: codexSettings !== null, efforts, codexEffort, selectEffort };
}
