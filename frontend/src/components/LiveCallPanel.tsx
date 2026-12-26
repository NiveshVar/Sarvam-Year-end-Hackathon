import React, { useEffect, useRef, useState } from 'react';
import {
  AgentState,
  BrowserAudioInterface,
  ConversationAgent,
  InteractionType,
} from '@sarvam/voice-agents-sdk/browser';
import type { InteractionConfig, ServerEventBase } from '@sarvam/voice-agents-sdk/browser';
import { getWorkerToken } from '../api/client';
import { StatusBadge } from './StatusBadge';
import { useI18n } from '../i18n/I18nProvider';

export interface LiveCallConfig {
  configured: boolean;
  org_id: string;
  workspace_id: string;
  app_id: string;
  version?: number;
  user_identifier: string;
  initial_language_name: string;
  agent_variables: Record<string, string>;
}

export interface LiveTranscriptLine {
  role: 'user' | 'bot';
  content: string;
}

interface LiveCallPanelProps {
  config: LiveCallConfig;
  title: string;
  onFinished: (messages: LiveTranscriptLine[], variables: Record<string, string>) => void;
  onError: (message: string) => void;
}

function statusMeta(
  state: AgentState,
  t: (key: string) => string,
): { label: string; tone: 'green' | 'amber' | 'red' | 'neutral' } {
  switch (state) {
    case AgentState.CONNECTING:
      return { label: t('voice.live_call_connecting'), tone: 'amber' };
    case AgentState.CONNECTED:
      return { label: t('voice.live_call_connected'), tone: 'green' };
    case AgentState.LISTENING:
      return { label: t('voice.live_call_listening'), tone: 'green' };
    case AgentState.SPEAKING:
      return { label: t('voice.live_call_speaking'), tone: 'amber' };
    case AgentState.ERROR:
      return { label: t('voice.live_call_error'), tone: 'red' };
    default:
      return { label: t('voice.live_call_connecting'), tone: 'neutral' };
  }
}

export const LiveCallPanel: React.FC<LiveCallPanelProps> = ({
  config,
  title,
  onFinished,
  onError,
}) => {
  const { t } = useI18n();
  const [agentState, setAgentState] = useState<AgentState>(AgentState.CONNECTING);
  const [messages, setMessages] = useState<LiveTranscriptLine[]>([]);
  const [isMuted, setIsMuted] = useState(false);

  const agentRef = useRef<ConversationAgent | null>(null);
  const messagesRef = useRef<LiveTranscriptLine[]>([]);
  const varsRef = useRef<Record<string, string>>({});
  const finishedRef = useRef(false);
  const startedRef = useRef(false);
  const onFinishedRef = useRef(onFinished);
  const onErrorRef = useRef(onError);
  onFinishedRef.current = onFinished;
  onErrorRef.current = onError;

  const finishOnce = () => {
    if (finishedRef.current) return;
    finishedRef.current = true;
    onFinishedRef.current(messagesRef.current, varsRef.current);
  };

  useEffect(() => {
    if (startedRef.current) return;
    startedRef.current = true;

    const token = getWorkerToken();
    const audioInterface = new BrowserAudioInterface(16000);
    const baseUrl = `${window.location.origin}/api/sarvam/`;

    const agent = new ConversationAgent({
      apiKey: '',
      baseUrl,
      customHeaders: token ? { Authorization: `Bearer ${token}` } : undefined,
      config: {
        org_id: config.org_id,
        workspace_id: config.workspace_id,
        app_id: config.app_id,
        version: config.version,
        user_identifier: config.user_identifier,
        user_identifier_type: 'custom',
        interaction_type: InteractionType.CALL,
        input_sample_rate: 16000,
        output_sample_rate: 16000,
        initial_language_name: config.initial_language_name as InteractionConfig['initial_language_name'],
        agent_variables: config.agent_variables,
      },
      audioInterface,
      stateCallback: (nextState) => {
        setAgentState(nextState);
      },
      transcriptCallback: async (msg) => {
        const text = (msg.content || '').trim();
        if (!text) return;
        const entry: LiveTranscriptLine = {
          role: String(msg.role) === 'user' ? 'user' : 'bot',
          content: text,
        };
        messagesRef.current = [...messagesRef.current, entry];
        setMessages(messagesRef.current);
      },
      eventCallback: async (event: ServerEventBase) => {
        const raw = event as unknown as Record<string, unknown>;
        const data = (raw.data || raw) as Record<string, unknown>;
        if (data && typeof data === 'object') {
          if (data.variable_name && data.value !== undefined) {
            varsRef.current[String(data.variable_name)] = String(data.value);
          }
          if (data.variables && typeof data.variables === 'object') {
            for (const [k, v] of Object.entries(data.variables as Record<string, unknown>)) {
              if (v !== undefined && v !== null) varsRef.current[k] = String(v);
            }
          }
        }
      },
      endCallback: async () => {
        agentRef.current = null;
        finishOnce();
      },
    });

    agentRef.current = agent;
    agent.start().catch((err: unknown) => {
      agentRef.current = null;
      finishedRef.current = true;
      const errObj = err as { name?: string; message?: string } | null;
      if (errObj?.name === 'NotAllowedError') {
        onErrorRef.current(t('voice.mic_unavailable'));
      } else {
        onErrorRef.current(errObj?.message || t('voice.live_call_error'));
      }
    });

    return () => {
      finishedRef.current = true;
      const active = agentRef.current;
      agentRef.current = null;
      if (active) {
        active.stop().catch(() => {});
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleToggleMute = () => {
    const active = agentRef.current;
    if (!active) return;
    if (active.isMuted()) {
      active.unmute();
      setIsMuted(false);
    } else {
      active.mute();
      setIsMuted(true);
    }
  };

  const handleHangUp = async () => {
    const active = agentRef.current;
    agentRef.current = null;
    if (active) {
      try {
        await active.stop();
      } catch {
        // Ignore close errors
      }
    }
    finishOnce();
  };

  const badge = statusMeta(agentState, t);

  return (
    <div className="card border-2 border-primary space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="text-base font-bold text-primary">{title}</h2>
        <StatusBadge label={badge.label} tone={badge.tone} />
      </div>

      <div className="max-h-48 overflow-y-auto space-y-2 p-2 border border-border rounded-md bg-bg">
        {messages.length === 0 ? (
          <p className="text-xs text-ink/70">{badge.label}</p>
        ) : (
          messages.map((m, i) => (
            <div key={i} className="text-sm">
              <span className="font-semibold text-primary">
                {m.role === 'user' ? t('voice.live_call_you') : t('voice.live_call_agent')}:{' '}
              </span>
              <span>{m.content}</span>
            </div>
          ))
        )}
      </div>

      <div className="grid grid-cols-2 gap-2">
        <button type="button" onClick={handleToggleMute} className="btn-secondary w-full text-sm">
          {isMuted ? t('voice.live_call_unmute') : t('voice.live_call_mute')}
        </button>
        <button type="button" onClick={() => void handleHangUp()} className="btn-danger w-full text-sm">
          {t('voice.live_call_end')}
        </button>
      </div>
    </div>
  );
};
