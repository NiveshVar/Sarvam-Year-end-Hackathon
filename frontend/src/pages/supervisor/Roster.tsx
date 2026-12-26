import React, { useCallback, useEffect, useState } from 'react';
import { apiRequest } from '../../api/client';
import { StatusBadge } from '../../components/StatusBadge';
import { useI18n } from '../../i18n/I18nProvider';
import type { RosterResponseDTO } from '../../types';

export const RosterPage: React.FC = () => {
  const { t } = useI18n();
  const [date, setDate] = useState('');
  const [roster, setRoster] = useState<RosterResponseDTO | null>(null);
  const [shiftId, setShiftId] = useState('morning');
  const [machineId, setMachineId] = useState('ring_frame_1');
  const [workerId, setWorkerId] = useState('');
  const [warnings, setWarnings] = useState<Array<{ code: string; message: string }>>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(
    async (targetDate?: string) => {
      setLoading(true);
      setError(null);
      try {
        const query = targetDate ? `?date=${encodeURIComponent(targetDate)}` : '';
        const data = await apiRequest<RosterResponseDTO>(`/api/supervisor/roster${query}`);
        setRoster(data);
        setDate(data.date);
        if (data.workers.length > 0) {
          setWorkerId((prev) => prev || String(data.workers[0].id));
        }
      } catch (err) {
        setError(err instanceof Error ? err.message : t('labels.error'));
      } finally {
        setLoading(false);
      }
    },
    [t],
  );

  useEffect(() => {
    void load();
  }, [load]);

  const handleAssign = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!roster || !workerId) return;
    setError(null);
    setWarnings([]);
    try {
      const res = await apiRequest<{ warnings: Array<{ code: string; message: string }> }>('/api/supervisor/roster', {
        method: 'POST',
        body: JSON.stringify({
          date,
          shift_id: shiftId,
          machine_id: machineId,
          worker_id: Number(workerId),
        }),
      });
      setWarnings(res.warnings || []);
      await load(date);
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    }
  };

  const handleRemove = async (assignmentId: number) => {
    try {
      await apiRequest(`/api/supervisor/roster/${assignmentId}`, { method: 'DELETE' });
      await load(date);
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-bold text-primary">{t('roster.title')}</h1>
        <input
          type="date"
          value={date}
          onChange={(e) => {
            setDate(e.target.value);
            void load(e.target.value);
          }}
          className="min-h-[48px] px-3 bg-surface border border-border rounded-md text-sm"
        />
      </div>

      {error && (
        <div role="alert" className="card border-danger text-danger text-sm">
          {error}
        </div>
      )}

      {warnings.length > 0 && (
        <div className="card border-warn space-y-1">
          <h2 className="text-sm font-semibold text-warn">{t('roster.warnings_title')}</h2>
          <ul className="list-disc pl-5 text-sm space-y-1">
            {warnings.map((w, i) => (
              <li key={i}>{w.message}</li>
            ))}
          </ul>
        </div>
      )}

      {loading || !roster ? (
        <div className="card text-sm">{t('labels.loading')}</div>
      ) : (
        <>
          <form onSubmit={(e) => void handleAssign(e)} className="card grid grid-cols-1 md:grid-cols-4 gap-3 items-end">
            <div>
              <label htmlFor="r-shift" className="block text-sm font-medium mb-1">
                {t('today.shift_label')}
              </label>
              <select id="r-shift" value={shiftId} onChange={(e) => setShiftId(e.target.value)} className="input-field">
                {roster.shifts.map((s) => (
                  <option key={s.id} value={s.id}>
                    {t(`shifts.${s.id}`)} ({s.start_time}–{s.end_time})
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="r-machine" className="block text-sm font-medium mb-1">
                {t('absence.machine')}
              </label>
              <select
                id="r-machine"
                value={machineId}
                onChange={(e) => setMachineId(e.target.value)}
                className="input-field"
              >
                {roster.machines.map((m) => (
                  <option key={m.id} value={m.id}>
                    {t(`machines.${m.id}`)}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="r-worker" className="block text-sm font-medium mb-1">
                {t('today.worker_label')}
              </label>
              <select
                id="r-worker"
                value={workerId}
                onChange={(e) => setWorkerId(e.target.value)}
                className="input-field"
              >
                {roster.workers.map((w) => (
                  <option key={w.id} value={w.id}>
                    {w.name} — {t('roster.rolling_hours', { hours: w.rolling_7d_hours, limit: w.max_weekly_hours })}
                  </option>
                ))}
              </select>
            </div>
            <button type="submit" className="btn-primary">
              {t('roster.assign_worker')}
            </button>
          </form>

          <div className="space-y-4">
            {roster.shifts.map((s) => {
              const shiftRows = roster.assignments.filter((a) => a.shift_id === s.id);
              return (
                <div key={s.id} className="card space-y-3">
                  <div className="flex items-center justify-between">
                    <h2 className="text-lg font-semibold text-primary">
                      {t(`shifts.${s.id}`)} ({s.start_time}–{s.end_time})
                    </h2>
                  </div>
                  {shiftRows.length === 0 ? (
                    <p className="text-sm text-ink/70">{t('roster.no_assignments')}</p>
                  ) : (
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                      {shiftRows.map((a) => (
                        <div key={a.id} className="flex items-center justify-between gap-2 p-3 border border-border rounded-md bg-bg">
                          <div>
                            <div className="font-semibold text-sm">{a.worker_name}</div>
                            <div className="text-xs text-ink/70">{t(`machines.${a.machine_id}`)}</div>
                          </div>
                          <button
                            type="button"
                            onClick={() => void handleRemove(a.id)}
                            className="btn-secondary text-sm text-danger border-danger"
                          >
                            {t('labels.delete')}
                          </button>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>

          <section className="card space-y-2">
            <div className="flex flex-wrap gap-2">
              {roster.workers.map((w) => (
                <StatusBadge
                  key={w.id}
                  label={`${w.name}: ${w.rolling_7d_hours}h / ${w.max_weekly_hours}h`}
                  tone={w.rolling_7d_hours >= w.max_weekly_hours ? 'red' : 'neutral'}
                />
              ))}
            </div>
          </section>
        </>
      )}
    </div>
  );
};
