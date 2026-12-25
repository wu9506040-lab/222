import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { apiGet, apiPost } from '../api/client';
import AccountabilityCard from '../components/AccountabilityCard';
import AutonomyBranchPanel from '../components/AutonomyBranchPanel';
import PlanBranchDiffModal, { type PlanBranchDiffRecord } from '../components/PlanBranchDiffModal';
import { SlideDrawer } from '../components/SlideDrawer';
import { TermTip } from '../components/TermTip';
import TraceNumber from '../components/TraceNumber';
import { useAppContext, useUnitConfig } from '../store/AppContext';
import { downloadCsv } from '../utils/csv';

interface DecisionRow {
  id: string;
  moId?: string;
  skuId?: string;
  lineCode?: string;
  alertId?: string;
  category: 'delivery' | 'shortage' | 'breakdown' | 'constraint' | 'alert';
  severity: 'high' | 'medium';
  title: string;
  detail: string;
  amountKind: '涉险销售' | '资金占用';
  salesImpactYuan: number;
  targetPath: string;
  actionLabel: string;
  branchKind: 'near_expiry_scan' | 'forecast_adjust' | 'safety_stock_change';
  branchPayload: Record<string, unknown>;
}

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

function fmtNum(v: number | null | undefined, digits = 0): string {
  const n = Number(v ?? 0);
  if (!Number.isFinite(n)) return '0';
  return n.toLocaleString('zh-CN', { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

export default function DecisionCenterPage() {
  const navigate = useNavigate();
  const { baseUom: _uom } = useUnitConfig();
  const { factory, refreshTick, refreshAll, startSandbox, platformCaps, currentUser, pushToast } = useAppContext();
  const [rows, setRows] = useState<DecisionRow[]>([]);
  const [intelItems, setIntelItems] = useState<IntelItem[]>([]);
  const [radarTitle, setRadarTitle] = useState('');
  const [bdCount, setBdCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [catFilter, setCatFilter] = useState<'all' | DecisionRow['category']>('all');
  const [search, setSearch] = useState('');
  const [scorecardOpen, setScorecardOpen] = useState(false);
  const [sandboxBusy, setSandboxBusy] = useState(false);
  const [branchBusyId, setBranchBusyId] = useState('');
  const [activeBranch, setActiveBranch] = useState<PlanBranchDiffRecord | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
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
        }>('/cockpit/overview', { factory }),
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
        }>('/aps/overview', { factory, horizon_days: 14 }),
        apiGet<{ items?: IntelItem[]; radar_title?: string; summary?: { radar_title?: string } }>('/intel/feed', { limit: 8 }).catch(() => ({ items: [] as IntelItem[], radar_title: '', summary: {} as { radar_title?: string } })),
        apiGet<{ policy?: { breakdown_downtime_cost_per_hour?: number; overtime_cost_per_hour?: number; changeover_downtime_cost_per_hour?: number } }>('/policies/shared').catch(
          () => ({ policy: {} }) as { policy?: { breakdown_downtime_cost_per_hour?: number; overtime_cost_per_hour?: number; changeover_downtime_cost_per_hour?: number } },
        ),
      ]);

      const next: DecisionRow[] = [];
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

      activeBds.forEach((bd, idx) => {
        const impactH = Number(bd.impact_h ?? 0);
        const lineRate = lineRateMap.get(bd.line_code) || 0;
        const impactYuan = Number(bd.downtime_loss_yuan || 0)
          || (lineRate > 0 && avgPrice > 0 ? Math.round(impactH * lineRate * avgPrice) : Math.round(impactH * policyDowntimeRate));
        next.push({
          id: `bd-${bd.id ?? idx}`,
          lineCode: bd.line_code,
          category: 'breakdown',
          severity: 'high',
          title: `${bd.line_code} 产线突发故障（${bd.confirm_stage || 'T0_REPORTED'}）`,
          detail: `${bd.label || '突发停机'} · 预计影响 ${impactH}h`,
          amountKind: '涉险销售',
          salesImpactYuan: impactYuan,
          targetPath: `/aps?line=${encodeURIComponent(bd.line_code)}`,
          actionLabel: '推进 T0–T3',
          branchKind: 'forecast_adjust',
          branchPayload: { factory, delta_pct: 0, line_code: bd.line_code },
        });
      });

      const seenMo = new Set<string>();
      apsItems.forEach((it) => {
        if (!it.mo_id || seenMo.has(it.mo_id)) return;
        const rev = Number(it.revenue_yuan || 0) || Math.round(Number(it.plan_qty || 0) * Number(it.unit_price || avgPrice));
        const kitStr = String(it.kitting_status || '');
        const isDelayed = it.on_time === false || it.status.includes('延') || it.status.includes('溢') || it.status.includes('排不下');
        const isShortage = kitStr.includes('缺') || kitStr.includes('部分');
        const isQms = Number(it.qms_quarantined_qty || 0) > 0;
        const isConstraint = Boolean((it.secondary_conflict_names && it.secondary_conflict_names.length > 0) || isQms);
        if (!isDelayed && !isShortage && !isConstraint) return;
        seenMo.add(it.mo_id);

        const tags: string[] = [];
        if (isShortage) tags.push(kitStr.includes('部分') ? '部分齐套' : '缺料阻塞');
        if (isDelayed) tags.push(it.status === '排不下' ? '产能溢出' : '交期延期');
        if (isQms) tags.push('QMS 隔离');
        else if (it.secondary_conflict_names?.length) tags.push('硬约束冲突');

        const details: string[] = [
          `${it.line_code} · 计划 ${fmtNum(it.plan_qty)} ${_uom} · 承诺交期 ${String(it.due_date || '').slice(5)}`,
        ];
        if (isShortage) details.push(`齐套状态：${kitStr}`);
        if (it.secondary_conflict_names?.length) details.push(`共享模具/技师撞模：${it.secondary_conflict_names.join('、')}`);
        if (isQms) details.push(`质检隔离 ${fmtNum(it.qms_quarantined_qty)}（放行前禁投料）`);

        const primaryCat: DecisionRow['category'] = isShortage ? 'shortage' : isDelayed ? 'delivery' : 'constraint';
        const prefix = primaryCat === 'shortage' ? 'kit' : primaryCat === 'delivery' ? 'del' : 'con';
        const targetPath = primaryCat === 'shortage'
          ? `/inventory?tab=materials&sku=${encodeURIComponent(it.sku_id || '')}`
          : primaryCat === 'constraint' && isQms
            ? '/inventory?tab=qms'
            : `/aps?mo=${encodeURIComponent(it.mo_id)}&line=${encodeURIComponent(it.line_code)}`;
        const actionLabel = primaryCat === 'shortage'
          ? '查齐套解锁'
          : primaryCat === 'delivery'
            ? '甘特图救火'
            : isQms
              ? '去质检放行'
              : '查硬约束';
        next.push({
          id: `${prefix}-${it.mo_id}`,
          moId: it.mo_id,
          skuId: it.sku_id,
          lineCode: it.line_code,
          category: primaryCat,
          severity: isShortage || isDelayed || isQms ? 'high' : 'medium',
          title: `${it.mo_id} · ${it.sku_name}（${tags.join(' / ')}）`,
          detail: details.join(' · '),
          amountKind: '涉险销售',
          salesImpactYuan: rev,
          targetPath,
          actionLabel,
          branchKind: primaryCat === 'delivery' ? 'forecast_adjust' : 'safety_stock_change',
          branchPayload: primaryCat === 'delivery'
            ? { factory, delta_pct: 0, line_code: it.line_code }
            : { factory, sku_id: it.sku_id, mo_id: it.mo_id },
        });
      });

      (cockpitRes?.alerts || []).forEach((al, idx) => {
        const rawLv = String(al.level || al.severity || '').toLowerCase();
        const isHigh = rawLv === '高' || rawLv === 'high' || rawLv === 'critical' || rawLv === 'red';
        const baseRoute = al.target_route || al.action_path || '/sop';
        const targetPath = al.target_query ? `${baseRoute}?${al.target_query}` : baseRoute;
        const isInvSummary = al.id === 'ALT-INV';
        const isCapSummary = al.id === 'ALT-CAP';
        next.push({
          id: `al-${al.id ?? idx}`,
          alertId: al.id,
          category: 'alert',
          severity: isHigh ? 'high' : 'medium',
          title: al.title || '经营预警',
          detail: (al.detail || al.summary || '').trim(),
          amountKind: isInvSummary ? '资金占用' : '涉险销售',
          salesImpactYuan: Number(al.risk_sales_yuan ?? al.impact_yuan ?? al.impact_cash ?? (al.impact_wan ? Number(al.impact_wan) * 10000 : 0)) || 0,
          targetPath,
          actionLabel: '定位核查',
          branchKind: isInvSummary ? 'near_expiry_scan' : isCapSummary ? 'forecast_adjust' : 'safety_stock_change',
          branchPayload: isCapSummary
            ? { factory, delta_pct: 0, alert_id: al.id }
            : { factory, alert_id: al.id },
        });
      });

      const sevRank = (v: DecisionRow['severity']) => (v === 'high' ? 0 : v === 'medium' ? 1 : 2);
      next.sort((a, b) => sevRank(a.severity) - sevRank(b.severity) || (b.salesImpactYuan - a.salesImpactYuan));
      setRows(next);
      setIntelItems(intelRes?.items || []);
      setRadarTitle(intelRes?.radar_title || intelRes?.summary?.radar_title || '');
    } finally {
      setLoading(false);
    }
  }, [factory, _uom]);

  useEffect(() => {
    void loadAll();
  }, [loadAll, refreshTick]);

  const catCounts = useMemo(() => {
    const counts: Record<'all' | DecisionRow['category'], number> = {
      all: rows.length,
      delivery: 0,
      shortage: 0,
      breakdown: 0,
      constraint: 0,
      alert: 0,
    };
    rows.forEach((r) => {
      counts[r.category] += 1;
    });
    return counts;
  }, [rows]);

  const filtered = useMemo(() => {
    const kw = search.trim().toLowerCase();
    return rows.filter((r) => {
      if (catFilter !== 'all' && r.category !== catFilter) return false;
      if (!kw) return true;
      return `${r.title} ${r.detail} ${r.moId || ''} ${r.skuId || ''} ${r.lineCode || ''}`.toLowerCase().includes(kw);
    });
  }, [rows, catFilter, search]);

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

  if (loading && rows.length === 0) {
    return <div className="banner banner-info">正在汇总全厂异常池、设备突发故障与行业情报...</div>;
  }

  return (
    <div className="v136-page" data-page-id="decisions">
      <div className="v136-toolbar">
        <div className="v136-toolbar-left">
          <span className="v136-page-badge">异常决策中心 · 全厂风险统一收口</span>
          <span className="v136-toolbar-sub">按涉险销售金额与紧急度排序，支持当场生成处置分支或直达排程救火</span>
        </div>
        <div className="v136-toolbar-right">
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

      <AutonomyBranchPanel />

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
              ? `另含临期/积压资金占用 ¥${fmtNum(totalCapitalImpactWan, 1)} 万（不与涉险销售混算）`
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
          <div className="v136-kpi-sub">原料波动、冷链天气与渠道异动实时追踪</div>
        </div>
      </section>

      <section className="v136-split-grid" style={{ gridTemplateColumns: '62% 1fr' }}>
        <div className="v136-card">
          <div className="v136-card-head" style={{ flexWrap: 'wrap', gap: 8 }}>
            <h3>异常处置任务清单（{filtered.length} 条）</h3>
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
          </div>
          <div className="v136-card-scroll">
            <table className="v136-table">
              <thead>
                <tr>
                  <th>级别</th>
                  <th>异常事项与影响说明</th>
                  <th className="num">金额口径 / 数值</th>
                  <th style={{ textAlign: 'right' }}>处置动作</th>
                </tr>
              </thead>
              <tbody>
                {filtered.map((r) => (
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
                    <td
                      className="num tnum"
                      style={{ fontWeight: 600, whiteSpace: 'nowrap', color: r.amountKind === '资金占用' ? '#b45309' : '#0f172a' }}
                      title={r.salesImpactYuan > 0 ? `精确金额：¥${fmtNum(r.salesImpactYuan)}` : undefined}
                    >
                      {r.salesImpactYuan > 0 ? (
                        <span>
                          <small style={{ fontSize: 10, fontWeight: 500, color: '#64748b', marginRight: 4 }}>{r.amountKind}</small>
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
                          className="btn btn-xs btn-primary"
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
                ))}
                {filtered.length === 0 && (
                  <tr><td colSpan={4} style={{ textAlign: 'center', color: '#64748b', padding: 20 }}>当前分类无待处置异常</td></tr>
                )}
              </tbody>
            </table>
          </div>
        </div>

        <div className="v136-card">
          <div className="v136-card-head">
            <h3>{radarTitle || platformCaps?.radar_title || '行业情报雷达'} · 外部风险摘要</h3>
            <span className="v136-pill">{intelItems.length} 条</span>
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
      </section>

      <PlanBranchDiffModal
        open={Boolean(activeBranch)}
        branch={activeBranch}
        onClose={() => setActiveBranch(null)}
        onBranchChange={(next) => setActiveBranch(next)}
        onMerged={() => {
          setActiveBranch(null);
          pushToast('ok', '处置分支已合并入主计划并刷新全站数据');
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
    </div>
  );
}
