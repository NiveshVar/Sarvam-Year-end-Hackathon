import React, { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ApiError, apiRequest, setToken, setWorkerToken } from '../../api/client';
import { useI18n } from '../../i18n/I18nProvider';

type LoginMode = 'supervisor' | 'worker';

export const PinLoginPage: React.FC = () => {
  const { t, lang, languages, setLang } = useI18n();
  const navigate = useNavigate();
  const [mode, setMode] = useState<LoginMode>('supervisor');
  const [phone, setPhone] = useState('');
  const [pin, setPin] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [lockSeconds, setLockSeconds] = useState(0);

  useEffect(() => {
    if (lockSeconds <= 0) return;
    const id = window.setInterval(() => {
      setLockSeconds((s) => (s > 1 ? s - 1 : 0));
    }, 1000);
    return () => window.clearInterval(id);
  }, [lockSeconds]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!pin.trim() || lockSeconds > 0) return;
    if (mode === 'worker' && !phone.trim()) return;
    setSubmitting(true);
    setError(null);
    try {
      if (mode === 'supervisor') {
        const res = await apiRequest<{ token: string; supervisor_language: string }>(
          '/api/supervisor/login',
          { method: 'POST', body: JSON.stringify({ pin }) },
          false,
        );
        setWorkerToken(null);
        setToken(res.token);
        if (res.supervisor_language) setLang(res.supervisor_language);
        navigate('/supervisor');
      } else {
        const res = await apiRequest<{ token: string; worker: { id: number; name: string; language: string } }>(
          '/api/worker/login',
          { method: 'POST', body: JSON.stringify({ phone, pin }) },
          false,
        );
        setToken(null);
        setWorkerToken(res.token);
        if (res.worker.language) setLang(res.worker.language);
        navigate('/worker');
      }
    } catch (err) {
      if (err instanceof ApiError && err.status === 429) {
        const secs = Number(err.detail.retry_after_seconds || 60);
        setLockSeconds(secs);
        setError(t('auth.locked_out', { seconds: secs }));
      } else if (err instanceof ApiError && err.status === 401) {
        setError(mode === 'supervisor' ? t('auth.invalid_pin') : t('voice.invalid_worker_login'));
      } else {
        setError(t('labels.error'));
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="min-h-screen bg-bg flex flex-col items-center justify-center p-4">
      <div className="w-full max-w-sm bg-surface border border-border rounded-md p-6 space-y-5">
        <div className="flex items-center justify-between gap-2">
          <h1 className="text-xl font-bold text-primary">{t('app_name')}</h1>
          <select
            aria-label={t('labels.language')}
            value={lang}
            onChange={(e) => setLang(e.target.value)}
            className="min-h-[48px] px-2 bg-surface border border-border rounded-md text-sm"
          >
            {languages.map((l) => (
              <option key={l.code} value={l.code}>
                {l.native_name}
              </option>
            ))}
          </select>
        </div>

        <div className="grid grid-cols-2 border border-border rounded-md overflow-hidden">
          <button
            type="button"
            onClick={() => {
              setMode('supervisor');
              setError(null);
              setPin('');
            }}
            className={`min-h-[48px] text-sm font-semibold ${
              mode === 'supervisor' ? 'bg-primary text-white' : 'bg-surface text-ink'
            }`}
          >
            {t('voice.login_supervisor_tab')}
          </button>
          <button
            type="button"
            onClick={() => {
              setMode('worker');
              setError(null);
              setPin('');
            }}
            className={`min-h-[48px] text-sm font-semibold ${
              mode === 'worker' ? 'bg-primary text-white' : 'bg-surface text-ink'
            }`}
          >
            {t('voice.login_worker_tab')}
          </button>
        </div>

        <form onSubmit={(e) => void handleSubmit(e)} className="space-y-4">
          {mode === 'worker' && (
            <div>
              <label htmlFor="phone-input" className="block text-sm font-medium mb-1">
                {t('workers.phone')}
              </label>
              <input
                id="phone-input"
                type="tel"
                inputMode="tel"
                autoComplete="tel"
                value={phone}
                onChange={(e) => setPhone(e.target.value)}
                className="input-field text-base"
                required
              />
            </div>
          )}

          <div>
            <label htmlFor="pin-input" className="block text-sm font-medium mb-1">
              {mode === 'supervisor' ? t('auth.pin_label') : t('voice.worker_pin_label')}
            </label>
            <input
              id="pin-input"
              type="password"
              inputMode="numeric"
              autoComplete="current-password"
              value={pin}
              onChange={(e) => setPin(e.target.value)}
              className="input-field text-lg tracking-widest"
              required
            />
          </div>

          {error && (
            <div role="alert" className="p-3 border border-danger text-danger text-sm rounded-md bg-surface">
              {lockSeconds > 0 ? t('auth.locked_out', { seconds: lockSeconds }) : error}
            </div>
          )}

          <button type="submit" disabled={submitting || lockSeconds > 0} className="btn-primary w-full">
            {submitting ? t('labels.loading') : t('auth.sign_in')}
          </button>
        </form>

        <p className="text-xs text-ink/70 border-t border-border pt-3">{t('auth.demo_reset_note')}</p>
      </div>
    </div>
  );
};
