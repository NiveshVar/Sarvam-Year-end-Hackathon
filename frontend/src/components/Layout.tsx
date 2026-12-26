import React, { useState } from 'react';
import { NavLink, useNavigate } from 'react-router-dom';
import { apiRequest, setToken } from '../api/client';
import { useI18n } from '../i18n/I18nProvider';

interface LayoutProps {
  children: React.ReactNode;
}

export const SupervisorLayout: React.FC<LayoutProps> = ({ children }) => {
  const { t, lang, languages, setLang } = useI18n();
  const navigate = useNavigate();
  const [confirmReset, setConfirmReset] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [resetError, setResetError] = useState<string | null>(null);

  const handleLanguageChange = async (nextLang: string) => {
    setLang(nextLang);
    try {
      await apiRequest('/api/supervisor/settings', {
        method: 'PUT',
        body: JSON.stringify({ supervisor_language: nextLang }),
      });
    } catch {
      // Keep local selection even if backend save fails transiently
    }
  };

  const handleResetDemo = async () => {
    setResetting(true);
    setResetError(null);
    try {
      await apiRequest('/api/supervisor/reset-demo', { method: 'POST' });
      setConfirmReset(false);
      navigate('/supervisor');
      window.location.reload();
    } catch (e) {
      setResetError(e instanceof Error ? e.message : t('labels.error'));
    } finally {
      setResetting(false);
    }
  };

  const handleLogout = () => {
    setToken(null);
    navigate('/login');
  };

  const navItems = [
    { to: '/supervisor', label: t('nav.today'), end: true },
    { to: '/supervisor/workers', label: t('nav.workers'), end: false },
    { to: '/supervisor/roster', label: t('nav.roster'), end: false },
    { to: '/supervisor/setup', label: t('nav.setup'), end: false },
    { to: '/supervisor/history', label: t('nav.history'), end: false },
  ];

  return (
    <div className="min-h-screen bg-bg text-ink">
      <header className="bg-surface border-b border-border">
        <div className="max-w-6xl mx-auto px-4 py-3 flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-3">
            <span className="text-lg font-bold text-primary tracking-tight">{t('app_name')}</span>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <label className="sr-only" htmlFor="sup-lang-select">
              {t('labels.language')}
            </label>
            <select
              id="sup-lang-select"
              value={lang}
              onChange={(e) => void handleLanguageChange(e.target.value)}
              className="min-h-[48px] px-3 bg-surface border border-border rounded-md text-sm font-medium"
            >
              {languages.map((l) => (
                <option key={l.code} value={l.code}>
                  {l.native_name}
                </option>
              ))}
            </select>

            <button type="button" onClick={() => setConfirmReset(true)} className="btn-secondary text-sm">
              {t('labels.reset_demo')}
            </button>

            <button type="button" onClick={handleLogout} className="btn-secondary text-sm">
              {t('labels.logout')}
            </button>
          </div>
        </div>

        <nav className="max-w-6xl mx-auto px-4 flex overflow-x-auto gap-1 border-t border-border">
          {navItems.map((item) => (
            <NavLink
              key={item.to}
              to={item.to}
              end={item.end}
              className={({ isActive }) =>
                `inline-flex items-center min-h-[48px] px-4 text-sm font-medium whitespace-nowrap border-b-2 ${
                  isActive
                    ? 'border-primary text-primary'
                    : 'border-transparent text-ink hover:border-border'
                }`
              }
            >
              {item.label}
            </NavLink>
          ))}
        </nav>
      </header>

      <main className="max-w-6xl mx-auto px-4 py-6">{children}</main>

      {confirmReset && (
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center p-4 z-50">
          <div className="bg-surface border border-border rounded-md max-w-md w-full p-5 space-y-4">
            <h2 className="text-lg font-semibold text-primary">{t('labels.reset_demo')}</h2>
            <p className="text-sm text-ink">{t('labels.reset_demo_confirm')}</p>
            {resetError && <p className="text-sm text-danger font-medium">{resetError}</p>}
            <div className="flex gap-2 justify-end">
              <button
                type="button"
                disabled={resetting}
                onClick={() => setConfirmReset(false)}
                className="btn-secondary"
              >
                {t('labels.cancel')}
              </button>
              <button
                type="button"
                disabled={resetting}
                onClick={() => void handleResetDemo()}
                className="btn-danger"
              >
                {resetting ? t('labels.loading') : t('labels.confirm')}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
