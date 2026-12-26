import React, { useCallback, useEffect, useState } from 'react';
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

export const CoverRequestPage: React.FC = () => {
  const { token } = useParams<{ token: string }>();
  const { t, setLang } = useI18n();
  const [data, setData] = useState<WorkerCoverData | null>(null);
  const [loading, setLoading] = useState(true);
  const [invalidLink, setInvalidLink] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [ttsLoading, setTtsLoading] = useState(false);
  const [ttsUrl, setTtsUrl] = useState<string | null>(null);
  const [ttsError, setTtsError] = useState<string | null>(null);

  useEffect(() => {
    return () => {
      if (ttsUrl) URL.revokeObjectURL(ttsUrl);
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
      setLang(res.worker.language);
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

  const respond = async (decision: 'accept' | 'decline') => {
    if (!token || busy) return;
    setBusy(true);
    setError(null);
    try {
      const res = await apiRequest<{ changed: boolean; request: WorkerCoverData }>(
        `/api/worker/cover/${token}/respond`,
        {
          method: 'POST',
          body: JSON.stringify({ decision }),
        },
        false,
      );
      setData(res.request);
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setBusy(false);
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
        <div className="max-w-md mx-auto px-4 py-3">
          <div className="text-sm font-bold text-primary">{t('app_name')}</div>
          <h1 className="text-xl font-bold text-ink mt-0.5">
            {data.status === 'pending' ? t('worker.cover_title') : t('worker.result_title')}
          </h1>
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

          {data.status === 'pending' && (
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
              <p className="text-xs text-ink/70">
                {t('absence.expires_at', { time: new Date(data.expires_at).toLocaleString() })}
              </p>
              <div className="grid grid-cols-1 gap-3 pt-1">
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void respond('accept')}
                  className="btn-ok w-full text-base"
                >
                  {busy ? t('labels.loading') : t('worker.accept')}
                </button>
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => void respond('decline')}
                  className="btn-danger w-full text-base"
                >
                  {busy ? t('labels.loading') : t('worker.decline')}
                </button>
              </div>
            </div>
          )}

          {data.status === 'accepted' && !isConfirmed && (
            <div className="p-3 border border-ok rounded-md bg-bg text-sm space-y-1">
              <p className="font-semibold text-ok">
                {data.absence_status === 'awaiting_approval'
                  ? t('worker.waiting_approval')
                  : t('worker.waiting_partner')}
              </p>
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
