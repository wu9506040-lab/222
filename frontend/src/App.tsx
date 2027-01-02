import { ReactNode, Suspense, lazy, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { BrowserRouter, Navigate, Route, Routes, useLocation, useNavigate } from 'react-router-dom';
import { apiGet, apiPost, subscribeNetActivity } from './api/client';
import { BRAND } from './brand';
import AiSidebar from './components/AiSidebar';
import { CommandPalette } from './components/common/CommandPalette';
import { QuickStartRail, ShortcutHelpModal } from './components/common/QuickStartAndShortcuts';
import { hasActiveOverlay } from './utils/overlayStack';
import ErrorBoundary from './components/ErrorBoundary';
import GlobalSimBar from './components/GlobalSimBar';
import IntelRadarDrawer, { type IntelFeedResponse, type IntelSummary } from './components/IntelRadarDrawer';
import NotificationCenter from './components/NotificationCenter';
import WeatherCenterDrawer from './components/WeatherCenterDrawer';
import TraceDrawer from './components/TraceDrawer';
import { TraceProvider } from './components/TraceContext';
import { ModalShell } from './components/Phase9Panels';
import { SlideDrawer } from './components/SlideDrawer';
import { LoginGate } from './components/common/PageStateBanner';
import { SparklesIcon } from './components/Icons';
import { AppProvider, useAppContext, useAsOfDate } from './store/AppContext';
import { useV2Scope } from './hooks/useV2Scope';

const ApsPage = lazy(() => import('./pages/ApsPage'));
const CockpitPage = lazy(() => import('./pages/CockpitPage'));
const DemandPage = lazy(() => import('./pages/DemandPage'));
const ConfigCenterPage = lazy(() => import('./pages/ConfigCenterPage'));
const SopPage = lazy(() => import('./pages/SopPage'));
const MpsPage = lazy(() => import('./pages/MpsPage'));
const InventoryKittingPage = lazy(() => import('./pages/InventoryKittingPage'));
const DecisionCenterPage = lazy(() => import('./pages/DecisionCenterPage'));
const OnboardingWizardPage = lazy(() => import('./pages/OnboardingWizardPage'));
const ExecutionLoopPage = lazy(() => import('./pages/ExecutionLoopPage'));
const WorkspaceHubPage = lazy(() => import('./pages/WorkspaceHubPage'));
const ReviewReportPage = lazy(() => import('./pages/ReviewReportPage'));
const ExecutiveShareViewPage = lazy(() => import('./pages/ExecutiveShareViewPage'));

interface FreshnessLine {
  key: string; label: string; status: string;
  last_sync: string; records: number; unit: string; source: string; note: string;
}

interface NavItem {
  path: string;
  label: string;
  permPath: string;
}

const NAV_ITEMS: NavItem[] = [
  { path: '/', label: '经营总览', permPath: '/' },
  { path: '/mps', label: '需求与主计划', permPath: '/aps' },
  { path: '/aps', label: '高级排程', permPath: '/aps' },
  { path: '/inventory', label: '库存齐套', permPath: '/sop' },
  { path: '/decisions', label: '异常决策中心', permPath: '/' },
];


function RequireRole({
  path,
  allowedRoutes,
  role,
  sessionChecked,
  onOpenLogin,
  children,
}: {
  path: string;
  allowedRoutes: string[];
  role: string;
  sessionChecked: boolean;
  onOpenLogin: () => void;
  children: ReactNode;
}) {
  const navigate = useNavigate();
  const ready = path === '/' || sessionChecked;
  const allowed = path === '/' || allowedRoutes.includes(path);
  if (!ready) {
    return (
      <div style={{ padding: '48px 24px', textAlign: 'center', color: '#64748b', fontSize: 13 }}>
        正在校验岗位会话权限…
      </div>
    );
  }
  if (!allowed) {
    return (
      <div style={{ padding: '48px 24px', display: 'flex', justifyContent: 'center' }} data-testid="v15-access-denied">
        <div className="card" style={{ maxWidth: 460, width: '100%', padding: 24, textAlign: 'center' }}>
          <h3 style={{ margin: '0 0 8px', fontSize: 16, color: '#0f172a' }}>无访问权限</h3>
          <p className="sub-text" style={{ margin: '0 0 16px', lineHeight: 1.6 }}>
            当前岗位身份「{role}」无权访问 <code>{path}</code>。请切换具备对应权限的岗位账号或返回经营总览。
          </p>
          <div style={{ display: 'flex', gap: 10, justifyContent: 'center' }}>
            <button type="button" className="btn" onClick={() => navigate('/')}>返回经营总览</button>
            <button type="button" className="btn btn-primary" onClick={onOpenLogin}>切换岗位账号</button>
          </div>
        </div>
      </div>
    );
  }
  return <>{children}</>;
}

function ShellLayout() {
  const { pathname } = useLocation();
  const navigate = useNavigate();
  const {
    meta,
    factory,
    setFactory,
    aiOpen,
    setAiOpen,
    askAiWith,
    setActiveEntity,
    toasts,
    dismissToast,
    currentUser,
    canAct,
    roleDenyReason,
    isAuthenticated,
    sessionChecked,
    loginUser,
    logout,
    pushToast,
    sandbox,
    startSandbox,
    setSandboxComposerOpen,
    refreshTick,
    refreshAll,
    platformCaps,
  } = useAppContext();

  const asOfDate = useAsOfDate();
  const [loginOpen, setLoginOpen] = useState(false);
  const [freshOpen, setFreshOpen] = useState(false);
  const [freshLines, setFreshLines] = useState<FreshnessLine[]>([]);
  const [freshLoading, setFreshLoading] = useState(false);
  const [recalcBusy, setRecalcBusy] = useState(false);
  const [isBlankTenant, setIsBlankTenant] = useState(false);
  const { scope: v2Scope, options: v2ScopeOptions, loading: v2ScopeLoading, setScope: setV2Scope } = useV2Scope();
  const hasV2RealScope = !v2ScopeLoading && Boolean(v2Scope) && v2ScopeOptions.length > 0;

  useEffect(() => {
    if (hasV2RealScope) setIsBlankTenant(false);
  }, [hasV2RealScope]);

  useEffect(() => {
    apiGet<{ is_blank?: boolean }>('/demo-pack/status')
      .then((res) => setIsBlankTenant(Boolean(res?.is_blank)))
      .catch(() => {});
  }, [meta]);
  const [loginName, setLoginName] = useState('');
  const [loginPwd, setLoginPwd] = useState('');
  const [loginBusy, setLoginBusy] = useState(false);
  const [loginError, setLoginError] = useState('');
  const [pendingBranchCount, setPendingBranchCount] = useState(0);
  const isLocalHost = typeof window !== 'undefined' && ['localhost', '127.0.0.1', '127.0.0.2', '::1'].includes(window.location.hostname);
  const [isOnline, setIsOnline] = useState(() => (isLocalHost ? true : typeof navigator !== 'undefined' ? navigator.onLine : true));
  const [weatherOpen, setWeatherOpen] = useState(false);
  const [intelOpen, setIntelOpen] = useState(false);
  const [cmdkOpen, setCmdkOpen] = useState(false);
  const [userMenuOpen, setUserMenuOpen] = useState(false);
  const [userMenuPos, setUserMenuPos] = useState<{ top: number; right: number }>({ top: 48, right: 16 });
  const userMenuBtnRef = useRef<HTMLButtonElement | null>(null);
  const userMenuPortalRef = useRef<HTMLDivElement | null>(null);
  const [showroomMode, setShowroomMode] = useState(() => {
    try { return sessionStorage.getItem('platform_showroom_mode') === '1'; } catch { return false; }
  });
  useEffect(() => {
    document.body.classList.toggle('is-showroom-mode', showroomMode);
    try { sessionStorage.setItem('platform_showroom_mode', showroomMode ? '1' : '0'); } catch { /* ignore */ }
  }, [showroomMode]);
  const [intelSummary, setIntelSummary] = useState<IntelSummary | null>(null);
  const [netBusy, setNetBusy] = useState(false);
  useEffect(() => subscribeNetActivity((n) => setNetBusy(n > 0)), []);
  useEffect(() => {
    let alive = true;
    const roleFilter = currentUser.role === '管理层' ? 'all' : currentUser.role;
    apiGet<{ pending_count: number }>('/plan-branches/badge', { owner_role: roleFilter }, { retries: 0 })
      .then((res) => {
        if (alive) setPendingBranchCount(Number(res.pending_count || 0));
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [currentUser.role, isAuthenticated, pathname]);
  const [activeJob, setActiveJob] = useState<{ job_id: string; title: string; progress_pct: number; stage_label: string; status: string } | null>(null);
  const allowedRoutes = currentUser.allowed_routes || ['/'];
  const inGovernance = pathname === '/config' || pathname === '/governance';
  const showBlankBanner = isBlankTenant && !hasV2RealScope && pathname !== '/onboarding';
  const selectedV2ScopeIdx = v2Scope
    ? v2ScopeOptions.findIndex((o) => o.tenant_id === v2Scope.tenantId && o.factory_code === v2Scope.factoryCode)
    : -1;

  const openFreshness = () => {
    setFreshOpen(true);
    setFreshLoading(true);
    apiGet<{ lines: FreshnessLine[] }>('/ingestion/state')
      .then((res) => setFreshLines(res.lines || []))
      .catch((e) => pushToast('err', `数据同步状态加载失败：${(e as Error).message}`))
      .finally(() => setFreshLoading(false));
  };

  useEffect(() => {
    const onOnline = () => setIsOnline(true);
    const onOffline = () => setIsOnline(false);
    window.addEventListener('online', onOnline);
    window.addEventListener('offline', onOffline);
    return () => {
      window.removeEventListener('online', onOnline);
      window.removeEventListener('offline', onOffline);
    };
  }, []);

  useEffect(() => {
    if (!isAuthenticated) {
      setActiveJob(null);
      return;
    }
    let alive = true;
    let timer: number | undefined;
    const poll = () => {
      if (document.hidden || !navigator.onLine) return;
      apiGet<{ items: { job_id: string; title: string; progress_pct: number; stage_label: string; status: string }[] }>('/jobs', { limit: 3 }, { retries: 0 })
        .then((res) => {
          if (!alive) return;
          const running = (res.items || []).find((j) => j.status === 'running' || j.status === 'pending') || null;
          setActiveJob((prev) => {
            if (prev && !running) {
              pushToast('ok', `后台任务「${prev.title}」已计算完成`);
            }
            return running;
          });
        })
        .catch(() => {});
    };
    const startTimer = () => {
      if (timer !== undefined) window.clearInterval(timer);
      timer = window.setInterval(poll, 8000);
    };
    const onVisibility = () => {
      if (document.hidden) {
        if (timer !== undefined) {
          window.clearInterval(timer);
          timer = undefined;
        }
      } else {
        poll();
        startTimer();
      }
    };
    poll();
    startTimer();
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      alive = false;
      if (timer !== undefined) window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [isAuthenticated, pushToast]);

  useEffect(() => {
    const onEscapeClose = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented || hasActiveOverlay()) return;
      const masks = Array.from(document.querySelectorAll<HTMLElement>('.modal-backdrop, .modal-mask, .cc-drawer-mask'));
      const visible = masks
        .filter((el) => {
          const r = el.getBoundingClientRect();
          const st = getComputedStyle(el);
          return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
        })
        .sort((a, b) => {
          const za = Number.parseInt(getComputedStyle(a).zIndex || '0', 10) || 0;
          const zb = Number.parseInt(getComputedStyle(b).zIndex || '0', 10) || 0;
          return zb - za;
        });
      const topMask = visible[0];
      if (topMask && topMask.getAttribute('data-non-dismissible') !== 'true') {
        e.preventDefault();
        topMask.click();
      }
    };
    window.addEventListener('keydown', onEscapeClose, false);
    return () => window.removeEventListener('keydown', onEscapeClose, false);
  }, []);

  useEffect(() => {
    setUserMenuOpen(false);
  }, [location.pathname]);

  useEffect(() => {
    if (!userMenuOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setUserMenuOpen(false);
    };
    const onPointerDown = (e: MouseEvent) => {
      const t = e.target as Node | null;
      if (t && (userMenuBtnRef.current?.contains(t) || userMenuPortalRef.current?.contains(t))) return;
      setUserMenuOpen(false);
    };
    const updatePos = () => {
      const r = userMenuBtnRef.current?.getBoundingClientRect();
      if (r) setUserMenuPos({ top: Math.round(r.bottom + 4), right: Math.max(8, Math.round(window.innerWidth - r.right)) });
    };
    updatePos();
    window.addEventListener('keydown', onKey);
    window.addEventListener('mousedown', onPointerDown);
    window.addEventListener('resize', updatePos);
    return () => {
      window.removeEventListener('keydown', onKey);
      window.removeEventListener('mousedown', onPointerDown);
      window.removeEventListener('resize', updatePos);
    };
  }, [userMenuOpen]);

  useEffect(() => {
    if (!isAuthenticated) {
      setIntelSummary(null);
      return;
    }
    let alive = true;
    const loadBadge = () => {
      apiGet<IntelFeedResponse>('/intel/feed', { limit: 1 })
        .then((res) => {
          if (alive && res?.summary) setIntelSummary(res.summary);
        })
        .catch(() => {});
    };
    const first = window.setTimeout(loadBadge, 2200);
    const timer = window.setInterval(loadBadge, 10 * 60 * 1000);
    return () => {
      alive = false;
      window.clearTimeout(first);
      window.clearInterval(timer);
    };
  }, [isAuthenticated, refreshTick, platformCaps?.active_pack_id]);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setCmdkOpen((v) => !v);
      } else if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'j') {
        e.preventDefault();
        setAiOpen(!aiOpen);
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [aiOpen, setAiOpen]);

  return (
    <div className="app-shell v136-top-shell">
      {netBusy && (
        <div
          aria-label="页面数据加载中"
          style={{
            position: 'fixed',
            top: 0,
            left: 0,
            right: 0,
            height: 3,
            zIndex: 'var(--z-toast, 9000)',
            background: 'linear-gradient(90deg, #2563eb 0%, #38bdf8 50%, #2563eb 100%)',
            pointerEvents: 'none',
          }}
        />
      )}
      <a href="#main-content" className="skip-link">跳转到主内容区</a>
      <div className="v136-stage">
        <header className="v136-hdr-wrap" data-v125-topbar="1" data-v136-topbar="1">
          <div className="v136-hdr-top">
            <div className="v125-hdr-left">
              <button
                type="button"
                className="v136-brand-btn"
                onClick={() => navigate('/')}
                title={BRAND.name}
              >
                <span className="brand-mark">{BRAND.logoChar}</span>
                <span className="v125-crumb-org">{meta?.enterprise.enterprise_name || BRAND.workspaceFallback}</span>
              </button>

              <span className="v125-hdr-div" aria-hidden="true" />

              <div className="hdr-meta">
                <select className="ctx-select ctx-select-sm" aria-label="工厂范围选择" value={factory} onChange={(e) => setFactory(e.target.value)} title="工厂范围">
                  <option value="all">全部工厂</option>
                  {(meta?.factories || []).map((f) => (
                    <option key={f.factory_code} value={f.factory_code}>
                      {f.factory_code} · {f.factory_name}
                    </option>
                  ))}
                </select>
                <span className="hdr-asof tnum" title="计划基准日">基准日 {meta?.enterprise.as_of_date || '—'}</span>
              </div>
            </div>

            <div className="v125-hdr-right">
              {activeJob && (
                <span className="pill pill-brand tnum" title={activeJob.stage_label}>
                  后台计算 {activeJob.progress_pct}%
                </span>
              )}

              <button
                type="button"
                className="env-entry-btn"
                data-open-weather-btn="1"
                onClick={() => setWeatherOpen(true)}
                title="天气中心：查看实时天气与预测因子"
              >
                <span aria-hidden="true">☀</span><span className="hdr-compact-txt"> 天气</span>
              </button>

              <button
                type="button"
                className={`env-entry-btn ${intelSummary && intelSummary.attention_count > 0 ? 'has-alert' : ''}`}
                data-open-intel-btn="1"
                onClick={() => setIntelOpen(true)}
                title={
                  intelSummary?.radar_title || platformCaps?.radar_title
                    ? `${intelSummary?.radar_title || platformCaps?.radar_title}：${intelSummary?.radar_subtitle || platformCaps?.radar_subtitle || '原料、供应、政策与市场异动'}`
                    : '行业情报雷达：原料、供应、政策与市场异动'
                }
              >
                <span aria-hidden="true">◉</span><span className="hdr-compact-txt"> 雷达</span>
                {intelSummary && intelSummary.attention_count > 0 && (
                  <span
                    className={`env-badge ${intelSummary.red_count > 0 ? 'is-red' : 'is-orange'}`}
                    data-intel-badge="1"
                    title={`红色预警 ${intelSummary.red_count} 条 · 橙色关注 ${intelSummary.orange_count} 条`}
                  >
                    {intelSummary.attention_count}
                  </span>
                )}
              </button>



              <span className="v125-hdr-div" aria-hidden="true" />

              <button
                type="button"
                className={`btn btn-sim-entry ${sandbox.active ? 'is-active' : ''}`}
                data-open-sandbox-btn="1"
                data-sandbox-entry-btn="1"
                onClick={() => {
                  const autoJump = meta?.policy_ui?.sandbox_auto_navigate_aps ?? true;
                  if (sandbox.active) {
                    if (autoJump && pathname !== '/aps') {
                      navigate('/aps');
                      setSandboxComposerOpen(true);
                    } else {
                      setSandboxComposerOpen(!sandbox.composerOpen);
                    }
                  } else {
                    void startSandbox(true);
                    if (autoJump && pathname !== '/aps') {
                      navigate('/aps');
                    }
                  }
                }}
                title="多因子推演沙箱：组合推演并对比正式基线，确认后才落地"
              >
                {sandbox.active ? `沙箱中 (${(sandbox.data?.basket?.length ?? 0) > 0 ? sandbox.data?.basket?.length : (sandbox.data?.ops_count ?? 0)})` : '多因子沙箱'}
              </button>

              <button
                type="button"
                className={`btn-ai-pill ${aiOpen ? 'on' : ''}`}
                onClick={() => setAiOpen(!aiOpen)}
                title="快捷键 Ctrl+J 呼出 AI 决策助手"
              >
                <SparklesIcon size={13} />
                AI 助手
              </button>

              <button
                type="button"
                className="v125-hdr-link"
                onClick={() => navigate('/decisions')}
                title={`待确认自动方案分支 ${pendingBranchCount} 条；点击前往异常决策中心`}
                data-testid="v15-pending-branch-badge"
                style={pendingBranchCount > 0 ? { color: '#b45309', fontWeight: 700 } : undefined}
              >
                待确认 {pendingBranchCount}
              </button>

              <NotificationCenter />

              {v2ScopeOptions.length > 0 && (
                <span className="v2u-scope-switcher" data-testid="global-v2-scope-switcher">
                  <select
                    className="v2u-scope-select"
                    aria-label="全局账套与工厂切换"
                    title="全局账套/工厂范围：同步经营总览、需求与主计划、高级排程、异常决策中心与配置中心"
                    value={selectedV2ScopeIdx >= 0 ? String(selectedV2ScopeIdx) : ''}
                    onChange={(e) => {
                      const idx = Number(e.target.value);
                      const picked = v2ScopeOptions[idx];
                      if (picked) setV2Scope({ tenantId: picked.tenant_id, factoryCode: picked.factory_code });
                    }}
                    data-testid="global-v2-scope-select"
                  >
                    {v2ScopeOptions.map((o, idx) => (
                      <option key={`${o.tenant_id}-${o.factory_code}-${idx}`} value={String(idx)}>
                        {o.label ? `${o.label}（${o.tenant_id} · ${o.factory_code}）` : `${o.tenant_id} · ${o.factory_code}`}
                      </option>
                    ))}
                  </select>
                </span>
              )}

              {allowedRoutes.includes('/config') && (
                <button
                  type="button"
                  className={`v125-hdr-link ${inGovernance ? 'active' : ''}`}
                  onClick={() => navigate('/config')}
                  title="管理员配置中心：版本化控制面、业务数据字典、经验规则库"
                  data-testid="hdr-config-link"
                >
                  ⚙ 配置中心
                </button>
              )}

              <button
                type="button"
                className="v125-hdr-link"
                data-cmdk-trigger="1"
                onClick={() => setCmdkOpen(true)}
                title="全局对象与页面速查（快捷键 Cmd/Ctrl + K）"
              >
                ⌘K 速查
              </button>

              <div className="w65-more-wrap">
                <button
                  ref={userMenuBtnRef}
                  type="button"
                  className="user-chip"
                  style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                  data-user-menu-btn="1"
                  aria-expanded={userMenuOpen}
                  onClick={() => {
                    const r = userMenuBtnRef.current?.getBoundingClientRect();
                    if (r) setUserMenuPos({ top: Math.round(r.bottom + 4), right: Math.max(8, Math.round(window.innerWidth - r.right)) });
                    setUserMenuOpen((v) => !v);
                  }}
                  title={`${currentUser.display_name} · ${currentUser.role}`}
                >
                  {(currentUser?.display_name || currentUser?.role || currentUser?.username || '访客').split('（')[0]} ▾
                </button>
                {userMenuOpen && createPortal(
                  <div
                    ref={userMenuPortalRef}
                    className="w65-more-menu"
                    style={{ position: 'fixed', top: userMenuPos.top, right: userMenuPos.right, zIndex: 1300 }}
                  >
                    <div style={{ padding: '4px 8px', fontSize: 11, color: '#64748b', borderBottom: '1px solid #f1f5f9', marginBottom: 2 }}>
                      {currentUser.display_name} · {currentUser.role}
                    </div>
                    <button type="button" className="btn btn-xs btn-ghost" onClick={() => { setUserMenuOpen(false); openFreshness(); }}>
                      数据同步状态
                    </button>
                    <button type="button" className="btn btn-xs btn-ghost" onClick={() => { setUserMenuOpen(false); setIntelOpen(true); }}>
                      行业情报雷达{intelSummary && intelSummary.attention_count > 0 ? ` (${intelSummary.attention_count})` : ''}
                    </button>
                    <button
                      type="button"
                      className={`btn btn-xs btn-ghost ${inGovernance ? 'active' : ''}`}
                      onClick={() => {
                        setUserMenuOpen(false);
                        if (!allowedRoutes.includes('/config')) {
                          pushToast('warn', `当前身份「${currentUser.role}」无权进入系统设置`);
                          return;
                        }
                        navigate('/config');
                      }}
                    >
                      ⚙ 系统设置与主数据
                    </button>
                    <button type="button" className="btn btn-xs btn-ghost" data-showroom-toggle="1" onClick={() => { setShowroomMode((v) => !v); setUserMenuOpen(false); }}>
                      📺 展厅大屏模式：{showroomMode ? '已开启' : '关闭'}
                    </button>
                    <button type="button" className="btn btn-xs btn-ghost" onClick={() => { setUserMenuOpen(false); setLoginOpen(true); }}>
                      {isAuthenticated ? '切换账号' : '账号登录'}
                    </button>
                    {isAuthenticated && (
                      <button
                        type="button"
                        className="btn btn-xs btn-ghost"
                        data-logout-btn="1"
                        onClick={() => {
                          setUserMenuOpen(false);
                          logout();
                          pushToast('ok', '已退出登录');
                        }}
                      >
                        退出登录
                      </button>
                    )}
                  </div>,
                  document.body,
                )}
              </div>
            </div>
          </div>

          <nav className="v136-nav-bar" aria-label="一级工作台" data-testid="v136-top-nav">
            {NAV_ITEMS.map((item) => {
              const allowed = item.permPath === '/' || allowedRoutes.includes(item.permPath);
              const active = pathname === item.path;
              return (
                <button
                  key={item.path}
                  type="button"
                  className={`v136-nav-tab ${active ? 'active' : ''}`}
                  data-nav-path={item.path}
                  style={allowed ? undefined : { opacity: 0.42 }}
                  title={allowed ? item.label : `当前角色「${currentUser.role}」无权访问此页面`}
                  aria-current={active ? 'page' : undefined}
                  onClick={() => {
                    if (!allowed) {
                      pushToast('warn', `当前身份「${currentUser.role}」无权进入「${item.label}」，请登录对应岗位账号`);
                      if (!isAuthenticated) setLoginOpen(true);
                      return;
                    }
                    navigate(item.path);
                  }}
                >
                  {allowed ? item.label : `🔒 ${item.label}`}
                </button>
              );
            })}
          </nav>
        </header>

        {sessionChecked && !isAuthenticated && (
          <div
            role="status"
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 12,
              padding: '6px 16px',
              background: '#eff6ff',
              borderBottom: '1px solid #bfdbfe',
              color: '#1e40af',
              fontSize: 12.5,
            }}
          >
            <span>当前为未登录访客只读态（写操作与岗位工作台已按 RBAC 保护）。请使用岗位账号密码登录解锁完整操作。</span>
            <button type="button" className="btn btn-sm btn-primary" onClick={() => setLoginOpen(true)}>
              立即登录
            </button>
          </div>
        )}

        {showBlankBanner && (
          <div
            data-testid="blank-tenant-banner"
            style={{
              display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 12,
              padding: '10px 18px', background: '#eff6ff', borderBottom: '1px solid #bfdbfe', fontSize: 13, color: '#1e3a8a',
            }}
          >
            <span>当前为空白企业账套（0 预设业务数据）：请选择开启新企业开账向导，或一键加载官方演示账套体验。</span>
            <div style={{ display: 'flex', gap: 8 }}>
              <button type="button" className="btn btn-sm btn-primary" onClick={() => navigate('/onboarding')}>
                开启新企业 6 步开账向导
              </button>
              <button
                type="button"
                className="btn btn-sm"
                onClick={async () => {
                  try {
                    await apiPost('/demo-pack/install', {});
                    setIsBlankTenant(false);
                    refreshAll();
                    pushToast('ok', '官方演示账套已安装');
                  } catch (e) {
                    pushToast('err', e instanceof Error ? e.message : '安装演示账套失败');
                  }
                }}
              >
                一键体验官方演示账套
              </button>
            </div>
          </div>
        )}

        {!isOnline && !isLocalHost && (
          <div className="offline-banner" role="alert">
            网络连接已断开，当前展示为本地缓存视图；恢复联网后将自动同步最新数据。
          </div>
        )}

        {!isBlankTenant && !hasV2RealScope && isAuthenticated && (
          <button
            type="button"
            data-demo-watermark="1"
            onClick={() => navigate('/onboarding')}
            title="当前运行官方演示账套数据，点击切换为自己公司开账"
            style={{
              position: 'fixed',
              bottom: 10,
              left: 12,
              zIndex: 900,
              cursor: 'pointer',
              padding: '3px 10px',
              borderRadius: 999,
              fontSize: 11,
              fontWeight: 600,
              color: '#92400e',
              background: 'rgba(254, 243, 199, 0.95)',
              border: '1px solid #fcd34d',
              boxShadow: '0 2px 6px rgba(15, 23, 42, 0.08)',
            }}
          >
            演示账套 · 换成我的公司{asOfDate ? ` · 基准日 ${asOfDate}` : ''}
          </button>
        )}

        {(sandbox.active || Boolean(sandbox.lastCommitReceipt)) && <GlobalSimBar />}
        {isAuthenticated && <QuickStartRail />}

        <div className="shell-body">
          <div className="main-col">
            <main id="main-content" className={`page-scroll v136-viewport-main ${inGovernance || sandbox.active ? 'is-scrollable' : 'is-onepage'}`}>
              {sessionChecked && !isAuthenticated ? (
                <LoginGate
                  loginName={loginName}
                  setLoginName={setLoginName}
                  loginPwd={loginPwd}
                  setLoginPwd={setLoginPwd}
                  loginBusy={loginBusy}
                  loginError={loginError}
                  onSubmit={async (e) => {
                    e.preventDefault();
                    if (loginBusy) return;
                    const u = loginName.trim();
                    const p = loginPwd.trim();
                    if (!u || !p) {
                      setLoginError('请输入用户名和密码后再登录');
                      return;
                    }
                    setLoginError('');
                    setLoginBusy(true);
                    try {
                      await loginUser(u, loginPwd);
                      setLoginPwd('');
                    } catch (err) {
                      setLoginError(err instanceof Error ? err.message : '登录失败');
                    } finally {
                      setLoginBusy(false);
                    }
                  }}
                />
              ) : (
              <ErrorBoundary key={pathname} scope={pathname}>
                <Suspense fallback={<div className="empty-state">页面模块加载中…</div>}>
                  <Routes>
                    <Route path="/" element={<CockpitPage />} />
                    <Route path="/v2" element={<Navigate to="/" replace />} />
                    <Route path="/v2/config" element={<Navigate to="/config" replace />} />
                    <Route
                      path="/demand"
                      element={
                        <RequireRole path="/demand" allowedRoutes={allowedRoutes} role={currentUser.role} sessionChecked={sessionChecked} onOpenLogin={() => setLoginOpen(true)}>
                          <DemandPage />
                        </RequireRole>
                      }
                    />
                    <Route
                      path="/sop"
                      element={
                        <RequireRole path="/sop" allowedRoutes={allowedRoutes} role={currentUser.role} sessionChecked={sessionChecked} onOpenLogin={() => setLoginOpen(true)}>
                          <SopPage />
                        </RequireRole>
                      }
                    />
                    <Route
                      path="/aps"
                      element={
                        <RequireRole path="/aps" allowedRoutes={allowedRoutes} role={currentUser.role} sessionChecked={sessionChecked} onOpenLogin={() => setLoginOpen(true)}>
                          <ApsPage />
                        </RequireRole>
                      }
                    />
                    <Route
                      path="/mps"
                      element={
                        <RequireRole path="/aps" allowedRoutes={allowedRoutes} role={currentUser.role} sessionChecked={sessionChecked} onOpenLogin={() => setLoginOpen(true)}>
                          <MpsPage />
                        </RequireRole>
                      }
                    />
                    <Route
                      path="/inventory"
                      element={
                        <RequireRole path="/sop" allowedRoutes={allowedRoutes} role={currentUser.role} sessionChecked={sessionChecked} onOpenLogin={() => setLoginOpen(true)}>
                          <InventoryKittingPage />
                        </RequireRole>
                      }
                    />
                    <Route path="/decisions" element={<DecisionCenterPage />} />
                    <Route path="/onboarding" element={<OnboardingWizardPage />} />
                    <Route
                      path="/execution"
                      element={
                        <RequireRole path="/execution" allowedRoutes={allowedRoutes} role={currentUser.role} sessionChecked={sessionChecked} onOpenLogin={() => setLoginOpen(true)}>
                          <ExecutionLoopPage />
                        </RequireRole>
                      }
                    />
                    <Route
                      path="/workspace"
                      element={
                        <RequireRole path="/workspace" allowedRoutes={allowedRoutes} role={currentUser.role} sessionChecked={sessionChecked} onOpenLogin={() => setLoginOpen(true)}>
                          <WorkspaceHubPage />
                        </RequireRole>
                      }
                    />
                    <Route
                      path="/review"
                      element={
                        <RequireRole path="/review" allowedRoutes={allowedRoutes} role={currentUser.role} sessionChecked={sessionChecked} onOpenLogin={() => setLoginOpen(true)}>
                          <ReviewReportPage />
                        </RequireRole>
                      }
                    />
                    <Route path="/share/:token" element={<ExecutiveShareViewPage />} />
                    <Route
                      path="/config"
                      element={
                        <RequireRole path="/config" allowedRoutes={allowedRoutes} role={currentUser.role} sessionChecked={sessionChecked} onOpenLogin={() => setLoginOpen(true)}>
                          <ConfigCenterPage />
                        </RequireRole>
                      }
                    />
                    <Route
                      path="/governance"
                      element={
                        <RequireRole path="/governance" allowedRoutes={allowedRoutes} role={currentUser.role} sessionChecked={sessionChecked} onOpenLogin={() => setLoginOpen(true)}>
                          <ConfigCenterPage />
                        </RequireRole>
                      }
                    />
                    <Route path="/ops" element={<Navigate to="/config?tab=data" replace />} />
                    <Route path="*" element={<Navigate to="/" replace />} />
                  </Routes>
                </Suspense>
              </ErrorBoundary>
              )}
            </main>
          </div>

          <AiSidebar />
      <CommandPalette
        open={cmdkOpen}
        onClose={() => setCmdkOpen(false)}
        onOpenAi={(seed) => {
          if (seed) askAiWith(seed);
          else setAiOpen(true);
        }}
        onSelectEntity={(ent) => setActiveEntity(ent)}
      />
        </div>
      </div>

      <SlideDrawer
        open={freshOpen}
        onClose={() => setFreshOpen(false)}
        title="数据同步状态"
        subtitle="三条数据线各自多久更新一次、谁负责、能不能立刻重算"
        width={520}
      >
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          {freshLoading && <div className="empty-state">正在读取数据中台同步状态…</div>}
          {!freshLoading && freshLines.length === 0 && (
            <div className="empty-state">暂无接入记录：请先在「系统设置 · 数据导入与对账」上传 WMS / ERP 数据</div>
          )}
          {freshLines.map((row) => (
            <div key={row.key} className="card" style={{ padding: '12px 14px' }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                <strong style={{ fontSize: 13 }}>{row.label}</strong>
                <span className={`pill ${row.status === '就绪' ? 'pill-ok' : 'pill-warn'}`}>{row.status}</span>
                <span className="sub-text">上次同步：{row.last_sync ? row.last_sync.replace('T', ' ').slice(0, 16) : '初始快照导入'}</span>
              </div>
              <div style={{ fontSize: 12, color: 'var(--ink-2)', marginTop: 6, lineHeight: 1.7 }}>
                <span className="tnum">{row.records.toLocaleString()}</span> {row.unit} · {row.source}
              </div>
              <div style={{ fontSize: 12, color: 'var(--muted)', marginTop: 4, lineHeight: 1.7 }}>{row.note}</div>
            </div>
          ))}

          <button
            type="button"
            className="btn btn-primary"
            disabled={recalcBusy || !canAct(['管理层', '需求计划员', '数据管理员'])}
            title={roleDenyReason(['管理层', '需求计划员', '数据管理员'])}
            onClick={async () => {
              setRecalcBusy(true);
              try {
                const res = await apiPost<{ version_name?: string; computed_at?: string }>('/demand/pipeline/run', {
                  trigger_by: 'manual',
                  actor: currentUser.display_name,
                });
                pushToast('ok', `预测已重算：${res.version_name || '新版本'}（${res.computed_at || ''}）`);
                refreshAll();
              } catch (err) {
                pushToast('err', err instanceof Error ? err.message : '预测重算失败');
              } finally {
                setRecalcBusy(false);
              }
            }}
          >
            {recalcBusy ? '重算中…' : '立即一键重算预测'}
          </button>
        </div>
      </SlideDrawer>

      <ModalShell
        open={loginOpen}
        onClose={() => { setLoginOpen(false); setLoginPwd(''); setLoginError(''); }}
        width={390}
        title="岗位账号密码登录（RBAC）"
        subtitle="切换真实签名 Token 会话（24小时有效期）"
      >
        <div style={{ fontSize: 12, color: 'var(--muted)' }}>
          请使用企业分配的岗位账号与密码登录。
        </div>
        <form
          style={{ display: 'flex', flexDirection: 'column', gap: 10 }}
          noValidate
          onSubmit={async (e) => {
            e.preventDefault();
            if (loginBusy) return;
            const u = loginName.trim();
            const p = loginPwd.trim();
            if (!u || !p) {
              setLoginError('请输入用户名和密码');
              pushToast('err', '请输入用户名和密码');
              return;
            }
            setLoginError('');
            setLoginBusy(true);
            try {
              await loginUser(u, loginPwd);
              setLoginOpen(false); setLoginPwd('');
            } catch (err) {
              const msg = err instanceof Error ? err.message : '登录失败';
              setLoginError(msg);
              pushToast('err', msg);
            } finally {
              setLoginBusy(false);
            }
          }}
        >
          <label className="field-label">
            用户名
            <input
              className="text-input"
              autoComplete="username"
              value={loginName}
              onChange={(e) => setLoginName(e.target.value)}
              placeholder="用户名"
              disabled={loginBusy}
            />
          </label>
          <label className="field-label">
            密码
            <input
              className="text-input"
              type="password"
              autoComplete="current-password"
              value={loginPwd}
              onChange={(e) => setLoginPwd(e.target.value)}
              placeholder="密码"
              disabled={loginBusy}
            />
          </label>
          <button type="submit" className="btn btn-primary" disabled={loginBusy}>
            {loginBusy ? '登录中…' : '确认登录'}
          </button>
        </form>
      </ModalShell>

      <WeatherCenterDrawer open={weatherOpen} onClose={() => setWeatherOpen(false)} />
      <TraceDrawer />
      <ShortcutHelpModal />
      <IntelRadarDrawer
        open={intelOpen}
        onClose={() => setIntelOpen(false)}
        onSummary={(s) => setIntelSummary(s)}
      />

      {toasts.length > 0 && (
        <div className="toast-stack" role="status" aria-live="polite">
          {toasts.map((t) => (
            <div key={t.id} className={`toast-item toast-${t.kind}`}>
              <span>{t.text}</span>
              {t.action && (
                <button
                  type="button"
                  data-toast-action="1"
                  style={{
                    marginLeft: 8,
                    padding: '2px 8px',
                    borderRadius: 5,
                    border: '1px solid currentColor',
                    background: 'rgba(255,255,255,0.2)',
                    cursor: 'pointer',
                    color: 'inherit',
                    fontWeight: 700,
                    fontSize: 11.5,
                    whiteSpace: 'nowrap',
                  }}
                  onClick={() => {
                    t.action?.onClick();
                    dismissToast(t.id);
                  }}
                >
                  {t.action.label}
                </button>
              )}
              <button
                type="button"
                aria-label="关闭通知"
                style={{ border: 'none', background: 'transparent', cursor: 'pointer', color: 'inherit', fontWeight: 700 }}
                onClick={() => dismissToast(t.id)}
              >
                ×
              </button>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export default function App() {
  return (
    <ErrorBoundary scope="root">
      <BrowserRouter future={{ v7_startTransition: true, v7_relativeSplatPath: true }}>
        <AppProvider>
          <TraceProvider>
            <ShellLayout />
          </TraceProvider>
        </AppProvider>
      </BrowserRouter>
    </ErrorBoundary>
  );
}