import { useCallback, useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  Bar,
  BarChart,
  CartesianGrid,
  Legend,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts';
import { apiGet, apiPost, isAbortError } from '../../api/client';
import { useV2Dictionary, useV2Scope } from '../../hooks/useV2Scope';
import { useAppContext } from '../../store/AppContext';
import {
  fmtInt,
  fmtNum,
  fmtPct,
  fmtSigned,
  type V2ContextData,
  type V2ExceptionResult,
  type V2PlanData,
  type V2SnapshotConfirmResult,
  type V2WorkOrderPackage,
} from '../../utils/v2Api';
import { V2DictTip } from './V2DictTip';
import { aggregateUnit, downloadJsonPackage, planPhysicalLine, unitForItem } from './v2UiShared';

type ExceptionType = 'RUSH_ORDER' | 'LINE_OUTAGE' | 'RM_QC_REJECT';
type PlanLabel = 'A' | 'B' | 'C';
const PLAN_LABELS: PlanLabel[] = ['A', 'B', 'C'];
const TYPE_LABEL: Record<string, string> = {
  RUSH_ORDER: '紧急插单',
  LINE_OUTAGE: '产线停机/缺人降载',
  RM_QC_REJECT: '来料质检不合格',
};

function isoAddDays(isoDate: string, days: number): string {
  const base = new Date(`${isoDate}T00:00:00Z`);
  if (Number.isNaN(base.getTime())) return isoDate;
  base.setUTCDate(base.getUTCDate() + days);
  return base.toISOString().slice(0, 10);
}

function PlanFinance({ plan, unit }: { plan: V2PlanData; unit: string }) {
  const fin = plan.financials;
  const configured = fin?.cost_rates_configured === true;
  if (!configured) {
    return (
      <div className="v2u-fin-box is-unconfigured" data-testid={`v2-exc-plan-finance-${plan.label}`}>
        <div className="v2u-fin-warn">未配置成本单价（去配置中心维护）</div>
        <div className="v2u-fin-physical">{planPhysicalLine(plan, unit)}</div>
      </div>
    );
  }
  const opDelta = Number(fin?.operational_cost_delta ?? 0);
  const profitMode = String(fin?.profit_mode || plan.profit_mode || '');
  const netProfit = fin?.estimated_net_profit ?? plan.estimated_net_profit ?? null;
  const profitDelta = fin?.profit_delta ?? plan.profit_delta ?? null;
  return (
    <div className="v2u-fin-box" data-testid={`v2-exc-plan-finance-${plan.label}`}>
      {profitMode === 'NET_PROFIT' && netProfit != null ? (
        <div className="v2u-fin-main">预计净边际利润 <strong>{fmtNum(netProfit, 2)} 元</strong> · 较基线 {fmtSigned(profitDelta, 2)} 元</div>
      ) : (
        <div className="v2u-fin-main">作业成本影响 <strong>{fmtNum(opDelta, 2)} 元</strong></div>
      )}
      <div className="v2u-fin-physical">{planPhysicalLine(plan, unit)}</div>
    </div>
  );
}

/** 主线二 · 三类异常 → A/B/C 三方案 → 四段式白话简报 → 快照锁定与工单包导出（嵌入 /decisions）。 */
export function V2ExceptionCenter() {
  const { scope, loading: scopeLoading, error: scopeError, reload: reloadScope } = useV2Scope();
  const { dictionary } = useV2Dictionary(scope?.tenantId);
  const { pushToast } = useAppContext();
  const [ctx, setCtx] = useState<V2ContextData | null>(null);
  const [ctxLoading, setCtxLoading] = useState(false);
  const [ctxError, setCtxError] = useState('');
  const [modalType, setModalType] = useState<ExceptionType | null>(null);
  const [formError, setFormError] = useState('');
  const [submitBusy, setSubmitBusy] = useState(false);

  const [rushItem, setRushItem] = useState('');
  const [rushQty, setRushQty] = useState('120');
  const [rushDue, setRushDue] = useState('');
  const [rushOrder, setRushOrder] = useState('');
  const [rushCustomer, setRushCustomer] = useState('');

  const [outageLine, setOutageLine] = useState('');
  const [outageStart, setOutageStart] = useState('');
  const [outageEnd, setOutageEnd] = useState('');
  const [outageMode, setOutageMode] = useState<'DERATING' | 'FULL_OUTAGE'>('DERATING');
  const [outageRatio, setOutageRatio] = useState('0.5');

  const [qcItem, setQcItem] = useState('');
  const [qcBatch, setQcBatch] = useState('');
  const [qcQty, setQcQty] = useState('');

  const [result, setResult] = useState<V2ExceptionResult | null>(null);
  const [lastPayload, setLastPayload] = useState<Record<string, unknown> | null>(null);
  const [selectedPlan, setSelectedPlan] = useState<PlanLabel>('C');
  const [snapshotId, setSnapshotId] = useState('');
  const [confirmBusy, setConfirmBusy] = useState(false);
  const [exportBusy, setExportBusy] = useState(false);

  const loadContext = useCallback(async (signal?: AbortSignal) => {
    if (!scope) {
      setCtx(null);
      return;
    }
    setCtxLoading(true);
    setCtxError('');
    try {
      const data = await apiGet<V2ContextData>(
        '/v2/planning/context',
        { tenant_id: scope.tenantId, factory_code: scope.factoryCode },
        { noCache: true, signal },
      );
      if (!signal?.aborted) setCtx(data);
    } catch (err) {
      if (signal?.aborted || isAbortError(err)) return;
      setCtx(null);
      setCtxError(err instanceof Error ? err.message : '异常处理上下文加载失败');
    } finally {
      if (!signal?.aborted) setCtxLoading(false);
    }
  }, [scope]);

  useEffect(() => {
    const ctrl = new AbortController();
    setResult(null);
    setLastPayload(null);
    setSnapshotId('');
    setModalType(null);
    void loadContext(ctrl.signal);
    return () => ctrl.abort();
  }, [loadContext]);

  useEffect(() => {
    if (!modalType) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !submitBusy) setModalType(null);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [modalType, submitBusy]);

  const unitGlobal = aggregateUnit(ctx);
  const rawItems = ctx?.raw_items || [];
  const rawBatches = ctx?.raw_batches || [];
  const itemBatches = useMemo(() => rawBatches.filter((b) => b.item_code === qcItem), [rawBatches, qcItem]);
  const selectedBatch = itemBatches.find((b) => b.batch_no === qcBatch);
  const qcUnit = unitForItem(ctx, qcItem);
  const rushUnit = unitForItem(ctx, rushItem);

  const openModal = (type: ExceptionType) => {
    setFormError('');
    setModalType(type);
    const start = ctx?.window?.plan_start || '';
    if (type === 'RUSH_ORDER') {
      setRushItem(ctx?.items?.[0]?.item_code || '');
      setRushQty('120');
      setRushDue(start ? isoAddDays(start, 2) : '');
      setRushOrder('');
      setRushCustomer('');
    } else if (type === 'LINE_OUTAGE') {
      setOutageLine(ctx?.lines?.[0] || '');
      setOutageStart(start ? isoAddDays(start, 2) : '');
      setOutageEnd(start ? isoAddDays(start, 3) : '');
      setOutageMode('DERATING');
      setOutageRatio('0.5');
    } else {
      const first = rawBatches[0];
      const firstItem = first?.item_code || rawItems[0]?.item_code || '';
      const batch = first && first.item_code === firstItem ? first : rawBatches.find((b) => b.item_code === firstItem);
      setQcItem(firstItem);
      setQcBatch(batch?.batch_no || '');
      setQcQty(batch ? String(batch.on_hand_qty) : '');
    }
  };

  const changeQcItem = (nextItem: string) => {
    setQcItem(nextItem);
    const batch = rawBatches.find((b) => b.item_code === nextItem);
    setQcBatch(batch?.batch_no || '');
    setQcQty(batch ? String(batch.on_hand_qty) : '');
  };

  const changeQcBatch = (nextBatch: string) => {
    setQcBatch(nextBatch);
    const batch = itemBatches.find((b) => b.batch_no === nextBatch);
    if (batch) setQcQty(String(batch.on_hand_qty));
  };

  const submitException = async () => {
    if (!scope || !ctx || !modalType) return;
    setFormError('');
    const common = {
      tenant_id: scope.tenantId,
      factory_code: scope.factoryCode,
      event_type: modalType,
      source_channel: 'UI',
    };
    let payload: Record<string, unknown> | null = null;
    if (modalType === 'RUSH_ORDER') {
      const qty = Number(rushQty);
      if (!rushItem) { setFormError('请选择需要紧急插入的 SKU'); return; }
      if (!Number.isFinite(qty) || qty <= 0) { setFormError('插单数量必须为大于 0 的数字'); return; }
      if (!rushDue) { setFormError('请填写加急交期'); return; }
      const orderNo = rushOrder.trim() || `RUSH-${Date.now().toString().slice(-6)}`;
      payload = {
        ...common,
        raw_description: `紧急插单：${rushItem} ${qty} ${rushUnit}，加急交期 ${rushDue}`,
        item_code: rushItem,
        affected_qty: qty,
        due_date: rushDue,
        order_no: orderNo,
        priority_level: 1,
        customer_tier: 'A',
        customer_code: rushCustomer.trim() || undefined,
      };
    } else if (modalType === 'LINE_OUTAGE') {
      if (!outageLine) { setFormError('请选择受影响产线'); return; }
      if (!outageStart || !outageEnd) { setFormError('请填写停机/降载起止日期'); return; }
      if (outageEnd < outageStart) { setFormError('结束日期不能早于开始日期'); return; }
      let ratio: number | undefined;
      if (outageMode === 'DERATING') {
        ratio = Number(outageRatio);
        if (!Number.isFinite(ratio) || ratio <= 0 || ratio > 1) { setFormError('降载后可用产能比例需在 0 到 1 之间（如 0.5 表示降载 50%）'); return; }
      }
      payload = {
        ...common,
        raw_description: `产线异常：${outageLine} ${outageStart} ~ ${outageEnd} ${outageMode === 'FULL_OUTAGE' ? '全停' : `降载至 ${Math.round((ratio || 0) * 100)}% 可用产能`}`,
        line_code: outageLine,
        outage_start_time: outageStart,
        outage_end_time: outageEnd,
        disruption_mode: outageMode,
        capacity_ratio: outageMode === 'DERATING' ? ratio : undefined,
      };
    } else {
      const qty = Number(qcQty);
      if (!qcItem) { setFormError('请选择来料物料'); return; }
      if (!qcBatch) { setFormError('请选择被质检判定不合格的批次'); return; }
      if (!Number.isFinite(qty) || qty <= 0) { setFormError('不合格扣减数量必须为大于 0 的数字'); return; }
      payload = {
        ...common,
        raw_description: `来料质检不合格：批次 ${qcBatch}（${qcItem}）冻结扣减 ${qty} ${qcUnit}`,
        item_code: qcItem,
        batch_no: qcBatch,
        affected_qty: qty,
      };
    }
    setSubmitBusy(true);
    try {
      const data = await apiPost<V2ExceptionResult>('/v2/planning/exception', payload);
      setResult(data);
      setLastPayload(payload);
      setSelectedPlan((data.recommended_plan || 'C') as PlanLabel);
      setSnapshotId('');
      setModalType(null);
      pushToast('ok', '三方案已由确定性引擎生成：A 保交期 / B 控成本换型 / C 平衡');
    } catch (err) {
      setFormError(err instanceof Error ? err.message : '异常重排失败');
      pushToast('err', err instanceof Error ? err.message : '异常重排失败');
    } finally {
      setSubmitBusy(false);
    }
  };

  const selectPlan = (label: PlanLabel) => {
    setSelectedPlan(label);
    setSnapshotId('');
  };

  const handleConfirm = async () => {
    if (!scope || !result || !lastPayload) return;
    setConfirmBusy(true);
    try {
      const res = await apiPost<V2SnapshotConfirmResult>('/v2/planning/confirm', {
        ...lastPayload,
        tenant_id: scope.tenantId,
        factory_code: scope.factoryCode,
        plan_type: 'EXCEPTION',
        plan_label: selectedPlan,
      });
      setSnapshotId(res.snapshot_id);
      pushToast('ok', `方案 ${selectedPlan} 已锁定快照 ${res.snapshot_id}（${res.work_order_count} 张工单）`);
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '方案快照锁定失败');
    } finally {
      setConfirmBusy(false);
    }
  };

  const handleExport = async () => {
    if (!snapshotId) return;
    setExportBusy(true);
    try {
      const pkg = await apiGet<V2WorkOrderPackage>(
        `/v2/planning/snapshots/${encodeURIComponent(snapshotId)}/export`,
        undefined,
        { noCache: true },
      );
      downloadJsonPackage(pkg, `SCM_v2_标准工单包_方案${selectedPlan}_${snapshotId}.json`);
      pushToast('ok', `方案 ${selectedPlan} 标准可执行工单包已按锁定快照原样导出（${pkg.work_order_count ?? 0} 张工单）`);
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '标准工单包导出失败');
    } finally {
      setExportBusy(false);
    }
  };

  const selectedPlanData = result?.plans?.[selectedPlan];
  const anyCostConfigured = PLAN_LABELS.some((l) => result?.plans?.[l]?.financials?.cost_rates_configured === true);
  const anyNetProfit = PLAN_LABELS.some((l) => {
    const f = result?.plans?.[l]?.financials;
    return f?.cost_rates_configured === true && f?.profit_mode === 'NET_PROFIT' && f?.estimated_net_profit != null;
  });
  const chartData = PLAN_LABELS.map((l) => {
    const p = result?.plans?.[l];
    const f = p?.financials;
    return {
      name: `方案 ${l}`,
      OTIF: Number(((Number(p?.kpis?.otif_rate || 0)) * 100).toFixed(2)),
      库存天数: Number(Number(p?.kpis?.inventory_dos_total ?? p?.kpis?.inventory_dos_days_total ?? 0).toFixed(2)),
      加班小时: Number(Number(p?.kpis?.overtime_hours || 0).toFixed(2)),
      缺口: Number(Number(p?.kpis?.shortage_qty || 0).toFixed(2)),
      作业成本: f?.cost_rates_configured ? Number(Number(f.operational_cost_delta || 0).toFixed(2)) : 0,
      净边际利润: f?.cost_rates_configured && f.estimated_net_profit != null ? Number(Number(f.estimated_net_profit).toFixed(2)) : 0,
    };
  });
  const recommended = result?.recommended_plan || '';
  const summaryLine = result ? `${TYPE_LABEL[result.event_type] || result.event_type} · ${result.parsed_event?.item_code || result.parsed_event?.line_code || ''} ${result.parsed_event?.affected_qty != null ? `${fmtNum(result.parsed_event.affected_qty, 0)} ${unitForItem(ctx, result.parsed_event?.item_code)}` : ''}`.trim() : '';

  return (
    <section className="v2u-panel v2u-exc-panel" data-testid="v2-exc-panel" aria-label="异常重排与三方案决策">
      <div className="v2u-exc-head">
        <div>
          <span className="v2-eyebrow">主线二 · 异常重排（三类异常 → A/B/C 三方案 → 锁定快照 → 工单包）</span>
          <h3>今天产线上出了状况？点一下，按交期、成本换型与平衡三种口径给出可执行方案</h3>
        </div>
        <span className="v2u-scope-chip">{scope ? `${scope.tenantId} · ${scope.factoryCode}` : scopeLoading ? '范围加载中…' : '未选择账套/工厂'}</span>
      </div>
      {scopeError ? (
        <div className="v2u-inline-alert" data-testid="v2-exc-scope-error">
          账套/工厂范围加载失败：{scopeError}
          <button type="button" className="v2u-link-btn" onClick={() => reloadScope()}>重试</button>
        </div>
      ) : null}
      {!scope && !scopeLoading ? <div className="v2u-inline-alert" data-testid="v2-exc-empty">当前账号暂无可用的账套/工厂范围，无法触发异常重排。</div> : null}
      {ctxLoading && !ctx ? <div className="v2u-inline-loading">正在加载异常处理上下文…</div> : null}
      {ctxError ? <div className="v2u-inline-alert" data-testid="v2-exc-error">异常处理上下文加载失败：{ctxError}</div> : null}

      <div className="v2u-exc-triggers" role="group" aria-label="异常触发入口">
        <button type="button" className="v2u-trigger-card" onClick={() => openModal('RUSH_ORDER')} disabled={!scope || !ctx} data-testid="v2-exc-trigger-RUSH_ORDER">
          <span className="v2u-trigger-icon">＋</span>
          <strong>紧急插单</strong>
          <span>大客户加急订单插队，优先保交期</span>
        </button>
        <button type="button" className="v2u-trigger-card" onClick={() => openModal('LINE_OUTAGE')} disabled={!scope || !ctx} data-testid="v2-exc-trigger-LINE_OUTAGE">
          <span className="v2u-trigger-icon">⊘</span>
          <strong>产线停机 / 缺人降载</strong>
          <span>支持全停 FULL_OUTAGE 或按比例降载</span>
        </button>
        <button type="button" className="v2u-trigger-card" onClick={() => openModal('RM_QC_REJECT')} disabled={!scope || !ctx} data-testid="v2-exc-trigger-RM_QC_REJECT">
          <span className="v2u-trigger-icon">!</span>
          <strong>来料质检不合格</strong>
          <span>冻结扣减不合格批次（单位按 base_uom）</span>
        </button>
      </div>

      {result ? (
        <div className="v2u-exc-result" data-testid="v2-exc-result">
          <div className="v2u-result-top">
            <div>
              <span className="v2u-event-pill" data-testid="v2-exc-event-summary">{summaryLine}</span>
              <span className="v2u-muted">计划窗口 {result.window?.plan_start} ~ {result.window?.plan_end} · 推荐方案 {recommended || '—'}</span>
            </div>
            <span className="v2u-scope-chip">基线口径 · 期末库存单位 {unitGlobal}</span>
          </div>

          <div className="v2u-chart-grid">
            <div className="v2u-chart-card" data-testid="v2-exc-chart-kpi">
              <div className="v2u-chart-title">三方案 KPI 对比（OTIF % / 库存天数）</div>
              <div className="v2u-chart-box">
                <ResponsiveContainer width="100%" height={220}>
                  <BarChart data={chartData} margin={{ top: 8, right: 12, left: 4, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" vertical={false} />
                    <XAxis dataKey="name" tickLine={false} axisLine={false} />
                    <YAxis tickLine={false} axisLine={false} width={46} />
                    <Tooltip />
                    <Legend />
                    <Bar dataKey="OTIF" fill="#2563eb" radius={[4, 4, 0, 0]} maxBarSize={34} />
                    <Bar dataKey="库存天数" fill="#0ea5e9" radius={[4, 4, 0, 0]} maxBarSize={34} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            </div>
            <div className="v2u-chart-card" data-testid="v2-exc-chart-finance">
              <div className="v2u-chart-title">
                {anyCostConfigured ? `三方案作业成本${anyNetProfit ? ' / 净边际利润' : ''}对比（元）` : '三方案物理量差异（未配置成本单价，不展示假 0 元）'}
              </div>
              <div className="v2u-chart-box">
                <ResponsiveContainer width="100%" height={220}>
                  <BarChart data={chartData} margin={{ top: 8, right: 12, left: 4, bottom: 0 }}>
                    <CartesianGrid strokeDasharray="3 3" vertical={false} />
                    <XAxis dataKey="name" tickLine={false} axisLine={false} />
                    <YAxis tickLine={false} axisLine={false} width={46} />
                    <Tooltip />
                    <Legend />
                    {anyCostConfigured ? (
                      <>
                        <Bar dataKey="作业成本" fill="#f59e0b" radius={[4, 4, 0, 0]} maxBarSize={34} />
                        {anyNetProfit ? <Bar dataKey="净边际利润" fill="#10b981" radius={[4, 4, 0, 0]} maxBarSize={34} /> : null}
                      </>
                    ) : (
                      <>
                        <Bar dataKey="加班小时" fill="#f59e0b" radius={[4, 4, 0, 0]} maxBarSize={34} />
                        <Bar dataKey="缺口" fill="#ef4444" radius={[4, 4, 0, 0]} maxBarSize={34} />
                      </>
                    )}
                  </BarChart>
                </ResponsiveContainer>
              </div>
              {!anyCostConfigured ? (
                <div className="v2u-fin-warn" data-testid="v2-exc-cost-unconfigured">
                  未配置成本单价（去配置中心维护）
                  <Link to="/config?tab=v2_control" className="v2u-link-btn">去配置中心维护</Link>
                </div>
              ) : null}
            </div>
          </div>

          <div className="v2u-plan-cards">
            {PLAN_LABELS.map((label) => {
              const p = result.plans?.[label];
              if (!p) return null;
              const ok = String(p.hard_constraints || '').toUpperCase().includes('PASS') || p.hard_constraints === '通过';
              return (
                <button
                  key={label}
                  type="button"
                  className={`v2u-plan-card${selectedPlan === label ? ' is-selected' : ''}`}
                  onClick={() => selectPlan(label)}
                  data-testid={`v2-exc-plan-card-${label}`}
                  aria-pressed={selectedPlan === label}
                >
                  <div className="v2u-plan-card-head">
                    <span className="v2u-plan-letter">{label}</span>
                    <div>
                      <strong>{p.name}</strong>
                      <span className="v2u-muted">{label === 'A' ? '保交期优先' : label === 'B' ? '控成本换型优先' : '交期/成本/库存平衡'}</span>
                    </div>
                    {recommended === label ? <span className="v2-status-pill is-ok">推荐</span> : null}
                  </div>
                  <div className="v2u-plan-kpi-grid">
                    <div><span><V2DictTip termCode="otif_rate" dictionary={dictionary} label="OTIF" /></span><strong>{fmtPct(p.kpis.otif_rate)}</strong></div>
                    <div><span><V2DictTip termCode="inventory_dos_days" dictionary={dictionary} label="库存天数" /></span><strong>{fmtNum(p.kpis.inventory_dos_total ?? p.kpis.inventory_dos_days_total, 2)} 天</strong></div>
                    <div><span><V2DictTip termCode="changeover_standard" dictionary={dictionary} label="换型" /></span><strong>{fmtInt(p.kpis.changeover_count)} 次 / {fmtInt(p.kpis.changeover_minutes)} 分</strong></div>
                    <div><span>加班 / 缺口</span><strong>{fmtNum(p.kpis.overtime_hours, 2)} h / {fmtInt(p.kpis.shortage_qty)} {unitGlobal}</strong></div>
                  </div>
                  <PlanFinance plan={p} unit={unitGlobal} />
                  <div className="v2u-plan-card-foot">
                    <span>变动工单 {fmtInt(p.kpis.changed_work_orders)} 张</span>
                    <span className={`v2-status-pill ${ok ? 'is-ok' : 'is-neutral'}`}>{p.partial_fulfillment ? '部分满足' : '硬约束校验'}</span>
                  </div>
                </button>
              );
            })}
          </div>

          {selectedPlanData ? (
            <div className="v2u-brief" data-testid="v2-exc-brief">
              <div className="v2u-brief-head">
                <strong>四段式白话决策简报 · 方案 {selectedPlan}（{selectedPlanData.name}）</strong>
                <div className="v2u-brief-tabs" role="tablist" aria-label="方案简报切换">
                  {PLAN_LABELS.map((l) => (
                    <button key={l} type="button" role="tab" aria-selected={selectedPlan === l} className={`v2u-seg-btn${selectedPlan === l ? ' is-active' : ''}`} onClick={() => selectPlan(l)} data-testid={`v2-exc-brief-tab-${l}`}>
                      方案 {l}
                    </button>
                  ))}
                </div>
              </div>
              <div className="v2u-brief-grid">
                <div data-testid="v2-exc-brief-changed"><span>① 改动了什么</span><p>{selectedPlanData.brief?.changed || '—'}</p></div>
                <div data-testid="v2-exc-brief-before_after"><span>② 前后变化</span><p>{selectedPlanData.brief?.before_after || '—'}</p></div>
                <div data-testid="v2-exc-brief-impact"><span>③ 造成什么影响</span><p>{selectedPlanData.brief?.impact || '—'}</p></div>
                <div data-testid="v2-exc-brief-why"><span>④ 为什么这么改动</span><p>{selectedPlanData.brief?.why || '—'}</p></div>
              </div>
            </div>
          ) : null}

          <div className="v2u-exc-footer">
            <button type="button" className="v2-btn v2-btn-primary" disabled={confirmBusy} onClick={() => void handleConfirm()} data-testid="v2-exc-confirm">
              {confirmBusy ? '锁定中…' : `确认采纳方案 ${selectedPlan} 并锁定快照`}
            </button>
            <button type="button" className="v2-btn v2-btn-primary" disabled={!snapshotId || exportBusy} onClick={() => void handleExport()} data-testid="v2-exc-export">
              {exportBusy ? '导出中…' : '一键导出标准工单包（ERP/MES）'}
            </button>
            {snapshotId ? <span className="v2u-snapshot-chip" data-testid="v2-exc-snapshot-id">快照已锁定：{snapshotId}</span> : null}
          </div>
        </div>
      ) : null}

      {modalType ? (
        <div className="v2-modal-backdrop" role="presentation" onMouseDown={(e) => { if (e.target === e.currentTarget && !submitBusy) setModalType(null); }}>
          <div className="v2-modal v2u-exc-modal" role="dialog" aria-modal="true" aria-label={`触发异常：${TYPE_LABEL[modalType]}`} data-testid="v2-exc-modal" data-event-type={modalType}>
            <div className="v2-modal-head">
              <div><span className="v2-eyebrow">异常事件录入</span><h2>{TYPE_LABEL[modalType]}</h2></div>
              <button type="button" className="v2-icon-btn" aria-label="关闭" onClick={() => setModalType(null)} disabled={submitBusy}>×</button>
            </div>
            <div className="v2-form">
              {modalType === 'RUSH_ORDER' ? (
                <>
                  <div className="v2-field-row">
                    <label className="v2-field"><span>加急 SKU</span>
                      <select className="v2-select" value={rushItem} onChange={(e) => setRushItem(e.target.value)} data-testid="v2-exc-rush-item">
                        {!ctx?.items?.length ? <option value="">暂无 SKU</option> : null}
                        {(ctx?.items || []).map((it) => <option key={it.item_code} value={it.item_code}>{it.item_code} · {it.item_name}</option>)}
                      </select>
                    </label>
                    <label className="v2-field"><span>插单数量（{rushUnit}）</span>
                      <input className="v2-input" type="number" min="0" step="1" value={rushQty} onChange={(e) => setRushQty(e.target.value)} data-testid="v2-exc-rush-qty" />
                    </label>
                  </div>
                  <div className="v2-field-row">
                    <label className="v2-field"><span>加急交期</span>
                      <input className="v2-input" type="date" value={rushDue} onChange={(e) => setRushDue(e.target.value)} data-testid="v2-exc-rush-due" />
                    </label>
                    <label className="v2-field"><span>客户（可选）</span>
                      <input className="v2-input" value={rushCustomer} onChange={(e) => setRushCustomer(e.target.value)} placeholder="如：大客户/渠道名" data-testid="v2-exc-rush-customer" />
                    </label>
                  </div>
                  <label className="v2-field"><span>紧急订单号（留空自动生成）</span>
                    <input className="v2-input" value={rushOrder} onChange={(e) => setRushOrder(e.target.value)} placeholder="自动生成 RUSH- 单号" data-testid="v2-exc-rush-order" />
                  </label>
                </>
              ) : null}
              {modalType === 'LINE_OUTAGE' ? (
                <>
                  <div className="v2-field-row">
                    <label className="v2-field"><span>受影响产线</span>
                      <select className="v2-select" value={outageLine} onChange={(e) => setOutageLine(e.target.value)} data-testid="v2-exc-outage-line">
                        {!(ctx?.lines || []).length ? <option value="">暂无产线</option> : null}
                        {(ctx?.lines || []).map((line) => <option key={line} value={line}>{line}</option>)}
                      </select>
                    </label>
                    <label className="v2-field"><span>异常类型</span>
                      <select className="v2-select" value={outageMode} onChange={(e) => setOutageMode(e.target.value as 'DERATING' | 'FULL_OUTAGE')} data-testid="v2-exc-outage-mode">
                        <option value="DERATING">缺人/故障降载（DERATING）</option>
                        <option value="FULL_OUTAGE">整线全停（FULL_OUTAGE）</option>
                      </select>
                    </label>
                  </div>
                  <div className="v2-field-row">
                    <label className="v2-field"><span>开始日期</span>
                      <input className="v2-input" type="date" value={outageStart} onChange={(e) => setOutageStart(e.target.value)} data-testid="v2-exc-outage-start" />
                    </label>
                    <label className="v2-field"><span>结束日期</span>
                      <input className="v2-input" type="date" value={outageEnd} onChange={(e) => setOutageEnd(e.target.value)} data-testid="v2-exc-outage-end" />
                    </label>
                  </div>
                  {outageMode === 'DERATING' ? (
                    <label className="v2-field"><span>降载后可用产能比例（0.5 表示降载 50%）</span>
                      <input className="v2-input" type="number" min="0.05" max="1" step="0.05" value={outageRatio} onChange={(e) => setOutageRatio(e.target.value)} data-testid="v2-exc-outage-ratio" />
                    </label>
                  ) : <div className="v2u-muted">全停模式：异常窗口内该产线全部可用产能记 0。</div>}
                </>
              ) : null}
              {modalType === 'RM_QC_REJECT' ? (
                <>
                  <div className="v2-field-row">
                    <label className="v2-field"><span>来料物料</span>
                      <select className="v2-select" value={qcItem} onChange={(e) => changeQcItem(e.target.value)} data-testid="v2-exc-qc-item">
                        {!rawItems.length ? <option value="">暂无来料主数据</option> : null}
                        {rawItems.map((it) => <option key={it.item_code} value={it.item_code}>{it.item_code} · {it.item_name}</option>)}
                      </select>
                    </label>
                    <label className="v2-field"><span>不合格批次</span>
                      <select className="v2-select" value={qcBatch} onChange={(e) => changeQcBatch(e.target.value)} data-testid="v2-exc-qc-batch">
                        {!itemBatches.length ? <option value="">该物料暂无库存批次</option> : null}
                        {itemBatches.map((b) => <option key={b.batch_no} value={b.batch_no}>{b.batch_no} · 在库 {fmtNum(b.on_hand_qty, 0)} {unitForItem(ctx, b.item_code)}</option>)}
                      </select>
                    </label>
                  </div>
                  <label className="v2-field"><span>质检不合格扣减数量（{qcUnit}，严格按 base_uom）</span>
                    <input className="v2-input" type="number" min="0" step="1" value={qcQty} onChange={(e) => setQcQty(e.target.value)} data-testid="v2-exc-qc-qty" />
                  </label>
                  {selectedBatch ? <div className="v2u-muted">批次 {selectedBatch.batch_no} 当前在库 {fmtNum(selectedBatch.on_hand_qty, 0)} {qcUnit}，质检状态 {selectedBatch.qc_status}；不合格后将冻结扣减，不得被排程领用。</div> : null}
                </>
              ) : null}
              {formError ? <div className="v2-form-error" data-testid="v2-exc-form-error">{formError}</div> : null}
              <div className="v2-modal-actions">
                <button type="button" className="v2-btn v2-btn-ghost" onClick={() => setModalType(null)} disabled={submitBusy}>取消</button>
                <button type="button" className="v2-btn v2-btn-primary" onClick={() => void submitException()} disabled={submitBusy} data-testid="v2-exc-submit">
                  {submitBusy ? '确定性引擎求解中…' : '提交并生成 A/B/C 三方案'}
                </button>
              </div>
            </div>
          </div>
        </div>
      ) : null}
    </section>
  );
}
