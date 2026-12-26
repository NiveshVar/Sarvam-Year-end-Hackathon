import React, { useCallback, useEffect, useState } from 'react';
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

export const MyShiftPage: React.FC = () => {
  const { token } = useParams<{ token: string }>();
  const { t, setLang } = useI18n();
  const [data, setData] = useState<PortalData | null>(null);
  const [loading, setLoading] = useState(true);
  const [invalidLink, setInvalidLink] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [showForm, setShowForm] = useState(false);
  const [selectedSlot, setSelectedSlot] = useState('');
  const [reason, setReason] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [reportedMsg, setReportedMsg] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!token) return;
    setLoading(true);
    setError(null);
    setInvalidLink(false);
    try {
      const res = await apiRequest<PortalData>(`/api/worker/portal/${token}`, {}, false);
      setData(res);
      setLang(res.worker.language);
      const firstOpen = res.upcoming_shifts.find((s) => !s.absence_id);
      if (firstOpen) {
        setSelectedSlot(`${firstOpen.date}|${firstOpen.shift_id}`);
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
        <div className="max-w-md mx-auto px-4 py-3">
          <div className="text-sm font-bold text-primary">{t('app_name')}</div>
          <h1 className="text-xl font-bold text-ink mt-0.5">{t('worker.hello', { name: data.worker.name })}</h1>
        </div>
      </header>

      <main className="max-w-md mx-auto px-4 py-4 space-y-4">
        {error && (
          <div role="alert" className="card border-danger text-danger text-sm">
            {error}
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
                className={`card space-y-2 ${req.status === 'cancelled' ? 'border-warn' : req.status === 'pending' ? 'border-primary' : ''}`}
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

        {/* Report absence action (typed/button flow; voice button added in Phase 4) */}
        {availableShifts.length > 0 && !showForm && (
          <button
            type="button"
            onClick={() => setShowForm(true)}
            className="btn-danger w-full text-base"
          >
            {t('worker.cant_come')}
          </button>
        )}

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
