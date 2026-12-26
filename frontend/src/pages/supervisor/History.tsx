import React, { useCallback, useEffect, useState } from 'react';
import { apiRequest } from '../../api/client';
import { useI18n } from '../../i18n/I18nProvider';
import type { AuditLogDTO } from '../../types';

export const HistoryPage: React.FC = () => {
  const { t } = useI18n();
  const [logs, setLogs] = useState<AuditLogDTO[]>([]);
  const [expandedId, setExpandedId] = useState<number | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await apiRequest<AuditLogDTO[]>('/api/supervisor/audit-logs?limit=200');
      setLogs(data);
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <div className="space-y-5">
      <h1 className="text-2xl font-bold text-primary">{t('history.title')}</h1>

      {error && (
        <div role="alert" className="card border-danger text-danger text-sm">
          {error}
        </div>
      )}

      {loading ? (
        <div className="card text-sm">{t('labels.loading')}</div>
      ) : logs.length === 0 ? (
        <div className="card text-sm">{t('labels.empty')}</div>
      ) : (
        <div className="card p-0 overflow-x-auto">
          <table className="w-full border-collapse min-w-[640px]">
            <thead>
              <tr className="bg-bg border-b border-border text-left text-sm font-semibold text-primary">
                <th className="p-3">{t('history.time')}</th>
                <th className="p-3">{t('history.actor')}</th>
                <th className="p-3">{t('history.action')}</th>
                <th className="p-3">{t('history.details')}</th>
              </tr>
            </thead>
            <tbody>
              {logs.map((log) => (
                <React.Fragment key={log.id}>
                  <tr className="border-b border-border text-sm">
                    <td className="p-3 whitespace-nowrap">{new Date(log.created_at).toLocaleString()}</td>
                    <td className="p-3 font-mono text-xs">{log.actor}</td>
                    <td className="p-3 font-semibold">{log.action}</td>
                    <td className="p-3">
                      <button
                        type="button"
                        onClick={() => setExpandedId(expandedId === log.id ? null : log.id)}
                        className="btn-secondary text-xs"
                      >
                        {expandedId === log.id ? t('history.hide_json') : t('history.show_json')}
                      </button>
                    </td>
                  </tr>
                  {expandedId === log.id && (
                    <tr className="border-b border-border bg-bg">
                      <td colSpan={4} className="p-3">
                        <pre className="text-xs overflow-x-auto whitespace-pre-wrap">
                          {JSON.stringify({ before: log.before, after: log.after }, null, 2)}
                        </pre>
                      </td>
                    </tr>
                  )}
                </React.Fragment>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
};
