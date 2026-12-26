import React, { useCallback, useEffect, useState } from 'react';
import { Link, useParams } from 'react-router-dom';
import { apiRequest, getToken } from '../../api/client';
import { StatusBadge, absenceStatusTone, coverStatusTone } from '../../components/StatusBadge';
import { useI18n } from '../../i18n/I18nProvider';
import type { AbsenceDetailDTO, CoverRequestDTO } from '../../types';

const AuthAudio: React.FC<{ url: string }> = ({ url }) => {
  const [blobUrl, setBlobUrl] = useState<string | null>(null);
  useEffect(() => {
    let cancelled = false;
    let created: string | null = null;
    const token = getToken();
    fetch(url, { headers: token ? { Authorization: `Bearer ${token}` } : {} })
      .then((res) => (res.ok ? res.blob() : null))
      .then((blob) => {
        if (!cancelled && blob) {
          created = URL.createObjectURL(blob);
          setBlobUrl(created);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
      if (created) URL.revokeObjectURL(created);
    };
  }, [url]);
  if (!blobUrl) return null;
  return <audio controls src={blobUrl} className="w-full" />;
};

function progressIndexForStatus(status: string): number {
  switch (status) {
    case 'requested':
    case 'reported':
    case 'needs_clarification':
      return 0;
    case 'leave_approved':
    case 'planning':
    case 'awaiting_plan_approval':
      return 1;
    case 'calling':
    case 'asking':
    case 'needs_decision':
      return 2;
    case 'accepted':
    case 'awaiting_approval':
      return 3;
    case 'confirmed':
      return 4;
    default:
      return -1;
  }
}

export const AbsenceDetailPage: React.FC = () => {
  const { id } = useParams<{ id: string }>();
  const { t, lang, langLabel } = useI18n();
  const [detail, setDetail] = useState<AbsenceDetailDTO | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [translatedText, setTranslatedText] = useState<string | null>(null);
  const [translating, setTranslating] = useState(false);
  const [translateError, setTranslateError] = useState<string | null>(null);
  const [voiceAgentEnabled, setVoiceAgentEnabled] = useState(false);

  useEffect(() => {
    apiRequest<{ configured: boolean }>('/api/supervisor/voice-agent/status')
      .then((res) => setVoiceAgentEnabled(Boolean(res.configured)))
      .catch(() => setVoiceAgentEnabled(false));
  }, []);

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

  // Auto-refresh every 5s so worker answers appear immediately
  useEffect(() => {
    if (busy) return;
    const timer = window.setInterval(() => {
      if (!document.hidden) void load();
    }, 5000);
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

  const runAction = async (path: string, method = 'POST', body?: unknown, successMsg?: string) => {
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      const res = await apiRequest<AbsenceDetailDTO & { approved?: boolean; absence?: AbsenceDetailDTO }>(path, {
        method,
        body: body ? JSON.stringify(body) : undefined,
      });
      setDetail(res.absence ?? res);
      if (successMsg) setNotice(successMsg);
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

  const steps = [
    t('voice.progress_requested'),
    t('voice.progress_approved'),
    t('voice.progress_calling'),
    t('voice.progress_accepted'),
    t('voice.progress_confirmed'),
  ];
  const stepIdx = progressIndexForStatus(detail.status);
  const canDecideLeave =
    detail.status === 'requested' || detail.status === 'reported' || detail.status === 'needs_clarification';
  const isFinalConfirmReady = detail.status === 'accepted' || detail.status === 'awaiting_approval';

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

      {/* Progress bar: Requested > Leave approved > Calling > Accepted > Confirmed */}
      {stepIdx >= 0 && (
        <section className="card">
          <ol className="flex flex-wrap gap-2">
            {steps.map((label, idx) => (
              <li
                key={label}
                className={`px-3 py-1.5 text-xs font-semibold rounded border ${
                  idx < stepIdx
                    ? 'border-ok text-ok bg-surface'
                    : idx === stepIdx
                      ? 'border-primary bg-primary text-white'
                      : 'border-border text-ink/60 bg-bg'
                }`}
              >
                {label}
              </li>
            ))}
          </ol>
        </section>
      )}

      {error && (
        <div role="alert" className="card border-danger text-danger text-sm">
          {error}
        </div>
      )}
      {notice && <div className="card border-ok text-ok text-sm font-medium">{notice}</div>}

      {/* Core metadata */}
      <section className="card grid grid-cols-2 md:grid-cols-4 gap-4 text-sm">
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
          {detail.audio_url ? (
            <AuthAudio url={detail.audio_url} />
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

      {/* Actions & Replacements */}
      <section className="card space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-lg font-semibold text-primary">{t('absence.proposed_plan')}</h2>
          <div className="flex flex-wrap gap-2">
            {canDecideLeave && (
              <>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void runAction(`/api/supervisor/absences/${detail.id}/approve-leave`)}
                  className="btn-ok"
                >
                  {t('voice.approve_leave')}
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() =>
                    void runAction(
                      `/api/supervisor/absences/${detail.id}/reject-leave`,
                      'POST',
                      undefined,
                      t('voice.leave_rejected_notice'),
                    )
                  }
                  className="btn-danger"
                >
                  {t('voice.reject_leave')}
                </button>
              </>
            )}
            {isFinalConfirmReady && (
              <button
                type="button"
                disabled={busy}
                onClick={() =>
                  void runAction(
                    `/api/supervisor/absences/${detail.id}/final-confirm`,
                    'POST',
                    undefined,
                    t('voice.final_confirmed_notice'),
                  )
                }
                className="btn-ok"
              >
                {t('voice.final_confirm')}
              </button>
            )}
            {detail.status === 'uncovered' && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void runAction(`/api/supervisor/absences/${detail.id}/approve-leave`)}
                className="btn-secondary"
              >
                {t('voice.find_another_worker')}
              </button>
            )}
          </div>
        </div>

        {canDecideLeave && (
          <p className="text-sm text-ink/80">{t('voice.plan_pending_supervisor')}</p>
        )}

        {detail.status === 'uncovered' && (
          <div className="p-4 border border-danger rounded-md text-danger font-semibold text-sm">
            {t('voice.leave_uncovered')}
          </div>
        )}

        {detail.active_plan_requests.length > 0 && (
          <div className="space-y-3">
            {detail.active_plan_requests.map((req) => {
              const isOpen = req.status === 'calling' || req.status === 'pending';
              return (
                <div key={req.id} className="p-4 border border-border rounded-md bg-bg space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="space-y-1">
                      <div className="font-semibold text-base">{describeMove(req)}</div>
                      {isOpen && (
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
                      {req.confirmed_via_voice_screen && (
                        <StatusBadge label={t('voice.confirmed_via_voice_screen')} tone="green" />
                      )}
                      {req.confirmed_via_call && (
                        <StatusBadge label={t('voice.confirmed_via_call')} tone="green" />
                      )}
                    </div>
                  </div>

                  {/* Replacement voice reply audio + text */}
                  {(req.reply_transcript || req.reply_audio_url) && (
                    <div className="p-3 border border-border rounded bg-surface space-y-2">
                      <div className="text-xs font-semibold text-ink/70">{t('voice.reply_audio_title')}</div>
                      {req.reply_transcript && <p className="text-sm">{req.reply_transcript}</p>}
                      {req.reply_audio_url && <AuthAudio url={req.reply_audio_url} />}
                    </div>
                  )}

                  {isOpen && (
                    <div className="flex flex-wrap gap-2">
                      {voiceAgentEnabled && (
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() =>
                            void runAction(
                              `/api/supervisor/cover-requests/${req.id}/call`,
                              'POST',
                              undefined,
                              t('voice.call_initiated'),
                            )
                          }
                          className="btn-primary text-sm"
                        >
                          {t('voice.call_worker')}
                        </button>
                      )}
                      {req.whatsapp_cover && (
                        <a
                          href={req.whatsapp_cover.url}
                          target="_blank"
                          rel="noreferrer"
                          className="btn btn-secondary text-sm"
                        >
                          {t('voice.share_backup_whatsapp')}
                        </a>
                      )}
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() =>
                          void runAction(`/api/supervisor/cover-requests/${req.id}/device-respond`, 'POST', {
                            decision: 'accept',
                          })
                        }
                        className="btn-ok text-sm"
                      >
                        {t('absence.record_accept')}
                      </button>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() =>
                          void runAction(`/api/supervisor/cover-requests/${req.id}/device-respond`, 'POST', {
                            decision: 'decline',
                          })
                        }
                        className="btn-danger text-sm"
                      >
                        {t('absence.record_decline')}
                      </button>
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
                          onClick={() =>
                            void runAction(`/api/supervisor/cover-requests/${req.id}/mark-notified`)
                          }
                          className="btn-primary text-sm"
                        >
                          {t('today.mark_sent')}
                        </button>
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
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

      {/* Full request history */}
      {detail.all_requests.length > detail.active_plan_requests.length && (
        <section className="card space-y-3">
          <h2 className="text-lg font-semibold text-primary">{t('absence.all_requests')}</h2>
          <div className="space-y-2">
            {detail.all_requests.map((req) => (
              <div key={req.id} className="flex flex-wrap items-center justify-between gap-2 p-3 border border-border rounded-md text-sm">
                <span className="font-semibold">{describeMove(req)}</span>
                <StatusBadge label={t(`cover_statuses.${req.status}`)} tone={coverStatusTone(req.status)} />
              </div>
            ))}
          </div>
        </section>
      )}
    </div>
  );
};
