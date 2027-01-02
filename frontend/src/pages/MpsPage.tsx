import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ScheduleReadinessBanner } from '../components/common/ScheduleReadinessBanner';
import { apiGet, apiPost, fmtNum, isAbortError } from '../api/client'; import { AsyncState } from '../components/common/AsyncState';
import { PlanVersionBar } from '../components/PlanVersionBar';
import PlanBranchDiffModal, { type PlanBranchDiffRecord } from '../components/PlanBranchDiffModal';
import { TermTip } from '../components/TermTip';
import TraceNumber from '../components/TraceNumber';
import { useAppContext, useUnitConfig } from '../store/AppContext';
import { downloadCsv } from '../utils/csv';
import { V2PlanWorkflowPanel } from '../components/v2/V2PlanWorkflowPanel';

interface MpsLineLoad {
  line_code: string;
  line_name: string;
  load_pct: number;
  scheduled_hours: number;
  available_hours: number;
  job_count?: number;
  jobs?: number;
  overflow_count?: number;
  shortage_count?: number;
  late_jobs?: number;
  risk_jobs?: number;
}

interface MpsJob {
  on_time?: boolean;
  mo_id: string;
  sku_id: string;
  sku_name: string;
  line_code: string;
  plan_qty: number;
  plan_hours: number;
  start_date: string;
  end_date: string;
  due_date: string;
  status: string;
  kitting_status: string;
  zone?: string;
  is_frozen?: boolean;
  wip_pct?: number;
  completed_qty?: number;
  revenue_yuan?: number;
  unit_price?: number;
  qms_quarantined_qty?: number;
  qms_quarantined_item?: string;
  qms_blocked?: boolean; overproduction_expiry_risk?: boolean;
  fulfillment_mode?: string; is_decoupling_point?: boolean; drive_label?: string;
}

interface MpsBottleneck {
  line_code: string;
  line_name: string;
  load_pct: number;
  risk_jobs?: number;
}

interface MpsOverviewRes {
  freeze_days?: number;
  bottleneck_line?: MpsBottleneck | null;
  active_plan: {
    otd_pct: number;
    load_pct: number;
    total_jobs: number;
    late_jobs: number;
    overflow_jobs?: number;
    shortage_jobs?: number;
    line_summary: MpsLineLoad[];
    items: MpsJob[];
    enterprise_constraints?: {
      load_profile?: { mode?: string };
    };
  };
}

interface MpsPreviewItem {
  sku_id: string;
  sku_name: string;
  category: string;
  line_code: string;
  line_name: string;
  factory_code: string;
  unit: string;
  forecast_qty: number;
  actual_order_qty: number;
  gross_requirement_qty: number;
  consumption_source: string;
  on_hand: number;
  in_transit: number;
  safety_stock: number;
  existing_mo_qty: number;
  net_gap: number;
  suggested_qty: number;
  est_hours: number;
  due_date: string;
  priority: string;
  kitting_status: string;
  shortage_detail: string; shelf_life_days: number; fefo_capped: boolean;
  fulfillment_mode?: string; is_decoupling_point?: boolean; drive_label?: string;
}

interface MpsPreviewRes {
  version: string; target_weeks: number; due_date: string;
  total_suggested_orders: number; total_suggested_qty: number; total_est_hours: number;
  kitting_ready_count: number; shortage_count: number; items: MpsPreviewItem[];
}


function isQmsHeld(it: MpsJob): boolean {
  return Boolean(it.qms_blocked) || Number(it.qms_quarantined_qty || 0) > 0;
}

function isRiskJob(it: MpsJob): boolean {
  const st = String(it.status || '');
  const kit = String(it.kitting_status || '');
  return (
    it.on_time === false
    || st.includes('排不下')
    || st.includes('延')
    || st.includes('溢')
    || st.includes('缺')
    || kit.includes('缺')
    || kit.includes('部分')
    || isQmsHeld(it)
  );
}

export default function MpsPage() {
  const navigate = useNavigate();
  const { baseUom: _uom } = useUnitConfig();
  const { factory, refreshTick, pushToast, refreshAll, currentUser, platformCaps } = useAppContext();
  const [data, setData] = useState<MpsOverviewRes | null>(null);
  const [preview, setPreview] = useState<MpsPreviewRes | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [previewError, setPreviewError] = useState('');
  const [lineFilter, setLineFilter] = useState('all');
  const [zoneFilter, setZoneFilter] = useState<'all' | 'frozen' | 'flex' | 'risk'>('all');
  const [rightTab, setRightTab] = useState<'orders' | 'suggestions'>('orders');
  const [selectedSkus, setSelectedSkus] = useState<Set<string>>(() => new Set());
  const [commitBusy, setCommitBusy] = useState(false);
  const [search, setSearch] = useState('');
  const [replanBusy, setReplanBusy] = useState(false);
  const [peakBusy, setPeakBusy] = useState(false);
  const [branchBusy, setBranchBusy] = useState(false);
  const [activeBranch, setActiveBranch] = useState<PlanBranchDiffRecord | null>(null);

  // 跨厂切换自动重置产线筛选，避免显示跨厂假空表
  useEffect(() => {
    setLineFilter('all');
  }, [factory]);

  const loadData = useCallback(async (signal?: AbortSignal) => {
    setLoading(true); setError(''); setPreviewError('');
    try {
      const [apsRes, prevOutcome] = await Promise.all([
        apiGet<MpsOverviewRes>('/aps/overview', { factory, horizon_days: 14 }, { signal }),
        apiGet<MpsPreviewRes>('/sop/mps/preview', { factory, horizon_weeks: 2 }, { signal })
          .then((res) => ({ ok: true as const, data: res }))
          .catch((err: unknown) => ({ ok: false as const, err })),
      ]);
      if (signal?.aborted) return;
      setData(apsRes);
      if (prevOutcome.ok) {
        setPreview(prevOutcome.data);
        setSelectedSkus(new Set(prevOutcome.data.items.filter((x) => Number(x.suggested_qty || 0) > 0).map((x) => x.sku_id)));
      } else {
        setPreview(null); setSelectedSkus(new Set());
        if (!isAbortError(prevOutcome.err)) setPreviewError(prevOutcome.err instanceof Error ? prevOutcome.err.message : '加载净需求建议补产失败');
      }
    } catch (e) {
      if (!signal?.aborted && !isAbortError(e)) setError(e instanceof Error ? e.message : '加载主生产计划失败');
    } finally {
      if (!signal?.aborted) setLoading(false);
    }
  }, [factory]);

  useEffect(() => { const ac = new AbortController(); void loadData(ac.signal); return () => ac.abort(); }, [loadData, refreshTick]);

  const plan = data?.active_plan;
  const freezeDays = Math.max(0, Number(data?.freeze_days ?? 3));
  const items = useMemo(() => plan?.items || [], [plan]);
  const previewItems = useMemo(() => preview?.items || [], [preview]);
  const lines = useMemo(() => {
    const raw = [...(plan?.line_summary || [])];
    return raw.sort((a, b) => {
      const na = parseInt(String(a.line_code || '').replace(/\D+/g, ''), 10) || 999;
      const nb = parseInt(String(b.line_code || '').replace(/\D+/g, ''), 10) || 999;
      return na !== nb ? na - nb : String(a.line_code).localeCompare(String(b.line_code));
    });
  }, [plan]);
  const isPeak = plan?.enterprise_constraints?.load_profile?.mode === 'peak_stress';

  const riskCountByLine = useMemo(() => {
    const map = new Map<string, number>();
    for (const it of items) {
      if (isRiskJob(it)) {
        map.set(it.line_code, (map.get(it.line_code) || 0) + 1);
      }
    }
    return map;
  }, [items]);

  const filteredItems = useMemo(() => {
    const q = search.trim().toLowerCase();
    return items.filter((it) => {
      if (lineFilter !== 'all' && it.line_code !== lineFilter) return false;
      const isRisk = isRiskJob(it);
      const isFrozen = Boolean(it.is_frozen) || it.zone === 'frozen';
      if (zoneFilter === 'frozen' && !isFrozen) return false;
      if (zoneFilter === 'flex' && isFrozen) return false;
      if (zoneFilter === 'risk' && !isRisk) return false;
      if (q && !`${it.mo_id} ${it.sku_id} ${it.sku_name} ${it.line_code}`.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [items, lineFilter, zoneFilter, search]);

  const filteredPreview = useMemo(() => {
    const q = search.trim().toLowerCase();
    return previewItems.filter((it) => {
      if (lineFilter !== 'all' && it.line_code !== lineFilter) return false;
      if (q && !`${it.sku_id} ${it.sku_name} ${it.category} ${it.line_code}`.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [previewItems, lineFilter, search]);

  const totalQty = useMemo(() => items.reduce((acc, it) => acc + Number(it.plan_qty || 0), 0), [items]);
  const riskJobs = useMemo(() => items.filter(isRiskJob), [items]);
  const qmsBlockedCount = useMemo(() => items.filter(isQmsHeld).length, [items]);
  const riskSalesWan = useMemo(
    () =>
      riskJobs.reduce((acc, it) => {
        const rev = Number(it.revenue_yuan || 0) || Number(it.plan_qty || 0) * Number(it.unit_price || 68);
        return acc + rev;
      }, 0) / 10000,
    [riskJobs],
  );
  const bottleneck = useMemo(() => {
    if (data?.bottleneck_line) return data.bottleneck_line;
    if (!lines.length) return null;
    return [...lines].sort((a, b) => {
      const ra = riskCountByLine.get(a.line_code) ?? Number(a.risk_jobs ?? 0);
      const rb = riskCountByLine.get(b.line_code) ?? Number(b.risk_jobs ?? 0);
      if (rb !== ra) return rb - ra;
      return Number(b.load_pct || 0) - Number(a.load_pct || 0);
    })[0];
  }, [data?.bottleneck_line, lines, riskCountByLine]);

  async function handleReplan() {
    setReplanBusy(true);
    try {
      await apiPost('/aps/recompute', { factory, horizon_days: 14, mode: 'keep_locked' });
      pushToast('ok', '主生产计划（MPS）已按最新供需与产能重算完成');
      refreshAll();
      await loadData();
    } catch (e) {
      pushToast('err', `重算失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setReplanBusy(false);
    }
  }

  async function handleTogglePeak() {
    setPeakBusy(true);
    const bLoad = plan?.load_pct ?? null; const bOtd = plan?.otd_pct ?? null;
    try {
      const res = await apiPost<{ active_plan?: { load_pct?: number; otd_pct?: number } }>('/aps/load-profile/toggle', { enable: !isPeak });
      const aLoad = res?.active_plan?.load_pct; const aOtd = res?.active_plan?.otd_pct;
      const dTxt = bLoad != null && aLoad != null ? `（均载 ${fmtNum(bLoad, 1)}%→${fmtNum(aLoad, 1)}%${bOtd != null && aOtd != null ? ` · OTD ${fmtNum(bOtd, 1)}%→${fmtNum(aOtd, 1)}%` : ''}）` : '';
      pushToast('ok', `${!isPeak ? '已切至旺季满载压测模式' : '已无损还原常规基线负荷'}${dTxt}`);
      refreshAll(); await loadData();
    } catch (e) { pushToast('err', `切换负荷失败：${e instanceof Error ? e.message : String(e)}`); } finally { setPeakBusy(false); }
  }

  async function handleOpenCapacityBranch() {
    setBranchBusy(true);
    try {
      const res = await apiPost<{ branch?: PlanBranchDiffRecord } & Partial<PlanBranchDiffRecord>>('/plan-branches/compute', {
        kind: 'forecast_adjust', title: `MPS 产能/缺口分支试算（${factory === 'all' ? '全集团' : factory} · 瓶颈 ${bottleneck?.line_code || '均衡'}）`,
        payload: { factory, delta_pct: 0, bottleneck_line: bottleneck?.line_code || '' }, precision: 'fast', owner_role: currentUser.role || '计划员', actor: currentUser.display_name,
      });
      const br = res?.branch ?? (res?.branch_id ? (res as PlanBranchDiffRecord) : null);
      if (br) { setActiveBranch(br); pushToast('ok', `已生成产能/缺口试算分支 ${br.branch_id}（主分支未改动）`); } else { pushToast('err', '分支试算未返回有效分支数据'); }
    } catch (e) { pushToast('err', `生成分支失败：${e instanceof Error ? e.message : String(e)}`); } finally { setBranchBusy(false); }
  }

  async function handleCommitSuggestions() {
    const skus = Array.from(selectedSkus);
    if (!skus.length) {
      pushToast('warn', '请先勾选至少一条需要下发的 MPS 建议补产工单');
      return;
    }
    setCommitBusy(true);
    try {
      const res = await apiPost<{
        created_count: number;
        total_qty: number;
        aps_after?: { otd_pct: number; load_pct: number };
      }>('/sop/mps/commit', {
        selected_skus: skus,
        version: preview?.version,
        factory,
        horizon_weeks: 2,
        actor: currentUser.display_name,
      });
      const otd = res?.aps_after?.otd_pct;
      const load = res?.aps_after?.load_pct;
      pushToast(
        'ok',
        `已下发 ${res.created_count} 张建议工单（合计 ${fmtNum(res.total_qty)} ${_uom}）至 APS`
        + (otd != null && load != null ? ` · 新准时率 ${fmtNum(otd, 1)}% / 均载 ${fmtNum(load, 1)}%` : ''),
      );
      setRightTab('orders');
      refreshAll();
      await loadData();
    } catch (e) {
      pushToast('err', `下发建议工单失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setCommitBusy(false);
    }
  }

  function handleExportCsv() {
    const stamp = new Date().toISOString().slice(0, 10);
    if (rightTab === 'suggestions') {
      const rows: (string | number)[][] = [
        ['SKU编码', '商品名称', '品类', '产线', '需求来源', `预测需求(${_uom})`, `实单量(${_uom})`, `现有库存(${_uom})`, `在途(${_uom})`, `安全库存(${_uom})`, `已有工单(${_uom})`, `净缺口(${_uom})`, `建议补产(${_uom})`, '预估工时(h)', '交期', '齐套状态', '效期封顶'],
        ...filteredPreview.map((it) => [
          it.sku_id, it.sku_name, it.category, it.line_code, it.consumption_source,
          Math.round(it.forecast_qty), Math.round(it.actual_order_qty), Math.round(it.on_hand),
          Math.round(it.in_transit), Math.round(it.safety_stock), Math.round(it.existing_mo_qty),
          Math.round(it.net_gap), Math.round(it.suggested_qty), it.est_hours, it.due_date,
          it.kitting_status, it.fefo_capped ? '是' : '否',
        ]),
      ];
      downloadCsv(rows, `MPS净需求建议工单-${stamp}.csv`);
      pushToast('ok', `已导出 ${filteredPreview.length} 条 MPS 净需求建议工单`);
      return;
    }
    const rows: (string | number)[][] = [
      ['工单号', '冻结区', 'SKU编码', '商品名称', '产线', `计划量(${_uom})`, '单价(元)', '货值(元)', '开始日', '交期', '齐套状态', 'QMS隔离量', '效期预警', '状态'],
      ...filteredItems.map((it) => {
        const isFrozen = Boolean(it.is_frozen) || it.zone === 'frozen';
        const qmsHeld = isQmsHeld(it);
        const effStatus = qmsHeld && it.status === '已排产'
          ? '质检隔离待放行'
          : (it.status === '排不下' ? '产能溢出' : it.on_time === false ? '预计延期' : (it.status || '正常'));
        return [
          it.mo_id, isFrozen ? '冻结' : '弹性', it.sku_id, it.sku_name, it.line_code,
          Math.round(it.plan_qty), it.unit_price ?? '', Math.round(Number(it.revenue_yuan || 0)),
          String(it.start_date || ''), String(it.due_date || ''), it.kitting_status || '待校验',
          Math.round(Number(it.qms_quarantined_qty || 0)), it.overproduction_expiry_risk ? '是' : '否', effStatus,
        ];
      }),
    ];
    downloadCsv(rows, `MPS主生产计划工单-${stamp}.csv`);
    pushToast('ok', `已导出 ${filteredItems.length} 条 MPS 主生产计划工单`);
  }

  function toggleAllSuggestions() {
    const selectable = filteredPreview.filter((x) => Number(x.suggested_qty || 0) > 0).map((x) => x.sku_id);
    const allSelected = selectable.length > 0 && selectable.every((id) => selectedSkus.has(id));
    setSelectedSkus((prev) => {
      const next = new Set(prev);
      if (allSelected) {
        selectable.forEach((id) => next.delete(id));
      } else {
        selectable.forEach((id) => next.add(id));
      }
      return next;
    });
  }

  if (error) return <div className="banner banner-err">主生产计划加载失败：{error}</div>;
  if (loading && !data) return <AsyncState loading={true} skeletonRows={6} minHeight={260}>{null}</AsyncState>;

  const selectableCount = filteredPreview.filter((x) => Number(x.suggested_qty || 0) > 0).length;
  const allShownSelected = selectableCount > 0 && filteredPreview.filter((x) => Number(x.suggested_qty || 0) > 0).every((x) => selectedSkus.has(x.sku_id));

  const hasLegacyMpsData = Boolean(plan && (Number(plan.total_jobs || 0) > 0 || lines.length > 0 || filteredItems.length > 0));

  return (
    <div className={`v136-page${hasLegacyMpsData ? '' : ' v2u-legacy-empty'}`} data-page-id="mps">
      <div className="v136-toolbar">
        <div className="v136-toolbar-left">
          <span className="v136-page-badge">MPS 主生产计划 · 14天滚动窗口</span>
          <span className="v136-toolbar-sub">
            {freezeDays > 0
              ? `冻结区 D1–D${freezeDays} 稳态锁单 · 弹性区 D${freezeDays + 1}–D14 滚动优化`
              : '当前无冻结锁单（D1–D14 全窗口弹性优化）'}
          </span>
        </div>
        <div className="v136-toolbar-right">
          <PlanVersionBar domain="mps" onChanged={() => void loadData()} />
          <button type="button" className="btn btn-sm" onClick={() => void handleOpenCapacityBranch()} disabled={branchBusy}>
            {branchBusy ? '试算中…' : '分支试算产能/缺口'}
          </button>
          <button type="button" className="btn btn-sm" onClick={() => void handleReplan()} disabled={replanBusy}>
            {replanBusy ? '重算中…' : '↻ 刷新 MPS 计划'}
          </button>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => void handleTogglePeak()}
            disabled={peakBusy}
            style={isPeak ? { background: '#fef2f2', color: '#b91c1c', borderColor: '#fca5a5' } : undefined}
          >
            {isPeak ? '🔥 旺季满载中（还原）' : '🔥 旺季满载压测'}
          </button>
          <button type="button" className="btn btn-sm" onClick={handleExportCsv}>导出 CSV</button>
          <button type="button" className="btn btn-sm btn-primary" onClick={() => navigate('/aps')}>
            进入高级排程甘特图 →
          </button>
        </div>
      </div>

      <V2PlanWorkflowPanel compact showKpiCards />
      <ScheduleReadinessBanner factory={factory} />
      {isPeak && (
        <div className="banner banner-warn" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12 }}>
          <span>
            <strong>🔥 当前处于旺季满载压测模式</strong> · 全站排程负荷已抬升至压测态，请勿误将压测数据作为日常排产基线。
          </span>
          <button type="button" className="btn btn-xs btn-soft" disabled={peakBusy} onClick={() => void handleTogglePeak()}>
            还原常规基线
          </button>
        </div>
      )}

      <section className="v136-kpi-grid-4">
        <div className="v136-kpi-card">
          <div className="v136-kpi-label">14 天计划总工单 / 总{_uom}数</div>
          <div className="v136-kpi-val tnum">{fmtNum(plan?.total_jobs)} 单 · {fmtNum(totalQty)} {_uom}</div>
          <div className="v136-kpi-sub">覆盖 {lines.length} 条主产线可执行计划{preview ? ` · 待下发建议 ${preview.total_suggested_orders} 条` : ''}</div>
        </div>
        <div className="v136-kpi-card">
          <div className="v136-kpi-label">14 天承诺交期准时率</div>
          <div className="v136-kpi-val tnum" style={{ color: (plan?.otd_pct ?? 0) >= 92 ? '#15803d' : '#b45309' }}>
            <TraceNumber traceRef="otd_14d:all:main" title="点击查看 14 天准时交付率白盒公式">
              {fmtNum(plan?.otd_pct, 1)}%
            </TraceNumber>
          </div>
          <div className="v136-kpi-sub">目标 ≥ 96.0% · 延期 {plan?.late_jobs ?? 0} 单 / 溢出 {plan?.overflow_jobs ?? 0} 单 / 缺料 {plan?.shortage_jobs ?? 0} 单</div>
        </div>
        <div className="v136-kpi-card">
          <div className="v136-kpi-label">全厂均载 / 瓶颈产线负荷</div>
          <div className="v136-kpi-val tnum" style={{ color: (bottleneck?.load_pct ?? 0) >= 85 ? '#dc2626' : '#0f172a' }}>
            {fmtNum(plan?.load_pct, 1)}% /{' '}
            <TraceNumber traceRef={`capacity_bottleneck:${bottleneck?.line_code || 'top'}:main`} title="点击查看瓶颈产线负荷与工时公式">
              {fmtNum(bottleneck?.load_pct, 1)}%
            </TraceNumber>
          </div>
          <div className="v136-kpi-sub">最高风险瓶颈：{bottleneck ? (bottleneck.line_name?.startsWith(bottleneck.line_code) ? bottleneck.line_name : `${bottleneck.line_code} ${bottleneck.line_name}`) : '均衡'}</div>
        </div>
        <div className="v136-kpi-card">
          <div className="v136-kpi-label">交付风险工单 / 涉险销售金额</div>
          <div className="v136-kpi-val tnum" style={{ color: riskJobs.length > 0 ? '#dc2626' : '#15803d' }}>
            <TraceNumber traceRef="kitting:all:main" title="点击查看真实齐套与 QMS 隔离计算链">
              {riskJobs.length} 笔
            </TraceNumber>
            {' '}· ¥{fmtNum(riskSalesWan, 1)} 万
          </div>
          <div className="v136-kpi-sub">
            按真实 SKU 单价核算 · 含 QMS 隔离 {qmsBlockedCount} 单 / 缺料及部分齐套 / 延期溢出
          </div>
        </div>
      </section>

      <section className="v136-split-grid" style={{ gridTemplateColumns: '34% 1fr' }}>
        <div className="v136-card">
          <div className="v136-card-head">
            <h3>粗能力产能负荷校验 (<TermTip term="RCCP" label="RCCP" />)</h3>
            <span className="v136-pill">{lines.length} 条产线</span>
          </div>
          <div className="v136-card-scroll">
            <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
              {lines.map((ln) => {
                const pct = Math.min(130, Number(ln.load_pct || 0));
                const tone = pct >= 90 ? '#ef4444' : pct >= 75 ? '#f59e0b' : '#2563eb';
                const selected = lineFilter === ln.line_code;
                const lineRiskCount = riskCountByLine.get(ln.line_code)
                  ?? (Number(ln.overflow_count || 0) + Number(ln.shortage_count || 0) + Number(ln.late_jobs || 0));
                return (
                  <button
                    key={ln.line_code}
                    type="button"
                    onClick={() => setLineFilter(selected ? 'all' : ln.line_code)}
                    style={{
                      textAlign: 'left',
                      padding: '8px 10px',
                      borderRadius: 8,
                      border: selected ? '1.5px solid #2563eb' : '1px solid #e5e7eb',
                      background: selected ? '#eff6ff' : '#ffffff',
                      cursor: 'pointer',
                    }}
                  >
                    <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 5 }}>
                      <strong style={{ fontSize: 12.5, color: '#0f172a' }}>{ln.line_name.startsWith(ln.line_code) ? ln.line_name : `${ln.line_code} · ${ln.line_name}`}</strong>
                      <span className="tnum" style={{ fontSize: 12.5, fontWeight: 700, color: tone }}>{fmtNum(ln.load_pct, 1)}%</span>
                    </div>
                    <div style={{ height: 6, background: '#f1f5f9', borderRadius: 99, overflow: 'hidden', marginBottom: 5 }}>
                      <div style={{ width: `${Math.min(100, pct)}%`, height: '100%', background: tone, borderRadius: 99 }} />
                    </div>
                    <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11, color: '#64748b' }}>
                      <span className="tnum">已排 {fmtNum(ln.scheduled_hours, 1)}h / 可用 {fmtNum(ln.available_hours, 1)}h</span>
                      <span className="tnum">
                        {ln.job_count ?? ln.jobs ?? 0} 单
                        {lineRiskCount > 0 && <strong style={{ color: '#dc2626', marginLeft: 4 }}>· 风险 {lineRiskCount} 单</strong>}
                      </span>
                    </div>
                  </button>
                );
              })}
            </div>
          </div>
        </div>

        <div className="v136-card">
          <div className="v136-card-head" style={{ flexWrap: 'wrap', gap: 8 }}>
            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <div className="seg-group" role="tablist" aria-label="MPS 工作区视角">
                <button
                  type="button"
                  className={`seg-btn ${rightTab === 'orders' ? 'active' : ''}`}
                  onClick={() => setRightTab('orders')}
                >
                  可执行工单明细 ({filteredItems.length})
                </button>
                <button
                  type="button"
                  className={`seg-btn ${rightTab === 'suggestions' ? 'active' : ''}`}
                  data-mps-tab="suggestions"
                  onClick={() => setRightTab('suggestions')}
                >
                  {previewError ? '净需求建议补产 (加载失败)' : `净需求建议补产 (${filteredPreview.length})`}
                </button>
              </div>
              {lineFilter !== 'all' && (
                <button
                  type="button"
                  className="pill pill-info"
                  style={{ cursor: 'pointer', border: 'none' }}
                  onClick={() => setLineFilter('all')}
                  title="点击清除产线筛选"
                >
                  产线: {lineFilter} ×
                </button>
              )}
            </div>
            <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
              {rightTab === 'orders' && (
                <div className="seg-group">
                  {(['all', 'frozen', 'flex', 'risk'] as const).map((z) => (
                    <button key={z} type="button" className={`seg-btn ${zoneFilter === z ? 'active' : ''}`} onClick={() => setZoneFilter(z)}>
                      {z === 'all' ? '全部' : z === 'frozen' ? '冻结区' : z === 'flex' ? '弹性区' : `风险(${riskJobs.length})`}
                    </button>
                  ))}
                </div>
              )}
              <input
                type="text"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder={rightTab === 'orders' ? '搜工单 / SKU / 产线…' : '搜 SKU / 品类 / 产线…'}
                style={{ height: 26, padding: '0 8px', fontSize: 12, borderRadius: 6, border: '1px solid #d1d5db', width: 155 }}
              />
            </div>
          </div>

          {rightTab === 'suggestions' ? (
            <>
              <div
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  gap: 10,
                  flexWrap: 'wrap',
                  padding: '8px 12px',
                  background: '#f8fafc',
                  borderBottom: '1px solid #e2e8f0',
                  fontSize: 12,
                }}
              >
                <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', color: '#334155' }} className="tnum">
                  <span>建议补产 <strong>{preview?.total_suggested_orders ?? filteredPreview.length}</strong> 条</span>
                  <span>合计 <strong>{fmtNum(preview?.total_suggested_qty ?? 0)}</strong> {_uom}</span>
                  <span>预估工时 <strong>{fmtNum(preview?.total_est_hours ?? 0, 1)}h</strong></span>
                  <span style={{ color: '#047857' }}>齐套可排 {preview?.kitting_ready_count ?? 0}</span>
                  {(preview?.shortage_count ?? 0) > 0 && (
                    <span style={{ color: '#dc2626' }}>缺料提示 {preview?.shortage_count}</span>
                  )}
                </div>
                <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                  <button type="button" className="btn btn-xs btn-soft" onClick={toggleAllSuggestions}>
                    {allShownSelected ? '清空勾选' : '全选建议单'}
                  </button>
                  <button
                    type="button"
                    className="btn btn-xs btn-primary"
                    disabled={commitBusy || selectedSkus.size === 0}
                    onClick={() => void handleCommitSuggestions()}
                  >
                    {commitBusy ? '下发中…' : `下发选中建议单到 APS (${selectedSkus.size})`}
                  </button>
                </div>
              </div>
              <div className="v136-card-scroll">
                <table className="v136-table">
                  <thead>
                    <tr>
                      <th style={{ width: 32 }} />
                      <th>商品 / 品类</th>
                      <th>产线</th>
                      <th className="num">预测 / 实单冲减</th>
                      <th className="num">现货 / 在途 / 已有单</th>
                      <th className="num">净缺口 / 建议补产</th>
                      <th>齐套与效期</th>
                    </tr>
                  </thead>
                  <tbody>
                    {filteredPreview.map((it) => {
                      const checked = selectedSkus.has(it.sku_id);
                      const isShort = String(it.kitting_status || '').includes('缺');
                      return (
                        <tr key={it.sku_id}>
                          <td>
                            <input
                              type="checkbox"
                              checked={checked}
                              disabled={Number(it.suggested_qty || 0) <= 0}
                              onChange={(e) => {
                                const on = e.target.checked;
                                setSelectedSkus((prev) => {
                                  const next = new Set(prev);
                                  if (on) next.add(it.sku_id);
                                  else next.delete(it.sku_id);
                                  return next;
                                });
                              }}
                              aria-label={`选择 ${it.sku_id}`}
                            />
                          </td>
                          <td>
                            <div style={{ fontWeight: 500, color: '#0f172a' }}>{it.sku_name}</div>
                            <div style={{ fontSize: 11, color: '#64748b' }}>{it.sku_id} · {it.category} · 交期 {it.due_date.slice(5)}</div>
                          </td>
                          <td>
                        <span className="v136-pill">{it.line_code}</span>
                        {it.fulfillment_mode && it.fulfillment_mode !== 'MTS' && <span className="pill pill-info" style={{ marginLeft: 4, fontSize: 10 }}>{it.fulfillment_mode}</span>}
                        {it.is_decoupling_point && <span className="pill pill-ok" style={{ marginLeft: 4, fontSize: 10 }}>解耦点</span>}
                      </td>
                          <td className="num tnum" style={{ fontSize: 11.5 }}>
                            <div>{fmtNum(it.forecast_qty)} / {fmtNum(it.actual_order_qty)}</div>
                            <div style={{ fontSize: 10.5, color: '#64748b' }}>
                              取{it.consumption_source === 'actual' ? '实单' : '预测'} {fmtNum(it.gross_requirement_qty)}
                            </div>
                          </td>
                          <td className="num tnum" style={{ fontSize: 11.5 }}>
                            <div>{fmtNum(it.on_hand)} / {fmtNum(it.in_transit)} / {fmtNum(it.existing_mo_qty)}</div>
                            <div style={{ fontSize: 10.5, color: '#64748b' }}>安全线 {fmtNum(it.safety_stock)}</div>
                          </td>
                          <td className="num tnum">
                            <div style={{ fontWeight: 700, color: '#1d4ed8' }}>+{fmtNum(it.suggested_qty)} {_uom}</div>
                            <div style={{ fontSize: 10.5, color: '#64748b' }}>缺口 {fmtNum(it.net_gap)} · {fmtNum(it.est_hours, 1)}h</div>
                          </td>
                          <td style={{ fontSize: 11.5 }}>
                            <span className={`v136-status ${isShort ? 'is-risk' : 'is-ok'}`}>{it.kitting_status}</span>
                            {it.fefo_capped && (
                              <div className="pill pill-warn" style={{ fontSize: 10, marginTop: 3, display: 'inline-block' }}>
                                {(platformCaps?.capabilities?.cap_lot_lifecycle ?? true) ? `保质期封顶 (${it.shelf_life_days}天)` : `库龄上限 (${it.shelf_life_days}天)`}
                              </div>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                    {previewError && (<tr><td colSpan={7} style={{ textAlign: 'center', color: '#dc2626', padding: 20 }}><span>净需求建议加载失败：{previewError} </span><button type="button" className="btn btn-xs btn-primary" onClick={() => void loadData()}>重试加载</button></td></tr>)}
                    {!previewError && filteredPreview.length === 0 && (<tr><td colSpan={7} style={{ textAlign: 'center', color: '#64748b', padding: 20 }}>当前筛选条件下无待下发 MPS 建议补产工单</td></tr>)}
                  </tbody>
                </table>
              </div>
            </>
          ) : (
            <div className="v136-card-scroll">
              <table className="v136-table">
                <thead>
                  <tr>
                    <th>工单号 / 分区</th>
                    <th>商品 / SKU</th>
                    <th>产线</th>
                    <th className="num">计划量({_uom})</th>
                    <th>排程窗 → 交期</th>
                    <th>齐套 / <TermTip term="WIP" label="WIP" /></th>
                    <th>状态</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {filteredItems.map((it) => {
                    const isFrozen = Boolean(it.is_frozen) || it.zone === 'frozen';
                    const qmsHeld = isQmsHeld(it);
                    const isRisk = isRiskJob(it);
                    const effStatus = qmsHeld && it.status === '已排产'
                      ? '质检隔离待放行'
                      : it.status === '排不下'
                        ? '产能溢出'
                        : it.on_time === false
                          ? '预计延期'
                          : (it.status || '正常');
                    return (
                      <tr key={it.mo_id}>
                        <td className="tnum" style={{ fontWeight: 600 }}>
                          <TraceNumber traceRef={`wo_schedule:${it.mo_id}:main`} title="点击查看 6 大排程约束命中链">
                            <span>{it.mo_id}</span>
                          </TraceNumber>
                          <div style={{ marginTop: 2 }}>
                            <span
                              className={`pill ${isFrozen ? 'pill-info' : 'pill-neutral'}`}
                              style={{ fontSize: 10, padding: '0 5px' }}
                            >
                              {isFrozen ? '🔒 冻结' : '弹性'}
                            </span>
                          </div>
                        </td>
                        <td>
                          <div style={{ fontWeight: 500, color: '#0f172a' }}>{it.sku_name}</div>
                          <div style={{ fontSize: 11, color: '#64748b' }}>
                            {it.sku_id}
                            {it.unit_price ? ` · ¥${fmtNum(it.unit_price, 2)}` : ''}
                          </div>
                        </td>
                        <td>
                        <span className="v136-pill">{it.line_code}</span>
                        {it.fulfillment_mode && it.fulfillment_mode !== 'MTS' && <span className="pill pill-info" style={{ marginLeft: 4, fontSize: 10 }}>{it.fulfillment_mode}</span>}
                        {it.is_decoupling_point && <span className="pill pill-ok" style={{ marginLeft: 4, fontSize: 10 }}>解耦点</span>}
                      </td>
                        <td className="num tnum">{fmtNum(it.plan_qty)}</td>
                        <td className="tnum" style={{ fontSize: 11.5 }}>{String(it.start_date || '').slice(5)} → {String(it.due_date || '').slice(5)}</td>
                        <td style={{ fontSize: 11.5 }}>
                          <div>
                            <span>{it.kitting_status || '待校验'}</span>
                            {Number(it.wip_pct || 0) > 0 && (
                              <span style={{ marginLeft: 4, color: '#15803d', fontWeight: 600 }}>WIP {fmtNum(it.wip_pct, 0)}%</span>
                            )}
                          </div>
                          {qmsHeld && (
                            <span
                              className="pill pill-risk"
                              style={{ fontSize: 10, padding: '0 5px', marginTop: 2, display: 'inline-block' }}
                              title={it.qms_quarantined_item || '受 QMS 质量隔离影响'}
                            >
                              QMS 隔离 {fmtNum(it.qms_quarantined_qty)}
                            </span>
                          )}
                          {it.overproduction_expiry_risk && (
                            <span
                              className="pill pill-warn"
                              style={{ fontSize: 10, padding: '0 5px', marginTop: 2, marginLeft: qmsHeld ? 4 : 0, display: 'inline-block' }}
                            >
                              效期预警
                            </span>
                          )}
                        </td>
                        <td>
                          <span className={`v136-status ${isRisk ? 'is-risk' : 'is-ok'}`}>{effStatus}</span>
                        </td>
                        <td>
                          <button
                            type="button"
                            className="btn btn-xs btn-ghost"
                            onClick={() => navigate(`/aps?mo=${encodeURIComponent(it.mo_id)}&line=${encodeURIComponent(it.line_code)}`)}
                          >
                            去排程
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                  {filteredItems.length === 0 && (
                    <tr>
                      <td colSpan={8} style={{ textAlign: 'center', color: '#64748b', padding: 20 }}>当前筛选条件下无匹配工单</td>
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </section>

      <PlanBranchDiffModal
        open={Boolean(activeBranch)}
        branch={activeBranch}
        onClose={() => setActiveBranch(null)}
        onBranchChange={(next) => setActiveBranch(next)}
        onMerged={() => {
          setActiveBranch(null);
          refreshAll();
          void loadData();
        }}
      />
    </div>
  );
}
