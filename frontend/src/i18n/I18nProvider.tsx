import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { apiRequest } from '../api/client';
import type { LanguageEntry, LanguageRegistry } from '../types';

type LocaleBundle = Record<string, unknown>;

interface I18nContextValue {
  ready: boolean;
  error: string | null;
  lang: string;
  languages: LanguageEntry[];
  setLang: (code: string) => void;
  t: (key: string, params?: Record<string, string | number>) => string;
  langLabel: (code: string) => string;
  reload: () => void;
}

const I18nContext = createContext<I18nContextValue | null>(null);

const LANG_STORAGE_KEY = 'sf_ui_lang';

function lookup(bundle: LocaleBundle | undefined, key: string): string | null {
  if (!bundle) return null;
  let node: unknown = bundle;
  for (const part of key.split('.')) {
    if (node && typeof node === 'object' && part in (node as Record<string, unknown>)) {
      node = (node as Record<string, unknown>)[part];
    } else {
      return null;
    }
  }
  return typeof node === 'string' ? node : null;
}

export const I18nProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [registry, setRegistry] = useState<LanguageRegistry | null>(null);
  const [bundles, setBundles] = useState<Record<string, LocaleBundle>>({});
  const [lang, setLangState] = useState<string>(() => localStorage.getItem(LANG_STORAGE_KEY) || 'en');
  const [ready, setReady] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setError(null);
    try {
      const data = await apiRequest<{ registry: LanguageRegistry; bundles: Record<string, LocaleBundle> }>(
        '/api/locales',
        {},
        false,
      );
      setRegistry(data.registry);
      setBundles(data.bundles);
      const valid = data.registry.languages.map((l) => l.code);
      const saved = localStorage.getItem(LANG_STORAGE_KEY);
      if (saved && valid.includes(saved)) {
        setLangState(saved);
      } else {
        setLangState(data.registry.default);
      }
      setReady(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : 'Failed to load languages');
      setReady(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const setLang = useCallback(
    (code: string) => {
      setLangState(code);
      localStorage.setItem(LANG_STORAGE_KEY, code);
      document.documentElement.lang = code;
    },
    [],
  );

  const t = useCallback(
    (key: string, params?: Record<string, string | number>): string => {
      const raw = lookup(bundles[lang], key) ?? lookup(bundles['en'], key) ?? key;
      if (!params) return raw;
      return raw.replace(/\{(\w+)\}/g, (_match, name: string) =>
        name in params ? String(params[name]) : `{${name}}`,
      );
    },
    [bundles, lang],
  );

  const langLabel = useCallback(
    (code: string): string => {
      const entry = registry?.languages.find((l) => l.code === code);
      return entry ? entry.native_name : code;
    },
    [registry],
  );

  return (
    <I18nContext.Provider
      value={{
        ready,
        error,
        lang,
        languages: registry?.languages || [],
        setLang,
        t,
        langLabel,
        reload: () => void load(),
      }}
    >
      {children}
    </I18nContext.Provider>
  );
};

export function useI18n(): I18nContextValue {
  const ctx = useContext(I18nContext);
  if (!ctx) throw new Error('useI18n must be used inside I18nProvider');
  return ctx;
}
