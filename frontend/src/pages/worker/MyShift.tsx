import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { ApiError, apiRequest } from '../../api/client';
import { StatusBadge, absenceStatusTone, coverStatusTone } from '../../components/StatusBadge';
import { useI18n } from '../../i18n/I18nProvider';

interface PortalShift {
  assignment_id: number;
  date: string;
  shift_id: string;
  shift_start_time: string;
  shift_end_time: string;
  machine_id: string;
  absence_id: number | null;
  absence_status: string | null;
}

interface PortalCover {
  id: number;
  token: string;
  status: string;
  cancelled_reason: string | null;
  date: string;
  shift_id: string;
  move: { from_machine_id: string | null; to_machine_id: string } | null;
}

interface PortalData {
  worker: { id: number; name: string; language: string };
  link_expires_at: string;
  upcoming_shifts: PortalShift[];
  cover_requests: PortalCover[];
}

interface VoiceDraft {
  audio_id: string;
  transcript: string;
  transcript_lang: string;
  extraction: {
    intent: string;
    date_iso: string | null;
    shift_id: string | null;
    reason: string | null;
    unclear_fields: string[];
  };
  needs_clarification: boolean;
  readback_text: string;
  readback_audio_b64: string | null;
}

const MAX_RECORD_SECONDS = 30;

export const MyShiftPage: React.FC = () => {
  const { token } = useParams<{ token: string }>();
  const { t, lang, languages, setLang } = useI18n();
  const didInitLangRef = useRef(false);
  const [data, setData] = useState<PortalData | null>(null);
  const [loading, setLoading] = useState(true);
  const [invalidLink, setInvalidLink] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [showForm, setShowForm] = useState(false);
  const [selectedSlot, setSelectedSlot] = useState('');
  const [reason, setReason] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [reportedMsg, setReportedMsg] = useState<string | null>(null);

  // Voice recording state
  const [recording, setRecording] = useState(false);
  const [recordSeconds, setRecordSeconds] = useState(0);
  const [processingVoice, setProcessingVoice] = useState(false);
  const [voiceNotice, setVoiceNotice] = useState<string | null>(null);
  const [draft, setDraft] = useState<VoiceDraft | null>(null);
  const [draftDate, setDraftDate] = useState('');
  const [draftShift, setDraftShift] = useState('morning');
  const [draftReason, setDraftReason] = useState('');

  const recorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const timerRef = useRef<number | null>(null);
  const streamRef = useRef<MediaStream | null>(null);

  const stopTimerAndTracks = () => {
    if (timerRef.current !== null) {
      window.clearInterval(timerRef.current);
      timerRef.current = null;
    }
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((tr) => tr.stop());
      streamRef.current = null;
    }
  };

  useEffect(() => {
    return () => {
      stopTimerAndTracks();
    };
  }, []);

  const load = useCallback(async () => {
    if (!token) return;
    setLoading(true);
    setError(null);
    setInvalidLink(false);
    try {
      const res = await apiRequest<PortalData>(`/api/worker/portal/${token}`, {}, false);
      setData(res);
      if (!didInitLangRef.current) {
        didInitLangRef.current = true;
        setLang(res.worker.language);
      }
      const firstOpen = res.upcoming_shifts.find((s) => !s.absence_id);
      if (firstOpen) {
        setSelectedSlot(`${firstOpen.date}|${firstOpen.shift_id}`);
        setDraftDate(firstOpen.date);
        setDraftShift(firstOpen.shift_id);
      }
    } catch (err) {
      if (err instanceof ApiError && (err.status === 404 || err.status === 410)) {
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

  const uploadVoiceBlob = async (blob: Blob) => {
    if (!token) return;
    setProcessingVoice(true);
    setVoiceNotice(null);
    setDraft(null);
    try {
      const form = new FormData();
      const ext = blob.type.includes('ogg') ? 'ogg' : blob.type.includes('mp4') ? 'm4a' : 'webm';
      form.append('file', blob, `recording.${ext}`);
      const res = await fetch(`/api/worker/portal/${token}/voice-draft`, { method: 'POST', body: form });
      if (!res.ok) {
        setVoiceNotice(t('voice.audio_unavailable'));
        setShowForm(true);
        return;
      }
      const d = (await res.json()) as VoiceDraft;
      setDraft(d);
      setDraftDate(d.extraction.date_iso || draftDate || new Date().toISOString().slice(0, 10));
      setDraftShift(d.extraction.shift_id || draftShift || 'morning');
      setDraftReason(d.extraction.reason || '');
    } catch {
      setVoiceNotice(t('voice.audio_unavailable'));
      setShowForm(true);
    } finally {
      setProcessingVoice(false);
    }
  };

  const startRecording = async () => {
    if (!navigator.mediaDevices || typeof MediaRecorder === 'undefined') {
      setVoiceNotice(t('voice.mic_unavailable'));
      setShowForm(true);
      return;
    }
    setVoiceNotice(null);
    setDraft(null);
    setShowForm(false);
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      chunksRef.current = [];
      const recorder = new MediaRecorder(stream);
      recorderRef.current = recorder;

      recorder.ondataavailable = (ev) => {
        if (ev.data && ev.data.size > 0) chunksRef.current.push(ev.data);
      };
      recorder.onstop = () => {
        const mime = recorder.mimeType || 'audio/webm';
        const blob = new Blob(chunksRef.current, { type: mime });
        stopTimerAndTracks();
        setRecording(false);
        setRecordSeconds(0);
        if (blob.size > 0) {
          void uploadVoiceBlob(blob);
        } else {
          setVoiceNotice(t('voice.audio_unavailable'));
          setShowForm(true);
        }
      };

      recorder.start();
      setRecording(true);
      setRecordSeconds(0);
      timerRef.current = window.setInterval(() => {
        setRecordSeconds((prev) => {
          if (prev + 1 >= MAX_RECORD_SECONDS) {
            if (recorderRef.current && recorderRef.current.state === 'recording') {
              recorderRef.current.stop();
            }
            return MAX_RECORD_SECONDS;
          }
          return prev + 1;
        });
      }, 1000);
    } catch {
      stopTimerAndTracks();
      setVoiceNotice(t('voice.mic_unavailable'));
      setShowForm(true);
    }
  };

  const stopRecording = () => {
    if (recorderRef.current && recorderRef.current.state === 'recording') {
      recorderRef.current.stop();
    }
  };

  const handleConfirmVoice = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!token || !draft || !draftDate || !draftShift) return;
    setSubmitting(true);
    setError(null);
    setReportedMsg(null);
    try {
      await apiRequest(
        `/api/worker/portal/${token}/voice-confirm`,
        {
          method: 'POST',
          body: JSON.stringify({
            audio_id: draft.audio_id,
            date: draftDate,
            shift_id: draftShift,
            reason: draftReason.trim() || null,
            transcript: draft.transcript,
            transcript_lang: draft.transcript_lang,
          }),
        },
        false,
      );
      setDraft(null);
      setReportedMsg(t('worker.absence_reported'));
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setSubmitting(false);
    }
  };

  const handleSubmitAbsence = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!token || !selectedSlot) return;
    const [date, shift_id] = selectedSlot.split('|');
    setSubmitting(true);
    setError(null);
    setReportedMsg(null);
    try {
      await apiRequest(
        `/api/worker/portal/${token}/absences`,
        {
          method: 'POST',
          body: JSON.stringify({ date, shift_id, reason: reason.trim() || null }),
        },
        false,
      );
      setShowForm(false);
      setReason('');
      setReportedMsg(t('worker.absence_reported'));
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setSubmitting(false);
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
          <p className="text-sm text-ink">{t('worker.link_invalid_body')}</p>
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

  const availableShifts = data.upcoming_shifts.filter((s) => !s.absence_id);

  return (
    <div className="min-h-screen bg-bg text-ink">
      <header className="bg-surface border-b border-border">
        <div className="max-w-md mx-auto px-4 py-3 flex flex-wrap items-center justify-between gap-2">
          <div>
            <div className="text-sm font-bold text-primary">{t('app_name')}</div>
            <h1 className="text-xl font-bold text-ink mt-0.5">{t('worker.hello', { name: data.worker.name })}</h1>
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
        {voiceNotice && (
          <div role="alert" className="card border-warn text-warn text-sm font-medium">
            {voiceNotice}
          </div>
        )}
        {reportedMsg && (
          <div className="card border-ok text-ok text-sm font-medium">{reportedMsg}</div>
        )}

        {/* Open cover requests or cancellation notices */}
        {data.cover_requests.length > 0 && (
          <section className="space-y-2">
            <h2 className="text-base font-semibold text-primary">{t('worker.open_requests')}</h2>
            {data.cover_requests.map((req) => (
              <div
                key={req.id}
                className={`card space-y-2 ${req.status === 'cancelled' ? 'border-warn' : req.status === 'pending' || req.status === 'calling' ? 'border-primary' : ''}`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-sm font-semibold">
                    {req.date} · {t(`shifts.${req.shift_id}`)}
                  </span>
                  <StatusBadge label={t(`cover_statuses.${req.status}`)} tone={coverStatusTone(req.status)} />
                </div>
                {req.status === 'cancelled' && (
                  <p className="text-xs text-warn font-medium">
                    {t(`cancellation_reasons.${req.cancelled_reason || 'superseded'}`)}
                  </p>
                )}
                <Link to={`/w/cover/${req.token}`} className="btn btn-primary w-full text-sm">
                  {t('worker.review_request')}
                </Link>
              </div>
            ))}
          </section>
        )}

        {/* Upcoming shifts */}
        <section className="space-y-2">
          <h2 className="text-base font-semibold text-primary">{t('worker.my_shifts')}</h2>
          {data.upcoming_shifts.length === 0 ? (
            <div className="card text-sm text-ink/70">{t('worker.no_upcoming_shifts')}</div>
          ) : (
            <div className="space-y-2">
              {data.upcoming_shifts.map((s) => (
                <div key={s.assignment_id} className="card space-y-1.5">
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

        {/* Voice + typed absence report actions */}
        {availableShifts.length > 0 && !showForm && !draft && (
          <div className="space-y-2">
            {!recording && !processingVoice && (
              <>
                <button type="button" onClick={() => void startRecording()} className="btn-primary w-full text-base">
                  {t('voice.speak_button')}
                </button>
                <button type="button" onClick={() => setShowForm(true)} className="btn-danger w-full text-base">
                  {t('worker.cant_come')}
                </button>
              </>
            )}

            {recording && (
              <div className="card border-danger space-y-3 text-center">
                <p className="text-sm font-semibold text-danger">
                  {t('voice.recording_seconds', { seconds: recordSeconds })}
                </p>
                <button type="button" onClick={stopRecording} className="btn-danger w-full">
                  {t('voice.stop_recording')}
                </button>
              </div>
            )}

            {processingVoice && (
              <div className="card text-sm text-center font-medium">{t('voice.processing')}</div>
            )}
          </div>
        )}

        {/* Voice confirmation screen before saving */}
        {draft && (
          <form onSubmit={(e) => void handleConfirmVoice(e)} className="card border-primary space-y-3">
            <h2 className="text-base font-bold text-primary">{t('voice.understood_label')}</h2>
            <div className="p-3 border border-border rounded-md bg-bg text-sm space-y-1">
              <div className="text-xs font-semibold text-ink/70">{t('voice.heard_label')}</div>
              <p>{draft.transcript}</p>
            </div>
            <p className="text-sm font-medium">{draft.readback_text}</p>
            {draft.readback_audio_b64 && (
              <audio
                controls
                className="w-full"
                src={`data:audio/mpeg;base64,${draft.readback_audio_b64}`}
              />
            )}

            <div>
              <label htmlFor="vd-date" className="block text-sm font-medium mb-1">
                {t('absence.date')}
              </label>
              <input
                id="vd-date"
                type="date"
                value={draftDate}
                onChange={(e) => setDraftDate(e.target.value)}
                className="input-field text-sm"
                required
              />
            </div>
            <div>
              <label htmlFor="vd-shift" className="block text-sm font-medium mb-1">
                {t('absence.shift')}
              </label>
              <select
                id="vd-shift"
                value={draftShift}
                onChange={(e) => setDraftShift(e.target.value)}
                className="input-field text-sm"
                required
              >
                <option value="morning">{t('shifts.morning')}</option>
                <option value="afternoon">{t('shifts.afternoon')}</option>
                <option value="night">{t('shifts.night')}</option>
              </select>
            </div>
            <div>
              <label htmlFor="vd-reason" className="block text-sm font-medium mb-1">
                {t('worker.reason_optional')}
              </label>
              <input
                id="vd-reason"
                type="text"
                value={draftReason}
                onChange={(e) => setDraftReason(e.target.value)}
                className="input-field text-sm"
              />
            </div>

            <div className="grid grid-cols-1 gap-2">
              <button type="submit" disabled={submitting} className="btn-ok w-full">
                {submitting ? t('labels.loading') : t('voice.confirm_and_send')}
              </button>
              <button
                type="button"
                onClick={() => {
                  setDraft(null);
                  setShowForm(true);
                }}
                className="btn-secondary w-full"
              >
                {t('voice.use_form_instead')}
              </button>
            </div>
          </form>
        )}

        {/* Typed / button fallback always available */}
        {showForm && (
          <form onSubmit={(e) => void handleSubmitAbsence(e)} className="card border-danger space-y-3">
            <h2 className="text-base font-bold text-ink">{t('worker.report_title')}</h2>
            <div>
              <label htmlFor="w-shift-select" className="block text-sm font-medium mb-1">
                {t('worker.choose_shift')}
              </label>
              <select
                id="w-shift-select"
                value={selectedSlot}
                onChange={(e) => setSelectedSlot(e.target.value)}
                className="input-field text-sm"
                required
              >
                {availableShifts.map((s) => (
                  <option key={s.assignment_id} value={`${s.date}|${s.shift_id}`}>
                    {s.date} · {t(`shifts.${s.shift_id}`)} · {t(`machines.${s.machine_id}`)}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="w-reason" className="block text-sm font-medium mb-1">
                {t('worker.reason_optional')}
              </label>
              <input
                id="w-reason"
                type="text"
                value={reason}
                onChange={(e) => setReason(e.target.value)}
                className="input-field text-sm"
              />
            </div>
            <div className="grid grid-cols-2 gap-2">
              <button type="button" onClick={() => setShowForm(false)} className="btn-secondary w-full">
                {t('labels.cancel')}
              </button>
              <button type="submit" disabled={submitting} className="btn-danger w-full">
                {submitting ? t('labels.loading') : t('worker.submit_absence')}
              </button>
            </div>
          </form>
        )}

        <p className="text-xs text-ink/60 text-center pt-2">
          {t('workers.link_expires', { date: new Date(data.link_expires_at).toLocaleDateString() })}
        </p>
      </main>
    </div>
  );
};
