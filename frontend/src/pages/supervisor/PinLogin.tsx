import React, { useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ApiError, apiRequest, setToken } from '../../api/client';
import { useI18n } from '../../i18n/I18nProvider';

export const PinLoginPage: React.FC = () => {
  const { t, lang, languages, setLang } = useI18n();
  const navigate = useNavigate();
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
    setSubmitting(true);
    setError(null);
    try {
      const res = await apiRequest<{ token: string; supervisor_language: string }>(
        '/api/supervisor/login',
        {
          method: 'POST',
          body: JSON.stringify({ pin }),
        },
        false,
      );
      setToken(res.token);
      if (res.supervisor_language) {
        setLang(res.supervisor_language);
      }
      navigate('/supervisor');
    } catch (err) {
      if (err instanceof ApiError && err.status === 429) {
        const secs = Number(err.detail.retry_after_seconds || 60);
        setLockSeconds(secs);
        setError(t('auth.locked_out', { seconds: secs }));
      } else if (err instanceof ApiError && err.status === 401) {
        setError(t('auth.invalid_pin'));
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

        <div className="space-y-1">
          <h2 className="text-lg font-semibold text-ink">{t('auth.title')}</h2>
          <p className="text-sm text-ink/80">{t('auth.subtitle')}</p>
        </div>

        <form onSubmit={(e) => void handleSubmit(e)} className="space-y-4">
          <div>
            <label htmlFor="pin-input" className="block text-sm font-medium mb-1">
              {t('auth.pin_label')}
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
