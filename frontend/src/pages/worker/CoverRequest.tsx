import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useParams } from 'react-router-dom';
import { ApiError, apiRequest } from '../../api/client';
import { StatusBadge, coverStatusTone } from '../../components/StatusBadge';
import { useI18n } from '../../i18n/I18nProvider';

export interface WorkerCoverData {
  id: number;
  token: string;
  status: string;
  cancelled_reason: string | null;
  confirmed_on_supervisor_device: boolean;
  confirmed_via_call?: boolean;
  confirmed_via_voice_screen?: boolean;
  expires_at: string;
  responded_at: string | null;
  date: string;
  shift_id: string;
  shift_start_time: string;
  shift_end_time: string;
  absence_status: string;
  move: { from_machine_id: string | null; to_machine_id: string } | null;
  current_machine_ids: string[];
  worker: { id: number; name: string; language: string };
}

interface VoiceAnswerDraft {
  transcript: string;
  answer: 'yes' | 'no' | 'unclear';
  repeat_back_text: string;
  repeat_back_audio_b64: string | null;
}

export const CoverRequestPage: React.FC = () => {
  const { token } = useParams<{ token: string }>();
  const { t, lang, languages, setLang } = useI18n();
  const didInitLangRef = useRef(false);
  const [data, setData] = useState<WorkerCoverData | null>(null);
  const [loading, setLoading] = useState(true);
  const [invalidLink, setInvalidLink] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [ttsLoading, setTtsLoading] = useState(false);
  const [ttsUrl, setTtsUrl] = useState<string | null>(null);
  const [ttsError, setTtsError] = useState<string | null>(null);

  // In-app voice yes/no screen state
  const [recording, setRecording] = useState(false);
  const [processingVoice, setProcessingVoice] = useState(false);
  const [voiceDraft, setVoiceDraft] = useState<VoiceAnswerDraft | null>(null);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const streamRef = useRef<MediaStream | null>(null);

  useEffect(() => {
    return () => {
      if (ttsUrl) URL.revokeObjectURL(ttsUrl);
      if (streamRef.current) streamRef.current.getTracks().forEach((tr) => tr.stop());
    };
  }, [ttsUrl]);

  const loadTts = async () => {
    if (!token || ttsLoading) return;
    setTtsLoading(true);
    setTtsError(null);
    try {
      const res = await fetch(`/api/worker/cover/${token}/tts`);
      if (!res.ok) {
        setTtsError(t('voice.audio_unavailable'));
        return;
      }
      const blob = await res.blob();
      if (ttsUrl) URL.revokeObjectURL(ttsUrl);
      setTtsUrl(URL.createObjectURL(blob));
    } catch {
      setTtsError(t('voice.audio_unavailable'));
    } finally {
      setTtsLoading(false);
    }
  };

  const load = useCallback(async () => {
    if (!token) return;
    setLoading(true);
    setError(null);
    setInvalidLink(false);
    try {
      const res = await apiRequest<WorkerCoverData>(`/api/worker/cover/${token}`, {}, false);
      setData(res);
      if (!didInitLangRef.current) {
        didInitLangRef.current = true;
        setLang(res.worker.language);
      }
    } catch (err) {
      if (err instanceof ApiError && (err.status === 404 || err.status === 410 || err.status === 403)) {
        setInvalidLink(true);
      } else {
        setError(err instanceof Error ? err.message : t('labels.error'));
      }
    } finally {
      setLoading(false);
    }
  }, [setLang, t, token]);

  useEffect(() => {
    void load();
  }, [load]);

  const respond = async (decision: 'accept' | 'decline', viaVoiceScreen = false) => {
    if (!token || busy) return;
    setBusy(true);
    setError(null);
    try {
      const res = await apiRequest<{ changed: boolean; request: WorkerCoverData }>(
        `/api/worker/cover/${token}/respond`,
        {
          method: 'POST',
          body: JSON.stringify({ decision, via_voice_screen: viaVoiceScreen }),
        },
        false,
      );
      setVoiceDraft(null);
      setData(res.request);
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setBusy(false);
    }
  };

  const startVoiceAnswer = async () => {
    if (!navigator.mediaDevices || typeof MediaRecorder === 'undefined') {
      setTtsError(t('voice.mic_unavailable'));
      return;
    }
    setTtsError(null);
    setVoiceDraft(null);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      chunksRef.current = [];
      const recorder = new MediaRecorder(stream);
      recorderRef.current = recorder;

      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) chunksRef.current.push(ev.data);
      };
      recorder.onstop = async () => {
        const mime = recorder.mimeType || 'audio/webm';
        const blob = new Blob(chunksRef.current, { type: mime });
        stream.getTracks().forEach((tr) => tr.stop());
        streamRef.current = null;
        setRecording(false);
        if (blob.size === 0 || !token) return;
        setProcessingVoice(true);
        try {
          const form = new FormData();
          const ext = blob.type.includes('ogg') ? 'ogg' : blob.type.includes('mp4') ? 'm4a' : 'webm';
          form.append('file', blob, `answer.${ext}`);
          const res = await fetch(`/api/worker/cover/${token}/voice-answer`, { method: 'POST', body: form });
          if (!res.ok) {
            setTtsError(t('voice.audio_unavailable'));
            return;
          }
          const d = (await res.json()) as VoiceAnswerDraft;
          setVoiceDraft(d);
        } catch {
          setTtsError(t('voice.audio_unavailable'));
        } finally {
          setProcessingVoice(false);
        }
      };

      recorder.start();
      setRecording(true);
      window.setTimeout(() => {
        if (recorderRef.current && recorderRef.current.state === 'recording') {
          recorderRef.current.stop();
        }
      }, 10000);
    } catch {
      setTtsError(t('voice.mic_unavailable'));
    }
  };

  const stopVoiceAnswer = () => {
    if (recorderRef.current && recorderRef.current.state === 'recording') {
      recorderRef.current.stop();
    }
  };

  if (loading) {
    return (
      <div className="min-h-screen bg-bg p-4 flex items-center justify-center">
        <div className="w-full max-w-md card text-sm text-center">{t('labels.loading')}</div>
      </div>
    );
  }

  if (invalidLink) {
    return (
      <div className="min-h-screen bg-bg p-4 flex items-center justify-center">
        <div className="w-full max-w-md card border-danger space-y-2">
          <h1 className="text-lg font-bold text-danger">{t('worker.link_invalid_title')}</h1>
          <p className="text-sm">{t('worker.link_invalid_body')}</p>
        </div>
      </div>
    );
  }

  if (!data) {
    return (
      <div className="min-h-screen bg-bg p-4 flex items-center justify-center">
        <div className="w-full max-w-md card border-danger space-y-3">
          <p className="text-sm text-danger">{error || t('labels.error')}</p>
          <button type="button" onClick={() => void load()} className="btn-secondary w-full">
            {t('labels.retry')}
          </button>
        </div>
      </div>
    );
  }

  const promptText = data.move
    ? data.move.from_machine_id
      ? t('worker.swap_prompt', {
          date: data.date,
          shift: t(`shifts.${data.shift_id}`),
          from: t(`machines.${data.move.from_machine_id}`),
          to: t(`machines.${data.move.to_machine_id}`),
        })
      : t('worker.direct_prompt', {
          date: data.date,
          shift: t(`shifts.${data.shift_id}`),
          machine: t(`machines.${data.move.to_machine_id}`),
        })
    : '';

  const isConfirmed = data.status === 'accepted' && data.absence_status === 'confirmed';
  const currentMachinesText =
    data.current_machine_ids.length > 0
      ? data.current_machine_ids.map((id) => t(`machines.${id}`)).join(', ')
      : t('worker.no_shift_assigned');

  return (
    <div className="min-h-screen bg-bg text-ink">
      <header className="bg-surface border-b border-border">
        <div className="max-w-md mx-auto px-4 py-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="text-sm font-bold text-primary">{t('app_name')}</div>
            <h1 className="text-xl font-bold text-ink mt-0.5">
              {data.status === 'pending' || data.status === 'calling'
                ? t('worker.cover_title')
                : t('worker.result_title')}
            </h1>
          </div>
          <select
            aria-label={t('labels.language')}
            value={lang}
            onChange={(e) => setLang(e.target.value)}
            className="min-h-[48px] px-2 bg-surface border border-border rounded-md text-xs font-medium"
          >
            {languages.map((l) => (
              <option key={l.code} value={l.code}>
                {l.native_name}
              </option>
            ))}
          </select>
        </div>
      </header>

      <main className="max-w-md mx-auto px-4 py-4 space-y-4">
        {error && (
          <div role="alert" className="card border-danger text-danger text-sm">
            {error}
          </div>
        )}

        <div className="card space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold text-base">{t('worker.hello', { name: data.worker.name })}</span>
            <StatusBadge label={t(`cover_statuses.${data.status}`)} tone={coverStatusTone(data.status)} />
          </div>

          {data.confirmed_on_supervisor_device && (
            <StatusBadge label={t('labels.confirmed_on_supervisor_device')} tone="amber" />
          )}
          {data.confirmed_via_call && (
            <StatusBadge label={t('voice.confirmed_via_call')} tone="green" />
          )}
          {data.confirmed_via_voice_screen && (
            <StatusBadge label={t('voice.confirmed_via_voice_screen')} tone="green" />
          )}

          <div className="border-t border-border pt-3 space-y-1 text-sm">
            <div>
              <span className="font-semibold">{t('absence.date')}: </span>
              {data.date}
            </div>
            <div>
              <span className="font-semibold">{t('absence.shift')}: </span>
              {t(`shifts.${data.shift_id}`)} ({data.shift_start_time}–{data.shift_end_time})
            </div>
          </div>

          {(data.status === 'pending' || data.status === 'calling') && (
            <div className="space-y-3 pt-2">
              <p className="text-base font-medium leading-snug">{promptText}</p>
              <button
                type="button"
                disabled={ttsLoading}
                onClick={() => void loadTts()}
                className="btn-secondary w-full text-sm"
              >
                {ttsLoading ? t('labels.loading') : t('voice.hear_request')}
              </button>
              {ttsUrl && <audio controls autoPlay src={ttsUrl} className="w-full" />}
              {ttsError && <p className="text-xs text-warn font-medium">{ttsError}</p>}

              {/* In-app voice yes/no call screen */}
              {!recording && !processingVoice && !voiceDraft && (
                <button
                  type="button"
                  onClick={() => void startVoiceAnswer()}
                  className="btn-primary w-full text-base"
                >
                  {t('voice.speak_answer')}
                </button>
              )}

              {recording && (
                <button type="button" onClick={stopVoiceAnswer} className="btn-danger w-full text-base">
                  {t('voice.stop_recording')}
                </button>
              )}

              {processingVoice && (
                <div className="p-3 border border-border rounded-md text-center text-sm font-medium">
                  {t('voice.processing')}
                </div>
              )}

              {voiceDraft && (
                <div className="p-3 border border-primary rounded-md bg-bg space-y-3">
                  <div className="text-xs font-semibold text-ink/70">{t('voice.heard_label')}</div>
                  <p className="text-sm">{voiceDraft.transcript}</p>
                  <p className="text-sm font-semibold">{voiceDraft.repeat_back_text}</p>
                  {voiceDraft.repeat_back_audio_b64 && (
                    <audio
                      controls
                      autoPlay
                      className="w-full"
                      src={`data:audio/mpeg;base64,${voiceDraft.repeat_back_audio_b64}`}
                    />
                  )}
                  <div className="grid grid-cols-1 gap-2">
                    {voiceDraft.answer === 'yes' && (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void respond('accept', true)}
                        className="btn-ok w-full"
                      >
                        {t('voice.confirm_yes')}
                      </button>
                    )}
                    {voiceDraft.answer === 'no' && (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void respond('decline', true)}
                        className="btn-danger w-full"
                      >
                        {t('voice.confirm_no')}
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => {
                        setVoiceDraft(null);
                        void startVoiceAnswer();
                      }}
                      className="btn-secondary w-full"
                    >
                      {t('voice.try_again')}
                    </button>
                  </div>
                </div>
              )}

              <p className="text-xs text-ink/70">
                {t('absence.expires_at', { time: new Date(data.expires_at).toLocaleString() })}
              </p>
              <div className="grid grid-cols-1 gap-3 pt-1">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void respond('accept', false)}
                  className="btn-ok w-full text-base"
                >
                  {busy ? t('labels.loading') : t('worker.accept')}
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void respond('decline', false)}
                  className="btn-danger w-full text-base"
                >
                  {busy ? t('labels.loading') : t('worker.decline')}
                </button>
              </div>
            </div>
          )}

          {data.status === 'accepted' && !isConfirmed && (
            <div className="p-3 border border-ok rounded-md bg-bg text-sm space-y-1">
              <p className="font-semibold text-ok">{t('worker.waiting_partner')}</p>
              <p className="text-xs text-ink/80">
                {t('worker.current_machine')}: {currentMachinesText}
              </p>
            </div>
          )}

          {isConfirmed && (
            <div className="p-3 border border-ok rounded-md bg-bg text-sm space-y-1">
              <p className="font-semibold text-ok">
                {t('worker.confirmed_shift', { machine: currentMachinesText })}
              </p>
            </div>
          )}

          {data.status === 'declined' && (
            <div className="p-3 border border-border rounded-md bg-bg text-sm">
              <p>{t('worker.declined_note')}</p>
              <p className="text-xs text-ink/70 mt-1">
                {t('worker.current_machine')}: {currentMachinesText}
              </p>
            </div>
          )}

          {data.status === 'expired' && (
            <div className="p-3 border border-danger rounded-md bg-bg text-sm text-danger font-medium">
              {t('worker.expired_note')}
            </div>
          )}

          {data.status === 'cancelled' && (
            <div className="p-3 border border-warn rounded-md bg-bg text-sm space-y-1">
              <div className="font-semibold text-warn">{t('worker.cancelled_title')}</div>
              <p>{t(`cancellation_reasons.${data.cancelled_reason || 'superseded'}`)}</p>
              <p className="text-xs text-ink/70">
                {t('worker.current_machine')}: {currentMachinesText}
              </p>
            </div>
          )}
        </div>
      </main>
    </div>
  );
};
