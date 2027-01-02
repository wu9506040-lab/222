import { useCallback, useEffect, useState } from 'react';
import { apiGet, isAbortError } from '../api/client';
import { useV2Dictionary, useV2Scope } from './useV2Scope';
import type { V2ContextData, V2PlanningStagesData } from '../utils/v2Api';

export interface V2PlanningBundle {
  scope: ReturnType<typeof useV2Scope>['scope'];
  scopeOptions: ReturnType<typeof useV2Scope>['options'];
  scopeLoading: boolean;
  scopeError: string;
  ctx: V2ContextData | null;
  stages: V2PlanningStagesData | null;
  dictionary: ReturnType<typeof useV2Dictionary>['dictionary'];
  loading: boolean;
  error: string;
  reload: () => void;
  reloadScope: () => void;
}

/** 所有统一业务页共用的只读 v2 数据源：/v2/planning/context + /v2/planning/stages + 业务数据字典 + 全局范围。 */
export function useV2Planning(): V2PlanningBundle {
  const { scope, options: scopeOptions, loading: scopeLoading, error: scopeError, reload: reloadScope } = useV2Scope();
  const { dictionary } = useV2Dictionary(scope?.tenantId);
  const [ctx, setCtx] = useState<V2ContextData | null>(null);
  const [stages, setStages] = useState<V2PlanningStagesData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [tick, setTick] = useState(0);
  const reload = useCallback(() => setTick((n) => n + 1), []);

  useEffect(() => {
    if (!scope) {
      setCtx(null);
      setStages(null);
      setLoading(scopeLoading);
      setError('');
      return;
    }
    const ctrl = new AbortController();
    setLoading(true);
    setError('');
    const params = { tenant_id: scope.tenantId, factory_code: scope.factoryCode };
    Promise.all([
      apiGet<V2ContextData>('/v2/planning/context', params, { noCache: true, signal: ctrl.signal }),
      apiGet<V2PlanningStagesData>('/v2/planning/stages', params, { noCache: true, signal: ctrl.signal }),
    ])
      .then(([context, stageData]) => {
        if (ctrl.signal.aborted) return;
        setCtx(context);
        setStages(stageData);
      })
      .catch((err: unknown) => {
        if (ctrl.signal.aborted || isAbortError(err)) return;
        setCtx(null);
        setStages(null);
        setError(err instanceof Error ? err.message : '标准计划数据加载失败');
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoading(false);
      });
    return () => ctrl.abort();
  }, [scope, scopeLoading, tick]);

  return { scope, scopeOptions, scopeLoading, scopeError, ctx, stages, dictionary, loading, error, reload, reloadScope };
}
