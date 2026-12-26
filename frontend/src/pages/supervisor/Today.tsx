import React, { useCallback, useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { ApiError, apiRequest, setToken } from '../../api/client';
import { StatusBadge, absenceStatusTone } from '../../components/StatusBadge';
import { useI18n } from '../../i18n/I18nProvider';
import type { BoardResponseDTO, WorkerDTO } from '../../types';

export const TodayPage: React.FC = () => {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [selectedDate, setSelectedDate] = useState<string>('');
  const [board, setBoard] = useState<BoardResponseDTO | null>(null);
  const [workers, setWorkers] = useState<WorkerDTO[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [showReport, setShowReport] = useState(false);
  const [reportWorkerId, setReportWorkerId] = useState<string>('');
  const [reportShiftId, setReportShiftId] = useState<string>('morning');
  const [reportReason, setReportReason] = useState<string>('');
  const [reporting, setReporting] = useState(false);
  const [reportError, setReportError] = useState<string | null>(null);

  const loadBoard = useCallback(
    async (dateParam?: string) => {
      setLoading(true);
      setError(null);
      try {
        const query = dateParam ? `?date=${encodeURIComponent(dateParam)}` : '';
        const [boardData, workersData] = await Promise.all([
          apiRequest<BoardResponseDTO>(`/api/supervisor/board${query}`),
          apiRequest<WorkerDTO[]>('/api/supervisor/workers'),
        ]);
        setBoard(boardData);
        setSelectedDate(boardData.date);
        setWorkers(workersData.filter((w) => w.active));
        if (workersData.length > 0) {
          setReportWorkerId((prev) => prev || String(workersData[0].id));
        }
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          setToken(null);
          navigate('/login');
          return;
        }
        setError(err instanceof Error ? err.message : t('labels.error'));
      } finally {
        setLoading(false);
      }
    },
    [navigate, t],
  );

  useEffect(() => {
    void loadBoard();
  }, [loadBoard]);

  // Auto-refresh every 10s while visible and modal is closed
  useEffect(() => {
    if (showReport) return;
    const id = window.setInterval(() => {
      if (!document.hidden) {
        void loadBoard(selectedDate || undefined);
      }
    }, 10000);
    return () => window.clearInterval(id);
  }, [loadBoard, selectedDate, showReport]);

  const handleMarkNoticeSent = async (requestId: number) => {
    try {
      await apiRequest(`/api/supervisor/cover-requests/${requestId}/mark-notified`, { method: 'POST' });
      void loadBoard(selectedDate);
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    }
  };

  const handleReportAbsence = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!board || !reportWorkerId) return;
    setReporting(true);
    setReportError(null);
    try {
      const created = await apiRequest<{ id: number }>('/api/supervisor/absences', {
        method: 'POST',
        body: JSON.stringify({
          worker_id: Number(reportWorkerId),
          date: selectedDate || board.demo_date,
          shift_id: reportShiftId,
          reason: reportReason.trim() || null,
        }),
      });
      setShowReport(false);
      setReportReason('');
      navigate(`/supervisor/absences/${created.id}`);
    } catch (err) {
      setReportError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setReporting(false);
    }
  };

  if (loading && !board) {
    return <div className="card text-sm">{t('labels.loading')}</div>;
  }

  if (error && !board) {
    return (
      <div className="card border-danger space-y-3">
        <p className="text-danger text-sm font-medium">{error}</p>
        <button type="button" onClick={() => void loadBoard(selectedDate)} className="btn-secondary">
          {t('labels.retry')}
        </button>
      </div>
    );
  }

  if (!board) return null;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-2xl font-bold text-primary">{t('today.title')}</h1>
          <p className="text-sm text-ink/80">{board.date}</p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <label htmlFor="board-date" className="sr-only">
            {t('today.date_label')}
          </label>
          <input
            id="board-date"
            type="date"
            value={selectedDate}
            onChange={(e) => {
              setSelectedDate(e.target.value);
              void loadBoard(e.target.value);
            }}
            className="min-h-[48px] px-3 bg-surface border border-border rounded-md text-sm"
          />
          <button
            type="button"
            onClick={() => void loadBoard(board.today)}
            className="btn-secondary text-sm"
          >
            {t('today.view_today')}
          </button>
          <button
            type="button"
            onClick={() => void loadBoard(board.demo_date)}
            className="btn-secondary text-sm"
          >
            {t('today.view_demo_day')}
          </button>
          <button type="button" onClick={() => setShowReport(true)} className="btn-primary text-sm">
            {t('today.report_absence')}
          </button>
        </div>
      </div>

      {error && (
        <div role="alert" className="card border-danger text-danger text-sm">
          {error}
        </div>
      )}

      {/* Pending cancellation notices for previously-accepted swap partners */}
      {board.pending_cancellation_notices.length > 0 && (
        <section className="card border-warn space-y-3">
          <h2 className="text-base font-semibold text-warn">{t('today.cancellation_notices')}</h2>
          <div className="space-y-2">
            {board.pending_cancellation_notices.map((n) => (
              <div
                key={n.id}
                className="flex flex-wrap items-center justify-between gap-3 p-3 border border-border rounded-md bg-bg"
              >
                <div className="space-y-1 text-sm">
                  <div className="font-semibold">{n.worker_name}</div>
                  <div>{t(`cancellation_reasons.${n.cancelled_reason || 'superseded'}`)}</div>
                </div>
                <div className="flex flex-wrap gap-2">
                  {n.whatsapp_cancellation && (
                    <a
                      href={n.whatsapp_cancellation.url}
                      target="_blank"
                      rel="noreferrer"
                      className="btn btn-secondary text-sm"
                    >
                      {t('today.share_cancel_whatsapp')}
                    </a>
                  )}
                  <button
                    type="button"
                    onClick={() => void handleMarkNoticeSent(n.id)}
                    className="btn-primary text-sm"
                  >
                    {t('today.mark_sent')}
                  </button>
                </div>
              </div>
            ))}
          </div>
        </section>
      )}

      {/* Shift-by-machine board */}
      <div className="card overflow-x-auto p-0">
        <table className="w-full border-collapse min-w-[680px]">
          <thead>
            <tr className="bg-bg border-b border-border">
              <th className="text-left p-3 text-sm font-semibold text-primary border-r border-border">
                {t('today.shift_label')}
              </th>
              {board.machines.map((m) => (
                <th key={m.id} className="text-left p-3 text-sm font-semibold text-primary border-r last:border-r-0 border-border">
                  {t(`machines.${m.id}`)}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {board.grid.map((row) => (
              <tr key={row.shift_id} className="border-b last:border-b-0 border-border align-top">
                <td className="p-3 border-r border-border whitespace-nowrap">
                  <div className="font-semibold text-sm">{t(`shifts.${row.shift_id}`)}</div>
                  <div className="text-xs text-ink/70">
                    {row.start_time}–{row.end_time}
                  </div>
                </td>
                {row.cells.map((cell) => {
                  const hasGap = cell.gap > 0;
                  return (
                    <td
                      key={cell.machine_id}
                      className={`p-3 border-r last:border-r-0 border-border ${hasGap ? 'bg-surface border-l-4 border-l-danger' : ''}`}
                    >
                      <div className="flex items-center justify-between gap-2 mb-2">
                        <StatusBadge
                          label={hasGap ? t('labels.gap') : t('labels.staffed')}
                          tone={hasGap ? 'red' : 'green'}
                        />
                        <span className="text-xs font-medium text-ink/80">
                          {t('today.staff_count', { present: cell.present_count, required: cell.staff_required })}
                        </span>
                      </div>
                      <div className="space-y-1.5">
                        {cell.workers.length === 0 ? (
                          <div className="text-xs text-ink/60">{t('labels.empty')}</div>
                        ) : (
                          cell.workers.map((w) => (
                            <div
                              key={w.assignment_id}
                              className={`text-sm p-2 border rounded ${
                                w.is_absent ? 'border-danger text-danger bg-bg' : 'border-border bg-bg'
                              }`}
                            >
                              <div className="flex items-center justify-between gap-1">
                                <span className="font-medium">{w.name}</span>
                              </div>
                              {!w.has_smartphone && (
                                <div className="text-xs text-ink/70 mt-0.5">{t('labels.no_smartphone')}</div>
                              )}
                              {w.is_absent && w.absence_id && (
                                <Link
                                  to={`/supervisor/absences/${w.absence_id}`}
                                  className="inline-block text-xs underline font-semibold mt-1"
                                >
                                  {t(`absence_statuses.${w.absence_status || 'reported'}`)}
                                </Link>
                              )}
                            </div>
                          ))
                        )}
                      </div>
                    </td>
                  );
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {/* Open absences */}
      <section className="card space-y-3">
        <h2 className="text-lg font-semibold text-primary">{t('today.open_absences')}</h2>
        {board.open_absences.length === 0 ? (
          <p className="text-sm text-ink/70">{t('today.no_open_absences')}</p>
        ) : (
          <div className="space-y-2">
            {board.open_absences.map((ab) => (
              <div
                key={ab.id}
                className="flex flex-wrap items-center justify-between gap-3 p-3 border border-border rounded-md bg-bg"
              >
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold">{ab.worker_name}</span>
                    <StatusBadge
                      label={t(`absence_statuses.${ab.status}`)}
                      tone={absenceStatusTone(ab.status)}
                    />
                    {ab.pending_request_count > 0 && (
                      <span className="text-xs font-medium text-warn">
                        {t('today.pending_requests', { count: ab.pending_request_count })}
                      </span>
                    )}
                    {ab.pending_notice_count > 0 && (
                      <span className="text-xs font-medium text-danger">
                        {t('today.needs_notice', { count: ab.pending_notice_count })}
                      </span>
                    )}
                  </div>
                  <div className="text-sm text-ink/80">
                    {ab.date} · {t(`shifts.${ab.shift_id}`)}
                    {ab.machine_id ? ` · ${t(`machines.${ab.machine_id}`)}` : ''}
                  </div>
                </div>
                <Link to={`/supervisor/absences/${ab.id}`} className="btn btn-secondary text-sm">
                  {t('today.view_details')}
                </Link>
              </div>
            ))}
          </div>
        )}
      </section>

      {showReport && (
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center p-4 z-50">
          <form
            onSubmit={(e) => void handleReportAbsence(e)}
            className="bg-surface border border-border rounded-md max-w-md w-full p-5 space-y-4"
          >
            <h2 className="text-lg font-semibold text-primary">{t('today.report_absence')}</h2>
            <div>
              <label htmlFor="rep-worker" className="block text-sm font-medium mb-1">
                {t('today.worker_label')}
              </label>
              <select
                id="rep-worker"
                value={reportWorkerId}
                onChange={(e) => setReportWorkerId(e.target.value)}
                className="input-field"
              >
                {workers.map((w) => (
                  <option key={w.id} value={w.id}>
                    {w.name}
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="rep-shift" className="block text-sm font-medium mb-1">
                {t('today.shift_label')}
              </label>
              <select
                id="rep-shift"
                value={reportShiftId}
                onChange={(e) => setReportShiftId(e.target.value)}
                className="input-field"
              >
                {board.shifts.map((s) => (
                  <option key={s.id} value={s.id}>
                    {t(`shifts.${s.id}`)} ({s.start_time}–{s.end_time})
                  </option>
                ))}
              </select>
            </div>
            <div>
              <label htmlFor="rep-reason" className="block text-sm font-medium mb-1">
                {t('today.reason_label')}
              </label>
              <input
                id="rep-reason"
                type="text"
                value={reportReason}
                onChange={(e) => setReportReason(e.target.value)}
                className="input-field"
              />
            </div>
            {reportError && <p className="text-sm text-danger">{reportError}</p>}
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setShowReport(false)} className="btn-secondary">
                {t('labels.cancel')}
              </button>
              <button type="submit" disabled={reporting} className="btn-primary">
                {reporting ? t('labels.loading') : t('labels.confirm')}
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
};
