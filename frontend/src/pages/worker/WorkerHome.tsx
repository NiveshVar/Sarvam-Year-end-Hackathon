import React, { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ApiError, getWorkerToken, setWorkerToken, workerApiRequest } from '../../api/client';
import { LiveCallPanel, type LiveCallConfig, type LiveTranscriptLine } from '../../components/LiveCallPanel';
import { StatusBadge, absenceStatusTone } from '../../components/StatusBadge';
import { useI18n } from '../../i18n/I18nProvider';

interface ShiftItem {
  assignment_id: number;
  date: string;
  shift_id: string;
  shift_start_time: string;
  shift_end_time: string;
  machine_id: string;
  absence_status: string | null;
}

interface AbsenceItem {
  id: number;
  date: string;
  shift_id: string;
  reason: string | null;
  status: string;
}

interface IncomingCall {
  id: number;
  token: string;
  status: string;
  date: string;
  shift_id: string;
  shift_start_time: string;
  shift_end_time: string;
  move: { from_machine_id: string | null; to_machine_id: string } | null;
  expires_at: string;
}

interface Dashboard {
  worker: { id: number; name: string; phone: string; language: string; ready_for_calls: boolean };
  today: string;
  upcoming_shifts: ShiftItem[];
  absences: AbsenceItem[];
  incoming_calls: IncomingCall[];
}

interface AgentDraft {
  audio_id: string;
  transcript: string;
  transcript_lang: string;
  extraction: {
    intent: string;
    date_iso: string | null;
    shift_id: string | null;
    reason: string | null;
  };
  ready_to_confirm: boolean;
  readback_text: string;
  readback_audio_b64: string | null;
}

interface ReplyDraft {
  audio_id: string;
  transcript: string;
  answer: 'yes' | 'no' | 'unclear';
  repeat_back_text: string;
  repeat_back_audio_b64: string | null;
}

function playGentleRingtone(ctx: AudioContext): void {
  try {
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = 'sine';
    osc.frequency.value = 660;
    gain.gain.setValueAtTime(0.08, ctx.currentTime);
    gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.55);
    osc.connect(gain);
    gain.connect(ctx.destination);
    osc.start();
    osc.stop(ctx.currentTime + 0.55);
  } catch {
    // Ignore autoplay restriction errors
  }
}

export const WorkerHomePage: React.FC = () => {
  const { t, lang, languages, setLang } = useI18n();
  const navigate = useNavigate();
  const [data, setData] = useState<Dashboard | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [readyCalls, setReadyCalls] = useState(false);

  // Incoming call UI state
  const [answeredCallId, setAnsweredCallId] = useState<number | null>(null);
  const [callTtsUrl, setCallTtsUrl] = useState<string | null>(null);
  const [replyDraft, setReplyDraft] = useState<ReplyDraft | null>(null);
  const [liveCoverConfig, setLiveCoverConfig] = useState<LiveCallConfig | null>(null);
  const [liveCoverTranscript, setLiveCoverTranscript] = useState<string | null>(null);
  const [liveCoverAnswer, setLiveCoverAnswer] = useState<'yes' | 'no' | 'unclear' | null>(null);
  const [callBusy, setCallBusy] = useState(false);

  // Outbound "Call agent" leave-request UI state
  const [showForm, setShowForm] = useState(false);
  const [formDate, setFormDate] = useState('');
  const [formShift, setFormShift] = useState('morning');
  const [formReason, setFormReason] = useState('');
  const [recordingMode, setRecordingMode] = useState<'none' | 'agent' | 'reply'>('none');
  const [liveLeaveConfig, setLiveLeaveConfig] = useState<LiveCallConfig | null>(null);
  const [processingVoice, setProcessingVoice] = useState(false);
  const [agentDraft, setAgentDraft] = useState<AgentDraft | null>(null);

  const audioCtxRef = useRef<AudioContext | null>(null);
  const recorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const streamRef = useRef<MediaStream | null>(null);
  const lastRungCallRef = useRef<number | null>(null);

  const load = useCallback(async () => {
    try {
      const res = await workerApiRequest<Dashboard>('/api/worker/me');
      setData(res);
      setReadyCalls(res.worker.ready_for_calls);
      setFormDate((prev) => prev || res.upcoming_shifts[0]?.date || res.today);
      setError(null);
    } catch (err) {
      if (err instanceof ApiError && (err.status === 401 || err.status === 403)) {
        setWorkerToken(null);
        navigate('/login');
        return;
      }
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setLoading(false);
    }
  }, [navigate, t]);

  useEffect(() => {
    void load();
  }, [load]);

  // Poll every 4 seconds while page is open (paused during recording or live call)
  useEffect(() => {
    const id = window.setInterval(() => {
      if (!document.hidden && recordingMode === 'none' && !liveLeaveConfig && !liveCoverConfig) {
        void load();
      }
    }, 4000);
    return () => window.clearInterval(id);
  }, [load, recordingMode, liveLeaveConfig, liveCoverConfig]);

  // Ring when a new incoming call arrives and Ready for calls is enabled
  const incomingCall = data?.incoming_calls[0] || null;
  useEffect(() => {
    if (!incomingCall) {
      lastRungCallRef.current = null;
      return;
    }
    if (readyCalls && audioCtxRef.current && lastRungCallRef.current !== incomingCall.id) {
      lastRungCallRef.current = incomingCall.id;
      playGentleRingtone(audioCtxRef.current);
    }
  }, [incomingCall, readyCalls]);

  useEffect(() => {
    return () => {
      if (callTtsUrl) URL.revokeObjectURL(callTtsUrl);
      if (streamRef.current) streamRef.current.getTracks().forEach((tr) => tr.stop());
    };
  }, [callTtsUrl]);

  const handleToggleReady = async () => {
    const next = !readyCalls;
    try {
      if (next && typeof AudioContext !== 'undefined') {
        if (!audioCtxRef.current) audioCtxRef.current = new AudioContext();
        await audioCtxRef.current.resume();
        playGentleRingtone(audioCtxRef.current);
      }
      await workerApiRequest('/api/worker/me/ready', {
        method: 'POST',
        body: JSON.stringify({ ready_for_calls: next }),
      });
      setReadyCalls(next);
    } catch {
      setError(t('labels.error'));
    }
  };

  const handleAnswerIncoming = async (call: IncomingCall) => {
    setAnsweredCallId(call.id);
    setReplyDraft(null);
    setLiveCoverTranscript(null);
    setLiveCoverAnswer(null);
    setLiveCoverConfig(null);
    setError(null);
    // Try true live two-way Sarvam Voice Agent call first
    try {
      const cfg = await workerApiRequest<LiveCallConfig>(
        `/api/worker/me/calls/${call.id}/live-config?lang=${encodeURIComponent(lang)}`,
      );
      if (cfg.configured) {
        setLiveCoverConfig(cfg);
        return;
      }
    } catch {
      // Fall back to voice-note / buttons below
    }
    const token = getWorkerToken();
    try {
      const res = await fetch(`/api/worker/me/calls/${call.id}/tts`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (res.ok) {
        const blob = await res.blob();
        if (callTtsUrl) URL.revokeObjectURL(callTtsUrl);
        setCallTtsUrl(URL.createObjectURL(blob));
      }
    } catch {
      // Text prompt remains visible
    }
  };

  const handleStartCallAgent = async () => {
    setError(null);
    setNotice(null);
    setAgentDraft(null);
    setShowForm(false);
    try {
      const cfg = await workerApiRequest<LiveCallConfig>(
        `/api/worker/me/live-leave-config?lang=${encodeURIComponent(lang)}`,
      );
      if (cfg.configured) {
        setLiveLeaveConfig(cfg);
        return;
      }
    } catch {
      // Fall back to recording or form
    }
    void startRecording('agent');
  };

  const handleLiveLeaveFinished = async (messages: LiveTranscriptLine[]) => {
    setLiveLeaveConfig(null);
    if (messages.length === 0) {
      setError(t('voice.live_call_no_speech'));
      setShowForm(true);
      return;
    }
    setProcessingVoice(true);
    try {
      const ext = await workerApiRequest<{
        transcript: string;
        extraction: { intent: string; date_iso: string | null; shift_id: string | null; reason: string | null };
        ready_to_confirm: boolean;
      }>('/api/worker/me/live-leave-extract', {
        method: 'POST',
        body: JSON.stringify({ messages }),
      });
      const dateIso = ext.extraction.date_iso;
      const shiftId = ext.extraction.shift_id;
      const reason = ext.extraction.reason;
      if (dateIso) setFormDate(dateIso);
      if (shiftId) setFormShift(shiftId);
      if (reason) setFormReason(reason);
      const readback =
        dateIso && shiftId
          ? reason
            ? t('voice.readback_with_reason', { date: dateIso, shift: t(`shifts.${shiftId}`), reason })
            : t('voice.readback_no_reason', { date: dateIso, shift: t(`shifts.${shiftId}`) })
          : t('voice.ask_missing');
      setAgentDraft({
        audio_id: '',
        transcript: ext.transcript,
        transcript_lang: lang || data?.worker.language || 'ta',
        extraction: ext.extraction,
        ready_to_confirm: ext.ready_to_confirm,
        readback_text: readback,
        readback_audio_b64: null,
      });
    } catch (err) {
      setError(err instanceof Error ? err.message : t('voice.live_call_error'));
      setShowForm(true);
    } finally {
      setProcessingVoice(false);
    }
  };

  const handleLiveCoverFinished = async (callId: number, messages: LiveTranscriptLine[], vars: Record<string, string>) => {
    setLiveCoverConfig(null);
    if (messages.length === 0) {
      setError(t('voice.live_call_no_speech'));
      return;
    }
    setProcessingVoice(true);
    try {
      const ext = await workerApiRequest<{ transcript: string; answer: 'yes' | 'no' | 'unclear' }>(
        `/api/worker/me/calls/${callId}/live-extract`,
        {
          method: 'POST',
          body: JSON.stringify({ messages }),
        },
      );
      setLiveCoverTranscript(ext.transcript);
      const varAns = (vars.answer || '').trim().toLowerCase();
      if (varAns === 'yes' || varAns === 'no') {
        setLiveCoverAnswer(varAns);
      } else {
        setLiveCoverAnswer(ext.answer);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : t('voice.live_call_error'));
    } finally {
      setProcessingVoice(false);
    }
  };

  const startRecording = async (target: 'agent' | 'reply', callId?: number) => {
    if (!navigator.mediaDevices || typeof MediaRecorder === 'undefined') {
      setError(t('voice.mic_unavailable'));
      if (target === 'agent') setShowForm(true);
      return;
    }
    setError(null);
    setNotice(null);
    if (target === 'agent') setAgentDraft(null);
    if (target === 'reply') setReplyDraft(null);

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
        setRecordingMode('none');
        if (blob.size === 0) return;

        setProcessingVoice(true);
        const token = getWorkerToken();
        const form = new FormData();
        const ext = blob.type.includes('ogg') ? 'ogg' : blob.type.includes('mp4') ? 'm4a' : 'webm';
        form.append('file', blob, `clip.${ext}`);
        try {
          if (target === 'agent') {
            const res = await fetch('/api/worker/me/call-agent-turn', {
              method: 'POST',
              headers: token ? { Authorization: `Bearer ${token}` } : {},
              body: form,
            });
            if (!res.ok) {
              let detailMsg = t('voice.audio_unavailable');
              try {
                const errJson = await res.json();
                const d = errJson?.detail;
                if (d?.message || d?.code) detailMsg = String(d.message || d.code);
              } catch {
                // Keep default message
              }
              setError(detailMsg);
              setShowForm(true);
              return;
            }
            const d = (await res.json()) as AgentDraft;
            setAgentDraft(d);
            if (d.extraction.date_iso) setFormDate(d.extraction.date_iso);
            if (d.extraction.shift_id) setFormShift(d.extraction.shift_id);
            if (d.extraction.reason) setFormReason(d.extraction.reason);
          } else if (callId) {
            const res = await fetch(`/api/worker/me/calls/${callId}/voice-answer`, {
              method: 'POST',
              headers: token ? { Authorization: `Bearer ${token}` } : {},
              body: form,
            });
            if (!res.ok) {
              setError(t('voice.audio_unavailable'));
              return;
            }
            setReplyDraft((await res.json()) as ReplyDraft);
          }
        } catch {
          setError(t('voice.audio_unavailable'));
          if (target === 'agent') setShowForm(true);
        } finally {
          setProcessingVoice(false);
        }
      };

      recorder.start();
      setRecordingMode(target);
      window.setTimeout(() => {
        if (recorderRef.current && recorderRef.current.state === 'recording') {
          recorderRef.current.stop();
        }
      }, target === 'agent' ? 30000 : 12000);
    } catch {
      setError(t('voice.mic_unavailable'));
      if (target === 'agent') setShowForm(true);
    }
  };

  const stopRecording = () => {
    if (recorderRef.current && recorderRef.current.state === 'recording') {
      recorderRef.current.stop();
    }
  };

  const submitLeaveRequest = async (e: React.FormEvent, useAgentDraft: boolean) => {
    e.preventDefault();
    if (!formDate || !formShift) return;
    setCallBusy(true);
    setError(null);
    setNotice(null);
    try {
      await workerApiRequest('/api/worker/me/requests', {
        method: 'POST',
        body: JSON.stringify({
          date: formDate,
          shift_id: formShift,
          reason: formReason.trim() || null,
          audio_id: useAgentDraft && agentDraft?.audio_id ? agentDraft.audio_id : null,
          transcript: useAgentDraft && agentDraft ? agentDraft.transcript : null,
          transcript_lang: useAgentDraft && agentDraft ? agentDraft.transcript_lang : null,
        }),
      });
      setAgentDraft(null);
      setShowForm(false);
      setFormReason('');
      setNotice(t('worker.absence_reported'));
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setCallBusy(false);
    }
  };

  const respondToCall = async (callId: number, decision: 'accept' | 'decline', viaVoice: boolean) => {
    setCallBusy(true);
    setError(null);
    try {
      await workerApiRequest(`/api/worker/me/calls/${callId}/respond`, {
        method: 'POST',
        body: JSON.stringify({
          decision,
          via_voice_screen: viaVoice,
          reply_transcript: viaVoice
            ? liveCoverTranscript || (replyDraft ? replyDraft.transcript : null)
            : null,
          reply_audio_id: viaVoice && replyDraft ? replyDraft.audio_id : null,
        }),
      });
      setAnsweredCallId(null);
      setReplyDraft(null);
      setLiveCoverConfig(null);
      setLiveCoverTranscript(null);
      setLiveCoverAnswer(null);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setCallBusy(false);
    }
  };

  const logout = () => {
    setWorkerToken(null);
    navigate('/login');
  };

  if (loading && !data) {
    return (
      <div className="min-h-screen bg-bg p-4 flex items-center justify-center">
        <div className="card w-full max-w-md text-sm text-center">{t('labels.loading')}</div>
      </div>
    );
  }
  if (!data) return null;

  const incomingPrompt = (call: IncomingCall) => {
    if (!call.move) return '';
    if (call.move.from_machine_id) {
      return t('worker.swap_prompt_with_time', {
        date: call.date,
        shift: t(`shifts.${call.shift_id}`),
        start: call.shift_start_time,
        end: call.shift_end_time,
        from: t(`machines.${call.move.from_machine_id}`),
        to: t(`machines.${call.move.to_machine_id}`),
      });
    }
    return t('worker.direct_prompt_with_time', {
      date: call.date,
      shift: t(`shifts.${call.shift_id}`),
      start: call.shift_start_time,
      end: call.shift_end_time,
      machine: t(`machines.${call.move.to_machine_id}`),
    });
  };

  return (
    <div className="min-h-screen bg-bg text-ink">
      <header className="bg-surface border-b border-border">
        <div className="max-w-md mx-auto px-4 py-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="text-xs font-bold text-primary">{t('app_name')}</div>
            <h1 className="text-lg font-bold">{t('worker.hello', { name: data.worker.name })}</h1>
          </div>
          <div className="flex items-center gap-2">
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
            <button type="button" onClick={logout} className="btn-secondary text-xs">
              {t('labels.logout')}
            </button>
          </div>
        </div>
      </header>

      <main className="max-w-md mx-auto px-4 py-4 space-y-4">
        {error && (
          <div role="alert" className="card border-danger text-danger text-sm">
            {error}
          </div>
        )}
        {notice && <div className="card border-ok text-ok text-sm font-medium">{notice}</div>}

        {/* Incoming call screen */}
        {incomingCall && (
          <section className="card border-2 border-primary space-y-3">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-lg font-bold text-primary">{t('voice.incoming_call')}</h2>
              <StatusBadge label={t('cover_statuses.calling')} tone="amber" />
            </div>

            {answeredCallId !== incomingCall.id ? (
              <div className="space-y-3">
                <p className="text-sm">{t('voice.ready_for_calls_note')}</p>
                <button
                  type="button"
                  onClick={() => void handleAnswerIncoming(incomingCall)}
                  className="btn-ok w-full text-base"
                >
                  {t('voice.answer_call')}
                </button>
              </div>
            ) : liveCoverConfig ? (
              <LiveCallPanel
                config={liveCoverConfig}
                title={t('voice.incoming_call')}
                onFinished={(msgs, vars) => void handleLiveCoverFinished(incomingCall.id, msgs, vars)}
                onError={(msg) => {
                  setLiveCoverConfig(null);
                  setError(msg);
                }}
              />
            ) : (
              <div className="space-y-3">
                <p className="text-base font-medium leading-snug">{incomingPrompt(incomingCall)}</p>
                {callTtsUrl && <audio controls autoPlay src={callTtsUrl} className="w-full" />}

                {liveCoverTranscript && !processingVoice && (
                  <div className="p-3 border border-primary rounded-md bg-bg space-y-2">
                    <div className="text-xs font-semibold text-ink/70">{t('voice.heard_label')}</div>
                    <p className="text-sm whitespace-pre-line">{liveCoverTranscript}</p>
                    <p className="text-sm font-semibold">
                      {liveCoverAnswer === 'yes'
                        ? t('voice.repeat_yes')
                        : liveCoverAnswer === 'no'
                          ? t('voice.repeat_no')
                          : t('voice.repeat_unclear')}
                    </p>
                    {liveCoverAnswer === 'yes' && (
                      <button
                        type="button"
                        disabled={callBusy}
                        onClick={() => void respondToCall(incomingCall.id, 'accept', true)}
                        className="btn-ok w-full"
                      >
                        {t('voice.confirm_yes')}
                      </button>
                    )}
                    {liveCoverAnswer === 'no' && (
                      <button
                        type="button"
                        disabled={callBusy}
                        onClick={() => void respondToCall(incomingCall.id, 'decline', true)}
                        className="btn-danger w-full"
                      >
                        {t('voice.confirm_no')}
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => void handleAnswerIncoming(incomingCall)}
                      className="btn-secondary w-full"
                    >
                      {t('voice.try_again')}
                    </button>
                  </div>
                )}

                {recordingMode === 'reply' ? (
                  <button type="button" onClick={stopRecording} className="btn-danger w-full">
                    {t('voice.stop_recording')}
                  </button>
                ) : processingVoice ? (
                  <div className="text-sm text-center font-medium">{t('voice.processing')}</div>
                ) : replyDraft ? (
                  <div className="p-3 border border-primary rounded-md bg-bg space-y-2">
                    <div className="text-xs font-semibold text-ink/70">{t('voice.heard_label')}</div>
                    <p className="text-sm">{replyDraft.transcript}</p>
                    <p className="text-sm font-semibold">{replyDraft.repeat_back_text}</p>
                    {replyDraft.repeat_back_audio_b64 && (
                      <audio
                        controls
                        autoPlay
                        className="w-full"
                        src={`data:audio/mpeg;base64,${replyDraft.repeat_back_audio_b64}`}
                      />
                    )}
                    {replyDraft.answer === 'yes' && (
                      <button
                        type="button"
                        disabled={callBusy}
                        onClick={() => void respondToCall(incomingCall.id, 'accept', true)}
                        className="btn-ok w-full"
                      >
                        {t('voice.confirm_yes')}
                      </button>
                    )}
                    {replyDraft.answer === 'no' && (
                      <button
                        type="button"
                        disabled={callBusy}
                        onClick={() => void respondToCall(incomingCall.id, 'decline', true)}
                        className="btn-danger w-full"
                      >
                        {t('voice.confirm_no')}
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => void startRecording('reply', incomingCall.id)}
                      className="btn-secondary w-full"
                    >
                      {t('voice.try_again')}
                    </button>
                  </div>
                ) : (
                  <button
                    type="button"
                    onClick={() => void startRecording('reply', incomingCall.id)}
                    className="btn-primary w-full"
                  >
                    {t('voice.speak_answer')}
                  </button>
                )}

                <div className="grid grid-cols-2 gap-2">
                  <button
                    type="button"
                    disabled={callBusy}
                    onClick={() => void respondToCall(incomingCall.id, 'accept', false)}
                    className="btn-ok w-full text-sm"
                  >
                    {t('worker.accept')}
                  </button>
                  <button
                    type="button"
                    disabled={callBusy}
                    onClick={() => void respondToCall(incomingCall.id, 'decline', false)}
                    className="btn-danger w-full text-sm"
                  >
                    {t('voice.decline_call')}
                  </button>
                </div>
              </div>
            )}
          </section>
        )}

        {/* Ready for calls toggle */}
        <section className="card space-y-2">
          <button
            type="button"
            onClick={() => void handleToggleReady()}
            className={readyCalls ? 'btn-ok w-full text-sm' : 'btn-secondary w-full text-sm'}
          >
            {readyCalls ? t('voice.ready_for_calls_on') : t('voice.ready_for_calls')}
          </button>
          <p className="text-xs text-ink/70">{t('voice.ready_for_calls_note')}</p>
        </section>

        {/* Call agent / typed leave request */}
        <section className="space-y-2">
          {liveLeaveConfig && (
            <LiveCallPanel
              config={liveLeaveConfig}
              title={t('voice.call_agent')}
              onFinished={(msgs) => void handleLiveLeaveFinished(msgs)}
              onError={(msg) => {
                setLiveLeaveConfig(null);
                setError(msg);
                setShowForm(true);
              }}
            />
          )}

          {!liveLeaveConfig && !agentDraft && !showForm && recordingMode !== 'agent' && !processingVoice && (
            <div className="grid grid-cols-1 gap-2">
              <button type="button" onClick={() => void handleStartCallAgent()} className="btn-primary w-full text-base">
                {t('voice.call_agent')}
              </button>
              <button type="button" onClick={() => setShowForm(true)} className="btn-secondary w-full text-sm">
                {t('voice.use_form_instead')}
              </button>
            </div>
          )}

          {recordingMode === 'agent' && (
            <div className="card border-danger space-y-2 text-center">
              <p className="text-sm font-semibold text-danger">{t('voice.call_agent')}...</p>
              <button type="button" onClick={stopRecording} className="btn-danger w-full">
                {t('voice.stop_recording')}
              </button>
            </div>
          )}

          {processingVoice && recordingMode === 'none' && !answeredCallId && (
            <div className="card text-center text-sm font-medium">{t('voice.processing')}</div>
          )}

          {agentDraft && (
            <form onSubmit={(e) => void submitLeaveRequest(e, true)} className="card border-primary space-y-3">
              <h2 className="text-base font-bold text-primary">{t('voice.understood_label')}</h2>
              <div className="p-2 border border-border rounded bg-bg text-sm">
                <div className="text-xs font-semibold text-ink/70">{t('voice.heard_label')}</div>
                <p className="whitespace-pre-line">{agentDraft.transcript}</p>
              </div>
              <p className="text-sm font-medium">
                {agentDraft.ready_to_confirm ? agentDraft.readback_text : t('voice.ask_missing')}
              </p>
              {agentDraft.readback_audio_b64 && (
                <audio
                  controls
                  autoPlay
                  className="w-full"
                  src={`data:audio/mpeg;base64,${agentDraft.readback_audio_b64}`}
                />
              )}
              <div>
                <label className="block text-sm font-medium mb-1">{t('absence.date')}</label>
                <input
                  type="date"
                  value={formDate}
                  onChange={(e) => setFormDate(e.target.value)}
                  className="input-field text-sm"
                  required
                />
              </div>
              <div>
                <label className="block text-sm font-medium mb-1">{t('absence.shift')}</label>
                <select
                  value={formShift}
                  onChange={(e) => setFormShift(e.target.value)}
                  className="input-field text-sm"
                >
                  <option value="morning">{t('shifts.morning')}</option>
                  <option value="afternoon">{t('shifts.afternoon')}</option>
                  <option value="night">{t('shifts.night')}</option>
                </select>
              </div>
              <div>
                <label className="block text-sm font-medium mb-1">{t('worker.reason_optional')}</label>
                <input
                  type="text"
                  value={formReason}
                  onChange={(e) => setFormReason(e.target.value)}
                  className="input-field text-sm"
                />
              </div>
              <button type="submit" disabled={callBusy} className="btn-ok w-full">
                {t('voice.confirm_and_send')}
              </button>
              <button type="button" onClick={() => void handleStartCallAgent()} className="btn-secondary w-full">
                {t('voice.try_again')}
              </button>
            </form>
          )}

          {showForm && (
            <form onSubmit={(e) => void submitLeaveRequest(e, false)} className="card border-danger space-y-3">
              <h2 className="text-base font-bold">{t('worker.report_title')}</h2>
              <div>
                <label className="block text-sm font-medium mb-1">{t('absence.date')}</label>
                <input
                  type="date"
                  value={formDate}
                  onChange={(e) => setFormDate(e.target.value)}
                  className="input-field text-sm"
                  required
                />
              </div>
              <div>
                <label className="block text-sm font-medium mb-1">{t('absence.shift')}</label>
                <select
                  value={formShift}
                  onChange={(e) => setFormShift(e.target.value)}
                  className="input-field text-sm"
                >
                  <option value="morning">{t('shifts.morning')}</option>
                  <option value="afternoon">{t('shifts.afternoon')}</option>
                  <option value="night">{t('shifts.night')}</option>
                </select>
              </div>
              <div>
                <label className="block text-sm font-medium mb-1">{t('worker.reason_optional')}</label>
                <input
                  type="text"
                  value={formReason}
                  onChange={(e) => setFormReason(e.target.value)}
                  className="input-field text-sm"
                />
              </div>
              <div className="grid grid-cols-2 gap-2">
                <button type="button" onClick={() => setShowForm(false)} className="btn-secondary w-full">
                  {t('labels.cancel')}
                </button>
                <button type="submit" disabled={callBusy} className="btn-danger w-full">
                  {t('worker.submit_absence')}
                </button>
              </div>
            </form>
          )}
        </section>

        {/* My leave requests */}
        <section className="space-y-2">
          <h2 className="text-base font-semibold text-primary">{t('voice.my_leave_requests')}</h2>
          {data.absences.length === 0 ? (
            <div className="card text-sm text-ink/70">{t('voice.no_leave_requests')}</div>
          ) : (
            <div className="space-y-2">
              {data.absences.map((ab) => (
                <div key={ab.id} className="card flex flex-wrap items-center justify-between gap-2">
                  <div className="text-sm">
                    <div className="font-semibold">{ab.date}</div>
                    <div>{t(`shifts.${ab.shift_id}`)}</div>
                  </div>
                  <StatusBadge label={t(`absence_statuses.${ab.status}`)} tone={absenceStatusTone(ab.status)} />
                </div>
              ))}
            </div>
          )}
        </section>

        {/* My shifts */}
        <section className="space-y-2">
          <h2 className="text-base font-semibold text-primary">{t('worker.my_shifts')}</h2>
          {data.upcoming_shifts.length === 0 ? (
            <div className="card text-sm text-ink/70">{t('worker.no_upcoming_shifts')}</div>
          ) : (
            <div className="space-y-2">
              {data.upcoming_shifts.map((s) => (
                <div key={s.assignment_id} className="card space-y-1">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="font-semibold text-base">{s.date}</span>
                    {s.absence_status && (
                      <StatusBadge
                        label={t(`absence_statuses.${s.absence_status}`)}
                        tone={absenceStatusTone(s.absence_status)}
                      />
                    )}
                  </div>
                  <div className="text-sm">
                    {t(`shifts.${s.shift_id}`)} ({s.shift_start_time}–{s.shift_end_time})
                  </div>
                  <div className="text-sm font-medium text-primary">{t(`machines.${s.machine_id}`)}</div>
                </div>
              ))}
            </div>
          )}
        </section>
      </main>
    </div>
  );
};
