import React, { useEffect, useRef, useState } from 'react';
import {
  AgentState,
  BrowserAudioInterface,
  ConversationAgent,
  InteractionType,
} from '@sarvam/voice-agents-sdk/browser';
import type { InteractionConfig, ServerEventBase } from '@sarvam/voice-agents-sdk/browser';
import { getWorkerToken } from '../api/client';
import { MicIcon, MicOffIcon, PhoneIcon, PhoneOffIcon } from './Icons';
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
  subtitle?: string;
  onFinished: (messages: LiveTranscriptLine[], variables: Record<string, string>) => void;
  onError: (message: string) => void;
}

function statusMeta(
  state: AgentState,
  t: (key: string) => string,
): { label: string; tone: 'green' | 'amber' | 'red' | 'neutral'; ringClass: string } {
  switch (state) {
    case AgentState.CONNECTING:
      return { label: t('voice.live_call_connecting'), tone: 'amber', ringClass: 'border-warn' };
    case AgentState.CONNECTED:
      return { label: t('voice.live_call_connected'), tone: 'green', ringClass: 'border-ok' };
    case AgentState.LISTENING:
      return { label: t('voice.live_call_listening'), tone: 'green', ringClass: 'border-ok' };
    case AgentState.SPEAKING:
      return { label: t('voice.live_call_speaking'), tone: 'amber', ringClass: 'border-primary' };
    case AgentState.ERROR:
      return { label: t('voice.live_call_error'), tone: 'red', ringClass: 'border-danger' };
    default:
      return { label: t('voice.live_call_connecting'), tone: 'neutral', ringClass: 'border-border' };
  }
}

function formatDuration(totalSeconds: number): string {
  const mins = Math.floor(totalSeconds / 60);
  const secs = totalSeconds % 60;
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
}

export const LiveCallPanel: React.FC<LiveCallPanelProps> = ({
  config,
  title,
  subtitle,
  onFinished,
  onError,
}) => {
  const { t } = useI18n();
  const [agentState, setAgentState] = useState<AgentState>(AgentState.CONNECTING);
  const [messages, setMessages] = useState<LiveTranscriptLine[]>([]);
  const [isMuted, setIsMuted] = useState(false);
  const [seconds, setSeconds] = useState(0);

  const agentRef = useRef<ConversationAgent | null>(null);
  const messagesRef = useRef<LiveTranscriptLine[]>([]);
  const varsRef = useRef<Record<string, string>>({});
  const finishedRef = useRef(false);
  const startedRef = useRef(false);
  const transcriptEndRef = useRef<HTMLDivElement | null>(null);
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
    transcriptEndRef.current?.scrollIntoView({ behavior: 'auto' });
  }, [messages.length]);

  useEffect(() => {
    if (
      agentState !== AgentState.CONNECTED &&
      agentState !== AgentState.LISTENING &&
      agentState !== AgentState.SPEAKING
    ) {
      return;
    }
    const id = window.setInterval(() => setSeconds((s) => s + 1), 1000);
    return () => window.clearInterval(id);
  }, [agentState]);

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
    <div
      role="dialog"
      aria-modal="true"
      aria-label={title}
      className="fixed inset-0 z-50 bg-bg text-ink flex flex-col"
    >
      {/* Top call bar */}
      <div className="bg-primary text-white px-4 py-5">
        <div className="max-w-md mx-auto flex flex-col items-center text-center gap-2">
          <div className={`w-16 h-16 rounded-full bg-surface text-primary border-4 ${badge.ringClass} flex items-center justify-center`}>
            <PhoneIcon className="w-7 h-7" />
          </div>
          <h2 className="text-xl font-bold leading-tight">{title}</h2>
          {subtitle && <p className="text-sm text-white/85">{subtitle}</p>}
          <div className="flex items-center gap-2 pt-1">
            <span className="text-sm font-mono font-semibold tabular-nums">{formatDuration(seconds)}</span>
            <span className="text-white/60">·</span>
            <StatusBadge label={badge.label} tone={badge.tone} />
          </div>
        </div>
      </div>

      {/* Live conversation transcript */}
      <div className="flex-1 overflow-y-auto px-4 py-4">
        <div className="max-w-md mx-auto space-y-3">
          <div className="text-xs font-semibold uppercase tracking-wide text-ink/60 text-center">
            {t('voice.call_transcript')}
          </div>
          {messages.length === 0 ? (
            <div className="card text-center text-sm text-ink/75">{badge.label}</div>
          ) : (
            messages.map((m, i) => (
              <div key={i} className={`flex ${m.role === 'user' ? 'justify-end' : 'justify-start'}`}>
                <div
                  className={`max-w-[85%] rounded-md px-3.5 py-2.5 text-sm leading-relaxed border ${
                    m.role === 'user'
                      ? 'bg-primary text-white border-primary'
                      : 'bg-surface text-ink border-border'
                  }`}
                >
                  <div
                    className={`text-[11px] font-semibold mb-0.5 ${
                      m.role === 'user' ? 'text-white/80' : 'text-primary'
                    }`}
                  >
                    {m.role === 'user' ? t('voice.live_call_you') : t('voice.live_call_agent')}
                  </div>
                  <p className="whitespace-pre-line">{m.content}</p>
                </div>
              </div>
            ))
          )}
          <div ref={transcriptEndRef} />
        </div>
      </div>

      {/* Bottom call controls (WhatsApp-style circular buttons with labels) */}
      <div className="bg-surface border-t border-border px-4 py-5">
        <div className="max-w-md mx-auto grid grid-cols-2 gap-6 items-start">
          <button
            type="button"
            onClick={handleToggleMute}
            className="flex flex-col items-center gap-2 min-h-[48px] text-ink"
          >
            <span
              className={`w-16 h-16 rounded-full border-2 flex items-center justify-center ${
                isMuted ? 'bg-primary text-white border-primary' : 'bg-bg text-ink border-border'
              }`}
            >
              {isMuted ? <MicOffIcon className="w-7 h-7" /> : <MicIcon className="w-7 h-7" />}
            </span>
            <span className="text-sm font-semibold">
              {isMuted ? t('voice.live_call_unmute') : t('voice.live_call_mute')}
            </span>
          </button>

          <button
            type="button"
            onClick={() => void handleHangUp()}
            className="flex flex-col items-center gap-2 min-h-[48px] text-danger"
          >
            <span className="w-16 h-16 rounded-full bg-danger text-white border-2 border-danger flex items-center justify-center">
              <PhoneOffIcon className="w-7 h-7" />
            </span>
            <span className="text-sm font-semibold">{t('voice.live_call_end')}</span>
          </button>
        </div>
      </div>
    </div>
  );
};
