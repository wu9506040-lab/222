import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { apiGet, apiPost, fmtNum, isAbortError } from '../api/client';
import AccountabilityCard from '../components/AccountabilityCard';
import AutonomyBranchPanel from '../components/AutonomyBranchPanel'; import { usePersistedFilter } from '../hooks/usePersistedFilter';
import PlanBranchDiffModal, { type PlanBranchDiffRecord } from '../components/PlanBranchDiffModal';
import RollingShadowPkModal from '../components/RollingShadowPkModal';
import { SlideDrawer } from '../components/SlideDrawer';
import { TermTip } from '../components/TermTip';
import TraceNumber from '../components/TraceNumber';
import { useAppContext, useAsOfDate, useTerminology, useUnitConfig } from '../store/AppContext';
import { PageStateBanner } from '../components/common/PageStateBanner';
import { downloadCsv } from '../utils/csv';
import { buildDecisionRows, countDecisionCategories, type DecisionRow } from '../utils/decisionRows';

interface IntelItem {
  id?: string | number;
  item_id?: string;
  title?: string;
  summary?: string;
  risk_level?: string;
  risk_label?: string;
  severity?: string;
  category?: string;
  published_at?: string;
}


interface AtRiskOrder {
  order_id: string;
  customer: string;
  channel: string;
  priority_rank: number;
  sku_id: string;
  sku_name: string;
  qty: number;
  order_value_yuan: number;
  due_date: string;
  projected_ready_date: string;
  delay_days: number;
  risk_reason: string;
  linked_mo: string;
  line_code: string;
  status: string;
}

interface OrderPeggingPayload {
  summary: {
    total_open_orders: number;
    at_risk_count: number;
    on_track_count: number;
    at_risk_sales_yuan: number;
    protected_ka_sales_yuan: number;
  };
  at_risk_orders: AtRiskOrder[];
}

export default function DecisionCenterPage() {
  const navigate = useNavigate();
  const { baseUom: _uom } = useUnitConfig();
  const asOfDate = useAsOfDate();
  const _t = useTerminology();
  const { factory, refreshTick, refreshAll, startSandbox, platformCaps, currentUser, pushToast } = useAppContext();
  const slowStockLabel = _t('slow_stock_label', '临期/积压');
  const intelShortSub = _t('intel_short_sub', '原料波动、冷链天气与渠道异动实时追踪');
  const [rows, setRows] = useState<DecisionRow[]>([]);
  const [intelItems, setIntelItems] = useState<IntelItem[]>([]);
  const [radarTitle, setRadarTitle] = useState('');
  const [bdCount, setBdCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');
  const [catFilter, setCatFilter] = useState<'all' | DecisionRow['category']>('all');
  const [zoneFilter, setZoneFilter] = useState<'all' | 'red' | 'yellow'>('all');
  const [autoResolvedCases, setAutoResolvedCases] = useState<number>(0);
  const [search, setSearch] = usePersistedFilter<string>('decisions_search', ''); const [autonomyExpanded, setAutonomyExpanded] = useState(false); const [intelExpanded, setIntelExpanded] = useState(false);
  const [scorecardOpen, setScorecardOpen] = useState(false);
  const [shadowPkOpen, setShadowPkOpen] = useState(false);
  const [leftTab, setLeftTab] = useState<'tasks' | 'orders'>('tasks');
  const [pegging, setPegging] = useState<OrderPeggingPayload | null>(null);
  const [sandboxBusy, setSandboxBusy] = useState(false);
  const [branchBusyId, setBranchBusyId] = useState('');
  const [activeBranch, setActiveBranch] = useState<PlanBranchDiffRecord | null>(null);
  const [lastMergedBranch, setLastMergedBranch] = useState<PlanBranchDiffRecord | null>(null);
  const [revertingBranchId, setRevertingBranchId] = useState<string>('');

  const loadAll = useCallback(async (signal?: AbortSignal) => {
    setLoading(true);
    setLoadError('');
    try {
      const [cockpitRes, apsRes, intelRes, policyRes] = await Promise.all([
        apiGet<{
          kpis?: { avg_price?: number };
          alerts?: Array<{
            id?: string;
            title?: string;
            detail?: string;
            summary?: string;
            level?: string;
            severity?: string;
            target_route?: string;
            target_query?: string;
            action_path?: string;
            impact_cash?: number;
            impact_yuan?: number;
            risk_sales_yuan?: number;
            impact_wan?: number;
          }>;
        }>('/cockpit/overview', { factory }, { signal }),
        apiGet<{
          line_capacities?: Array<{ line_code: string; net_rate?: number }>;
          active_plan?: {
            items?: Array<{
              mo_id: string;
              sku_id?: string;
              sku_name: string;
              line_code: string;
              plan_qty: number;
              status: string;
              on_time?: boolean;
              kitting_status?: string;
              due_date?: string;
              revenue_yuan?: number;
              unit_price?: number;
              secondary_conflict_names?: string[];
              qms_quarantined_qty?: number;
            }>;
            maint_blocks?: Array<{
              id?: number;
              line_code: string;
              event_category?: string;
              down_type?: string;
              label?: string;
              impact_h?: number;
              downtime_loss_yuan?: number;
              confirm_stage?: string;
            }>;
          };
        }>('/aps/overview', { factory, horizon_days: 14 }, { signal }),
        apiGet<{ items?: IntelItem[]; radar_title?: string; summary?: { radar_title?: string } }>('/intel/feed', { limit: 8 }, { signal }).catch(() => ({ items: [] as IntelItem[], radar_title: '', summary: {} as { radar_title?: string } })),
        apiGet<{ policy?: { breakdown_downtime_cost_per_hour?: number; overtime_cost_per_hour?: number; changeover_downtime_cost_per_hour?: number } }>('/policies/shared', undefined, { signal }).catch(
          () => ({ policy: {} }) as { policy?: { breakdown_downtime_cost_per_hour?: number; overtime_cost_per_hour?: number; changeover_downtime_cost_per_hour?: number } },
        ),
      ]);

      if (signal?.aborted) return;
      const apsItems = apsRes?.active_plan?.items || [];
      const maints = apsRes?.active_plan?.maint_blocks || [];
      const avgPrice = Number(cockpitRes?.kpis?.avg_price || 0);
      const policy = policyRes?.policy || {};
      const policyDowntimeRate = Number(policy.breakdown_downtime_cost_per_hour ?? policy.overtime_cost_per_hour ?? policy.changeover_downtime_cost_per_hour ?? 0);
      const lineRateMap = new Map<string, number>();
      (apsRes?.line_capacities || []).forEach((lc) => {
        if (lc.line_code && Number(lc.net_rate || 0) > 0) lineRateMap.set(lc.line_code, Number(lc.net_rate));
      });
      const activeBds = maints.filter((m) => m.event_category === 'BD' || String(m.down_type || '').includes('故障'));
      setBdCount(activeBds.length);

      const next = buildDecisionRows({
        factory,
        uom: _uom,
        avgPrice,
        policyDowntimeRate,
        lineRateMap,
        activeBds,
        apsItems,
        cockpitAlerts: cockpitRes?.alerts || [],
        fmtNum,
      });
      setRows(next); setIntelItems(intelRes?.items || []); setRadarTitle(intelRes?.radar_title || intelRes?.summary?.radar_title || '');
    } catch (e: unknown) {
      if (!signal?.aborted && !isAbortError(e)) {
        const msg = e instanceof Error ? e.message : '未知错误';
        setLoadError(msg);
        pushToast('err', `异常决策中心加载失败：${msg}`);
      }
    } finally { if (!signal?.aborted) setLoading(false); }
  }, [factory, _uom, pushToast]);

  useEffect(() => {
    const ac = new AbortController();
    void loadAll(ac.signal);
    apiGet<{ kpis?: { prebuild_resolved_units?: number; alt_line_resolved_units?: number } }>(`/cockpit/overview?factory=${encodeURIComponent(factory || 'all')}&horizon_weeks=12`, undefined, { signal: ac.signal })
      .then((res) => {
        if (ac.signal.aborted) return;
        const k = res?.kpis;
        setAutoResolvedCases(Math.round(Number(k?.prebuild_resolved_units || 0) + Number(k?.alt_line_resolved_units || 0)));
      })
      .catch((e) => { if (!ac.signal.aborted && !isAbortError(e)) setAutoResolvedCases(0); });
    apiGet<OrderPeggingPayload>('/orders/at-risk-pegging', { factory: factory || 'all' }, { signal: ac.signal })
      .then((res) => { if (!ac.signal.aborted) setPegging(res); })
      .catch((e) => { if (!ac.signal.aborted && !isAbortError(e)) setPegging(null); });
    return () => ac.abort();
  }, [loadAll, refreshTick, factory]);

  const catCounts = useMemo(() => countDecisionCategories(rows), [rows]);

  const liveDecisionSummary = useMemo(() => ({
    totalCount: rows.length,
    highCount: rows.filter((r) => r.severity === 'high').length,
    mediumCount: rows.filter((r) => r.severity !== 'high').length,
    autoResolvedCases,
  }), [rows, autoResolvedCases]);

  const filtered = useMemo(() => {
    const kw = search.trim().toLowerCase();
    return rows.filter((r) => {
      if (zoneFilter === 'red' && r.severity !== 'high') return false;
      if (zoneFilter === 'yellow' && r.severity === 'high') return false;
      if (catFilter !== 'all' && !(r.categories?.includes(catFilter) || r.category === catFilter)) return false;
      if (!kw) return true;
      return `${r.title} ${r.detail} ${r.moId || ''} ${r.skuId || ''} ${r.lineCode || ''}`.toLowerCase().includes(kw);
    });
  }, [rows, catFilter, zoneFilter, search]);

  const getOwnerSla = (r: DecisionRow): { owner: string; sla: string; cls: string } => {
    if (r.category === 'breakdown') return { owner: '设备/生产主管', sla: 'SLA 2h 响应', cls: 'pill-err' };
    if (r.category === 'shortage' || r.alertId === 'ALT-MAT' || r.title.includes('缺料') || r.title.includes('质检隔离')) {
      return { owner: '物控/质检主管', sla: 'SLA 4h 闭环', cls: r.severity === 'high' ? 'pill-err' : 'pill-warn' };
    }
    if (r.category === 'delivery') return { owner: 'PMC 排程主管', sla: 'SLA 8h 闭环', cls: 'pill-warn' };
    return { owner: 'S&OP 计划经理', sla: 'SLA 24h 拍板', cls: 'pill-info' };
  };

  const { totalSalesImpactWan, totalCapitalImpactWan } = useMemo(() => {
    const hasPerMoShortage = rows.some((r) => r.category === 'shortage');
    const byKey = new Map<string, number>();
    let capitalSum = 0;
    for (const r of rows) {
      if (r.amountKind === '资金占用') {
        capitalSum += Number(r.salesImpactYuan || 0);
        continue;
      }
      // 已存在逐笔缺料工单时，不重复计入汇总型 ALT-MAT 金额
      if (hasPerMoShortage && r.id === 'al-ALT-MAT') continue;
      const m = r.id.match(/^(?:del|kit|con|late|short)-(.+)$/);
      const key = r.moId ? `mo:${r.moId}` : (m ? `mo:${m[1]}` : r.id);
      const val = Number(r.salesImpactYuan || 0);
      byKey.set(key, Math.max(byKey.get(key) || 0, val));
    }
    let totalSales = 0;
    for (const v of byKey.values()) totalSales += v;
    return {
      totalSalesImpactWan: totalSales / 10000,
      totalCapitalImpactWan: capitalSum / 10000,
    };
  }, [rows]);

  const highIntelCount = useMemo(
    () => intelItems.filter((x) => {
      const lv = String(x.risk_level || x.severity || '').toLowerCase();
      return lv === 'red' || lv === 'high' || lv === 'orange';
    }).length,
    [intelItems],
  );

  const handleOpenDecisionBranch = async (row: DecisionRow) => {
    setBranchBusyId(row.id);
    try {
      if (row.branchKind === 'near_expiry_scan') {
        const scanRes = await apiPost<{ branches?: PlanBranchDiffRecord[] }>('/inventory-truth/near-expiry/scan', { factory });
        const first = scanRes?.branches?.[0];
        if (first) {
          setActiveBranch(first);
          return;
        }
      }
      const res = await apiPost<{ branch?: PlanBranchDiffRecord }>('/plan-branches/compute', {
        kind: row.branchKind === 'near_expiry_scan' ? 'safety_stock_change' : row.branchKind,
        title: `异常处置分支：${row.title}`,
        payload: row.branchPayload,
        precision: 'fast',
        owner_role: currentUser.role || '管理层',
        actor: currentUser.display_name,
      });
      if (res?.branch) {
        setActiveBranch(res.branch);
      } else {
        pushToast('ok', '已生成待确认处置分支');
      }
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '生成处置分支失败');
    } finally {
      setBranchBusyId('');
    }
  };

  const handleEnterSandbox = async () => {
    setSandboxBusy(true);
    try {
      await startSandbox(true);
      navigate('/aps');
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '拉起沙箱失败');
    } finally {
      setSandboxBusy(false);
    }
  };

  const handleExportCsv = () => {
    const stamp = new Date().toISOString().slice(0, 10);
    const csvRows: (string | number)[][] = [
      ['级别', '分类', '异常事项', '详情', '金额口径', '金额(元)', '目标路径'],
      ...filtered.map((r) => [
        r.severity === 'high' ? '高优' : '关注',
        r.category,
        r.title,
        r.detail,
        r.amountKind,
        Math.round(r.salesImpactYuan),
        r.targetPath,
      ]),
    ];
    downloadCsv(csvRows, `异常决策清单-${stamp}.csv`);
    pushToast('ok', `已导出 ${filtered.length} 条异常决策记录`);
  };

  if (loadError && rows.length === 0) {
    return (
      <div className="page-pad">
        <PageStateBanner
          error={loadError}
          errorTitle="异常决策中心数据加载失败（不展示虚假 0 条异常）"
          onRetry={() => { void loadAll(); }}
        />
      </div>
    );
  }

  if (loading && rows.length === 0) {
    return (
      <div className="page-pad">
        <PageStateBanner loading loadingText="正在汇总全厂异常池、设备突发故障与行业情报…" />
      </div>
    );
  }

  return (
    <div className="v136-page" data-page-id="decisions">
      <div className="v136-toolbar">
        <div className="v136-toolbar-left">
          <span className="v136-page-badge">异常决策中心 · 全厂风险统一收口</span>
          <span className="v136-toolbar-sub">按涉险销售金额与紧急度排序，支持当场生成处置分支或直达排程救火</span>
        </div>
        <div className="v136-toolbar-right">
          <button type="button" className="btn btn-sm" onClick={() => setShadowPkOpen(true)}>
            🧪 8周滚动仿真 · 影子PK
          </button>
          <button type="button" className="btn btn-sm" onClick={() => setScorecardOpen(true)}>
            跨部门归因记分卡
          </button>
          <button type="button" className="btn btn-sm" onClick={handleExportCsv}>
            导出 CSV
          </button>
          <button
            type="button"
            className="btn btn-sm btn-primary"
            disabled={sandboxBusy}
            onClick={() => void handleEnterSandbox()}
          >
            {sandboxBusy ? '正在拉起沙箱…' : '拉起多因子沙箱推演 →'}
          </button>
        </div>
      </div>

      <div className="decision-summary-bar" data-testid="decision-autonomy-summary-bar">
        <span style={{ fontSize: 12.5, color: '#334155' }}><b>基准日（{asOfDate}）自动方案分支</b>：待处置 <b>{rows.length}</b> 条 · 点击右侧展开绿/黄/红自治看板</span>
        <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
          <button type="button" className="btn btn-xs btn-soft" data-testid="toggle-intel-panel-btn" onClick={() => setIntelExpanded((v) => !v)}>
            {intelExpanded ? `◂ 收起行业情报 (${intelItems.length})` : `▸ 展开行业情报 (${intelItems.length})`}
          </button>
          <button type="button" className="btn btn-xs btn-soft" onClick={() => setAutonomyExpanded((v) => !v)}>
            {autonomyExpanded ? '▾ 收起自动方案' : '▸ 展开自动方案分支'}
          </button>
        </div>
      </div>
      {autonomyExpanded && <AutonomyBranchPanel liveDecisionSummary={liveDecisionSummary} activeZoneFilter={zoneFilter} onSelectZone={setZoneFilter} />}

      {lastMergedBranch && (
        <div
          data-decision-merge-undo="1"
          style={{
            marginBottom: 10,
            padding: '8px 14px',
            borderRadius: 8,
            background: '#ecfdf5',
            border: '1px solid #a7f3d0',
            color: '#065f46',
            display: 'flex',
            justifyContent: 'space-between',
            alignItems: 'center',
            gap: 10,
            fontSize: 12.5,
          }}
        >
          <span>
            ✅ 已合并处置分支 <strong>{lastMergedBranch.branch_id}</strong>（{lastMergedBranch.title}）· 徽标、待处置异常数与涉险销售金额已同步刷新
          </span>
          <div style={{ display: 'flex', gap: 6, flexShrink: 0 }}>
            <button
              type="button"
              className="btn btn-xs btn-soft"
              data-decision-undo-merge-btn="1"
              disabled={revertingBranchId === lastMergedBranch.branch_id}
              onClick={async () => {
                setRevertingBranchId(lastMergedBranch.branch_id);
                try {
                  await apiPost(`/plan-branches/${encodeURIComponent(lastMergedBranch.branch_id)}/revert`, { actor: currentUser?.display_name || '计划主管' });
                  setLastMergedBranch(null);
                  pushToast('ok', `已回滚合并分支 ${lastMergedBranch.branch_id}，异常计数与涉险额已还原`);
                  refreshAll();
                  void loadAll();
                } catch (e) {
                  pushToast('err', `撤销合并失败：${e instanceof Error ? e.message : '未知错误'}`);
                } finally {
                  setRevertingBranchId('');
                }
              }}
            >
              {revertingBranchId === lastMergedBranch.branch_id ? '撤销中…' : '↩ 撤销本次合并'}
            </button>
            <button type="button" className="btn btn-xs btn-ghost" onClick={() => setLastMergedBranch(null)}>关闭</button>
          </div>
        </div>
      )}
      <section className="v136-kpi-grid-4">
        <div className="v136-kpi-card">
          <div className="v136-kpi-label">待处置异常总数</div>
          <div className="v136-kpi-val tnum" style={{ color: rows.length > 0 ? '#dc2626' : '#15803d' }}>
            <TraceNumber traceRef="kitting:all:main" title="点击查看真值齐套与拦截来源">
              {rows.length} 条
            </TraceNumber>
          </div>
          <div className="v136-kpi-sub">覆盖<TermTip term="OTIF" label="交期延期" />、缺料/部分齐套、<TermTip term="QMS" label="质检隔离" />、故障与经营预警</div>
        </div>
        <div className="v136-kpi-card">
          <div className="v136-kpi-label">涉险预计销售金额（去重）</div>
          <div className="v136-kpi-val tnum" style={{ color: '#b45309' }}>
            <TraceNumber traceRef="net_gap:all:main" title="点击查看产销净缺口计算链">
              ¥{fmtNum(totalSalesImpactWan, 1)} 万
            </TraceNumber>
          </div>
          <div className="v136-kpi-sub">
            {totalCapitalImpactWan > 0
              ? `另含${slowStockLabel}资金占用 ¥${fmtNum(totalCapitalImpactWan, 1)} 万（不与涉险销售混算）`
              : '按涉险工单与停机影响对应销售金额去重核算'}
          </div>
        </div>
        <div className="v136-kpi-card">
          <div className="v136-kpi-label">设备突发故障</div>
          <div className="v136-kpi-val tnum" style={{ color: bdCount > 0 ? '#dc2626' : '#15803d' }}>
            {bdCount} 起
          </div>
          <div className="v136-kpi-sub">点击异常可直达甘特图推进故障闭环并统计<TermTip term="MTTR" label="平均修复时长" /></div>
        </div>
        <div className="v136-kpi-card">
          <div className="v136-kpi-label">外部情报动态追踪</div>
          <div className="v136-kpi-val tnum">{intelItems.length} 条{highIntelCount > 0 ? ` · 高优 ${highIntelCount}` : ''}</div>
          <div className="v136-kpi-sub">{intelShortSub}</div>
        </div>
      </section>

      <section className={`v136-split-grid ui-collapsible-grid ${intelExpanded ? 'is-side-open' : 'is-side-collapsed'}`} data-intel-expanded={intelExpanded ? '1' : '0'}>
        <div className="v136-card">
          <div className="v136-card-head" style={{ flexWrap: 'wrap', gap: 8 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <div className="seg-group">
                <button type="button" className={`seg-btn ${leftTab === 'tasks' ? 'active' : ''}`} onClick={() => setLeftTab('tasks')}>
                  异常处置任务 ({filtered.length})
                </button>
                <button
                  type="button"
                  data-testid="decision-order-pegging-tab"
                  className={`seg-btn ${leftTab === 'orders' ? 'active' : ''}`}
                  onClick={() => setLeftTab('orders')}
                >
                  🎯 客户订单违约雷达 ({pegging?.summary.at_risk_count ?? 0})
                </button>
              </div>
              {zoneFilter !== 'all' && leftTab === 'tasks' && (
                <button
                  type="button"
                  className="pill pill-info"
                  style={{ cursor: 'pointer', border: 'none', fontSize: 11 }}
                  onClick={() => setZoneFilter('all')}
                >
                  {zoneFilter === 'red' ? '红区高优筛选' : '黄区关注筛选'} ×
                </button>
              )}
            </div>
            {leftTab === 'tasks' && (
            <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
              <div className="seg-group">
                {(
                  [
                    ['all', '全部'],
                    ['delivery', '延期'],
                    ['shortage', '缺料'],
                    ['breakdown', '故障'],
                    ['constraint', '硬约束'],
                    ['alert', '预警'],
                  ] as const
                ).map(([k, lbl]) => (
                  <button key={k} type="button" className={`seg-btn ${catFilter === k ? 'active' : ''}`} onClick={() => setCatFilter(k)}>
                    {lbl}({catCounts[k]})
                  </button>
                ))}
              </div>
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="搜工单 / SKU / 产线…"
                style={{ height: 26, padding: '0 8px', fontSize: 12, borderRadius: 6, border: '1px solid #d1d5db', width: 145 }}
              />
              {search && (
                <button type="button" className="btn btn-xs btn-soft" onClick={() => setSearch('')}>
                  清除
                </button>
              )}
            </div>
            )}
          </div>
          {leftTab === 'orders' ? (
            <div className="v136-card-scroll" style={{ padding: '6px 10px' }} data-testid="order-pegging-panel">
              {pegging && (
                <div style={{ display: 'flex', gap: 10, flexWrap: 'wrap', padding: '7px 10px', marginBottom: 8, background: '#fef2f2', border: '1px solid #fecaca', borderRadius: 6, fontSize: 12, color: '#991b1b' }}>
                  <span>在手未闭环 <strong>{pegging.summary.total_open_orders}</strong> 单</span>
                  <span>·</span>
                  <span>违约风险 <strong>{pegging.summary.at_risk_count}</strong> 单</span>
                  <span>·</span>
                  <span>涉险客户销售额 <strong>¥{fmtNum(pegging.summary.at_risk_sales_yuan / 10000, 1)} 万</strong></span>
                  {pegging.summary.protected_ka_sales_yuan > 0 && (
                    <>
                      <span>·</span>
                      <span style={{ color: '#065f46' }}>Fair-Share 可保住 KA <strong>¥{fmtNum(pegging.summary.protected_ka_sales_yuan / 10000, 1)} 万</strong></span>
                    </>
                  )}
                </div>
              )}
              <table className="v136-table">
                <thead>
                  <tr>
                    <th>客户 / 订单号</th>
                    <th>SKU / 数量</th>
                    <th className="num">订单金额</th>
                    <th>承诺交期 → 预计</th>
                    <th>违约根因</th>
                    <th style={{ textAlign: 'right' }}>处置</th>
                  </tr>
                </thead>
                <tbody>
                  {(pegging?.at_risk_orders || []).map((od) => (
                    <tr key={od.order_id}>
                      <td>
                        <div style={{ fontWeight: 600, color: '#0f172a' }}>{od.customer} <span className="pill" style={{ fontSize: 11, padding: '0 4px' }}>{od.channel}</span></div>
                        <div className="muted tnum" style={{ fontSize: 11 }}>{od.order_id}{od.linked_mo ? ` · ${od.linked_mo}` : ''}</div>
                      </td>
                      <td>
                        <div style={{ fontSize: 12 }}>{od.sku_name}</div>
                        <div className="muted tnum" style={{ fontSize: 11 }}>{fmtNum(od.qty, 0)} {_uom}</div>
                      </td>
                      <td className="num tnum" style={{ fontWeight: 700, color: '#b91c1c' }}>¥{fmtNum(od.order_value_yuan / 10000, 1)} 万</td>
                      <td className="tnum" style={{ fontSize: 11.5 }}>
                        <div>{od.due_date.slice(5)} → <strong>{od.projected_ready_date.slice(5)}</strong></div>
                        <span className="pill pill-err" style={{ fontSize: 11, padding: '0 5px' }}>晚 {od.delay_days} 天</span>
                      </td>
                      <td>
                        <span className="v136-status is-warn">{od.risk_reason}</span>
                      </td>
                      <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                        <button
                          type="button"
                          className="btn btn-xs btn-ghost"
                          onClick={() => navigate(od.linked_mo ? `/aps?mo=${encodeURIComponent(od.linked_mo)}` : '/aps')}
                        >
                          救火排产 →
                        </button>
                      </td>
                    </tr>
                  ))}
                  {(!pegging || pegging.at_risk_orders.length === 0) && (
                    <tr><td colSpan={6} style={{ textAlign: 'center', color: '#059669', padding: 20 }}>当前在手客户订单全部准时受控</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          ) : (
          <div className="v136-card-scroll">
            <table className="v136-table">
              <thead>
                <tr>
                  <th>级别</th>
                  <th>异常事项与影响说明</th>
                  <th>责任岗位 / SLA</th>
                  <th className="num">金额口径 / 数值</th>
                  <th style={{ textAlign: 'right' }}>处置动作</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((r) => {
                  const os = getOwnerSla(r);
                  return (
                  <tr key={r.id}>
                    <td>
                      <span className={`v136-status ${r.severity === 'high' ? 'is-risk' : 'is-warn'}`}>
                        {r.severity === 'high' ? '高优' : '关注'}
                      </span>
                    </td>
                    <td>
                      <div style={{ fontWeight: 600, color: '#0f172a' }}>{r.title}</div>
                      <div style={{ fontSize: 11.5, color: '#64748b' }}>{r.detail}</div>
                    </td>
                    <td style={{ whiteSpace: 'nowrap' }}>
                      <div style={{ fontSize: 11.5, fontWeight: 600, color: '#334155' }}>{os.owner}</div>
                      <span className={`pill ${os.cls}`} style={{ fontSize: 11, padding: '1px 5px', marginTop: 2 }}>{os.sla}</span>
                    </td>
                    <td
                      className="num tnum"
                      style={{ fontWeight: 600, whiteSpace: 'nowrap', color: r.amountKind === '资金占用' ? '#b45309' : '#0f172a' }}
                      title={r.salesImpactYuan > 0 ? `精确金额：¥${fmtNum(r.salesImpactYuan)}` : undefined}
                    >
                      {r.salesImpactYuan > 0 ? (
                        <span>
                          <small style={{ fontSize: 11, fontWeight: 500, color: '#64748b', marginRight: 4 }}>{r.amountKind}</small>
                          {r.salesImpactYuan >= 10000
                            ? `¥${(r.salesImpactYuan / 10000).toFixed(1)}万`
                            : `¥${fmtNum(r.salesImpactYuan)}`}
                        </span>
                      ) : '—'}
                    </td>
                    <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                      <div style={{ display: 'inline-flex', gap: 6 }}>
                        <button
                          type="button"
                          className="btn btn-xs btn-soft"
                          disabled={branchBusyId === r.id}
                          onClick={() => void handleOpenDecisionBranch(r)}
                        >
                          {branchBusyId === r.id ? '算中…' : '生成分支'}
                        </button>
                        <button type="button" className="btn btn-xs btn-ghost" onClick={() => navigate(r.targetPath)}>
                          {r.actionLabel}
                        </button>
                      </div>
                    </td>
                  </tr>
                  );
                })}
                {filtered.length === 0 && (
                  <tr>
                    <td colSpan={5} style={{ textAlign: 'center', color: '#64748b', padding: 22 }}>
                      {rows.length > 0 ? (
                        <div style={{ display: 'flex', flexDirection: 'column', alignItems: 'center', gap: 8 }}>
                          <span>当前筛选或搜索条件下无匹配异常（全厂共 {rows.length} 条）</span>
                          <button
                            type="button"
                            className="btn btn-xs btn-soft"
                            onClick={() => { setCatFilter('all'); setZoneFilter('all'); setSearch(''); }}
                          >
                            清空全部筛选条件
                          </button>
                        </div>
                      ) : (
                        <span style={{ color: '#059669', fontWeight: 600 }}>当前全厂无待处置异常</span>
                      )}
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
          )}
        </div>

        {intelExpanded && (
        <div className="v136-card" data-testid="decision-intel-panel">
          <div className="v136-card-head">
            <h3>{radarTitle || platformCaps?.radar_title || '行业情报雷达'} · 外部风险摘要</h3>
            <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
              <span className="v136-pill">{intelItems.length} 条</span>
              <button type="button" className="btn btn-xs btn-ghost" onClick={() => setIntelExpanded(false)}>收起</button>
            </div>
          </div>
          <div className="v136-card-scroll">
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              {intelItems.map((item, idx) => {
                const lv = String(item.risk_level || item.severity || '').toLowerCase();
                const isRed = lv === 'red' || lv === 'high';
                return (
                  <div
                    key={String(item.item_id ?? item.id ?? idx)}
                    style={{
                      padding: '9px 11px',
                      borderRadius: 8,
                      border: '1px solid #e5e7eb',
                      background: '#f8fafc',
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, marginBottom: 4 }}>
                      <strong style={{ fontSize: 12.5, color: '#0f172a' }}>{item.title || '行业情报更新'}</strong>
                      <span className={`v136-status ${isRed ? 'is-risk' : 'is-warn'}`}>
                        {item.risk_label || item.category || '情报'}
                      </span>
                    </div>
                    <div style={{ fontSize: 11.5, color: '#475569', lineHeight: 1.45 }}>
                      {(() => {
                        const rawTitle = (item.title || '').trim();
                        let sum = (item.summary || '').trim();
                        if (rawTitle && sum.startsWith(rawTitle)) {
                          sum = sum.slice(rawTitle.length).replace(/^[\s·\-—:：]+/, '').trim();
                        }
                        if (!sum) return `分类：${item.category || '行业情报'} · 建议结合需求预测与库存水位评估影响`;
                        return sum.length <= 24 ? `来源：${sum} · 建议关注原料与节令需求波动` : sum;
                      })()}
                    </div>
                  </div>
                );
              })}
              {intelItems.length === 0 && (
                <div style={{ textAlign: 'center', color: '#64748b', padding: 20, fontSize: 12.5 }}>暂无最新外部情报条目</div>
              )}
            </div>
          </div>
        </div>
        )}
      </section>

      <PlanBranchDiffModal
        open={Boolean(activeBranch)}
        branch={activeBranch}
        onClose={() => setActiveBranch(null)}
        onBranchChange={(next) => setActiveBranch(next)}
        onMerged={(merged) => {
          setActiveBranch(null);
          setLastMergedBranch(merged);
          pushToast('ok', `处置分支 ${merged.branch_id} 已合并入主计划，异常计数与涉险额已同步`, {
            label: '撤销合并',
            onClick: () => {
              void (async () => {
                setRevertingBranchId(merged.branch_id);
                try {
                  await apiPost(`/plan-branches/${encodeURIComponent(merged.branch_id)}/revert`, { actor: currentUser?.display_name || '计划主管' });
                  setLastMergedBranch(null);
                  pushToast('ok', `已回滚合并分支 ${merged.branch_id}，全站指标已还原`);
                  refreshAll();
                  void loadAll();
                } catch (e) {
                  pushToast('err', `撤销合并失败：${e instanceof Error ? e.message : '未知错误'}`);
                } finally {
                  setRevertingBranchId('');
                }
              })();
            },
          });
          refreshAll();
          void loadAll();
        }}
      />

      <SlideDrawer
        open={scorecardOpen}
        onClose={() => setScorecardOpen(false)}
        title="跨部门产销偏差归因记分卡 (S&OP Accountability)"
        width={960}
      >
        <AccountabilityCard />
      </SlideDrawer>

      <RollingShadowPkModal open={shadowPkOpen} onClose={() => setShadowPkOpen(false)} />
    </div>
  );
}
