import AllocationPanel from '../components/AllocationPanel';
import { isAbortError } from '../api/client';
import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import {
  Area, Brush, CartesianGrid, ComposedChart, Line, ReferenceArea, ReferenceDot, ReferenceLine, ResponsiveContainer, Tooltip, XAxis, YAxis,
} from 'recharts';
import { apiGet, apiPost, apiPut, fmtNum } from '../api/client';
import { computeDualLayerAxisLayout, formatCalendarTickLabel, shouldShowBrush, validateDateRange } from '../utils/timeSeries';
import { TermTip } from '../components/TermTip';
import InventoryWorkbench from '../components/InventoryWorkbench';
import TraceNumber from '../components/TraceNumber';
import PlanBranchDiffModal, { type PlanBranchDiffRecord } from '../components/PlanBranchDiffModal';
import { useAppContext, useUnitConfig } from '../store/AppContext';
import { downloadCsv } from '../utils/csv';
import type {
  ExpiryBoardData,
  InventoryAlert,
  InventoryHealthResponse,
  MaterialItemV3,
  MaterialsV3Response,
  MetricUnit,
  SeverityFilter,
  SopBalanceOverview,
  ViewTab,
} from '../components/sop/sopTypes';
import { ProjectionTooltip, SEVERITY_LABEL, SEVERITY_PILL } from '../components/sop/sopHelpers';
import { SopChannelTierDrawer, SopWarehouseCards } from '../components/sop/SopWarehouseCards';

export default function SopPage() {
  const { baseUom: _uom, rateUom: _rateUom } = useUnitConfig();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const {
    version, factory, refreshTick, refreshAll, currentUser, pushToast,
    simState, openGlobalSim, runGlobalSimEvent, updateSimStrategies, platformCaps,
  } = useAppContext();
  const activePackLabel = platformCaps?.active_pack?.name || '食品饮料快消';

  const [view, setView] = useState<ViewTab>('balance');
  const [unit, setUnit] = useState<MetricUnit>('qty');
  const [whFilter, setWhFilter] = useState<string>('all');
  const [catFilter, setCatFilter] = useState<string>('all');
  const [sevFilter, setSevFilter] = useState<SeverityFilter>('all');
  const [channelTierDrawerOpen, setChannelTierDrawerOpen] = useState(false);
  const [productSubView, setProductSubView] = useState<'alerts' | 'expiry' | 'ledger' | 'allocation'>('alerts');
  const [balanceData, setBalanceData] = useState<SopBalanceOverview | null>(null);
  const [expiryBoard, setExpiryBoard] = useState<ExpiryBoardData | null>(null);

  useEffect(() => {
    let alive = true;
    apiGet<typeof expiryBoard>(`/sop/expiry-clearance?factory=${encodeURIComponent(factory || 'all')}`)
      .then((res) => { if (alive) setExpiryBoard(res); })
      .catch(() => { if (alive) setExpiryBoard(null); });
    return () => { alive = false; };
  }, [factory, refreshTick]);

  const handleExportExpiryCsv = () => {
    const items = expiryBoard?.items || [];
    if (!items.length) {
      pushToast('warn', '当前筛选条件下暂无可导出的临期清货明细');
      return;
    }
    const stamp = new Date().toISOString().slice(0, 10);
    const rows = [
      ['SKU编码', '商品名称', '品类', '主销售渠道', '渠道效期红线', '总保质期(天)', '剩余保质期(天)', '剩余占比(%)', `有效可用(${_uom})`, `临期拦截(${_uom})`, '状态', '建议止损清货渠道', '清仓现金回笼(元)', '较报废少亏(元)'],
      ...items.map((r) => [
        r.sku_id, r.sku_name, r.category, r.main_channel, r.gate_desc,
        r.total_shelf_life_days, r.remaining_days, r.remaining_ratio_pct,
        r.effective_available_qty, r.at_risk_expiry_qty, r.status,
        r.clearance_channel || '正常渠道发货', r.clearance_recovery_yuan, r.net_saved_yuan,
      ]),
    ];
    downloadCsv(rows, `临期转特通清货清单-${stamp}.csv`);
    pushToast('ok', `已导出 ${items.length} 条临期转特通清货清单（可直接发销售部执行）`);
  };
  const [search, setSearch] = useState<string>('');
  const [matOnlyRisk, setMatOnlyRisk] = useState<boolean>(false);
  const [horizonWeeks, setHorizonWeeks] = useState<number>(8);
  const [startDate, setStartDate] = useState<string>('');
  const [endDate, setEndDate] = useState<string>('');

  const [health, setHealth] = useState<InventoryHealthResponse | null>(null);
  const [matData, setMatData] = useState<MaterialsV3Response | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [selectedAlertId, setSelectedAlertId] = useState<string>('');
  const [editingSsKey, setEditingSsKey] = useState<string>('');
  const [ssBranch, setSsBranch] = useState<PlanBranchDiffRecord | null>(null);
  const [editingSsVal, setEditingSsVal] = useState<string>('');
  const [savingSs, setSavingSs] = useState<boolean>(false);
  const [overridingMid, setOverridingMid] = useState<string>('');
  const [matOverrideTarget, setMatOverrideTarget] = useState<MaterialItemV3 | null>(null);
  const [matRelaxPct, setMatRelaxPct] = useState<number>(30);
  const [matEtaDate, setMatEtaDate] = useState<string>('');
  const [matOverrideReason, setMatOverrideReason] = useState<string>('');
  const [highlightAlert, setHighlightAlert] = useState<string>('');
  const [togglingMid, setTogglingMid] = useState<string>('');
  const [submittingSim, setSubmittingSim] = useState<boolean>(false);
  const [autoSchedBusy, setAutoSchedBusy] = useState<boolean>(false);
  const [autoSchedBanner, setAutoSchedBanner] = useState<string | null>(null);
  const [branchBusyKey, setBranchBusyKey] = useState<string>('');

  async function handleOpenBalanceBranch(week?: string, bottleneckLine?: string, netGap?: number) {
    const busyKey = week || 'balance-all';
    setBranchBusyKey(busyKey);
    try {
      const res = await apiPost<{ branch?: PlanBranchDiffRecord }>('/plan-branches/compute', {
        kind: 'forecast_adjust',
        title: week
          ? `产销缺口处置分支：${week}（${bottleneckLine || '瓶颈线'} 净缺口 ${Math.round(netGap || 0)} ${_uom}）`
          : '未来 8 周产销净缺口加班/外协分支试算',
        payload: {
          factory,
          delta_pct: 0,
          week: week || '',
          bottleneck_line: bottleneckLine || '',
          net_gap: netGap || 0,
        },
        precision: 'fast',
        owner_role: currentUser.role || '计划员',
        actor: currentUser.display_name,
      });
      if (res?.branch) {
        setSsBranch(res.branch);
        pushToast('ok', `已生成产销缺口处置分支 ${res.branch.branch_id}（主分支未改动，请对比方案成本后决策）`);
      }
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '生成产销缺口分支失败');
    } finally {
      setBranchBusyKey('');
    }
  }

  async function handleOpenExpiryBranch(alert: InventoryAlert) {
    setBranchBusyKey(`expiry-${alert.alert_id}`);
    try {
      const res = await apiPost<{ branches?: PlanBranchDiffRecord[] }>('/inventory-truth/near-expiry/scan', { factory });
      const list = res?.branches || [];
      const matched = list.find((b) => String(b.payload?.sku_id || '') === alert.sku_id || b.title.includes(alert.sku_name)) || list[0];
      if (matched) {
        setSsBranch(matched);
        pushToast('ok', `已生成临期去库处置分支 ${matched.branch_id}（主分支未改动）`);
        return;
      }
      pushToast('warn', '当前未扫描到需拦截的临期批次，可切换至「渠道效期红线与临期止损」清单核查');
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '生成临期去库分支失败');
    } finally {
      setBranchBusyKey('');
    }
  }

  async function handleOpenOverstockBranch(alert: InventoryAlert) {
    setBranchBusyKey(`overstock-${alert.alert_id}`);
    try {
      const curWh = alert.warehouse_levels.find((w) => w.warehouse_code === alert.warehouse_code);
      const targetSs = Math.max(0, Math.round((curWh?.safety_stock ?? 200) * 0.85));
      const res = await apiPost<{ branch?: PlanBranchDiffRecord }>('/plan-branches/compute', {
        kind: 'safety_stock_change',
        title: `控产降库分支：${alert.sku_name}@${alert.warehouse_name}（安全线 → ${targetSs} ${_uom}）`,
        payload: {
          sku_id: alert.sku_id,
          warehouse_code: alert.warehouse_code,
          safety_stock_qty: targetSs,
          factory,
          reason: '积压控产降库试算（下调安全线 15%）',
        },
        precision: 'fast',
        owner_role: currentUser.role || '计划员',
        actor: currentUser.display_name,
      });
      if (res?.branch) {
        setSsBranch(res.branch);
        pushToast('ok', `已生成控产降库分支 ${res.branch.branch_id}（主分支未改动）`);
      }
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '生成控产降库分支失败');
    } finally {
      setBranchBusyKey('');
    }
  }

  async function handleAutoScheduleShortage(targetSkuId?: string, targetWh?: string, topN = 5) {
    setAutoSchedBusy(true);
    setAutoSchedBanner(null);
    try {
      const res = await apiPost<{
        created_count: number;
        created_orders: { mo_id: string; sku_name: string; line_code: string; plan_qty: number; due_date: string }[];
        before_load_pct: number;
        after_load_pct: number;
        after_otd_pct: number;
      }>('/sop/shortage-auto-schedule', {
        sku_id: targetSkuId || undefined,
        warehouse_code: targetWh || undefined,
        top_n: topN,
        factory,
      });
      const mos = (res.created_orders || []).map((o) => `${o.mo_id}(${o.line_code}·${o.plan_qty}${_uom})`).join('、');
      setAutoSchedBanner(
        `✅ 已自动生成 ${res.created_count} 张补产工单并写入 APS 排程：${mos}｜全厂 14 天负荷 ${res.before_load_pct}% → ${res.after_load_pct}%（准时交付率 ${res.after_otd_pct}%）`,
      );
      refreshAll();
      void loadData();
    } catch (e) {
      setAutoSchedBanner(`❌ 补产排程失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setAutoSchedBusy(false);
    }
  }

  useEffect(() => {
    const tab = searchParams.get('tab');
    const skuParam = searchParams.get('sku');
    if (tab === 'material' || tab === 'materials') {
      setView('material');
    } else if (tab === 'expiry') {
      setView('product');
      setSevFilter('expiry');
    } else if (tab === 'product') {
      setView('product');
    }
    if (skuParam) {
      setView('product');
      setSearch(skuParam);
    }
    if (searchParams.get('onlyRisk') === '1') {
      setSevFilter('shortage');
      setMatOnlyRisk(true);
    }
    const sev = searchParams.get('severity');
    if (sev === 'expiry') setSevFilter('expiry');
    const alertParam = searchParams.get('alert') || '';
    setHighlightAlert(alertParam);
    if (tab === 'material' || alertParam === 'ALT-MAT') {
      setView('material');
      const matParam = searchParams.get('material');
      if (matParam) setSearch(matParam);
    }
  }, [searchParams]);

  const sopDateCheck = validateDateRange(startDate, endDate);
  const sopSpanDays = startDate && endDate && sopDateCheck.valid
    ? Math.max(0, Math.round((Date.parse(endDate) - Date.parse(startDate)) / 86400000))
    : 0;
  const sopTruncatedHint = Boolean(startDate && endDate && sopDateCheck.valid && sopSpanDays > 366);

  const loadData = useCallback(() => {
    if (!sopDateCheck.valid) {
      pushToast('err', sopDateCheck.error || '起止日期无效');
      return () => {};
    }
    const ctrl = new AbortController();
    setLoading(true);
    Promise.all([
      apiGet<InventoryHealthResponse>('/sop/health', {
        version: version || undefined,
        factory,
        warehouse: whFilter,
        category: catFilter,
        horizon_weeks: horizonWeeks,
        start_date: startDate || undefined,
        end_date: endDate || undefined,
      }, { signal: ctrl.signal }),
      apiGet<MaterialsV3Response>('/sop/materials-v3', {
        version: version || undefined,
        factory,
      }, { signal: ctrl.signal }),
      apiGet<SopBalanceOverview>('/cockpit/overview', {
        version: version || 'v1.0',
        factory: factory || 'all',
        category: catFilter || 'all',
        mode: 'adj',
        horizon_weeks: Math.max(8, Math.min(52, horizonWeeks + 4)),
      }, { signal: ctrl.signal }).catch(() => null),
    ])
      .then(([hRes, mRes, bRes]) => {
        if (ctrl.signal.aborted) return;
        setHealth(hRes);
        setMatData(mRes);
        if (bRes) setBalanceData(bRes);
      })
      .catch((e: unknown) => {
        if (isAbortError(e) || ctrl.signal.aborted) return;
        pushToast('err', `库存健康数据加载失败：${e instanceof Error ? e.message : '未知错误'}`);
      })
      .finally(() => {
        if (!ctrl.signal.aborted) setLoading(false);
      });
    return () => { ctrl.abort(); };
  }, [version, factory, whFilter, catFilter, horizonWeeks, startDate, endDate, sopDateCheck.valid, pushToast]);

  useEffect(() => {
    return loadData();
  }, [loadData, refreshTick]);

  const warehouses = useMemo(() => health?.warehouses ?? [], [health]);
  const policyUi = health?.policy_ui;
  const shelfLifeEnabled = policyUi?.enable_shelf_life_control ?? true;
  const isSingleWarehouse = warehouses.length === 1 || policyUi?.warehouse_mode === 'single';
  const channelAlerts = health?.channel_shelf_life_alerts ?? [];

  const filteredAlerts = useMemo(() => {
    const list = health?.alerts ?? [];
    const kw = search.trim().toLowerCase();
    return list.filter((a) => {
      if (sevFilter !== 'all' && a.severity !== sevFilter) return false;
      if (!kw) return true;
      return `${a.sku_name}${a.sku_id}${a.warehouse_name}${a.category}`.toLowerCase().includes(kw);
    });
  }, [health, sevFilter, search]);

  const selectedAlert = useMemo(() => {
    if (!filteredAlerts.length) return null;
    return filteredAlerts.find((a) => a.alert_id === selectedAlertId) ?? filteredAlerts[0];
  }, [filteredAlerts, selectedAlertId]);

  useEffect(() => {
    if (!selectedAlert) return;
    setSelectedAlertId(selectedAlert.alert_id);
    setEditingSsKey('');
  }, [selectedAlert?.alert_id, isSingleWarehouse]);

  // 异常详情聚焦异常识别与推演动作，安全库存与补货参数统一在下方成品库存台账中下钻维护。
  const planTransferQty = selectedAlert && selectedAlert.severity === 'shortage' && !isSingleWarehouse
    ? Math.max(0, Math.round(selectedAlert.transfer_plan.recommended_transfer_qty))
    : 0;
  const planProduceQty = selectedAlert && selectedAlert.severity === 'shortage'
    ? Math.max(0, Math.round(selectedAlert.transfer_plan.recommended_produce_qty))
    : 0;
  const planPromoDiscountPct = selectedAlert?.severity === 'expiry' ? 15 : 10;
  const donorFloorDays = selectedAlert?.transfer_plan.transfer_floor_days ?? 14;

  async function handleSaveSafetyStock(skuId: string, warehouseCode: string) {
    const qty = Number(editingSsVal);
    if (!Number.isFinite(qty) || qty < 0) {
      pushToast('err', `请输入大于等于 0 的有效安全库存（${_uom}）`);
      return;
    }
    setSavingSs(true);
    try {
      const res = await apiPut<{
        via_branch?: boolean;
        branch?: PlanBranchDiffRecord;
        old_safety_stock?: number;
        new_safety_stock?: number;
        health?: InventoryHealthResponse;
      }>('/sop/safety-stock', {
        sku_id: skuId,
        warehouse_code: warehouseCode,
        safety_stock_qty: qty,
        factory,
        actor: currentUser.display_name,
        reason: '库存健康页人工调整安全库存红线',
        via_branch: true,
      });
      if (res.branch) {
        setSsBranch(res.branch);
        setEditingSsKey('');
        pushToast('ok', `已生成安全库存调整分支 ${res.branch.branch_id}（主分支未改动，请查看影响账单后合并）`);
        return;
      }
      if (res.health) setHealth(res.health);
      setEditingSsKey('');
      refreshAll();
      pushToast('ok', `已将 ${skuId}@${warehouseCode} 安全库存从 ${fmtNum(res.old_safety_stock ?? 0, 0)} 调整为 ${fmtNum(res.new_safety_stock ?? qty, 0)} ${_uom}（支持撤销）`);
    } catch (e: unknown) {
      pushToast('err', `安全库存保存失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setSavingSs(false);
    }
  }

  async function handleSubmitMaterialOverride() {
    if (!matOverrideTarget) return;
    setOverridingMid(matOverrideTarget.material_id);
    try {
      const res = await apiPost<{ new_safety_stock: number; new_eta_date: string; materials: MaterialsV3Response }>('/sop/materials/safety-override', {
        material_id: matOverrideTarget.material_id,
        relax_safety_pct: matRelaxPct,
        new_eta_date: matEtaDate,
        factory,
        actor: currentUser.display_name,
        reason: matOverrideReason || `物控人工放宽 ${matOverrideTarget.material_name} 安全垫 ${matRelaxPct}%${matEtaDate ? ` · 催料 ETA 更新为 ${matEtaDate}` : ''}`,
      });
      if (res.materials) setMatData(res.materials);
      refreshAll();
      pushToast('ok', `已处置「${matOverrideTarget.material_name}」：安全垫放宽 ${matRelaxPct}% → 新安全线 ${fmtNum(res.new_safety_stock, 0)}${matOverrideTarget.unit}${matEtaDate ? `，催料 ETA ${res.new_eta_date || matEtaDate}` : ''}，齐套率与受阻工单已重算`);
      setMatOverrideTarget(null);
      setMatOverrideReason('');
    } catch (e: unknown) {
      pushToast('err', `原料处置失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOverridingMid('');
    }
  }

  // 推演场景测算（按规则推荐值测算，不在异常详情暴露手工调数控件）
  const liveCalc = useMemo(() => {
    if (!selectedAlert) return null;
    const tp = selectedAlert.transfer_plan;
    const effTransfer = isSingleWarehouse ? 0 : planTransferQty;
    const effProduce = planProduceQty;
    const trucks = effTransfer > 0 ? Math.ceil(effTransfer / Math.max(1, tp.cases_per_truck)) : 0;
    const freightWan = Number(((trucks * tp.freight_per_truck_yuan) / 10000).toFixed(2));
    const donorRemOh = Math.max(0, tp.from_on_hand - effTransfer);
    const donorRemDays = tp.from_daily_demand > 0 ? Number((donorRemOh / tp.from_daily_demand).toFixed(1)) : 0;
    const donorSafe = donorRemDays >= donorFloorDays;

    if (selectedAlert.severity === 'shortage') {
      const coveredQty = Math.min(selectedAlert.gap_qty, effTransfer + effProduce);
      const savedMarginWan = Number(((coveredQty * selectedAlert.unit_margin) / 10000).toFixed(2));
      const overtimeExtraWan = Number(((effProduce * selectedAlert.unit_cost * 0.06) / 10000).toFixed(2));
      const netGainWan = Number((savedMarginWan - freightWan - overtimeExtraWan).toFixed(2));
      const gapCleared = effTransfer + effProduce >= selectedAlert.gap_qty;
      return {
        trucks,
        freightWan,
        donorRemDays,
        donorSafe,
        savedMarginWan,
        overtimeExtraWan,
        netGainWan,
        gapCleared,
        coveredQty,
      };
    }

    // 临期或积压清仓算账（按推荐折让档）
    const clearQty = Math.round(selectedAlert.gap_qty * Math.min(0.95, 0.5 + planPromoDiscountPct * 0.025));
    const recoveredCashWan = Number(((clearQty * selectedAlert.unit_price * (1 - planPromoDiscountPct / 100)) / 10000).toFixed(2));
    const discountCostWan = Number(((clearQty * selectedAlert.unit_price * (planPromoDiscountPct / 100)) / 10000).toFixed(2));
    const avoidWriteoffWan = Number(((clearQty * selectedAlert.unit_cost * (selectedAlert.severity === 'expiry' ? 0.85 : 0.25)) / 10000).toFixed(2));
    const netGainWan = Number((avoidWriteoffWan - discountCostWan).toFixed(2));
    return {
      trucks: 0,
      freightWan: 0,
      donorRemDays,
      donorSafe: true,
      savedMarginWan: recoveredCashWan,
      overtimeExtraWan: discountCostWan,
      netGainWan,
      gapCleared: clearQty >= selectedAlert.gap_qty * 0.8,
      coveredQty: clearQty,
    };
  }, [selectedAlert, isSingleWarehouse, planTransferQty, planProduceQty, planPromoDiscountPct, donorFloorDays]);

  const liveProjection = useMemo(() => {
    if (!selectedAlert) return [];
    const base = selectedAlert.projection_8w;
    if (selectedAlert.severity !== 'shortage') {
      const clearBoost = planPromoDiscountPct * 12;
      return base.map((pt, idx) => ({
        ...pt,
        with_plan: Math.max(pt.safety_line * 0.8, Math.round(pt.no_action - (idx >= 1 ? clearBoost : 0))),
      }));
    }
    const tp = selectedAlert.transfer_plan;
    const effTransfer = isSingleWarehouse ? 0 : planTransferQty;
    const deltaTransfer = effTransfer - tp.recommended_transfer_qty;
    const deltaProduce = planProduceQty - tp.recommended_produce_qty;
    const w1ProdShare = effTransfer === 0 ? 0.65 : 0;
    const w2ProdShare = effTransfer === 0 ? 0.35 : 1;
    return base.map((pt, idx) => ({
      ...pt,
      with_plan: Math.round(
        pt.with_plan
        + deltaTransfer
        + (idx === 0 ? deltaProduce * w1ProdShare : deltaProduce * (w1ProdShare + w2ProdShare)),
      ),
    }));
  }, [selectedAlert, isSingleWarehouse, planTransferQty, planProduceQty, planPromoDiscountPct]);

  const yAxisDomain = useMemo<[number, number]>(() => {
    if (!liveProjection.length) return [0, 1000];
    const safety = liveProjection[0]?.safety_line ?? 0;
    let minVal = 0;
    let maxVal = Math.max(safety * 1.25, 200);
    for (const pt of liveProjection) {
      minVal = Math.min(minVal, pt.no_action, pt.with_plan);
      maxVal = Math.max(maxVal, pt.no_action, pt.with_plan, pt.safety_line * 1.2);
    }
    const padLow = minVal < 0 ? Math.floor(minVal * 1.12 / 100) * 100 : 0;
    const padHigh = Math.ceil((maxVal * 1.1) / 100) * 100;
    return [padLow, Math.max(padHigh, 200)];
  }, [liveProjection]);

  const filteredMaterials = useMemo(() => {
    const list = matData?.materials ?? [];
    const kw = search.trim().toLowerCase();
    return list.filter((m) => {
      const effSt = m.truth_status || m.status;
      if (matOnlyRisk && effSt === '齐套充足') return false;
      if (!kw) return true;
      return `${m.material_name}${m.material_id}${m.supplier}${m.material_type}`.toLowerCase().includes(kw);
    });
  }, [matData, matOnlyRisk, search]);

  async function handleToggleAlternate(m: MaterialItemV3) {
    if (!m.alternate) return;
    const nextEnabled = !m.alternate.is_enabled;
    setTogglingMid(m.material_id);
    try {
      if (simState.active && simState.result && !simState.result.needs_clarification) {
        const res = await updateSimStrategies({ use_alternate_material: nextEnabled });
        if (res) {
          pushToast(
            'ok',
            `沙箱态：已${nextEnabled ? '启用' : '撤销'}替代料「${m.alternate.alt_material_name}」推演（齐套率 ${res.diff.new_kitting_pct ?? 92.9}%，未改动正式库）`,
          );
        }
        return;
      }
      const updated = await apiPost<MaterialsV3Response>(`/sop/alternates/${m.material_id}/toggle`, {
        enabled: nextEnabled,
        actor: currentUser.display_name,
      });
      setMatData(updated);
      pushToast(
        'ok',
        nextEnabled
          ? `已启用替代料「${m.alternate.alt_material_name}」，释放受阻工单 ${updated.kpis.released_wo_count} 笔，原料齐套率实时重算为 ${updated.kpis.kitting_rate_pct}%`
          : `已撤销替代料「${m.alternate.alt_material_name}」，受阻工单恢复为 ${updated.kpis.blocked_wo_count} 笔，齐套率 ${updated.kpis.kitting_rate_pct}%`,
      );
    } catch (e: unknown) {
      pushToast('err', `替代料切换失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setTogglingMid('');
    }
  }

  async function handleJoinGlobalSim() {
    if (!selectedAlert || !liveCalc) return;
    setSubmittingSim(true);
    try {
      if (simState.active && simState.result && !simState.result.needs_clarification && selectedAlert.severity === 'shortage') {
        const res = await updateSimStrategies({
          enable_transfer: !isSingleWarehouse && planTransferQty > 0,
          transfer_qty: !isSingleWarehouse ? planTransferQty : 0,
        });
        if (res) {
          pushToast('ok', `沙箱态已联动跨仓调拨 ${planTransferQty} ${selectedAlert.unit}（交付率 ${res.diff.new_otd}%，未改动正式库存）`);
        }
        return;
      }
      let scenarioText = '';
      if (selectedAlert.severity === 'shortage') {
        if (!isSingleWarehouse && planTransferQty > 0) {
          scenarioText = `${selectedAlert.sku_name} 从${selectedAlert.transfer_plan.from_warehouse_name}调拨 ${planTransferQty} ${selectedAlert.unit} 至 ${selectedAlert.warehouse_name}（${liveCalc.trucks}辆重卡，运费¥${liveCalc.freightWan}万），并紧急补产 ${planProduceQty} ${selectedAlert.unit}，3天后交货`;
        } else {
          scenarioText = `${selectedAlert.sku_name} 在${selectedAlert.warehouse_name}紧急补产 ${Math.max(planProduceQty, 300)} ${selectedAlert.unit}，3天后交货`;
        }
      } else {
        scenarioText = `${selectedAlert.sku_name} 在${selectedAlert.warehouse_name}启动 ${planPromoDiscountPct}% 折扣促销清仓，加速消化 ${liveCalc.coveredQty} ${selectedAlert.unit}`;
      }
      openGlobalSim();
      const res = await runGlobalSimEvent(scenarioText);
      if (res) {
        pushToast('ok', `已将「${selectedAlert.sku_name}」调拨/补产方案加入橙色全站平行推演态`);
      }
    } finally {
      setSubmittingSim(false);
    }
  }

  function handleExportCsv() {
    const stamp = new Date().toISOString().slice(0, 10);
    if (view === 'balance') {
      const fcRows = (balanceData?.balance_trend || []).filter((pt) => pt.phase === 'forecast');
      const invByWk = new Map((balanceData?.inventory_trend || []).map((x) => [x.week, x]));
      const rows: (string | number)[][] = [
        ['周次', `预测需求(${_uom})`, `有效产能(${_uom})`, `计划产出含备库(${_uom})`, `提前备库入(${_uom})`, `提前备库用(${_uom})`, `备库后净缺口(${_uom})`, `期末预计库存(${_uom})`, '全网可售天数', '平衡状态'],
        ...fcRows.map((pt) => {
          const pbIn = Math.round(Number(pt.prebuild_in_qty || 0));
          const pbUse = Math.round(Number(pt.prebuild_use_qty || 0));
          const netGap = Math.round(Number(pt.net_gap_after_prebuild ?? pt.gap ?? 0));
          const rawGap = Math.round(Number(pt.gap || 0));
          const invPt = invByWk.get(pt.week);
          const statusLabel = netGap > 0
            ? '净缺口需处置'
            : rawGap > 0 && pbUse > 0
              ? '提前备库已化解'
              : pbIn > 0
                ? '提前备库蓄水'
                : '产销平衡';
          return [
            pt.week,
            Math.round(pt.forecast_need),
            Math.round(pt.effective_capacity),
            Math.round(pt.planned_output_with_prebuild ?? pt.planned_output),
            pbIn,
            pbUse,
            Math.max(0, netGap),
            invPt ? Math.round(invPt.inventory) : '',
            invPt?.network_dos_days ?? '',
            statusLabel,
          ];
        }),
      ];
      downloadCsv(rows, `产销平衡总表-${stamp}.csv`);
      pushToast('ok', `已导出 ${fcRows.length} 周产销平衡总表`);
    } else if (view === 'product') {
      const rows: (string | number)[][] = [
        ['SKU编码', '商品名称', '品类', '现有库存', '在途库存', '安全库存', '可售天数', '最短保质期(天)', '总保质期(天)', '库存金额(万元)', '健康状态'],
        ...(health?.products ?? []).map((p) => [
          p.sku_id, p.sku_name, p.category, p.on_hand, p.in_transit, p.safety_stock,
          p.dos_days, p.min_shelf_life_days, p.total_shelf_life_days, p.stock_value_wan, p.status,
        ]),
      ];
      downloadCsv(rows, `库存健康明细-成品-${stamp}.csv`);
      pushToast('ok', `已导出 ${health?.products.length ?? 0} 条成品库存健康明细`);
    } else {
      const rows: (string | number)[][] = [
        ['物料编码', '物料名称', '类型', '供应商', '现有库存', '可用库存', 'QMS隔离量', '安全库存', '在途PO', '到货ETA', '排产需求', '真有效缺口', '齐套率(%)', '真相状态'],
        ...filteredMaterials.map((m) => [
          m.material_id, m.material_name, m.material_type, m.supplier, m.on_hand, m.usable_onhand ?? m.on_hand,
          m.qms_quarantined_qty ?? 0, m.safety_stock, m.in_transit, m.eta_date || '—',
          m.plan_week_demand, m.true_effective_gap ?? m.effective_gap, m.kitting_pct, m.truth_status || m.status,
        ]),
      ];
      downloadCsv(rows, `原料齐套与替代料清单-${stamp}.csv`);
      pushToast('ok', `已导出 ${filteredMaterials.length} 条原料齐套清单`);
    }
  }

  if (loading && !health && !matData) {
    return <div className="empty-state"><div>正在同步全网分仓库存与 BOM 齐套数据…</div></div>;
  }

  const kpis = health?.kpis;
  const healthTotal = kpis?.health_total_slots ?? 0;
  const matKpis = matData?.kpis;

  return (
    <div className="v3-sop">
      {/* 顶栏双视角切换与口径工具条 */}
      <div className="v3-sop-topbar">
        <div className="v3-sop-tabs">
          <button
            className={`v3-sop-tab ${view === 'balance' ? 'is-active' : ''}`}
            data-sop-tab="balance"
            onClick={() => { setView('balance'); setSearch(''); }}
          >
            产销平衡总表
            <span className="v3-tab-badge">
              {(balanceData?.balance_trend || []).filter((pt) => pt.phase === 'forecast').length || 8}周
            </span>
          </button>
          <button
            className={`v3-sop-tab ${view === 'product' ? 'is-active' : ''}`}
            data-sop-tab="product"
            onClick={() => { setView('product'); setSearch(''); }}
          >
            成品库存与分仓调拨
            <span className="v3-tab-badge">{health?.alerts.length ?? 0}</span>
          </button>
          <button
            className={`v3-sop-tab ${view === 'material' ? 'is-active' : ''}`}
            onClick={() => { setView('material'); setSearch(''); }}
            title={matKpis?.truth_summary
              ? `真缺料 ${matKpis.truth_summary.true_shortage_count} 项 · 在途已覆盖 ${matKpis.truth_summary.in_transit_covered_count} 项 · QMS 隔离拦截 ${matKpis.truth_summary.qms_blocked_mo_count} 单`
              : '查看未来 14 天原材料与包材齐套状态'}
          >
            原材料齐套与保供
            <span className={`v3-tab-badge ${((matKpis?.truth_summary?.true_shortage_count ?? matKpis?.shortage_material_count ?? 0) > 0 || (matKpis?.truth_summary?.qms_blocked_mo_count ?? 0) > 0) ? 'is-risk' : ''}`}>
              {matKpis?.truth_summary ? matKpis.truth_summary.true_shortage_count : (matKpis?.shortage_material_count ?? 0)}
            </span>
          </button>
          {isSingleWarehouse && (
            <span className="v3-single-wh-pill" title="当前仅配置 1 个仓库，已自动隐藏跨仓调拨与干线运费">
              单仓模式 · 自动降级
            </span>
          )}
          {view === 'product' && shelfLifeEnabled && channelAlerts.length > 0 && (
            <button
              type="button"
              className="btn btn-xs v3-insight-trigger is-warn"
              data-open-channel-shelf-drawer="1"
              onClick={() => setChannelTierDrawerOpen(true)}
              title="查看分渠道保质期允收分级预警（提前 30 天拦截临近商超红线批次）"
            >
              🎯 效期分级预警 <b className="tnum">{channelAlerts.length}</b>
            </button>
          )}
        </div>

        <div className="v3-sop-controls" style={{ flexWrap: 'wrap', gap: 6 }}>
          {view === 'product' && (
            <>
              <div className="seg-group" role="group" aria-label="推演时间跨度">
                {[
                  { w: 4, label: '1个月' },
                  { w: 8, label: '2个月' },
                  { w: 13, label: '3个月' },
                  { w: 26, label: '半年' },
                  { w: 52, label: '1年' },
                ].map((opt) => (
                  <button
                    key={opt.w}
                    type="button"
                    data-sop-horizon={opt.w}
                    className={`seg-btn ${!startDate && !endDate && horizonWeeks === opt.w ? 'active' : ''}`}
                    onClick={() => { setStartDate(''); setEndDate(''); setHorizonWeeks(opt.w); }}
                  >
                    {opt.label}
                  </button>
                ))}
              </div>
              <div style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                <input
                  type={startDate ? 'date' : 'text'}
                  placeholder="开始日期"
                  onFocus={(e) => { e.currentTarget.type = 'date'; }}
                  onBlur={(e) => { if (!e.currentTarget.value) e.currentTarget.type = 'text'; }}
                  className="text-input"
                  style={{ padding: '4px 6px', fontSize: 12, width: 112 }}
                  value={startDate}
                  onChange={(e) => setStartDate(e.target.value)}
                  aria-label="开始日期"
                  data-sop-start-date="1"
                />
                <span className="sub-text">~</span>
                <input
                  type={endDate ? 'date' : 'text'}
                  placeholder="结束日期"
                  onFocus={(e) => { e.currentTarget.type = 'date'; }}
                  onBlur={(e) => { if (!e.currentTarget.value) e.currentTarget.type = 'text'; }}
                  className="text-input"
                  style={{ padding: '4px 6px', fontSize: 12, width: 112 }}
                  value={endDate}
                  onChange={(e) => setEndDate(e.target.value)}
                  aria-label="结束日期"
                  data-sop-end-date="1"
                />
                {(startDate || endDate) && (
                  <button
                    type="button"
                    className="btn btn-xs btn-soft"
                    onClick={() => { setStartDate(''); setEndDate(''); }}
                    title="重置为快捷跨度"
                  >
                    清空
                  </button>
                )}
                {!sopDateCheck.valid && (
                  <button
                    type="button"
                    className="btn btn-xs is-risk"
                    data-date-swap-btn="1"
                    onClick={() => { const s = startDate; setStartDate(endDate); setEndDate(s); }}
                    title={sopDateCheck.error}
                  >
                    日期反向 · 点此对调
                  </button>
                )}
              </div>
              <span
                className="pill pill-neutral"
                data-sop-unit-template="1"
                title={`当前行业配置包「${activePackLabel}」计量模板为「${_uom}」，可在系统配置切换行业包联动变更单位模板`}
              >
                单位模板：{_uom}（{activePackLabel}）
              </span>
              <div className="seg-group">
                <button className={`seg-btn ${unit === 'qty' ? 'active' : ''}`} onClick={() => setUnit('qty')}>按{_uom}</button>
                <button className={`seg-btn ${unit === 'amount' ? 'active' : ''}`} onClick={() => setUnit('amount')}>按万元</button>
              </div>
              {!isSingleWarehouse && (
                <select className="v3-select" value={whFilter} onChange={(e) => setWhFilter(e.target.value)} aria-label="选择仓库">
                  <option value="all">全网仓库 ({warehouses.length}仓)</option>
                  {warehouses.map((w) => (
                    <option key={w.warehouse_code} value={w.warehouse_code}>
                      {w.warehouse_name} ({w.role})
                    </option>
                  ))}
                </select>
              )}
              <select className="v3-select" value={catFilter} onChange={(e) => setCatFilter(e.target.value)} aria-label="选择品类">
                <option value="all">全部品类</option>
                {(health?.categories ?? []).map((c) => (
                  <option key={c} value={c}>{c}</option>
                ))}
              </select>
              {(whFilter !== 'all' || catFilter !== 'all' || Boolean(startDate || endDate) || horizonWeeks !== 8) && (
                <button
                  type="button"
                  className="btn btn-xs btn-ghost"
                  data-reset-filters="1"
                  onClick={() => {
                    setWhFilter('all');
                    setCatFilter('all');
                    setStartDate('');
                    setEndDate('');
                    setHorizonWeeks(8);
                  }}
                  title="恢复默认筛选条件"
                >
                  重置筛选
                </button>
              )}
            </>
          )}
          <button className="btn btn-sm" onClick={handleExportCsv}>导出 CSV</button>
        </div>
      </div>

      {/* 推演态横幅 */}
      {simState.active && simState.result?.inventory_draft && (
        <div className="banner banner-warn v3-sim-notice">
          <span>
            <strong>全站平行推演态</strong> · {String(simState.result.inventory_draft.note || simState.result.summary)}
          </span>
          <span>当前测算仅在沙盒生效，不改动 WMS 账面库存</span>
        </div>
      )}

      {/* 顶部 KPI 按当前视角精准展示，消除 8 卡叠罗汉与跨视角错位 */}
      {view === 'product' && (productSubView === 'alerts' ? (
        <div className="v1414-sop-kpi-ribbon" data-sop-kpi-ribbon="1">
          <div className="v1414-kpi-pill">
            <span className="muted">全网总库存</span>
            <strong className="tnum">
              {unit === 'qty'
                ? `${fmtNum(kpis?.total_stock_qty ?? 0, 0)} ${_uom}`
                : `¥${fmtNum(kpis?.total_stock_value_wan ?? 0, 1)} 万`}
            </strong>
            <span className={`pill ${(kpis?.dos_days ?? 0) <= (kpis?.dos_target_days ?? 35) ? 'pill-ok' : 'pill-warn'}`}>
              周转 {fmtNum(kpis?.dos_days ?? 0, 1)} 天
            </span>
          </div>
          <div className="v1414-kpi-pill">
            <span className="muted">健康度</span>
            <div className="v1414-mini-health-bar" role="img" aria-label="健康度分布">
              {(kpis?.health_buckets ?? []).map((b) => (
                <span
                  key={b.key}
                  style={{ width: `${Math.max(b.pct, b.count > 0 ? 5 : 0)}%`, background: b.color }}
                  title={`${b.label}：${b.count} 项 (${b.pct}%)`}
                />
              ))}
            </div>
            {(kpis?.health_buckets ?? []).filter((b) => b.key === 'shortage' || b.key === 'expiry' || b.key === 'overstock').map((b) => (
              <button
                key={b.key}
                type="button"
                className="v1414-mini-filter"
                onClick={() => setSevFilter(b.key as SeverityFilter)}
              >
                <i style={{ background: b.color }} />
                {b.label.replace(/（.*）/, '')} <b className="tnum">{b.count}</b>
              </button>
            ))}
          </div>
          {expiryBoard?.summary && (
            <button
              type="button"
              className="v1414-kpi-pill is-clickable"
              onClick={() => setProductSubView('expiry')}
              title="点击切换至渠道效期红线与临期止损账本"
            >
              <span className="muted">商超效期拦截</span>
              <strong className="tnum" style={{ color: '#b45309' }}>
                {fmtNum(expiryBoard.summary.at_risk_expiry_qty, 0)} {_uom}
              </strong>
              <span className="muted">({expiryBoard.summary.blocked_sku_count}品 →)</span>
            </button>
          )}
        </div>
      ) : (
        <SopWarehouseCards
          kpis={kpis}
          matKpis={matKpis}
          warehouses={warehouses}
          healthTotal={healthTotal}
          unit={unit}
          uom={_uom}
          view={view}
          whFilter={whFilter}
          setWhFilter={setWhFilter}
          setSevFilter={setSevFilter}
          setView={setView}
          setProductSubView={setProductSubView}
          shelfLifeEnabled={shelfLifeEnabled}
          policyUi={policyUi}
          channelAlerts={channelAlerts}
          expiryBoard={expiryBoard}
        />
      ))}

      {view === 'material' && (
        <div className="v3-sop-kpis" data-sop-material-kpis="1">
          <div className="card v3-kpi-card">
            <div className="v3-kpi-head">
              <span>未来 14 天完全齐套率</span>
              <span className={`pill ${(matKpis?.blocked_wo_count ?? 0) > 0 ? 'pill-risk' : 'pill-ok'}`}>
                受阻 {matKpis?.blocked_wo_count ?? 0} 单
              </span>
            </div>
            <div className="v3-kpi-val tnum">
              <TraceNumber traceRef="kitting_rate:all:main" title="点击查看 14 天原料齐套率白盒公式">
                {fmtNum(matKpis?.kitting_rate_pct ?? 0, 1)}%
              </TraceNumber>
              {(matKpis?.kitting_delta_pct ?? 0) > 0 && (
                <small className="v3-delta-up">+{matKpis?.kitting_delta_pct}% 替代料增益</small>
              )}
            </div>
            <div className="v3-kpi-sub">共 {matKpis?.total_work_orders ?? 0} 笔工单校验 · 与经营总览同源</div>
          </div>
          <div className="card v3-kpi-card">
            <div className="v3-kpi-head">
              <span>真缺料项数（扣在途/隔离）</span>
              <span className={`pill ${(matKpis?.truth_summary?.true_shortage_count ?? 0) > 0 ? 'pill-risk' : 'pill-ok'}`}>
                WP-05 真值
              </span>
            </div>
            <div className="v3-kpi-val tnum" style={{ color: (matKpis?.truth_summary?.true_shortage_count ?? 0) > 0 ? '#dc2626' : '#047857' }}>
              <TraceNumber traceRef="kitting:all:main" title="点击查看真实齐套与在途覆盖计算链">
                {matKpis?.truth_summary ? matKpis.truth_summary.true_shortage_count : (matKpis?.shortage_material_count ?? 0)} 项
              </TraceNumber>
            </div>
            <div className="v3-kpi-sub">
              {factory === 'all' ? '已剔除在途 PO 可覆盖的假缺料' : `仅统计 ${factory} 工厂工单消耗物料`}
            </div>
          </div>
          <div className="card v3-kpi-card">
            <div className="v3-kpi-head">
              <span>在途 PO 已覆盖（消假缺料）</span>
              <span className="pill pill-info">按 ETA 抵扣</span>
            </div>
            <div className="v3-kpi-val tnum" style={{ color: '#1d4ed8' }}>
              {matKpis?.truth_summary?.in_transit_covered_count ?? 0} 项
            </div>
            <div className="v3-kpi-sub">现货低于需求但有效在途足额覆盖，无需虚报缺料</div>
          </div>
          <div className="card v3-kpi-card">
            <div className="v3-kpi-head">
              <span>QMS 质量隔离拦截</span>
              <span className={`pill ${(matKpis?.truth_summary?.qms_blocked_mo_count ?? 0) > 0 ? 'pill-risk' : 'pill-ok'}`}>
                {(matKpis?.truth_summary?.qms_blocked_mo_count ?? 0) > 0 ? '严禁排产放行' : '无隔离'}
              </span>
            </div>
            <div className="v3-kpi-val tnum" style={{ color: (matKpis?.truth_summary?.qms_blocked_mo_count ?? 0) > 0 ? '#7c3aed' : '#047857' }}>
              {matKpis?.truth_summary?.qms_blocked_mo_count ?? 0} 单
            </div>
            <div className="v3-kpi-sub" title={(matKpis?.truth_summary?.qms_blocked_mos ?? []).join('、')}>
              {(matKpis?.truth_summary?.qms_blocked_mos ?? []).length > 0
                ? `受拦：${(matKpis?.truth_summary?.qms_blocked_mos ?? []).slice(0, 3).join(' / ')}`
                : '当前无受 QMS 质量隔离影响的工单'}
            </div>
          </div>
        </div>
      )}

      {/* 二层渐进式披露：分渠道保质期允收分级预警抽屉（释放首屏 170px 高度给异常处置主工作台） */}
      <SopChannelTierDrawer
        open={channelTierDrawerOpen}
        onClose={() => setChannelTierDrawerOpen(false)}
        channelAlerts={channelAlerts}
        policyUi={policyUi}
        uom={_uom}
        onNavigateConfig={() => { setChannelTierDrawerOpen(false); navigate('/config?tab=customer'); }}
      />

      {/* 主工作区：成品分仓调拨 vs 原材料齐套 */}
      {view === 'balance' ? (() => {
        const fcRows = (balanceData?.balance_trend || []).filter((pt) => pt.phase === 'forecast');
        const invByWk = new Map((balanceData?.inventory_trend || []).map((x) => [x.week, x]));
        const totalDemand = Math.round(fcRows.reduce((a, r) => a + Number(r.forecast_need || 0), 0));
        const totalCap = Math.round(fcRows.reduce((a, r) => a + Number(r.effective_capacity || 0), 0));
        const totalPrebuildUse = Math.round(fcRows.reduce((a, r) => a + Number(r.prebuild_use_qty || 0), 0));
        const totalRawGap = Math.round(fcRows.reduce((a, r) => a + Number(r.gap || 0), 0));
        const totalNetGap = Math.round(fcRows.reduce((a, r) => a + Number(r.net_gap_after_prebuild ?? r.gap ?? 0), 0));
        return (
          <div className="v1413-balance-wrap" data-sop-balance-panel="1">
            <div className="v3-sop-kpis">
              <div className="card v3-kpi-card">
                <div className="v3-kpi-label">未来 {fcRows.length} 周预测总需求</div>
                <div className="v3-kpi-val tnum">
                  <TraceNumber traceRef="demand_total:all:main" title="点击查看未来 8 周需求预测构成公式">
                    {fmtNum(totalDemand)} {_uom}
                  </TraceNumber>
                </div>
                <div className="v3-kpi-sub">与经营总览、需求预测 100% 同源</div>
              </div>
              <div className="card v3-kpi-card">
                <div className="v3-kpi-label">区间有效总产能</div>
                <div className="v3-kpi-val tnum">
                  <TraceNumber traceRef="capacity_bottleneck:top:main" title="点击查看瓶颈产线与有效工时公式">
                    {fmtNum(totalCap)} {_uom}
                  </TraceNumber>
                </div>
                <div className="v3-kpi-sub">按 12h/天工作制与产线稼动率核算</div>
              </div>
              <div className="card v3-kpi-card">
                <div className="v3-kpi-label">提前备库自动化解</div>
                <div className="v3-kpi-val tnum" style={{ color: '#047857' }}>+{fmtNum(totalPrebuildUse)} {_uom}</div>
                <div className="v3-kpi-sub">原单线缺口 {fmtNum(totalRawGap)} {_uom} · 弹性区自动削峰</div>
              </div>
              <div className="card v3-kpi-card">
                <div className="v3-kpi-label">备库后净缺口（需人工拍板）</div>
                <div className="v3-kpi-val tnum" style={{ color: totalNetGap > 0 ? '#dc2626' : '#047857' }}>
                  <TraceNumber traceRef="net_gap:all:main" title="点击查看 6 周提前备库后净缺口计算链">
                    {fmtNum(totalNetGap)} {_uom}
                  </TraceNumber>
                </div>
                <div className="v3-kpi-sub">
                  {totalNetGap > 0 ? '突破仓容/保质期红线，建议瓶颈产线加班或外协' : '全部周次产销平衡，无需额外加班'}
                </div>
              </div>
            </div>

            <div className="card" style={{ padding: 16 }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap', marginBottom: 12 }}>
                <div>
                  <h3 style={{ margin: 0, fontSize: 15, fontWeight: 700, color: '#0f172a' }}>
                    周度产-销-存平衡总表（需求 · 产能 · 提前备库 · 期末库存 · 净缺口）
                  </h3>
                  <div className="muted" style={{ fontSize: 12, marginTop: 2 }}>
                    与经营总览大盘同源计算；点击「生成加班/外协分支试算」可在当前页对比三套产能方案成本，点击「成品库存与分仓调拨」可下钻单品水位。
                  </div>
                </div>
                <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                  {totalNetGap > 0 && (
                    <button
                      type="button"
                      className="btn btn-xs btn-primary"
                      disabled={branchBusyKey === 'balance-all'}
                      onClick={() => void handleOpenBalanceBranch(undefined, undefined, totalNetGap)}
                    >
                      {branchBusyKey === 'balance-all' ? '试算中…' : '生成加班/外协分支试算'}
                    </button>
                  )}
                  <button type="button" className="btn btn-xs" onClick={() => setView('product')}>
                    去分仓补货与调拨 →
                  </button>
                  <button type="button" className="btn btn-xs btn-soft" onClick={() => navigate('/inventory')}>
                    去库存齐套与质检放行 →
                  </button>
                </div>
              </div>
              <div style={{ overflowX: 'auto' }}>
                <table className="v136-table">
                  <thead>
                    <tr>
                      <th>周次</th>
                      <th className="num">预测需求 ({_uom})</th>
                      <th className="num">有效产能 ({_uom})</th>
                      <th className="num">计划产出含备库 ({_uom})</th>
                      <th className="num">提前备库入 / 用</th>
                      <th className="num">备库后净缺口 ({_uom})</th>
                      <th className="num">期末预计库存</th>
                      <th>平衡状态</th>
                      <th style={{ textAlign: 'right' }}>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {fcRows.map((pt) => {
                      const pbIn = Math.round(Number(pt.prebuild_in_qty || 0));
                      const pbUse = Math.round(Number(pt.prebuild_use_qty || 0));
                      const netGap = Math.round(Number(pt.net_gap_after_prebuild ?? pt.gap ?? 0));
                      const rawGap = Math.round(Number(pt.gap || 0));
                      const invPt = invByWk.get(pt.week);
                      const statusLabel = netGap > 0
                        ? '净缺口需处置'
                        : rawGap > 0 && pbUse > 0
                          ? '提前备库已化解'
                          : pbIn > 0
                            ? '提前备库蓄水'
                            : '产销平衡';
                      const statusCls = netGap > 0 ? 'is-risk' : rawGap > 0 ? 'is-ok' : pbIn > 0 ? 'is-warn' : 'is-ok';
                      return (
                        <tr key={pt.week}>
                          <td className="tnum" style={{ fontWeight: 600 }}>{pt.week}</td>
                          <td className="num tnum">{fmtNum(Math.round(pt.forecast_need))}</td>
                          <td className="num tnum">{fmtNum(Math.round(pt.effective_capacity))}</td>
                          <td className="num tnum" style={{ fontWeight: 600 }}>
                            {fmtNum(Math.round(pt.planned_output_with_prebuild ?? pt.planned_output))}
                          </td>
                          <td className="num tnum" style={{ color: '#047857' }}>
                            {pbIn > 0 ? `+${fmtNum(pbIn)} 入` : ''}{pbIn > 0 && pbUse > 0 ? ' / ' : ''}{pbUse > 0 ? `${fmtNum(pbUse)} 用` : (pbIn === 0 ? '—' : '')}
                          </td>
                          <td className="num tnum" style={{ fontWeight: 700, color: netGap > 0 ? '#dc2626' : '#047857' }}>
                            {netGap > 0 ? fmtNum(netGap) : '0'}
                          </td>
                          <td className="num tnum">
                            {invPt ? `${fmtNum(Math.round(invPt.inventory))} (${invPt.network_dos_days ?? '—'}天)` : '—'}
                          </td>
                          <td>
                            <span className={`v136-status ${statusCls}`}>{statusLabel}</span>
                          </td>
                          <td style={{ textAlign: 'right', whiteSpace: 'nowrap' }}>
                            {netGap > 0 ? (
                              <div style={{ display: 'inline-flex', gap: 6 }}>
                                <button
                                  type="button"
                                  className="btn btn-xs btn-soft"
                                  disabled={branchBusyKey === pt.week}
                                  onClick={() => void handleOpenBalanceBranch(pt.week, pt.bottleneck_line, netGap)}
                                >
                                  {branchBusyKey === pt.week ? '算中…' : '分支试算'}
                                </button>
                                <button
                                  type="button"
                                  className="btn btn-xs btn-primary"
                                  onClick={() => navigate(`/aps?focus=capacity&week=${pt.week}&line=${pt.bottleneck_line || ''}`)}
                                >
                                  去排程 →
                                </button>
                              </div>
                            ) : (
                              <span className="muted" style={{ fontSize: 12 }}>无需干预</span>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                    {fcRows.length === 0 && (
                      <tr><td colSpan={9} style={{ textAlign: 'center', color: '#64748b', padding: 20 }}>正在加载产销平衡总表…</td></tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </div>
        );
      })() : view === 'product' ? (
        <>
          <div className="v3-sop-subbar">
            <div className="seg-group" role="tablist" aria-label="成品库存工作视角">
              <button
                type="button"
                className={`seg-btn ${productSubView === 'alerts' ? 'active' : ''}`}
                onClick={() => setProductSubView('alerts')}
              >
                异常处置工作台 ({filteredAlerts.length})
              </button>
              <button
                type="button"
                className={`seg-btn ${productSubView === 'expiry' ? 'active' : ''}`}
                data-sop-subtab="expiry"
                onClick={() => setProductSubView('expiry')}
              >
                渠道效期红线与临期止损 ({expiryBoard?.summary?.blocked_sku_count ?? 0})
              </button>
              <button
                type="button"
                className={`seg-btn ${productSubView === 'ledger' ? 'active' : ''}`}
                data-sop-subtab="ledger"
                onClick={() => setProductSubView('ledger')}
              >
                全网成品库存台账
              </button>
              <button
                type="button"
                className={`seg-btn ${productSubView === 'allocation' ? 'active' : ''}`}
                data-sop-subtab="allocation"
                onClick={() => setProductSubView('allocation')}
              >
                缺货保供与渠道配额
              </button>
            </div>
            <span className="v3-sop-subbar-hint">
              {productSubView === 'alerts'
                ? '异常优先队列 · 点左侧异常在右侧实时算账与调拨'
                : productSubView === 'expiry'
                  ? 'KA ≥ 2/3 · 电商 ≥ 1/2 · 特通 ≥ 1/3 收货红线核算'
                  : productSubView === 'allocation'
                    ? '紧产能/现货紧张时按渠道优先级与保供比例分配可承诺库存'
                    : '全网分仓现货、在途、批次与安全库存台账'}
            </span>
          </div>
          {productSubView === 'alerts' ? (
          <div className="v3-sop-main-grid">
            {/* 左侧：异常待办队列 */}
            <div className="card v3-sop-queue">
              <div className="v3-panel-head">
                <div>
                  <h3>异常待办队列 ({filteredAlerts.length})</h3>
                  <small>优先处理断货风险、食品 &lt;1/3 临期与高库龄积压</small>
                </div>
              </div>
              <div className="v3-queue-filters">
                <div className="seg-group">
                  <button className={`seg-btn ${sevFilter === 'all' ? 'active' : ''}`} onClick={() => setSevFilter('all')}>全部</button>
                  <button className={`seg-btn ${sevFilter === 'shortage' ? 'active' : ''}`} onClick={() => setSevFilter('shortage')}>缺货</button>
                  <button className={`seg-btn ${sevFilter === 'expiry' ? 'active' : ''}`} onClick={() => setSevFilter('expiry')}>临期</button>
                  <button className={`seg-btn ${sevFilter === 'overstock' ? 'active' : ''}`} onClick={() => setSevFilter('overstock')}>积压</button>
                </div>
                <input
                  className="text-input v3-queue-search"
                  placeholder="搜 SKU / 仓库 / 品类"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                />
              </div>

              <div className="v3-queue-list">
                {filteredAlerts.map((a) => {
                  const active = selectedAlert?.alert_id === a.alert_id;
                  return (
                    <button
                      key={a.alert_id}
                      type="button"
                      className={`v3-queue-item ${active ? 'is-selected' : ''}`}
                      onClick={() => setSelectedAlertId(a.alert_id)}
                    >
                      <div className="v3-queue-item-top">
                        <strong>{a.sku_name}</strong>
                        <span className={SEVERITY_PILL[a.severity]}>{SEVERITY_LABEL[a.severity]}</span>
                      </div>
                      <div className="v3-queue-meta tnum">
                        <span>{a.sku_id} · {a.demand_class}</span>
                        <span>{a.warehouse_name}</span>
                      </div>
                      <div className="v3-queue-title">{a.title}</div>
                      <div className="v3-queue-sub">{a.subtitle}</div>
                    </button>
                  );
                })}
                {!filteredAlerts.length && (
                  <div className="v3-empty-inline">当前筛选条件下无待处理库存异常</div>
                )}
              </div>
            </div>

            {/* 右侧：分仓水位对比 + 调拨/补产实时算账工作区 */}
            <div className="card v3-sop-decision">
              {selectedAlert && liveCalc ? (
                <>
                  <div className="v3-decision-head">
                    <div>
                      <div className="v3-decision-title">
                        <h3>{selectedAlert.sku_name}</h3>
                        <span className={SEVERITY_PILL[selectedAlert.severity]}>{SEVERITY_LABEL[selectedAlert.severity]}</span>
                        <span className="v3-wh-tag">{selectedAlert.warehouse_name}</span>
                      </div>
                      <div className="v3-decision-sub">{selectedAlert.title} · {selectedAlert.subtitle}</div>
                    </div>
                    <div className="v3-decision-impact tnum">
                      <span>涉险销售金额</span>
                      <strong>¥{fmtNum(selectedAlert.impact_revenue_wan, 1)} 万</strong>
                    </div>
                  </div>

                  {/* 未来 8 周安全库存走势图 */}
                  <div className="v3-chart-box">
                    <div className="v3-chart-head">
                      <strong>
                        {health?.date_range
                          ? `区间 ${health.date_range.start_date} ~ ${health.date_range.end_date}（${health.date_range.horizon_weeks} 周）库存安全水位推演`
                          : `未来 ${horizonWeeks} 周库存安全水位推演`}
                      </strong>
                      <div className="v3-mini-legend">
                        <span><i style={{ background: '#ef4444' }} />不干预走势</span>
                        <span><i style={{ background: '#10b981' }} />采纳方案后</span>
                        <span><i style={{ background: '#64748b' }} />安全库存线</span>
                      </div>
                    </div>
                    {(() => {
                      const minNoAct = liveProjection.length ? Math.min(...liveProjection.map((pt) => pt.no_action)) : 0;
                      const minWithP = liveProjection.length ? Math.min(...liveProjection.map((pt) => pt.with_plan)) : 0;
                      const tp = selectedAlert.transfer_plan;
                      return (
                        <div className="v1414-plan-card" data-sop-plan-explainer="1">
                          <div className="v1414-plan-col is-risk">
                            <div className="v1414-plan-col-head">
                              <span className="v1414-dot is-red" />
                              <strong>① 不干预后果（红虚线）</strong>
                            </div>
                            <div className="v1414-plan-col-body tnum">
                              {selectedAlert.severity === 'shortage' ? (
                                <>
                                  <div><b>{selectedAlert.crossing_label || '近期'}断货</b>（{selectedAlert.days_to_out ?? '—'}天内）· 缺口 <b>{fmtNum(selectedAlert.gap_qty)} {_uom}</b></div>
                                  <div className="muted">最低水位跌至 <b style={{ color: '#dc2626' }}>{fmtNum(minNoAct)} {_uom}</b>（红线波峰为双周例行到货）</div>
                                </>
                              ) : (
                                <>
                                  <div>临期/积压 <b>{fmtNum(selectedAlert.gap_qty)} {_uom}</b> · 涉险 <b>¥{fmtNum(selectedAlert.impact_revenue_wan, 1)} 万</b></div>
                                  <div className="muted">若不促销去库，库存将持续压库或触碰商超效期红线</div>
                                </>
                              )}
                            </div>
                          </div>

                          <div className="v1414-plan-col is-action">
                            <div className="v1414-plan-col-head">
                              <span className="v1414-dot is-green" />
                              <strong>② 推荐执行动作（绿实线）</strong>
                              <span className="v1413-preview-badge">未执行 · 预览</span>
                            </div>
                            <div className="v1414-plan-col-body tnum">
                              {selectedAlert.severity === 'shortage' ? (() => {
                                const w2Pt = liveProjection[1];
                                const w2Week = w2Pt?.week ? `${w2Pt.week}周` : '下周';
                                const w2Qty = Math.round(Number(w2Pt?.replenish_order_qty || planProduceQty));
                                const followBatches = liveProjection
                                  .slice(2)
                                  .filter((pt) => Number(pt.replenish_order_qty || 0) > 0)
                                  .slice(0, 3)
                                  .map((pt) => `${pt.week}周 +${fmtNum(Number(pt.replenish_order_qty), 0)}`);
                                const lineTag = selectedAlert.main_line ? `${selectedAlert.main_line}产线` : '主产线';
                                const truckUtil = liveCalc.trucks > 0
                                  ? Math.round((planTransferQty / Math.max(1, liveCalc.trucks * tp.cases_per_truck)) * 100)
                                  : 0;
                                return (
                                  <>
                                    <div>
                                      {!isSingleWarehouse && planTransferQty > 0
                                        ? <>1) 跨仓急救：本周从 <b>{tp.from_warehouse_name}</b> 调 <b>{fmtNum(planTransferQty)} {_uom}</b>（{liveCalc.trucks}车·满载{truckUtil}%·运费¥{fmtNum(liveCalc.freightWan, 2)}万）</>
                                        : <>1) <b>不跨仓调拨</b>（{tp.transfer_skip_reason || '零干线运费，直接本厂补产更划算'}）</>}
                                    </div>
                                    <div>
                                      2) <b>单次紧急加排</b>：{lineTag} <b>{w2Week}</b>前加排 <b>{fmtNum(w2Qty)} {_uom}</b> 入库
                                      {followBatches.length > 0
                                        ? <span className="muted">；后续按周触发（非按月）：{followBatches.join('、')}</span>
                                        : <span className="muted">；未来 8 周无需再次追加</span>}
                                    </div>
                                  </>
                                );
                              })() : (
                                <>
                                  <div>1) 定向折让 <b>{planPromoDiscountPct}%</b> 加速去库 <b>{fmtNum(liveCalc.coveredQty)} {_uom}</b></div>
                                  <div>2) 暂停非冻结新排产，优先消耗临期/高龄批次</div>
                                </>
                              )}
                            </div>
                          </div>

                          <div className="v1414-plan-col is-gain">
                            <div className="v1414-plan-col-head">
                              <strong>③ 采纳后收益与水位</strong>
                            </div>
                            <div className="v1414-plan-col-body tnum">
                              {selectedAlert.severity === 'shortage' ? (
                                <>
                                  <div>
                                    挽回毛利 <b style={{ color: '#047857' }}>¥{fmtNum(liveCalc.savedMarginWan, 2)}万</b> · 净收益{' '}
                                    <b style={{ color: liveCalc.netGainWan >= 0 ? '#047857' : '#dc2626' }}>
                                      {liveCalc.netGainWan >= 0 ? '+' : ''}¥{fmtNum(liveCalc.netGainWan, 2)}万
                                    </b>
                                  </div>
                                  <div className="muted">
                                    {(() => {
                                      const sLine = liveProjection[0]?.safety_line ?? 0;
                                      const minW2 = liveProjection.length > 1 ? Math.min(...liveProjection.slice(1).map((pt) => pt.with_plan)) : minWithP;
                                      const tail = minWithP >= sLine
                                        ? '（全程稳在安全线上）'
                                        : minW2 >= sLine
                                          ? '（次周起恢复至安全线上，首周受冻结/交付期约束）'
                                          : '（仍低于安全线，建议叠加跨仓调拨或加急排产）';
                                      return (
                                        <>
                                          最低水位 <b>{fmtNum(minNoAct)}</b> → <b style={{ color: minWithP >= sLine ? '#047857' : '#d97706' }}>{minWithP >= 0 ? '+' : ''}{fmtNum(minWithP)} {_uom}</b>{tail}
                                        </>
                                      );
                                    })()}
                                  </div>
                                </>
                              ) : (
                                <>
                                  <div>现金回笼 <b style={{ color: '#047857' }}>¥{fmtNum(liveCalc.savedMarginWan, 2)}万</b> · 较报废少亏 <b>¥{fmtNum(liveCalc.netGainWan, 2)}万</b></div>
                                  <div className="muted">执行后库存水位平滑回落至安全带</div>
                                </>
                              )}
                            </div>
                          </div>
                        </div>
                      );
                    })()}
                    {sopTruncatedHint && (
                      <div className="v3-dense-hint" data-sop-cap-hint="1">
                        所选区间超过一年（约 {Math.round(sopSpanDays / 7)} 周）：库存安全水位推演自当前基准周起最长支持 52 周（1 年），已自动对齐推演上限，可拖动下方滑块聚焦局部周次。
                      </div>
                    )}
                    {(() => {
                      const sopShowBrush = shouldShowBrush(liveProjection.length);
                      const sopAxisLayout = computeDualLayerAxisLayout(
                        liveProjection.map((pt) => pt.week_start || ''),
                        9,
                      );
                      return (
                    <div style={{ width: '100%', height: sopShowBrush ? 196 : 160 }}>
                      <ResponsiveContainer>
                        <ComposedChart data={liveProjection} margin={{ top: 20, right: 20, left: 8, bottom: sopShowBrush ? 12 : 8 }}>
                          <CartesianGrid strokeDasharray="3 3" stroke="#e2e8f0" vertical={false} />
                          {sopAxisLayout.yearBoundaryIndices.map((bi) => (
                            <ReferenceLine
                              key={`sop-yr-${liveProjection[bi].week}`}
                              x={liveProjection[bi].week}
                              stroke="#cbd5e1"
                              strokeDasharray="3 3"
                              strokeWidth={1}
                            />
                          ))}
                          <XAxis
                            dataKey="week"
                            tickLine={false}
                            axisLine={{ stroke: '#cbd5e1' }}
                            tickMargin={4}
                            interval={0}
                            height={sopShowBrush ? 46 : 36}
                            padding={{ left: 20, right: 20 }}
                            tick={(tickProps: { x?: number; y?: number; index?: number; payload?: { value?: string } }) => {
                              const tx = Number(tickProps.x ?? 0);
                              const ty = Number(tickProps.y ?? 0);
                              const val = String(tickProps.payload?.value ?? '');
                              const idx = typeof tickProps.index === 'number'
                                ? tickProps.index
                                : liveProjection.findIndex((pt) => pt.week === val);
                              const showTick = sopAxisLayout.visibleTickIndices.has(idx);
                              const yearTag = sopAxisLayout.yearAnchorByIndex.get(idx);
                              if (!showTick && !yearTag) return <g />;
                              const pt = idx >= 0 ? liveProjection[idx] : undefined;
                              const labelTxt = pt?.week_start
                                ? formatCalendarTickLabel(pt.week_start, 'week')
                                : val;
                              return (
                                <g transform={`translate(${tx},${ty})`}>
                                  {showTick && (
                                    <text x={0} y={11} textAnchor="middle" fill="#475569" fontSize={10.5} fontWeight={yearTag ? 600 : 400}>
                                      {labelTxt}
                                    </text>
                                  )}
                                  {yearTag && (
                                    <text x={0} y={25} textAnchor="middle" fill="#0f172a" fontSize={10} fontWeight={700}>
                                      {yearTag}
                                    </text>
                                  )}
                                </g>
                              );
                            }}
                          />
                          <YAxis tick={{ fontSize: 11, fill: '#64748b' }} width={52} domain={yAxisDomain} />
                          <Tooltip content={<ProjectionTooltip unitLabel={_uom} />} position={{ y: -28 }} allowEscapeViewBox={{ x: false, y: true }} wrapperStyle={{ zIndex: 60, pointerEvents: 'none' }} />
                          {yAxisDomain[0] < 0 && (
                            <ReferenceArea y1={yAxisDomain[0]} y2={0} fill="#fef2f2" fillOpacity={0.75} />
                          )}
                          <ReferenceLine y={0} stroke="#dc2626" strokeWidth={1.2} strokeDasharray="2 2" />
                          <ReferenceLine
                            y={liveProjection[0]?.safety_line ?? 0}
                            stroke="#64748b"
                            strokeDasharray="4 4"
                            label={{ value: `安全线 ${fmtNum(liveProjection[0]?.safety_line ?? 0, 0)}`, position: 'insideTopRight', fontSize: 10, fill: '#475569' }}
                          />
                          <Area
                            isAnimationActive={false}
                            type="monotone"
                            dataKey="with_plan"
                            name="采纳方案后"
                            stroke="#10b981"
                            strokeWidth={2.2}
                            fill="#d1fae5"
                            fillOpacity={0.45}
                            activeDot={{ r: 4, fill: '#10b981', stroke: '#fff', strokeWidth: 1.5 }}
                          />
                          <Line
                            isAnimationActive={false}
                            type="monotone"
                            dataKey="no_action"
                            name="不干预走势"
                            stroke="#ef4444"
                            strokeWidth={2}
                            strokeDasharray="5 4"
                            dot={{ r: 3, fill: '#ef4444', stroke: '#fff', strokeWidth: 1 }}
                            activeDot={{ r: 4.5, fill: '#ef4444', stroke: '#fff', strokeWidth: 1.5 }}
                          />
                          {(() => {
                            const firstStockout = liveProjection.find((pt) => pt.no_action < 0);
                            if (!firstStockout) return null;
                            return (
                              <ReferenceDot
                                x={firstStockout.week}
                                y={firstStockout.no_action}
                                r={4.5}
                                fill="#dc2626"
                                stroke="#fff"
                                strokeWidth={2}
                                label={(lblProps: { viewBox?: { x?: number; y?: number } }) => {
                                  const cx = Number(lblProps.viewBox?.x ?? 0);
                                  const cy = Number(lblProps.viewBox?.y ?? 0);
                                  const txt = `${selectedAlert.crossing_label || firstStockout.week} 断货拐点（${selectedAlert.days_to_out ?? '—'}天内）`;
                                  const w = Math.max(124, txt.length * 7.2 + 16);
                                  const bx = Math.max(8, cx - w / 2);
                                  const by = cy - 28;
                                  return (
                                    <g pointerEvents="none">
                                      <rect x={bx} y={by} width={w} height={19} rx={9.5} fill="#ffffff" stroke="#fca5a5" strokeWidth={1} />
                                      <text x={bx + w / 2} y={by + 13} textAnchor="middle" fill="#b91c1c" fontSize={10} fontWeight={700}>
                                        {txt}
                                      </text>
                                    </g>
                                  );
                                }}
                              />
                            );
                          })()}
                          {sopShowBrush && (
                            <Brush
                              dataKey="week"
                              height={20}
                              stroke="#0f766e"
                              fill="#f8fafc"
                              travellerWidth={8}
                              tickFormatter={(v: unknown) => {
                                const hit = liveProjection.find((pt) => pt.week === String(v ?? ''));
                                return hit?.week_start ? formatCalendarTickLabel(hit.week_start, 'week') : String(v ?? '');
                              }}
                            />
                          )}
                        </ComposedChart>
                      </ResponsiveContainer>
                    </div>
                      );
                    })()}
                  </div>

                  {/* 各分仓水位横向对比 */}
                  <div className="v3-wh-compare">
                    <div className="v3-subsec-title">
                      {isSingleWarehouse ? '单仓安全水位体检' : '全网分仓水位与可调拨余量对比'}
                    </div>
                    <div className="v3-wh-compare-grid">
                      {selectedAlert.warehouse_levels.map((wl) => {
                        const ratio = Math.min(100, Math.round((wl.on_hand / Math.max(1, wl.safety_stock * 2)) * 100));
                        const isTarget = wl.warehouse_code === selectedAlert.warehouse_code;
                        const editKey = `${selectedAlert.sku_id}@${wl.warehouse_code}`;
                        const isEditing = editingSsKey === editKey;
                        return (
                          <div key={wl.warehouse_code} className={`v3-wh-card ${isTarget ? 'is-target' : ''}`}>
                            <div className="v3-wh-card-top">
                              <strong>{wl.warehouse_name}</strong>
                              <span className={`pill ${wl.on_hand < wl.safety_stock ? 'pill-risk' : wl.dos_days > 42 ? 'pill-info' : 'pill-ok'}`}>
                                {wl.dos_days} 天
                              </span>
                            </div>
                            <div className="v3-wh-card-nums tnum">
                              <span>现货 {fmtNum(wl.on_hand, 0)}</span>
                              <TraceNumber traceRef={`safety_stock:${selectedAlert.sku_id}@${wl.warehouse_code}:main`} title="点击查看 {z, σ, LT, k_event, 保质期封顶} 公式分解">
                                <span>
                                  安全线 {fmtNum(wl.safety_stock, 0)}{' '}
                                  {wl.ss_source === 'model' ? (
                                    <span className="pill pill-info" style={{ fontSize: 9.5, padding: '0 4px', marginLeft: 2 }}>模型</span>
                                  ) : wl.ss_source === 'manual' ? (
                                    <span
                                      className="pill pill-warn"
                                      style={{ fontSize: 9.5, padding: '0 4px', marginLeft: 2 }}
                                      title={wl.ss_expires_at ? `手工覆盖有效期至 ${wl.ss_expires_at}` : '手工设定'}
                                    >
                                      手工
                                    </span>
                                  ) : (
                                    <span
                                      className="pill pill-neutral"
                                      style={{ fontSize: 9.5, padding: '0 4px', marginLeft: 2 }}
                                      title="静态基线水位，点击下方「模型重算安全线」可按 WP-04 动态推导"
                                    >
                                      基线
                                    </span>
                                  )}
                                </span>
                              </TraceNumber>
                              <span>在途 {fmtNum(wl.in_transit, 0)}</span>
                            </div>
                            <div className="v3-wh-sat-track">
                              <div
                                className="v3-wh-sat-fill"
                                style={{
                                  width: `${ratio}%`,
                                  background: wl.on_hand < wl.safety_stock ? '#ef4444' : wl.dos_days > 42 ? '#3b82f6' : '#10b981',
                                }}
                              />
                            </div>
                            <div className="v3-ss-edit-row">
                              {isEditing ? (
                                <>
                                  <input
                                    type="number"
                                    className="v3-ss-input"
                                    value={editingSsVal}
                                    min={0}
                                    step={50}
                                    onChange={(e) => setEditingSsVal(e.target.value)}
                                    aria-label={`调整 ${wl.warehouse_name} 安全库存`}
                                  />
                                  <button
                                    type="button"
                                    className="btn btn-xs btn-primary"
                                    disabled={savingSs}
                                    onClick={() => void handleSaveSafetyStock(selectedAlert.sku_id, wl.warehouse_code)}
                                  >
                                    {savingSs ? '保存…' : '保存'}
                                  </button>
                                  <button type="button" className="btn btn-xs" onClick={() => setEditingSsKey('')}>取消</button>
                                </>
                              ) : (
                                <>
                                  {!isSingleWarehouse && (
                                    <span className="v3-wh-card-foot tnum">
                                      余量 {fmtNum(wl.max_transferable, 0)} · 效期 {wl.min_shelf_life_days}天
                                    </span>
                                  )}
                                  <button
                                    type="button"
                                    className="btn-link-xs"
                                    onClick={() => {
                                      setEditingSsKey(editKey);
                                      setEditingSsVal(String(Math.round(wl.safety_stock)));
                                    }}
                                  >
                                    调安全线
                                  </button>
                                </>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>

                  {/* 精简处置区：仅保留决策动作，不再堆放旧版重卡核算/调拨面板与滑块 */}
                  {autoSchedBanner && (
                    <div
                      data-testid="v142-auto-schedule-banner"
                      style={{
                        marginBottom: 8,
                        padding: '8px 12px',
                        borderRadius: 8,
                        background: autoSchedBanner.startsWith('✅') ? '#ecfdf5' : '#fef2f2',
                        color: autoSchedBanner.startsWith('✅') ? '#047857' : '#b91c1c',
                        border: `1px solid ${autoSchedBanner.startsWith('✅') ? '#a7f3d0' : '#fecaca'}`,
                        fontSize: 12,
                        fontWeight: 600,
                      }}
                    >
                      {autoSchedBanner}
                    </div>
                  )}
                  <div className="v3-calc-actions v1414-compact-actions" data-alert-actions="1">
                    {selectedAlert.severity === 'shortage' && (
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        data-testid="v142-auto-schedule-btn"
                        disabled={autoSchedBusy}
                        onClick={() => void handleAutoScheduleShortage(selectedAlert?.sku_id, selectedAlert.warehouse_code, 1)}
                      >
                        {autoSchedBusy ? '正在自动排产…' : '⚡ 立即采纳并自动排产'}
                      </button>
                    )}
                    {selectedAlert.severity === 'expiry' && (
                      <>
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          data-testid="v15-expiry-branch-btn"
                          disabled={branchBusyKey === `expiry-${selectedAlert.alert_id}`}
                          onClick={() => void handleOpenExpiryBranch(selectedAlert)}
                        >
                          {branchBusyKey === `expiry-${selectedAlert.alert_id}` ? '扫描中…' : '生成临期去库分支试算'}
                        </button>
                        <button type="button" className="btn btn-sm" onClick={() => setProductSubView('expiry')}>
                          查看临期特通止损清单 →
                        </button>
                      </>
                    )}
                    {selectedAlert.severity === 'overstock' && (
                      <button
                        type="button"
                        className="btn btn-primary btn-sm"
                        data-testid="v15-overstock-branch-btn"
                        disabled={branchBusyKey === `overstock-${selectedAlert.alert_id}`}
                        onClick={() => void handleOpenOverstockBranch(selectedAlert)}
                      >
                        {branchBusyKey === `overstock-${selectedAlert.alert_id}` ? '试算中…' : '生成降安全线/控产分支'}
                      </button>
                    )}
                    <button
                      type="button"
                      className="btn btn-sm"
                      disabled={submittingSim}
                      onClick={() => { void handleJoinGlobalSim(); }}
                    >
                      {submittingSim ? '正在写入推演态…' : selectedAlert.severity === 'overstock' ? '加入全站推演态试算（控产去库）' : '加入全站推演态试算'}
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      data-testid="v15-model-ss-recompute-btn"
                      onClick={async () => {
                        try {
                          const res = await apiPost<{ branch?: PlanBranchDiffRecord }>('/safety-stock/recompute', {
                            factory,
                            horizon_weeks: 8,
                            via_branch: true,
                            actor: currentUser.display_name,
                          });
                          if (res.branch) {
                            setSsBranch(res.branch);
                            pushToast('ok', `已生成模型安全库存重算分支 ${res.branch.branch_id}（主分支未改动）`);
                          }
                        } catch (err) {
                          pushToast('err', err instanceof Error ? err.message : '模型重算安全线失败');
                        }
                      }}
                    >
                      模型重算安全线
                    </button>
                    {selectedAlert.severity === 'shortage' && (
                      <button
                        type="button"
                        className="btn btn-sm"
                        data-testid="v142-batch-auto-schedule-btn"
                        disabled={autoSchedBusy}
                        style={{ background: '#fffbeb', borderColor: '#f59e0b', color: '#92400e', fontWeight: 600 }}
                        onClick={() => void handleAutoScheduleShortage(undefined, undefined, 5)}
                      >
                        ⚡ 全网Top5批量补产
                      </button>
                    )}
                    <button type="button" className="btn btn-sm" onClick={() => navigate('/aps')}>
                      去排程核验产能 →
                    </button>
                    <span className="sub-text v1414-action-note">
                      口径：<TermTip term="DOS" label="可售天数" />&lt;7天/临期&lt;1/3；{selectedAlert.severity === 'shortage' ? <>补产联动<TermTip term="MOQ" label="最小起订量" />与<TermTip term="RCCP" label="产能负荷" /></> : '临期/积压商品已禁用自动补产，防止加剧报废'}
                    </span>
                  </div>
                </>
              ) : (
                <div className="v3-empty-inline">请从左侧选择一条库存异常查看分仓水位与算账方案</div>
              )}
            </div>
          </div>

          ) : productSubView === 'expiry' ? (
          <div className="card" data-expiry-clearance-panel="1" style={{ padding: '14px 16px' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8, marginBottom: 12 }}>
              <div>
                <strong style={{ fontSize: 15 }}>渠道效期红线与临期止损账本</strong>
                <span className="sub-text" style={{ marginLeft: 10 }}>
                  KA 商超 ≥ 67%（2/3） · 电商 ≥ 50%（1/2） · 批发/特通 ≥ 33%（1/3）
                </span>
              </div>
              <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', fontSize: 12 }}>
                <span className="pill pill-ok tnum">
                  有效可用 {fmtNum(expiryBoard?.summary?.effective_available_qty ?? 0, 0)} {_uom}
                </span>
                <span className="pill pill-warn tnum">
                  渠道拦截 {expiryBoard?.summary?.blocked_sku_count ?? 0} 个 SKU / {fmtNum(expiryBoard?.summary?.at_risk_expiry_qty ?? 0, 0)} {_uom}
                </span>
                <span className="pill pill-info tnum">
                  清仓现金回笼 ¥{fmtNum(expiryBoard?.summary?.clearance_recovery_wan ?? 0, 2)} 万（现金回笼）
                </span>
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  data-export-expiry-csv="1"
                  onClick={handleExportExpiryCsv}
                >
                  导出临期特通清货清单 (CSV)
                </button>
              </div>
            </div>

            <div className="table-wrap">
              <table className="tbl v3-compact-tbl">
                <thead>
                  <tr>
                    <th>SKU / 品类</th>
                    <th>主渠道与收货红线</th>
                    <th className="num">剩余效期</th>
                    <th className="num">有效可用</th>
                    <th className="num">渠道拦截风险</th>
                    <th>状态</th>
                    <th>建议止损渠道</th>
                    <th className="num" title="清仓回笼现金减去清货费用，表示较直接报废减少的现金损失">较报废少亏</th>
                  </tr>
                </thead>
                <tbody>
                  {(expiryBoard?.items || []).map((row) => (
                    <tr key={row.sku_id} data-expiry-row={row.sku_id}>
                      <td>
                        <strong>{row.sku_name}</strong>
                        <div className="v3-cell-sub">{row.sku_id} · {row.category}</div>
                      </td>
                      <td>
                        <span>{row.main_channel}</span>
                        <div className="v3-cell-sub">{row.gate_desc}</div>
                      </td>
                      <td className="num tnum">
                        {row.remaining_days} / {row.total_shelf_life_days} 天
                        <div className="v3-cell-sub">{fmtNum(row.remaining_ratio_pct, 1)}%</div>
                      </td>
                      <td className="num tnum">{fmtNum(row.effective_available_qty, 0)} {_uom}</td>
                      <td className="num tnum">
                        <span className={row.at_risk_expiry_qty > 0 ? 'is-risk-txt' : ''}>
                          {fmtNum(row.at_risk_expiry_qty, 0)} {_uom}
                        </span>
                      </td>
                      <td>
                        <span className={`pill ${row.status === '可正常发货' ? 'pill-ok' : row.status === '临期折价预警' ? 'pill-warn' : 'pill-risk'}`}>
                          {row.status}
                        </span>
                      </td>
                      <td>{row.clearance_channel || '正常渠道发货'}</td>
                      <td className="num tnum">
                        {row.net_saved_yuan > 0 ? `¥${fmtNum(row.net_saved_yuan, 0)}` : '—'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
          ) : productSubView === 'allocation' ? (
            <div data-sop-allocation-panel="1">
              <AllocationPanel
                factory={factory}
                products={health?.products ?? []}
                onOpenConfig={() => navigate('/config')}
              />
            </div>
          ) : (
          <InventoryWorkbench factory={factory} refreshKey={refreshTick} />
          )}
        </>
      ) : (
        /* 视角 2：原材料与包材齐套保供 */
        <div className="card v3-sop-mat-card">
          <div className="v3-panel-head">
            <div>
              <h3>原材料与包材 BOM 齐套明细（未来 14 天排产需求 · 联动 <TermTip term="QMS" label="QMS" /> / <TermTip term="ATP" label="ATP" />）</h3>
              <small>支持在途 PO ETA 跟踪，以及已审批替代料一键启用/撤销（实时重算齐套率与释放工单数）</small>
            </div>
            <div className="v3-mat-toolbar">
              <label className="sop-risk-check">
                <input type="checkbox" checked={matOnlyRisk} onChange={(e) => setMatOnlyRisk(e.target.checked)} />
                仅看缺料 / 预警物料
              </label>
              <input
                className="text-input v3-queue-search"
                placeholder="搜原料名称 / 编码 / 供应商"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
            </div>
          </div>

          <div className="tbl-wrap">
            <table className="tbl v3-mat-table">
              <colgroup>
                <col style={{ width: '17%' }} />
                <col style={{ width: '11%' }} />
                <col style={{ width: '8%' }} />
                <col style={{ width: '8%' }} />
                <col style={{ width: '11%' }} />
                <col style={{ width: '10%' }} />
                <col style={{ width: '14%' }} />
                <col style={{ width: '21%' }} />
              </colgroup>
              <thead>
                <tr>
                  <th>物料 / 供应商</th>
                  <th className="num">现货 / 安全线</th>
                  <th className="num">14天需求</th>
                  <th className="num">有效缺口</th>
                  <th>在途 PO / ETA</th>
                  <th>齐套状态</th>
                  <th>受影响工单</th>
                  <th>已审批替代料操作</th>
                </tr>
              </thead>
              <tbody>
                {filteredMaterials.map((m) => {
                  const alt = m.alternate;
                  const truthSt = m.truth_status || m.status;
                  const trueGap = m.true_effective_gap ?? m.effective_gap;
                  const qmsQty = m.qms_quarantined_qty ?? 0;
                  const qmsMos = m.qms_blocked_mos ?? [];
                  const mergedMos = Array.from(new Set([...qmsMos, ...m.affected_mo]));
                  const statusCls = truthSt === '质检隔离拦截' || truthSt === '真缺料' || truthSt === '缺料'
                    ? 'pill pill-risk'
                    : truthSt === '在途已覆盖'
                      ? 'pill pill-info'
                      : truthSt === '低于安全库存'
                        ? 'pill pill-warn'
                        : 'pill pill-ok';
                  return (
                    <tr key={m.material_id} className={highlightAlert === 'ALT-MAT' && search && (m.material_id.includes(search) || m.material_name.includes(search)) ? 'is-highlight-row' : ''} data-material-row={m.material_id}>
                      <td>
                        <strong>{m.material_name}</strong>
                        <div className="v3-cell-sub tnum">
                          <TraceNumber traceRef={`kitting:${m.material_id}:main`} title="点击查看 FEFO 批次分配与齐套扣减链">
                            <span>{m.material_id}</span>
                          </TraceNumber>
                          {' '}· {m.material_type} · {m.supplier}
                        </div>
                      </td>
                      <td className="num tnum">
                        <strong className={m.on_hand < m.safety_stock ? 'is-risk-txt' : ''}>{fmtNum(m.on_hand, 0)}</strong>
                        <span className="v3-cell-sub"> / {fmtNum(m.safety_stock, 0)} {m.unit}</span>
                      </td>
                      <td className="num tnum">{fmtNum(m.plan_week_demand, 0)} {m.unit}</td>
                      <td className="num tnum">
                        <TraceNumber traceRef={`kitting:${m.material_id}:main`} title="点击查看扣减在途与 QMS 隔离后的 FEFO 批次明细">
                          {trueGap > 0 ? (
                            <strong className="is-risk-txt">-{fmtNum(trueGap, 0)} {m.unit}</strong>
                          ) : m.in_transit_covered ? (
                            <span style={{ color: '#1d4ed8', fontWeight: 600 }}>0（在途覆盖）</span>
                          ) : (
                            <span className="is-ok-txt">0</span>
                          )}
                        </TraceNumber>
                      </td>
                      <td className="tnum">
                        {m.in_transit > 0 ? (
                          <div>
                            <strong>{fmtNum(m.in_transit, 0)} {m.unit}</strong>
                            <div className="v3-cell-sub">ETA {m.eta_date || '待确认'}</div>
                          </div>
                        ) : (
                          <span className="v3-cell-sub">无在途 PO</span>
                        )}
                      </td>
                      <td>
                        <span className={statusCls}>
                          {truthSt} ({m.kitting_pct}%)
                        </span>
                        {qmsQty > 0 && (
                          <div className="v3-cell-sub" style={{ color: '#7c3aed', fontWeight: 600 }}>
                            QMS 隔离 {fmtNum(qmsQty, 0)} {m.unit}
                          </div>
                        )}
                      </td>
                      <td className="tnum v3-wrap-cell v3-mo-wrap" title={mergedMos.join(' / ')}>
                        {mergedMos.length ? mergedMos.slice(0, 3).map((mo) => (
                          qmsMos.includes(mo) ? `${mo}(QMS)` : mo
                        )).join(' / ') : '—'}
                      </td>
                      <td>
                        {alt ? (
                          <div className="v3-alt-cell">
                            <div className="v3-alt-info">
                              <strong title={alt.alt_material_name}>{alt.alt_material_name}</strong>
                              <small>
                                可用 {fmtNum(alt.available_qty, 0)}{alt.unit} · {alt.cost_delta_pct >= 0 ? '+' : ''}{alt.cost_delta_pct}%
                              </small>
                            </div>
                            <button
                              className={`btn btn-xs ${alt.is_enabled ? 'btn-warn-outline' : 'btn-primary'}`}
                              disabled={togglingMid === m.material_id}
                              onClick={() => { void handleToggleAlternate(m); }}
                            >
                              {togglingMid === m.material_id
                                ? '重算中…'
                                : alt.is_enabled ? '撤销替代' : '启用替代料'}
                            </button>
                          </div>
                        ) : truthSt === '真缺料' || truthSt === '质检隔离拦截' || truthSt === '低于安全库存' || m.status === '缺料' ? (
                          <button
                            type="button"
                            className="btn btn-xs btn-warn-outline"
                            disabled={overridingMid === m.material_id}
                            data-material-override-btn={m.material_id}
                            onClick={() => {
                              setMatOverrideTarget(m);
                              setMatRelaxPct(30);
                              setMatEtaDate('');
                              setMatOverrideReason('');
                            }}
                          >
                            {overridingMid === m.material_id ? '处置中…' : '放宽安全垫 / 催料改 ETA'}
                          </button>
                        ) : (
                          <span className="v3-cell-sub">{truthSt === '在途已覆盖' ? '等待在途到货' : '无需替代'}</span>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {matOverrideTarget && (
        <div className="modal-backdrop" onClick={() => setMatOverrideTarget(null)}>
          <div className="modal-card" style={{ maxWidth: 520 }} onClick={(e) => e.stopPropagation()} data-modal="material-override">
            <div className="modal-head">
              <div>
                <strong>物控缺料处置 · {matOverrideTarget.material_name}</strong>
                <small style={{ display: 'block', color: '#64748b', marginTop: 2 }}>{matOverrideTarget.material_id} · 供应商 {matOverrideTarget.supplier} · 当前安全线 {fmtNum(matOverrideTarget.safety_stock, 0)} {matOverrideTarget.unit}</small>
              </div>
              <button type="button" className="link-btn" onClick={() => setMatOverrideTarget(null)}>关闭</button>
            </div>
            <div className="modal-body">
              <div className="v3-gov-form">
                <label className="v3-gov-field">
                  <span>临时放宽安全垫比例（%）</span>
                  <input type="number" className="text-input tnum" min={0} max={80} step={5} value={matRelaxPct} onChange={(e) => setMatRelaxPct(Math.max(0, Math.min(80, Number(e.target.value) || 0)))} data-mat-relax-pct="1" />
                </label>
                <label className="v3-gov-field">
                  <span>催料后预计到货日 ETA（可选）</span>
                  <input type="date" className="text-input" value={matEtaDate} onChange={(e) => setMatEtaDate(e.target.value)} data-mat-new-eta="1" />
                </label>
                <label className="v3-gov-field is-grow">
                  <span>处置说明（原因）</span>
                  <input type="text" className="text-input" placeholder="例：供应商已确认提前 2 天到货，同步放宽安全垫释放受阻工单" value={matOverrideReason} onChange={(e) => setMatOverrideReason(e.target.value)} data-mat-reason="1" />
                </label>
              </div>
              <div className="sub-text" style={{ marginTop: 8 }}>提交后将按最新库存余额与 ETA 重新校核 BOM 齐套并重排 APS；前端不再写死固定 30%，也不再用“一刀切清缺口”的假动作。</div>
              <div className="v3-gov-actions" style={{ marginTop: 12 }}>
                <button type="button" className="btn btn-primary" disabled={overridingMid === matOverrideTarget.material_id} onClick={() => void handleSubmitMaterialOverride()} data-mat-override-submit="1">
                  {overridingMid === matOverrideTarget.material_id ? '重算中…' : '确认处置并重算齐套 / APS'}
                </button>
                <button type="button" className="btn btn-soft" onClick={() => setMatOverrideTarget(null)}>取消</button>
              </div>
            </div>
          </div>
        </div>
      )}
      <PlanBranchDiffModal
        open={Boolean(ssBranch)}
        branch={ssBranch}
        onClose={() => setSsBranch(null)}
        onBranchChange={(next) => setSsBranch(next)}
        onMerged={() => {
          refreshAll();
        }}
      />
    </div>
  );
}
