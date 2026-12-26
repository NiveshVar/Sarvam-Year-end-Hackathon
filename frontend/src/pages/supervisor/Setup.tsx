import React, { useCallback, useEffect, useState } from 'react';
import { apiRequest } from '../../api/client';
import { useI18n } from '../../i18n/I18nProvider';
import type { MachineDTO, SettingsDTO, ShiftDTO } from '../../types';

export const SetupPage: React.FC = () => {
  const { t, languages, setLang } = useI18n();
  const [settings, setSettings] = useState<SettingsDTO | null>(null);
  const [machines, setMachines] = useState<MachineDTO[]>([]);
  const [shifts, setShifts] = useState<ShiftDTO[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [savedMsg, setSavedMsg] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await apiRequest<{ settings: SettingsDTO; machines: MachineDTO[]; shifts: ShiftDTO[] }>(
        '/api/supervisor/setup',
      );
      setSettings(data.settings);
      setMachines(data.machines);
      setShifts(data.shifts);
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    void load();
  }, [load]);

  const flashSaved = () => {
    setSavedMsg(t('setup.saved'));
    window.setTimeout(() => setSavedMsg(null), 2000);
  };

  const handleSaveSettings = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!settings) return;
    setError(null);
    try {
      const updated = await apiRequest<SettingsDTO>('/api/supervisor/settings', {
        method: 'PUT',
        body: JSON.stringify(settings),
      });
      setSettings(updated);
      setLang(updated.supervisor_language);
      flashSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    }
  };

  const updateMachine = async (m: MachineDTO) => {
    try {
      await apiRequest(`/api/supervisor/machines/${m.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ name: m.name, staff_required: Number(m.staff_required) }),
      });
      flashSaved();
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    }
  };

  const updateShift = async (s: ShiftDTO) => {
    try {
      await apiRequest(`/api/supervisor/shifts/${s.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ name: s.name, start_time: s.start_time, end_time: s.end_time }),
      });
      flashSaved();
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    }
  };

  if (loading) return <div className="card text-sm">{t('labels.loading')}</div>;
  if (!settings) return <div className="card text-danger text-sm">{error || t('labels.error')}</div>;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-2xl font-bold text-primary">{t('setup.title')}</h1>
        {savedMsg && <span className="text-sm font-semibold text-ok">{savedMsg}</span>}
      </div>

      {error && (
        <div role="alert" className="card border-danger text-danger text-sm">
          {error}
        </div>
      )}

      <form onSubmit={(e) => void handleSaveSettings(e)} className="card space-y-4">
        <div>
          <h2 className="text-lg font-semibold text-primary">{t('setup.limits_title')}</h2>
          <p className="text-xs text-ink/70 mt-1">{t('labels.demo_limits_note')}</p>
        </div>

        <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
          <div>
            <label htmlFor="s-rest" className="block text-sm font-medium mb-1">
              {t('setup.min_rest_hours')}
            </label>
            <input
              id="s-rest"
              type="number"
              step="0.5"
              min="0"
              max="48"
              value={settings.min_rest_hours}
              onChange={(e) => setSettings({ ...settings, min_rest_hours: Number(e.target.value) })}
              className="input-field"
            />
          </div>

          <div>
            <label htmlFor="s-weekly" className="block text-sm font-medium mb-1">
              {t('setup.max_weekly_hours')}
            </label>
            <input
              id="s-weekly"
              type="number"
              step="1"
              min="8"
              max="168"
              value={settings.max_weekly_hours}
              onChange={(e) => setSettings({ ...settings, max_weekly_hours: Number(e.target.value) })}
              className="input-field"
            />
          </div>

          <div>
            <label htmlFor="s-timeout" className="block text-sm font-medium mb-1">
              {t('setup.reply_timeout_minutes')}
            </label>
            <input
              id="s-timeout"
              type="number"
              min="1"
              max="1440"
              value={settings.reply_timeout_minutes}
              onChange={(e) => setSettings({ ...settings, reply_timeout_minutes: Number(e.target.value) })}
              className="input-field"
            />
          </div>

          <div>
            <label htmlFor="s-expiry" className="block text-sm font-medium mb-1">
              {t('setup.portal_link_expiry_days')}
            </label>
            <input
              id="s-expiry"
              type="number"
              min="1"
              max="90"
              value={settings.portal_link_expiry_days}
              onChange={(e) => setSettings({ ...settings, portal_link_expiry_days: Number(e.target.value) })}
              className="input-field"
            />
          </div>

          <div>
            <label htmlFor="s-lang" className="block text-sm font-medium mb-1">
              {t('setup.supervisor_language')}
            </label>
            <select
              id="s-lang"
              value={settings.supervisor_language}
              onChange={(e) => setSettings({ ...settings, supervisor_language: e.target.value })}
              className="input-field"
            >
              {languages.map((l) => (
                <option key={l.code} value={l.code}>
                  {l.native_name}
                </option>
              ))}
            </select>
          </div>
        </div>

        <button type="submit" className="btn-primary">
          {t('labels.save')}
        </button>
      </form>

      <section className="card space-y-3">
        <h2 className="text-lg font-semibold text-primary">{t('setup.machines_title')}</h2>
        <div className="space-y-2">
          {machines.map((m, idx) => (
            <div key={m.id} className="grid grid-cols-1 md:grid-cols-4 gap-2 items-end border-b last:border-b-0 border-border pb-3 last:pb-0">
              <div>
                <div className="text-xs font-medium text-ink/70">{t('setup.machine_id')}</div>
                <div className="text-sm font-mono py-3">{m.id}</div>
              </div>
              <div>
                <label className="block text-xs font-medium mb-1">{t('setup.machine_name')}</label>
                <input
                  value={m.name}
                  onChange={(e) => {
                    const copy = [...machines];
                    copy[idx] = { ...m, name: e.target.value };
                    setMachines(copy);
                  }}
                  className="input-field"
                />
              </div>
              <div>
                <label className="block text-xs font-medium mb-1">{t('setup.staff_required')}</label>
                <input
                  type="number"
                  min="1"
                  max="50"
                  value={m.staff_required}
                  onChange={(e) => {
                    const copy = [...machines];
                    copy[idx] = { ...m, staff_required: Number(e.target.value) };
                    setMachines(copy);
                  }}
                  className="input-field"
                />
              </div>
              <button type="button" onClick={() => void updateMachine(m)} className="btn-secondary">
                {t('labels.save')}
              </button>
            </div>
          ))}
        </div>
      </section>

      <section className="card space-y-3">
        <div>
          <h2 className="text-lg font-semibold text-primary">{t('setup.shifts_title')}</h2>
          <p className="text-xs text-ink/70 mt-1">{t('setup.overnight_note')}</p>
        </div>
        <div className="space-y-2">
          {shifts.map((s, idx) => (
            <div key={s.id} className="grid grid-cols-1 md:grid-cols-5 gap-2 items-end border-b last:border-b-0 border-border pb-3 last:pb-0">
              <div>
                <div className="text-xs font-medium text-ink/70">{t('setup.shift_id')}</div>
                <div className="text-sm font-mono py-3">{s.id}</div>
              </div>
              <div>
                <label className="block text-xs font-medium mb-1">{t('setup.shift_name')}</label>
                <input
                  value={s.name}
                  onChange={(e) => {
                    const copy = [...shifts];
                    copy[idx] = { ...s, name: e.target.value };
                    setShifts(copy);
                  }}
                  className="input-field"
                />
              </div>
              <div>
                <label className="block text-xs font-medium mb-1">{t('setup.start_time')}</label>
                <input
                  value={s.start_time}
                  onChange={(e) => {
                    const copy = [...shifts];
                    copy[idx] = { ...s, start_time: e.target.value };
                    setShifts(copy);
                  }}
                  className="input-field"
                />
              </div>
              <div>
                <label className="block text-xs font-medium mb-1">{t('setup.end_time')}</label>
                <input
                  value={s.end_time}
                  onChange={(e) => {
                    const copy = [...shifts];
                    copy[idx] = { ...s, end_time: e.target.value };
                    setShifts(copy);
                  }}
                  className="input-field"
                />
              </div>
              <button type="button" onClick={() => void updateShift(s)} className="btn-secondary">
                {t('labels.save')}
              </button>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
};
