import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { apiGet } from '../api/client';
import AutonomyBranchPanel from '../components/AutonomyBranchPanel';
import { TermTip } from '../components/TermTip';
import { useAppContext, useUnitConfig } from '../store/AppContext';

interface DecisionRow {
  id: string;
  moId?: string;
  category: 'delivery' | 'shortage' | 'breakdown' | 'constraint' | 'alert';
  severity: 'high' | 'medium';
  title: string;
  detail: string;
  salesImpactYuan: number;
  targetPath: string;
  actionLabel: string;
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
  const { factory, refreshTick, startSandbox, platformCaps } = useAppContext();
  const [rows, setRows] = useState<DecisionRow[]>([]);
  const [intelItems, setIntelItems] = useState<IntelItem[]>([]);
  const [radarTitle, setRadarTitle] = useState('');
  const [bdCount, setBdCount] = useState(0);
  const [loading, setLoading] = useState(true);
  const [catFilter, setCatFilter] = useState<'all' | DecisionRow['category']>('all');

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
          category: 'breakdown',
          severity: 'high',
          title: `${bd.line_code} 产线突发故障（${bd.confirm_stage || 'T0_REPORTED'}）`,
          detail: `${bd.label || '突发停机'} · 预计影响 ${impactH}h`,
          salesImpactYuan: impactYuan,
          targetPath: '/aps',
          actionLabel: '推进 T0–T3',
        });
      });

      const seenMo = new Set<string>();
      apsItems.forEach((it) => {
        if (!it.mo_id || seenMo.has(it.mo_id)) return;
        const rev = Number(it.revenue_yuan || 0) || Math.round(Number(it.plan_qty || 0) * Number(it.unit_price || avgPrice));
        const isDelayed = it.on_time === false || it.status.includes('延') || it.status.includes('溢') || it.status.includes('排不下');
        const isShortage = String(it.kitting_status || '').includes('缺');
        const isConstraint = Boolean((it.secondary_conflict_names && it.secondary_conflict_names.length > 0) || Number(it.qms_quarantined_qty || 0) > 0);
        if (!isDelayed && !isShortage && !isConstraint) return;
        seenMo.add(it.mo_id);

        const tags: string[] = [];
        if (isShortage) tags.push('缺料阻塞');
        if (isDelayed) tags.push(it.status === '排不下' ? '产能溢出' : '交期延期');
        if (isConstraint) tags.push('硬约束冲突');

        const details: string[] = [
          `${it.line_code} · 计划 ${fmtNum(it.plan_qty)} ${_uom} · 承诺交期 ${String(it.due_date || '').slice(5)}`,
        ];
        if (isShortage) details.push(`齐套状态：${it.kitting_status}`);
        if (it.secondary_conflict_names?.length) details.push(`共享模具/技师撞模：${it.secondary_conflict_names.join('、')}`);
        else if (Number(it.qms_quarantined_qty || 0) > 0) details.push(`质检隔离 ${fmtNum(it.qms_quarantined_qty)} ${_uom}`);

        const primaryCat: DecisionRow['category'] = isShortage ? 'shortage' : isDelayed ? 'delivery' : 'constraint';
        const prefix = primaryCat === 'shortage' ? 'kit' : primaryCat === 'delivery' ? 'del' : 'con';
        next.push({
          id: `${prefix}-${it.mo_id}`,
          moId: it.mo_id,
          category: primaryCat,
          severity: isShortage || isDelayed ? 'high' : 'medium',
          title: `${it.mo_id} · ${it.sku_name}（${tags.join(' / ')}）`,
          detail: details.join(' · '),
          salesImpactYuan: primaryCat === 'constraint' ? Math.round(rev * 0.4) : rev,
          targetPath: primaryCat === 'shortage' ? '/inventory' : '/aps',
          actionLabel: primaryCat === 'shortage' ? '查齐套解锁' : primaryCat === 'delivery' ? '甘特图救火' : '查硬约束',
        });
      });

      (cockpitRes?.alerts || []).forEach((al, idx) => {
        const rawLv = String(al.level || al.severity || '').toLowerCase();
        const isHigh = rawLv === '高' || rawLv === 'high' || rawLv === 'critical' || rawLv === 'red';
        const baseRoute = al.target_route || al.action_path || '/sop';
        const targetPath = al.target_query ? `${baseRoute}?${al.target_query}` : baseRoute;
        next.push({
          id: `al-${al.id ?? idx}`,
          category: 'alert',
          severity: isHigh ? 'high' : 'medium',
          title: al.title || '经营预警',
          detail: (al.detail || al.summary || '').trim(),
          salesImpactYuan: Number(al.risk_sales_yuan ?? al.impact_yuan ?? al.impact_cash ?? (al.impact_wan ? Number(al.impact_wan) * 10000 : 0)) || 0,
          targetPath,
          actionLabel: '定位核查',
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

  const filtered = useMemo(
    () => (catFilter === 'all' ? rows : rows.filter((r) => r.category === catFilter)),
    [rows, catFilter],
  );
  const totalSalesImpactWan = useMemo(() => {
    const byKey = new Map<string, number>();
    for (const r of rows) {
      const m = r.id.match(/^(?:del|kit|con|late|short)-(.+)$/);
      const key = r.moId ? `mo:${r.moId}` : (m ? `mo:${m[1]}` : r.id);
      const val = Number(r.salesImpactYuan || 0);
      byKey.set(key, Math.max(byKey.get(key) || 0, val));
    }
    let total = 0;
    for (const v of byKey.values()) total += v;
    return total / 10000;
  }, [rows]);
  const highIntelCount = useMemo(
    () => intelItems.filter((x) => {
      const lv = String(x.risk_level || x.severity || '').toLowerCase();
      return lv === 'red' || lv === 'high' || lv === 'orange';
    }).length,
    [intelItems],
  );

  if (loading && rows.length === 0) {
    return <div className="banner banner-info">正在汇总全厂异常池、设备突发故障与行业情报...</div>;
  }

  return (
    <div className="v136-page" data-page-id="decisions">
      <div className="v136-toolbar">
        <div className="v136-toolbar-left">
          <span className="v136-page-badge">异常决策中心 · 全厂风险统一收口</span>
          <span className="v136-toolbar-sub">按涉险销售金额与紧急度排序，一键直达排程救火或沙箱推演</span>
        </div>
        <div className="v136-toolbar-right">
          <button
            type="button"
            className="btn btn-sm btn-primary"
            onClick={() => {
              void startSandbox(true);
              navigate('/aps');
            }}
          >
            拉起多因子沙箱推演 →
          </button>
        </div>
      </div>

      <AutonomyBranchPanel />

      <section className="v136-kpi-grid-4">
        <div className="v136-kpi-card">
          <div className="v136-kpi-label">待处置异常总数</div>
          <div className="v136-kpi-val tnum" style={{ color: rows.length > 0 ? '#dc2626' : '#15803d' }}>
            {rows.length} 条
          </div>
          <div className="v136-kpi-sub">覆盖<TermTip term="OTIF" label="交期延期" />、缺料、<TermTip term="QMS" label="质检隔离" />、故障与经营预警</div>
        </div>
        <div className="v136-kpi-card">
          <div className="v136-kpi-label">涉险预计销售金额</div>
          <div className="v136-kpi-val tnum" style={{ color: '#b45309' }}>¥{fmtNum(totalSalesImpactWan, 1)} 万</div>
          <div className="v136-kpi-sub">按涉险工单与停机影响对应销售金额估算</div>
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

      <section className="v136-split-grid" style={{ gridTemplateColumns: '60% 1fr' }}>
        <div className="v136-card">
          <div className="v136-card-head">
            <h3>异常处置任务清单（{filtered.length} 条）</h3>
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
                  {lbl}
                </button>
              ))}
            </div>
          </div>
          <div className="v136-card-scroll">
            <table className="v136-table">
              <thead>
                <tr>
                  <th>级别</th>
                  <th>异常事项与影响说明</th>
                  <th className="num">涉险销售金额</th>
                  <th>处置动作</th>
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
                      style={{ fontWeight: 600 }}
                      title={r.salesImpactYuan > 0 ? `精确金额：¥${fmtNum(r.salesImpactYuan)}` : undefined}
                    >
                      {r.salesImpactYuan >= 10000
                        ? `¥${(r.salesImpactYuan / 10000).toFixed(1)}万`
                        : r.salesImpactYuan > 0
                          ? `¥${fmtNum(r.salesImpactYuan)}`
                          : '—'}
                    </td>
                    <td>
                      <button type="button" className="btn btn-xs btn-ghost" onClick={() => navigate(r.targetPath)}>
                        {r.actionLabel}
                      </button>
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
    </div>
  );
}
