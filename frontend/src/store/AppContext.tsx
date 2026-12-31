import React, { createContext, useCallback, useContext, useEffect, useMemo, useState } from 'react';
import { apiGet, apiPut } from '../api/client';
import {
  EMPTY_SIM,
  type ActiveEntity,
  type AppContextValue,
  type MetaContextData,
  type PlatformCapabilitiesData,
  type SimState,
  type ToastItem,
} from './appTypes';
import { useAuthSlice } from './useAuthSlice';
import { useGlobalSimSlice } from './useGlobalSimSlice';
import { useSandboxSlice } from './useSandboxSlice';
import { useToastSlice } from './useToastSlice';

export * from './appTypes';

interface ToastContextValue {
  toasts: ToastItem[];
  pushToast: (kind: ToastItem['kind'], text: string, action?: ToastItem['action']) => void;
  dismissToast: (id: string) => void;
}
interface AiUiContextValue {
  aiOpen: boolean;
  setAiOpen: (v: boolean) => void;
  pendingPrompt: string | null;
  askAiWith: (prompt: string) => void;
  consumePendingPrompt: () => void;
}
const AppContext = createContext<AppContextValue | null>(null);
const ToastContext = createContext<ToastContextValue | null>(null);
const AiUiContext = createContext<AiUiContextValue | null>(null);

export function AppProvider({ children }: { children: React.ReactNode }) {
  const [meta, setMeta] = useState<MetaContextData | null>(null);
  const [factory, setFactoryState] = useState<string>(() => {
    try {
      return window.sessionStorage.getItem('platform_selected_factory') || 'all';
    } catch {
      return 'all';
    }
  });
  const setFactory = useCallback((f: string) => {
    const next = (f || 'all').trim() || 'all';
    setFactoryState(next);
    try {
      window.sessionStorage.setItem('platform_selected_factory', next);
    } catch {
      /* ignore storage errors */
    }
  }, []);
  const [mode, setMode] = useState<'base' | 'adj'>('adj');
  const [version, setVersion] = useState('');
  const [selectedSku, setSelectedSku] = useState('');
  const [aiOpen, setAiOpen] = useState(false);
  const [activeEntity, setActiveEntity] = useState<ActiveEntity | null>(null);
  const [pendingPrompt, setPendingPrompt] = useState<string | null>(null);
  const [refreshTick, setRefreshTick] = useState(0);
  const [simState, setSimState] = useState<SimState>(EMPTY_SIM);
  const [platformCaps, setPlatformCaps] = useState<PlatformCapabilitiesData | null>(null);

  const refreshAll = useCallback(() => {
    setRefreshTick((t) => t + 1);
  }, []);

  const { toasts, setToasts, pushToast, dismissToast } = useToastSlice();
  const { currentUser, isAuthenticated, sessionChecked, loginUser, logout, canAct, roleDenyReason } = useAuthSlice(
    refreshAll,
    setToasts,
  );

  const loadPlatformCaps = useCallback(() => {
    if (!isAuthenticated) return;
    apiGet<PlatformCapabilitiesData>('/platform/capabilities')
      .then((data) => setPlatformCaps(data))
      .catch(() => {});
  }, [isAuthenticated]);

  const loadMeta = useCallback(() => {
    apiGet<MetaContextData>('/meta/context')
      .then((data) => {
        setMeta(data);
        setVersion((prev) => prev || data.enterprise?.active_version || 'v1.0');
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    loadMeta();
    loadPlatformCaps();
  }, [loadMeta, loadPlatformCaps, refreshTick]);

  const askAiWith = useCallback((prompt: string) => {
    setAiOpen(true);
    setPendingPrompt(prompt);
  }, []);

  const consumePendingPrompt = useCallback(() => {
    setPendingPrompt(null);
  }, []);

  const sandboxSlice = useSandboxSlice({
    factory,
    actorName: currentUser.display_name,
    pushToast,
    refreshAll,
    setSimState,
  });

  const simSlice = useGlobalSimSlice({
    simState,
    setSimState,
    sandboxActive: sandboxSlice.sandbox.active,
    setSandbox: sandboxSlice.setSandbox,
    startSandbox: sandboxSlice.startSandbox,
    factory,
    actorName: currentUser.display_name,
    pushToast,
    refreshAll,
  });

  const switchIndustryPack = useCallback(
    async (packId: string): Promise<PlatformCapabilitiesData | null> => {
      try {
        const res = await apiPut<PlatformCapabilitiesData>('/platform/industry-pack', {
          pack_id: packId,
          actor: currentUser.display_name || '企业管理员',
        });
        setPlatformCaps(res);
        setRefreshTick((t) => t + 1);
        pushToast('ok', `已切换行业包：${res.active_pack?.name || packId}（基础单位：${res.uom?.base_uom || '箱'}）`);
        return res;
      } catch (e) {
        pushToast('err', e instanceof Error ? e.message : '行业包切换失败');
        return null;
      }
    },
    [currentUser.display_name, pushToast],
  );

  const updatePlatformCaps = useCallback(
    async (patch: {
      capabilities?: Record<string, boolean>;
      uom?: Record<string, unknown>;
      custom_intel_keywords?: string[];
    }): Promise<PlatformCapabilitiesData | null> => {
      try {
        const res = await apiPut<PlatformCapabilitiesData>('/platform/capabilities', {
          ...patch,
          actor: currentUser.display_name || '企业管理员',
        });
        setPlatformCaps(res);
        setRefreshTick((t) => t + 1);
        pushToast('ok', '可插拔能力配置已保存并即时生效');
        return res;
      } catch (e) {
        pushToast('err', e instanceof Error ? e.message : '能力配置保存失败');
        return null;
      }
    },
    [currentUser.display_name, pushToast],
  );

  const contextValue = useMemo<AppContextValue>(
    () => ({
      meta,
      platformCaps,
      switchIndustryPack,
      updatePlatformCaps,
      factory,
      setFactory,
      mode,
      setMode,
      version,
      setVersion,
      selectedSku,
      setSelectedSku,
      aiOpen,
      setAiOpen,
      activeEntity,
      setActiveEntity,
      pendingPrompt,
      askAiWith,
      consumePendingPrompt,
      toasts,
      pushToast,
      dismissToast,
      refreshTick,
      refreshAll,
      currentUser,
      isAuthenticated,
      sessionChecked,
      loginUser,
      logout,
      canAct,
      roleDenyReason,
      simState,
      ...simSlice,
      sandbox: sandboxSlice.sandbox,
      startSandbox: sandboxSlice.startSandbox,
      startEventSandbox: sandboxSlice.startEventSandbox,
      selectSandboxCandidate: sandboxSlice.selectSandboxCandidate,
      setSandboxComposerOpen: sandboxSlice.setSandboxComposerOpen,
      runSandboxOp: sandboxSlice.runSandboxOp,
      undoSandboxOp: sandboxSlice.undoSandboxOp,
      commitSandbox: sandboxSlice.commitSandbox,
      rollbackLastCommit: sandboxSlice.rollbackLastCommit,
      dismissCommitReceipt: sandboxSlice.dismissCommitReceipt,
      discardSandbox: sandboxSlice.discardSandbox,
      addBasketItem: sandboxSlice.addBasketItem,
      uploadBasketFile: sandboxSlice.uploadBasketFile,
      importBasketItems: sandboxSlice.importBasketItems,
      updateBasketItem: sandboxSlice.updateBasketItem,
      removeBasketItem: sandboxSlice.removeBasketItem,
      clearBasket: sandboxSlice.clearBasket,
      evaluateBasket: sandboxSlice.evaluateBasket,
    }),
    [
      meta,
      platformCaps,
      switchIndustryPack,
      updatePlatformCaps,
      factory,
      mode,
      version,
      selectedSku,
      aiOpen,
      pendingPrompt,
      askAiWith,
      consumePendingPrompt,
      toasts,
      pushToast,
      dismissToast,
      refreshTick,
      refreshAll,
      currentUser,
      isAuthenticated,
      sessionChecked,
      loginUser,
      logout,
      canAct,
      roleDenyReason,
      simState,
      simSlice,
      sandboxSlice,
    ],
  );

  const toastCtxValue = useMemo<ToastContextValue>(
    () => ({ toasts, pushToast, dismissToast }),
    [toasts, pushToast, dismissToast],
  );
  const aiUiCtxValue = useMemo<AiUiContextValue>(
    () => ({ aiOpen, setAiOpen, pendingPrompt, askAiWith, consumePendingPrompt }),
    [aiOpen, pendingPrompt, askAiWith, consumePendingPrompt],
  );

  return (
    <ToastContext.Provider value={toastCtxValue}>
      <AiUiContext.Provider value={aiUiCtxValue}>
        <AppContext.Provider value={contextValue}>{children}</AppContext.Provider>
      </AiUiContext.Provider>
    </ToastContext.Provider>
  );
}

/** 返回当前系统计划基准日（优先来自 meta.enterprise.as_of_date，绝不硬编码历史日期）。 */
export function useAsOfDate(): string {
  const { meta } = useAppContext();
  return meta?.enterprise?.as_of_date || new Date().toISOString().slice(0, 10);
}

/** 根据工厂代码动态返回主数据中的工厂中文名称（绝不硬编码二元三目）。 */
export function useFactoryLabel(): (code: string | null | undefined) => string {
  const { meta } = useAppContext();
  return useMemo(() => {
    const map = new Map<string, string>();
    (meta?.factories || []).forEach((f) => {
      map.set(f.factory_code, f.factory_name);
    });
    return (code: string | null | undefined) => {
      if (!code || code === 'all') return '全部工厂';
      return map.get(code) || code;
    };
  }, [meta?.factories]);
}

/** 动态返回当前行业包计量单位与币种（绝不硬编码“箱”）。 */
export function useUnitConfig() {
  const { platformCaps, meta } = useAppContext();
  return useMemo(() => {
    const baseUom =
      platformCaps?.uom?.base_uom ||
      platformCaps?.uom?.base_unit ||
      platformCaps?.base_unit ||
      meta?.policy_ui?.primary_unit ||
      '箱';
    return {
      baseUom,
      rateUom: platformCaps?.uom?.rate_uom || `${baseUom}/h`,
      currencySymbol: platformCaps?.uom?.currency_symbol || '¥',
      currencyUnit: platformCaps?.uom?.currency_unit || '万元',
    };
  }, [platformCaps?.uom, platformCaps?.base_unit, meta?.policy_ui?.primary_unit]);
}

/** 动态返回当前行业包术语映射（如“效期/批次”“换线/CIP”等）。 */
const EMPTY_RECORD: Readonly<Record<string, string>> = Object.freeze({});
const EMPTY_CAPS: Readonly<Record<string, boolean>> = Object.freeze({});

export function useTerminology() {
  const { platformCaps } = useAppContext();
  const terms = platformCaps?.terminology ?? EMPTY_RECORD;
  return useCallback((key: string, fallback: string) => terms[key] || fallback, [terms]);
}

/** 动态查询当前启用的可插拔能力开关。 */
export function useCapabilities() {
  const { platformCaps } = useAppContext();
  const caps = platformCaps?.capabilities ?? EMPTY_CAPS;
  const isEnabled = useCallback((capKey: string, fallback = true) => {
    if (capKey in caps) return Boolean(caps[capKey]);
    return fallback;
  }, [caps]);
  return { caps, isEnabled, activePackId: platformCaps?.active_pack_id || 'fmcg_food', platformCaps };
}

export function useAppContext(): AppContextValue {
  const ctx = useContext(AppContext);
  if (!ctx) throw new Error('useAppContext 必须在 AppProvider 内使用');
  return ctx;
}

export function useToastContext(): ToastContextValue {
  const ctx = useContext(ToastContext);
  if (!ctx) throw new Error('useToastContext must be used inside AppProvider');
  return ctx;
}

export function useAiUiContext(): AiUiContextValue {
  const ctx = useContext(AiUiContext);
  if (!ctx) throw new Error('useAiUiContext must be used inside AppProvider');
  return ctx;
}
