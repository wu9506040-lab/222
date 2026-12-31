import { useCallback, useEffect, useState } from 'react';

export interface PersistedFilterOptions<T> {
  validator?: (v: unknown) => v is T;
  /** U21: 若传入 urlParam，则自动与 URL 查询参数双向同步（可分享/刷新保活）。 */
  urlParam?: string;
}

function readUrlParam<T>(param: string | undefined, defaultValue: T, validator?: (v: unknown) => v is T): T | undefined {
  if (!param || typeof window === 'undefined') return undefined;
  try {
    const sp = new URLSearchParams(window.location.search);
    const raw = sp.get(param);
    if (raw === null) return undefined;
    let candidate: unknown = raw;
    if (typeof defaultValue === 'number') {
      const n = Number(raw);
      candidate = Number.isFinite(n) ? n : defaultValue;
    } else if (typeof defaultValue === 'boolean') {
      candidate = raw === '1' || raw === 'true';
    }
    if (validator && !validator(candidate)) return undefined;
    return candidate as T;
  } catch {
    return undefined;
  }
}

function writeUrlParam<T>(param: string | undefined, value: T, defaultValue: T): void {
  if (!param || typeof window === 'undefined') return;
  try {
    const url = new URL(window.location.href);
    const isDefault = value === defaultValue || value === '' || value === null || value === undefined;
    if (isDefault) {
      url.searchParams.delete(param);
    } else {
      url.searchParams.set(param, String(value));
    }
    const nextSearch = url.searchParams.toString();
    const nextUrl = `${url.pathname}${nextSearch ? `?${nextSearch}` : ''}${url.hash}`;
    if (`${window.location.pathname}${window.location.search}${window.location.hash}` !== nextUrl) {
      window.history.replaceState(window.history.state, '', nextUrl);
    }
  } catch {
    // Ignore history API restrictions
  }
}

/**
 * U21 升级：支持 sessionStorage + 可选 URL 查询参数双向同步的持久化筛选 Hook。
 * 兼容旧签名 usePersistedFilter(key, defaultValue, validator) 与新签名 options 对象。
 */
export function usePersistedFilter<T>(
  storageKey: string,
  defaultValue: T,
  validatorOrOpts?: ((v: unknown) => v is T) | PersistedFilterOptions<T>,
): [T, (next: T | ((prev: T) => T)) => void, () => void] {
  const fullKey = `smf_filter_v1:${storageKey}`;
  const validator = typeof validatorOrOpts === 'function' ? validatorOrOpts : validatorOrOpts?.validator;
  const urlParam = typeof validatorOrOpts === 'object' ? validatorOrOpts?.urlParam : undefined;

  const [value, setValue] = useState<T>(() => {
    const fromUrl = readUrlParam(urlParam, defaultValue, validator);
    if (fromUrl !== undefined) return fromUrl;
    try {
      const raw = window.sessionStorage.getItem(fullKey);
      if (raw === null) return defaultValue;
      const parsed: unknown = JSON.parse(raw);
      if (validator && !validator(parsed)) return defaultValue;
      return parsed as T;
    } catch {
      return defaultValue;
    }
  });

  useEffect(() => {
    try {
      window.sessionStorage.setItem(fullKey, JSON.stringify(value));
    } catch {
      // Ignore storage quota or private-mode errors
    }
    writeUrlParam(urlParam, value, defaultValue);
  }, [fullKey, value, urlParam, defaultValue]);

  const reset = useCallback(() => {
    setValue(defaultValue);
    try {
      window.sessionStorage.removeItem(fullKey);
    } catch {
      // Ignore
    }
    writeUrlParam(urlParam, defaultValue, defaultValue);
  }, [defaultValue, fullKey, urlParam]);

  return [value, setValue, reset];
}
