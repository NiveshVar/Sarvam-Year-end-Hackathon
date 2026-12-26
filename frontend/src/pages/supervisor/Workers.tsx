import React, { useCallback, useEffect, useState } from 'react';
import { apiRequest } from '../../api/client';
import { StatusBadge } from '../../components/StatusBadge';
import { useI18n } from '../../i18n/I18nProvider';
import type { MachineDTO, WorkerDTO } from '../../types';

export const WorkersPage: React.FC = () => {
  const { t, languages } = useI18n();
  const [workers, setWorkers] = useState<WorkerDTO[]>([]);
  const [machines, setMachines] = useState<MachineDTO[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<number | null>(null);

  const [editing, setEditing] = useState<WorkerDTO | 'new' | null>(null);
  const [name, setName] = useState('');
  const [phone, setPhone] = useState('');
  const [language, setLanguage] = useState('ta');
  const [skillIds, setSkillIds] = useState<string[]>([]);
  const [hasSmartphone, setHasSmartphone] = useState(true);
  const [workerPin, setWorkerPin] = useState('');
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [wData, sData] = await Promise.all([
        apiRequest<WorkerDTO[]>('/api/supervisor/workers'),
        apiRequest<{ machines: MachineDTO[] }>('/api/supervisor/setup'),
      ]);
      setWorkers(wData);
      setMachines(sData.machines);
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    void load();
  }, [load]);

  const openNew = () => {
    setEditing('new');
    setName('');
    setPhone('+91 90000 ');
    setLanguage(languages[0]?.code || 'ta');
    setSkillIds([]);
    setHasSmartphone(true);
    setWorkerPin('');
  };

  const openEdit = (w: WorkerDTO) => {
    setEditing(w);
    setName(w.name);
    setPhone(w.phone);
    setLanguage(w.language);
    setSkillIds(w.skill_ids);
    setHasSmartphone(w.has_smartphone);
    setWorkerPin('');
  };

  const toggleSkill = (mid: string) => {
    setSkillIds((prev) => (prev.includes(mid) ? prev.filter((x) => x !== mid) : [...prev, mid]));
  };

  const handleSave = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setError(null);
    try {
      if (editing === 'new') {
        await apiRequest('/api/supervisor/workers', {
          method: 'POST',
          body: JSON.stringify({
            name,
            phone,
            language,
            skill_ids: skillIds,
            has_smartphone: hasSmartphone,
            pin: workerPin,
          }),
        });
      } else if (editing) {
        const body: Record<string, unknown> = {
          name,
          phone,
          language,
          skill_ids: skillIds,
          has_smartphone: hasSmartphone,
        };
        if (workerPin.trim()) body.pin = workerPin.trim();
        await apiRequest(`/api/supervisor/workers/${editing.id}`, {
          method: 'PATCH',
          body: JSON.stringify(body),
        });
      }
      setEditing(null);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    } finally {
      setSaving(false);
    }
  };

  const toggleActive = async (w: WorkerDTO) => {
    try {
      await apiRequest(`/api/supervisor/workers/${w.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ active: !w.active }),
      });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    }
  };

  const issueLink = async (workerId: number) => {
    try {
      await apiRequest(`/api/supervisor/workers/${workerId}/portal-link`, { method: 'POST' });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    }
  };

  const revokeLink = async (linkId: number) => {
    try {
      await apiRequest(`/api/supervisor/portal-links/${linkId}/revoke`, { method: 'POST' });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : t('labels.error'));
    }
  };

  const copyUrl = async (workerId: number, url: string) => {
    try {
      await navigator.clipboard.writeText(url);
      setCopiedId(workerId);
      window.setTimeout(() => setCopiedId(null), 2000);
    } catch {
      setError(url);
    }
  };

  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-2xl font-bold text-primary">{t('workers.title')}</h1>
        <button type="button" onClick={openNew} className="btn-primary">
          {t('workers.add_worker')}
        </button>
      </div>

      {error && (
        <div role="alert" className="card border-danger text-danger text-sm">
          {error}
        </div>
      )}

      {loading ? (
        <div className="card text-sm">{t('labels.loading')}</div>
      ) : workers.length === 0 ? (
        <div className="card text-sm">{t('labels.empty')}</div>
      ) : (
        <div className="space-y-3">
          {workers.map((w) => (
            <div key={w.id} className="card space-y-3">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="space-y-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-lg font-semibold">{w.name}</span>
                    <StatusBadge
                      label={w.active ? t('labels.active') : t('labels.inactive')}
                      tone={w.active ? 'green' : 'neutral'}
                    />
                    <StatusBadge
                      label={w.has_smartphone ? t('labels.smartphone') : t('labels.no_smartphone')}
                      tone={w.has_smartphone ? 'neutral' : 'amber'}
                    />
                  </div>
                  <div className="text-sm text-ink/80">{w.phone}</div>
                  <div className="text-sm">
                    {w.skill_ids.map((sid) => t(`machines.${sid}`)).join(', ') || '—'}
                  </div>
                </div>

                <div className="flex flex-wrap gap-2">
                  <button type="button" onClick={() => openEdit(w)} className="btn-secondary text-sm">
                    {t('labels.edit')}
                  </button>
                  <button type="button" onClick={() => void toggleActive(w)} className="btn-secondary text-sm">
                    {w.active ? t('workers.deactivate') : t('workers.activate')}
                  </button>
                </div>
              </div>

              <div className="border-t border-border pt-3 flex flex-wrap items-center justify-between gap-2">
                <div className="text-xs text-ink/80">
                  <span className="font-semibold">{t('workers.portal_link')}: </span>
                  {w.portal_link
                    ? t('workers.link_expires', { date: new Date(w.portal_link.expires_at).toLocaleDateString() })
                    : t('workers.no_active_link')}
                </div>
                <div className="flex flex-wrap gap-2">
                  {w.portal_link && (
                    <>
                      <button
                        type="button"
                        onClick={() => void copyUrl(w.id, w.portal_link!.url)}
                        className="btn-secondary text-sm"
                      >
                        {copiedId === w.id ? t('labels.copied') : t('labels.copy_link')}
                      </button>
                      {w.has_smartphone && (
                        <a
                          href={w.portal_link.whatsapp_url}
                          target="_blank"
                          rel="noreferrer"
                          className="btn btn-secondary text-sm"
                        >
                          {t('workers.share_portal_whatsapp')}
                        </a>
                      )}
                      <button
                        type="button"
                        onClick={() => void revokeLink(w.portal_link!.id)}
                        className="btn-secondary text-sm text-danger border-danger"
                      >
                        {t('workers.revoke_link')}
                      </button>
                    </>
                  )}
                  <button type="button" onClick={() => void issueLink(w.id)} className="btn-secondary text-sm">
                    {t('workers.issue_link')}
                  </button>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}

      {editing && (
        <div className="fixed inset-0 bg-black/40 flex items-center justify-center p-4 z-50">
          <form
            onSubmit={(e) => void handleSave(e)}
            className="bg-surface border border-border rounded-md max-w-md w-full p-5 space-y-4 max-h-[90vh] overflow-y-auto"
          >
            <h2 className="text-lg font-semibold text-primary">
              {editing === 'new' ? t('workers.add_worker') : t('workers.edit_worker')}
            </h2>

            <div>
              <label htmlFor="w-name" className="block text-sm font-medium mb-1">
                {t('workers.name')}
              </label>
              <input id="w-name" value={name} onChange={(e) => setName(e.target.value)} className="input-field" required />
            </div>

            <div>
              <label htmlFor="w-phone" className="block text-sm font-medium mb-1">
                {t('workers.phone')}
              </label>
              <input id="w-phone" value={phone} onChange={(e) => setPhone(e.target.value)} className="input-field" required />
            </div>

            <div>
              <label htmlFor="w-lang" className="block text-sm font-medium mb-1">
                {t('workers.language')}
              </label>
              <select id="w-lang" value={language} onChange={(e) => setLanguage(e.target.value)} className="input-field">
                {languages.map((l) => (
                  <option key={l.code} value={l.code}>
                    {l.native_name}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <span className="block text-sm font-medium mb-2">{t('workers.skills')}</span>
              <div className="grid grid-cols-2 gap-2">
                {machines.map((m) => (
                  <label
                    key={m.id}
                    className="flex items-center gap-2 min-h-[48px] px-3 border border-border rounded-md cursor-pointer"
                  >
                    <input
                      type="checkbox"
                      checked={skillIds.includes(m.id)}
                      onChange={() => toggleSkill(m.id)}
                      className="w-4 h-4"
                    />
                    <span className="text-sm">{t(`machines.${m.id}`)}</span>
                  </label>
                ))}
              </div>
            </div>

            <label className="flex items-center gap-2 min-h-[48px] cursor-pointer">
              <input
                type="checkbox"
                checked={hasSmartphone}
                onChange={(e) => setHasSmartphone(e.target.checked)}
                className="w-4 h-4"
              />
              <span className="text-sm font-medium">{t('workers.has_smartphone')}</span>
            </label>

            <div>
              <label htmlFor="w-pin" className="block text-sm font-medium mb-1">
                {t('voice.worker_pin_label')}
              </label>
              <input
                id="w-pin"
                type="password"
                inputMode="numeric"
                minLength={4}
                value={workerPin}
                onChange={(e) => setWorkerPin(e.target.value)}
                className="input-field"
                required={editing === 'new'}
              />
              <p className="text-xs text-ink/70 mt-1">{t('voice.worker_pin_help')}</p>
            </div>

            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setEditing(null)} className="btn-secondary">
                {t('labels.cancel')}
              </button>
              <button type="submit" disabled={saving} className="btn-primary">
                {saving ? t('labels.loading') : t('labels.save')}
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
};
