import React, { useCallback, useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { apiRequest, getToken } from '../../api/client';
import { StatusBadge, absenceStatusTone, coverStatusTone } from '../../components/StatusBadge';
import { useI18n } from '../../i18n/I18nProvider';
import type { AbsenceDetailDTO, CoverRequestDTO } from '../../types';

export const AbsenceDetailPage: React.FC = () => {
  const { id } = useParams<{ id: string }>();
  const { t, lang, langLabel } = useI18n();
  const [detail, setDetail] = useState<AbsenceDetailDTO | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [audioBlobUrl, setAudioBlobUrl] = useState<string | null>(null);
  const [translatedText, setTranslatedText] = useState<string | null>(null);
  const [translating, setTranslating] = useState(false);
  const [translateError, setTranslateError] = useState<string | null>(null);
  const [voiceAgentEnabled, setVoiceAgentEnabled] = useState(false);

  useEffect(() => {
    apiRequest<{ configured: boolean }>('/api/supervisor/voice-agent/status')
      .then((res) => setVoiceAgentEnabled(Boolean(res.configured)))
      .catch(() => setVoiceAgentEnabled(false));
  }, []);

  useEffect(() => {
    return () => {
      if (audioBlobUrl) URL.revokeObjectURL(audioBlobUrl);
    };
  }, [audioBlobUrl]);

  useEffect(() => {
    if (!detail?.audio_url) return;
    let cancelled = false;
    const token = getToken();
    fetch(detail.audio_url, { headers: token ? { Authorization: `Bearer ${token}` } : {} })
      .then((res) => (res.ok ? res.blob() : null))
      .then((blob) => {
        if (!cancelled && blob) {
          setAudioBlobUrl(URL.createObjectURL(blob));
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [detail?.audio_url]);

  const load = useCallback(async () => {
    if (!id) return;
    setError(null);
    try {
      const data = await apiRequest<AbsenceDetailDTO>(`/api/supervisor/absences/${id}`);
      setDetail(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setLoading(false);
    }
  }, [id, t]);

  useEffect(() => {
    setLoading(true);
    void load();
  }, [load]);

  // Auto-refresh every 10s so call/WhatsApp replies appear automatically
  useEffect(() => {
    if (busy) return;
    const timer = window.setInterval(() => {
      if (!document.hidden) {
        void load();
      }
    }, 10000);
    return () => window.clearInterval(timer);
  }, [busy, load]);

  const handleTranslate = async () => {
    if (!detail || !detail.transcript) return;
    setTranslating(true);
    setTranslateError(null);
    try {
      const res = await apiRequest<{ translated_transcript: string | null }>(
        `/api/supervisor/absences/${detail.id}/translate?lang=${encodeURIComponent(lang)}`,
      );
      setTranslatedText(res.translated_transcript);
    } catch (err) {
      setTranslateError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setTranslating(false);
    }
  };

  const describeMove = (req: CoverRequestDTO) => {
    if (!req.move) return '';
    if (req.move.from_machine_id) {
      return t('absence.move_from_to', {
        worker: req.worker_name,
        from: t(`machines.${req.move.from_machine_id}`),
        to: t(`machines.${req.move.to_machine_id}`),
      });
    }
    return t('absence.move_free_to', {
      worker: req.worker_name,
      to: t(`machines.${req.move.to_machine_id}`),
    });
  };

  const handleApprovePlan = async () => {
    if (!detail) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<{ approved: boolean; absence: AbsenceDetailDTO }>(
        `/api/supervisor/absences/${detail.id}/approve-plan`,
        { method: 'POST' },
      );
      setDetail(res.absence);
      setNotice(res.approved ? t('voice.plan_approved_notice') : t('absence.approval_conflict'));
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setBusy(false);
    }
  };

  const handleCallWorker = async (requestId: number) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<{ absence: AbsenceDetailDTO }>(
        `/api/supervisor/cover-requests/${requestId}/call`,
        { method: 'POST' },
      );
      setDetail(res.absence);
      setNotice(t('voice.call_initiated'));
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setBusy(false);
    }
  };

  const handleDeviceRespond = async (requestId: number, decision: 'accept' | 'decline') => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<{ auto_confirmed?: boolean; absence: AbsenceDetailDTO }>(
        `/api/supervisor/cover-requests/${requestId}/device-respond`,
        { method: 'POST', body: JSON.stringify({ decision }) },
      );
      setDetail(res.absence);
      if (res.auto_confirmed) {
        setNotice(t('voice.auto_confirmed_notice'));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setBusy(false);
    }
  };

  const handleReplan = async () => {
    if (!detail) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<AbsenceDetailDTO>(`/api/supervisor/absences/${detail.id}/replan`, {
        method: 'POST',
      });
      setDetail(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setBusy(false);
    }
  };

  const handleGrantLeave = async () => {
    if (!detail) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<AbsenceDetailDTO>(`/api/supervisor/absences/${detail.id}/grant-leave`, {
        method: 'POST',
      });
      setDetail(res);
      setNotice(t('voice.leave_granted_notice'));
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setBusy(false);
    }
  };

  const handleCancel = async () => {
    if (!detail) return;
    setBusy(true);
    setError(null);
    try {
      const res = await apiRequest<AbsenceDetailDTO>(`/api/supervisor/absences/${detail.id}/cancel`, {
        method: 'POST',
      });
      setDetail(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setBusy(false);
    }
  };

  const handleRevoke = async (requestId: number) => {
    setBusy(true);
    try {
      await apiRequest(`/api/supervisor/cover-requests/${requestId}/revoke`, { method: 'POST' });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setBusy(false);
    }
  };

  const handleMarkNotified = async (requestId: number) => {
    setBusy(true);
    try {
      await apiRequest(`/api/supervisor/cover-requests/${requestId}/mark-notified`, { method: 'POST' });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setBusy(false);
    }
  };

  if (loading && !detail) return <div className="card text-sm">{t('labels.loading')}</div>;
  if (!detail) {
    return (
      <div className="card border-danger space-y-3">
        <p className="text-sm text-danger">{error || t('labels.error')}</p>
        <Link to="/supervisor" className="btn btn-secondary">
          {t('absence.back_to_board')}
        </Link>
      </div>
    );
  }

  const isClosed =
    detail.status === 'confirmed' ||
    detail.status === 'cancelled' ||
    detail.status === 'granted_without_cover';

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="space-y-1">
          <Link to="/supervisor" className="text-sm underline text-primary">
            {t('absence.back_to_board')}
          </Link>
          <h1 className="text-2xl font-bold text-primary">
            {t('absence.title')} — {detail.worker_name}
          </h1>
        </div>
        <StatusBadge label={t(`absence_statuses.${detail.status}`)} tone={absenceStatusTone(detail.status)} />
      </div>

      {error && (
        <div role="alert" className="card border-danger text-danger text-sm">
          {error}
        </div>
      )}
      {notice && <div className="card border-ok text-ok text-sm font-medium">{notice}</div>}

      {/* Core metadata */}
      <section className="card grid grid-cols-1 md:grid-cols-4 gap-4 text-sm">
        <div>
          <div className="text-xs text-ink/70">{t('absence.date')}</div>
          <div className="font-semibold">{detail.date}</div>
        </div>
        <div>
          <div className="text-xs text-ink/70">{t('absence.shift')}</div>
          <div className="font-semibold">{t(`shifts.${detail.shift_id}`)}</div>
        </div>
        <div>
          <div className="text-xs text-ink/70">{t('absence.machine')}</div>
          <div className="font-semibold">{detail.machine_id ? t(`machines.${detail.machine_id}`) : '—'}</div>
        </div>
        <div>
          <div className="text-xs text-ink/70">{t('absence.reason')}</div>
          <div className="font-semibold">{detail.reason || '—'}</div>
        </div>
      </section>

      {/* Audio & Transcript */}
      <section className="card grid grid-cols-1 md:grid-cols-2 gap-4">
        <div className="space-y-2">
          <h2 className="text-base font-semibold text-primary">{t('absence.audio_title')}</h2>
          {audioBlobUrl ? (
            <audio controls src={audioBlobUrl} className="w-full" />
          ) : (
            <p className="text-sm text-ink/70">{t('absence.no_audio')}</p>
          )}
        </div>
        <div className="space-y-2">
          <h2 className="text-base font-semibold text-primary">{t('absence.transcript_original')}</h2>
          <p className="text-sm">{detail.transcript || t('absence.no_transcript')}</p>
          {detail.transcript && (
            <div className="pt-2 border-t border-border space-y-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="text-xs font-semibold text-ink/70">
                  {t('absence.transcript_translated')} ({langLabel(lang)})
                </div>
                <button
                  type="button"
                  disabled={translating}
                  onClick={() => void handleTranslate()}
                  className="btn-secondary text-xs"
                >
                  {translating ? t('voice.translating') : t('voice.translate_button')}
                </button>
              </div>
              {(translatedText || detail.translated_transcript) && (
                <p className="text-sm">{translatedText || detail.translated_transcript}</p>
              )}
              {translateError && <p className="text-xs text-danger">{translateError}</p>}
            </div>
          )}
        </div>
      </section>

      {/* Proposed Plan */}
      <section className="card space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-lg font-semibold text-primary">{t('absence.proposed_plan')}</h2>
          <div className="flex flex-wrap gap-2">
            {detail.status === 'awaiting_plan_approval' && (
              <button type="button" disabled={busy} onClick={() => void handleApprovePlan()} className="btn-ok">
                {t('voice.approve_plan_to_contact')}
              </button>
            )}
            {(detail.status === 'needs_decision' || detail.status === 'unfilled') && (
              <>
                <button type="button" disabled={busy} onClick={() => void handleReplan()} className="btn-primary">
                  {t('voice.find_another_worker')}
                </button>
                <button type="button" disabled={busy} onClick={() => void handleGrantLeave()} className="btn-danger">
                  {t('voice.grant_leave_without_cover')}
                </button>
              </>
            )}
            {!isClosed && (
              <button type="button" disabled={busy} onClick={() => void handleCancel()} className="btn-secondary">
                {t('absence.cancel_absence')}
              </button>
            )}
          </div>
        </div>

        {detail.status === 'awaiting_plan_approval' && (
          <div className="p-3 border border-warn rounded-md bg-bg text-sm text-warn font-medium">
            {t('voice.plan_pending_supervisor')}
          </div>
        )}

        {detail.active_plan_requests.length === 0 ? (
          <div className="p-4 border border-danger rounded-md text-danger font-medium text-sm">
            {t('labels.no_valid_cover')}
          </div>
        ) : (
          <div className="space-y-3">
            {detail.active_plan_requests.map((req) => (
              <div key={req.id} className="p-4 border border-border rounded-md bg-bg space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="space-y-1">
                    <div className="font-semibold text-base">{describeMove(req)}</div>
                    {req.status === 'pending' && (
                      <div className="text-xs text-ink/70">
                        {t('absence.expires_at', { time: new Date(req.expires_at).toLocaleString() })}
                      </div>
                    )}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <StatusBadge label={t(`cover_statuses.${req.status}`)} tone={coverStatusTone(req.status)} />
                    {req.confirmed_on_supervisor_device && (
                      <StatusBadge label={t('labels.confirmed_on_supervisor_device')} tone="amber" />
                    )}
                    {req.confirmed_via_call && (
                      <StatusBadge label={t('voice.confirmed_via_call')} tone="green" />
                    )}
                    {req.confirmed_via_voice_screen && (
                      <StatusBadge label={t('voice.confirmed_via_voice_screen')} tone="green" />
                    )}
                    {req.latest_call && (
                      <StatusBadge
                        label={
                          req.latest_call.answer === 'yes'
                            ? t('voice.call_answer_yes')
                            : req.latest_call.answer === 'no'
                              ? t('voice.call_answer_no')
                              : req.latest_call.answer === 'unclear'
                                ? t('voice.call_answer_unclear')
                                : t('voice.call_initiated')
                        }
                        tone={
                          req.latest_call.answer === 'yes'
                            ? 'green'
                            : req.latest_call.answer === 'no'
                              ? 'red'
                              : 'amber'
                        }
                      />
                    )}
                  </div>
                </div>

                {!req.worker_has_smartphone && req.status === 'pending' && (
                  <p className="text-xs text-warn font-medium">{t('absence.not_smartphone_note')}</p>
                )}

                {req.status === 'pending' && (
                  <div className="flex flex-wrap gap-2">
                    {voiceAgentEnabled && (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void handleCallWorker(req.id)}
                        className="btn-primary text-sm"
                      >
                        {busy ? t('voice.calling') : t('voice.call_worker')}
                      </button>
                    )}
                    {req.whatsapp_cover && (
                      <a
                        href={req.whatsapp_cover.url}
                        target="_blank"
                        rel="noreferrer"
                        className="btn btn-primary text-sm"
                      >
                        {t('absence.share_whatsapp')}
                      </a>
                    )}
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleDeviceRespond(req.id, 'accept')}
                      className="btn-ok text-sm"
                    >
                      {t('absence.record_accept')}
                    </button>
                    <button
                      type="button"
                      disabled={busy}
                      onClick={() => void handleDeviceRespond(req.id, 'decline')}
                      className="btn-danger text-sm"
                    >
                      {t('absence.record_decline')}
                    </button>
                    {!req.revoked_at && (
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void handleRevoke(req.id)}
                        className="btn-secondary text-sm"
                      >
                        {t('absence.revoke_link')}
                      </button>
                    )}
                  </div>
                )}

                {req.needs_cancellation_notice && (
                  <div className="p-3 border border-warn rounded-md bg-surface space-y-2">
                    <p className="text-sm text-warn font-medium">
                      {t(`cancellation_reasons.${req.cancelled_reason || 'superseded'}`)}
                    </p>
                    <div className="flex flex-wrap gap-2">
                      {req.whatsapp_cancellation && (
                        <a
                          href={req.whatsapp_cancellation.url}
                          target="_blank"
                          rel="noreferrer"
                          className="btn btn-secondary text-sm"
                        >
                          {t('today.share_cancel_whatsapp')}
                        </a>
                      )}
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void handleMarkNotified(req.id)}
                        className="btn-primary text-sm"
                      >
                        {t('today.mark_sent')}
                      </button>
                    </div>
                  </div>
                )}
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Why each worker was not chosen */}
      <section className="card space-y-3">
        <h2 className="text-lg font-semibold text-primary">{t('absence.why_rejected')}</h2>
        {detail.rejections.length === 0 ? (
          <p className="text-sm text-ink/70">{t('absence.all_eligible')}</p>
        ) : (
          <div className="divide-y divide-border">
            {detail.rejections.map((rej) => (
              <div key={rej.worker_id} className="py-2.5 flex flex-wrap justify-between gap-2 text-sm">
                <span className="font-semibold">{rej.worker_name}</span>
                <span className="text-ink/80">{rej.reasons.map((r) => r.message).join(' · ')}</span>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Request history */}
      {detail.all_requests.length > detail.active_plan_requests.length && (
        <section className="card space-y-3">
          <h2 className="text-lg font-semibold text-primary">{t('absence.all_requests')}</h2>
          <div className="space-y-2">
            {detail.all_requests.map((req) => (
              <div key={req.id} className="flex flex-wrap items-center justify-between gap-2 p-3 border border-border rounded-md text-sm">
                <div>
                  <span className="font-semibold">{describeMove(req)}</span>
                  {req.confirmed_on_supervisor_device && (
                    <span className="ml-2 text-xs text-warn">({t('labels.confirmed_on_supervisor_device')})</span>
                  )}
                  {req.confirmed_via_call && (
                    <span className="ml-2 text-xs text-ok">({t('voice.confirmed_via_call')})</span>
                  )}
                </div>
                <div className="flex flex-wrap gap-2 items-center">
                  <StatusBadge label={t(`cover_statuses.${req.status}`)} tone={coverStatusTone(req.status)} />
                  {req.needs_cancellation_notice && req.whatsapp_cancellation && (
                    <a
                      href={req.whatsapp_cancellation.url}
                      target="_blank"
                      rel="noreferrer"
                      className="btn btn-secondary text-sm"
                    >
                      {t('today.share_cancel_whatsapp')}
                    </a>
                  )}
                </div>
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  );
};
