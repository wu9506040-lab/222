import { useCallback, useEffect, useRef, useState } from 'react';
import { apiGet } from '../api/client';
import {
  fetchV2Scopes,
  getExplicitV2Scope,
  pickV2Scope,
  rememberV2Scope,
  type V2DictionaryTerm,
  type V2Scope,
  type V2ScopeOption,
} from '../utils/v2Api';

export const V2_SCOPE_EVENT = 'scm:v2-scope-changed';

function readRememberedScope(): V2Scope | null {
  const s = getExplicitV2Scope();
  return s.tenantId && s.factoryCode ? s : null;
}

function broadcastScope(): void {
  try {
    window.dispatchEvent(new Event(V2_SCOPE_EVENT));
  } catch {
    // ignore event dispatch failures in non-browser test environments
  }
}

/** 全局统一账套/工厂范围：顶栏与各业务页共享同一来源（后端 scopes 接口），禁止前端硬编码租户。 */
export function useV2Scope() {
  const [options, setOptions] = useState<V2ScopeOption[]>([]);
  const [scope, setScopeState] = useState<V2Scope | null>(() => readRememberedScope());
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [reloadTick, setReloadTick] = useState(0);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    const ctrl = new AbortController();
    setLoading(true);
    setError('');
    fetchV2Scopes(ctrl.signal)
      .then((list) => {
        if (ctrl.signal.aborted) return;
        setOptions(list);
        const explicit = readRememberedScope();
        const next = pickV2Scope(list, explicit || undefined);
        if (next) {
          setScopeState(next);
          const same = explicit && explicit.tenantId === next.tenantId && explicit.factoryCode === next.factoryCode;
          if (!same) {
            rememberV2Scope(next);
            broadcastScope();
          }
        } else {
          setScopeState(null);
        }
      })
      .catch((err: unknown) => {
        if (ctrl.signal.aborted) return;
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setOptions([]);
        setError(err instanceof Error ? err.message : '账套/工厂范围加载失败');
      })
      .finally(() => {
        if (!ctrl.signal.aborted && mountedRef.current) setLoading(false);
      });
    return () => ctrl.abort();
  }, [reloadTick]);

  useEffect(() => {
    const sync = () => {
      const explicit = readRememberedScope();
      if (!explicit) return;
      setScopeState((prev) => (prev && prev.tenantId === explicit.tenantId && prev.factoryCode === explicit.factoryCode ? prev : explicit));
    };
    window.addEventListener(V2_SCOPE_EVENT, sync);
    window.addEventListener('storage', sync);
    return () => {
      window.removeEventListener(V2_SCOPE_EVENT, sync);
      window.removeEventListener('storage', sync);
    };
  }, []);

  const setScope = useCallback((next: V2Scope) => {
    if (!next.tenantId || !next.factoryCode) return;
    setScopeState(next);
    rememberV2Scope(next);
    broadcastScope();
  }, []);

  const reload = useCallback(() => setReloadTick((n) => n + 1), []);

  return { scope, options, loading, error, setScope, reload };
}

/** 读取业务数据字典当前生效版本（驱动全站指标 ? 悬停提示）。 */
export function useV2Dictionary(tenantId: string | undefined) {
  const [dictionary, setDictionary] = useState<V2DictionaryTerm[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!tenantId) {
      setDictionary([]);
      return;
    }
    const ctrl = new AbortController();
    setLoading(true);
    setError('');
    apiGet<V2DictionaryTerm[]>('/v2/dictionary/display', { tenant_id: tenantId }, { noCache: true, signal: ctrl.signal })
      .then((rows) => {
        if (!ctrl.signal.aborted) setDictionary(Array.isArray(rows) ? rows : []);
      })
      .catch((err: unknown) => {
        if (ctrl.signal.aborted) return;
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setDictionary([]);
        setError(err instanceof Error ? err.message : '业务数据字典加载失败');
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoading(false);
      });
    return () => ctrl.abort();
  }, [tenantId]);

  return { dictionary, loading, error };
}
