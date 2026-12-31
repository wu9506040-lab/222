import FvaAuditCard from '../components/FvaAuditCard';
import { ForecastBenchmarkStrip } from '../components/demand/ForecastBenchmarkStrip';
import ActiveFeaturesStrip from '../components/ActiveFeaturesStrip';
import PlanBranchDiffModal, { type PlanBranchDiffRecord } from '../components/PlanBranchDiffModal';
import { isAbortError } from '../api/client';
import { useEffect, useMemo, useRef, useState, type CSSProperties, type ReactElement } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import {
  Area, Brush, CartesianGrid, ComposedChart, Line,
  ResponsiveContainer, Tooltip, XAxis, YAxis,
  ReferenceArea, ReferenceLine,
} from 'recharts';
import { apiDelete, apiGet, apiPost, apiPut, fmtNum } from '../api/client';
import { ChartTooltipCard, TooltipRow, fmtSignedQty as fmtSignedQtyBase, formatQtyAxis } from '../components/ChartUtils';
import { RichHoverCard } from '../components/RichHoverCard';
import { PageStateBanner } from '../components/common/PageStateBanner';
import { renderForecastSeamDivider, renderForecastZoneBg } from '../components/ForecastSeamOverlay';
import {
  type AggregationMode,
  type EffectiveGranularity,
  type GranularityChoice,
  granularityLabel,
  isPartialPeriod,
  pickVisibleHolidayIndices,
  quarterKeyOf,
  resolveGranularity,
  computeDualLayerAxisLayout,
  formatCalendarTickLabel,
  shouldShowBrush,
  validateDateRange,
} from '../utils/timeSeries';
import { useAppContext, useAsOfDate, useTerminology, useUnitConfig } from '../store/AppContext';
import { formatWeekRange, formatWeekTooltipTitle } from '../utils/weekFormat';

import {
  DEMAND_WINDOW_LABEL,
  addDaysIso,
  buildNiceTicks,
  ciBandLabel,
  monthKey,
  skuOfNode,
  windowSplit,
} from '../components/demand/demandHelpers';
import type {
  Activity,
  Board,
  ChartPoint,
  ConsensusLog,
  ConsensusPreview,
  DemandOverview,
  ForecastConfigData,
  Metric,
  NetReqSummary,
  PromoSimResult,
  RollingWindow,
  ScopeData,
  ScopeNode,
  SkuDetail,
  TreeFilter,
} from '../components/demand/demandTypes';
import { DemandEventsLedgerDrawer } from '../components/demand/DemandEventsLedgerDrawer';
import { DemandHistoryModal } from '../components/demand/DemandHistoryModal';
import { DemandNetReqDrawer } from '../components/demand/DemandNetReqDrawer';
import { DemandPromoSimModal } from '../components/demand/DemandPromoSimModal';
import { DemandWeekBlocksDrawer } from '../components/demand/DemandWeekBlocksDrawer';
import { DemandActivityModal } from '../components/demand/DemandActivityModal';
import { DemandScopeHeader } from '../components/demand/DemandScopeHeader';
import { DemandConsensusMatrix } from '../components/demand/DemandConsensusMatrix';

export default function DemandPage() {
  const { baseUom: _uom, rateUom: _rateUom } = useUnitConfig();
  const _t = useTerminology();
  const fmtSignedQty = (v: number, unit = _uom) => fmtSignedQtyBase(v, unit);
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const asOfDate = useAsOfDate();
  const {
    meta, version, setVersion, factory, selectedSku, setSelectedSku, refreshTick, refreshAll,
    pushToast, currentUser, simState, openGlobalSim, sandbox, runSandboxOp, platformCaps,
  } = useAppContext();
  const [overview, setOverview] = useState<DemandOverview | null>(null);
  const [loadError, setLoadError] = useState<string>('');
  const [scope, setScope] = useState<ScopeData | null>(null);
  const [board, setBoard] = useState<Board | null>(null);
  const [detail, setDetail] = useState<SkuDetail | null>(null);
  const [metric, setMetric] = useState<Metric>('qty');
  const [granularityChoice, setGranularityChoice] = useState<GranularityChoice>('month');
  const [aggMode, setAggMode] = useState<AggregationMode>('weekly_avg');
  const [rollingWindow, setRollingWindow] = useState<RollingWindow>(52);
  const [dateStart, setDateStart] = useState<string>('');
  const [dateEnd, setDateEnd] = useState<string>('');
  const isCustomDateRange = Boolean(dateStart || dateEnd);
  const dateCheck = validateDateRange(dateStart, dateEnd);
  const { histN, futureN } = windowSplit(rollingWindow);
  const [selectedNodeId, setSelectedNodeId] = useState('root');
  const [expanded, setExpanded] = useState<Set<string>>(new Set(['root']));
  const [treeSearch, setTreeSearch] = useState('');
  const [treeFilter, setTreeFilter] = useState<TreeFilter>('all');
  const [selectedWeek, setSelectedWeek] = useState('');
  const [draftCell, setDraftCell] = useState<Record<string, string>>({});
  const [busy, setBusy] = useState('');
  const [draftPreview, setDraftPreview] = useState<ConsensusPreview | null>(null);
  const [reasonCode, setReasonCode] = useState('PROMO');
  const [reasonText, setReasonText] = useState('');
  const [confirmFreeze, setConfirmFreeze] = useState(false);
  const [confirmThreshold, setConfirmThreshold] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [editLogs, setEditLogs] = useState<ConsensusLog[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [activityOpen, setActivityOpen] = useState(false);
  const [allActivities, setAllActivities] = useState<Activity[]>([]);
  const [actEditing, setActEditing] = useState<Activity | null>(null);
  const [actBusy, setActBusy] = useState(false);
  const [actForm, setActForm] = useState({ event_type: '促销', sku_id: '', start_week: '', end_week: '', pct: 10, reason: '', auto_adopt: true });
  const [pipelineBusy, setPipelineBusy] = useState(false);
  const [eventsOpen, setEventsOpen] = useState(false);
  const [ledgerOpen, setLedgerOpen] = useState(false);
  const [fcConfigOpen, setFcConfigOpen] = useState(false);
  const [demandCanvasTab, setDemandCanvasTab] = useState<'curve' | 'matrix'>('curve');
  const [matrixAggMode, setMatrixAggMode] = useState<'auto' | 'week' | 'month'>('month');
  const [hiddenDemandSeries, setHiddenDemandSeries] = useState<Set<string>>(() => new Set(['restored', 'yoy', 'delta', 'events'])); const [zeroBaseline, setZeroBaseline] = useState(true); const [showFeatStrip, setShowFeatStrip] = useState(false);
  const toggleDemandSeries = (key: string) => {
    setHiddenDemandSeries((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  };
  const [fcConfig, setFcConfig] = useState<ForecastConfigData | null>(null);
  const [fcForcedModel, setFcForcedModel] = useState('auto');
  const [fcStockoutRestore, setFcStockoutRestore] = useState(true);
  const [fcOutlier3Sigma, setFcOutlier3Sigma] = useState(true);
  const [fcPullforwardPct, setFcPullforwardPct] = useState(15);
  const [fcCiLevel, setFcCiLevel] = useState(90);
  const [fcSaving, setFcSaving] = useState(false);
  const [eventRows, setEventRows] = useState<Activity[]>([]);
  const [eventLoading, setEventLoading] = useState(false);
  const [manualStamp, setManualStamp] = useState('');
  const [ssDays, setSsDays] = useState<number | null>(null);
  const [transitDays, setTransitDays] = useState<number | null>(null);
  const [netReq, setNetReq] = useState<NetReqSummary | null>(null);
  const [netReqDrawerOpen, setNetReqDrawerOpen] = useState(false);
  const [blocksDrawerOpen, setBlocksDrawerOpen] = useState(false);
  const [skuSsOverrides, setSkuSsOverrides] = useState<Record<string, number>>({});
  // 整体按比例调整 + 多 SKU 临时促销测算状态
  const [bulkPct, setBulkPct] = useState<number>(10);
  const [promoOpen, setPromoOpen] = useState<boolean>(false);
  const [promoSkus, setPromoSkus] = useState<string[]>([]);
  const [promoLiftPct, setPromoLiftPct] = useState<number>(25);
  const [promoDiscount, setPromoDiscount] = useState<number>(0.92);
  const [promoCost, setPromoCost] = useState<number>(15000);
  const [promoName, setPromoName] = useState<string>('双旦多品联动大促');
  const [promoSim, setPromoSim] = useState<PromoSimResult | null>(null);
  const [promoBusy, setPromoBusy] = useState<boolean>(false);
  const [promoSkuSearch, setPromoSkuSearch] = useState<string>('');
  const [netReqOnlyPending, setNetReqOnlyPending] = useState<boolean>(true);
  const [demandBranch, setDemandBranch] = useState<PlanBranchDiffRecord | null>(null);
  const [branchBusy, setBranchBusy] = useState<boolean>(false);
  const urlIntentHandled = useRef(false);
  const activeVersion = meta?.enterprise.active_version || '';
  const effectiveVersion = version || overview?.version || activeVersion;
  const archived = Boolean(activeVersion && effectiveVersion && effectiveVersion !== activeVersion);
  useEffect(() => {
    const ctrl = new AbortController();
    apiGet<DemandOverview>('/demand/overview', { version: version || undefined, factory, mode: 'adj' }, { signal: ctrl.signal })
      .then((res) => { if (!ctrl.signal.aborted) setOverview(res); })
      .catch((e) => { if (!isAbortError(e) && !ctrl.signal.aborted) pushToast('err', `需求总览加载失败：${(e as Error).message}`); });
    return () => { ctrl.abort(); };
  }, [version, factory, refreshTick, pushToast]);
  useEffect(() => {
    if (!dateCheck.valid) {
      pushToast('err', dateCheck.error || '起止日期无效');
      return;
    }
    const ctrl = new AbortController();
    apiGet<ScopeData>('/demand/scope', {
      version: version || undefined,
      factory,
      horizon_weeks: futureN,
      start_date: dateStart || undefined,
      end_date: dateEnd || undefined,
    }, { signal: ctrl.signal })
      .then((res) => { if (!ctrl.signal.aborted) { setScope(res); setLoadError(''); } })
      .catch((e) => { if (!isAbortError(e) && !ctrl.signal.aborted) { const msg = (e as Error).message; setLoadError(msg); pushToast('err', `商品层级树加载失败：${msg}`); } });
    return () => { ctrl.abort(); };
  }, [version, factory, futureN, dateStart, dateEnd, refreshTick, pushToast]);
  useEffect(() => {
    if (!dateCheck.valid) return;
    const ctrl = new AbortController();
    apiGet<Board>('/demand/consensus', {
      version: version || undefined,
      factory,
      horizon_weeks: futureN,
      start_date: dateStart || undefined,
      end_date: dateEnd || undefined,
    }, { signal: ctrl.signal })
      .then((res) => {
        if (ctrl.signal.aborted) return;
        setBoard(res);
        setSelectedWeek((prev) => (prev && res.weeks.includes(prev) ? prev : res.weeks[0] || ''));
      })
      .catch((e) => { if (!isAbortError(e) && !ctrl.signal.aborted) { const msg = (e as Error).message; setLoadError(msg); pushToast('err', `S&OP 共识矩阵加载失败：${msg}`); } });
    return () => { ctrl.abort(); };
  }, [version, factory, futureN, dateStart, dateEnd, refreshTick, pushToast]);
  useEffect(() => {
    if (!selectedSku) return;
    let alive = true;
    apiGet<SkuDetail>(`/demand/skus/${selectedSku}`, { version: version || undefined, horizon_weeks: 12 })
      .then((res) => { if (alive) setDetail(res); })
      .catch(() => { if (alive) setDetail(null); });
    return () => { alive = false; };
  }, [selectedSku, version, refreshTick]);
  useEffect(() => {
    let alive = true;
    const skuKey = skuOfNode(selectedNodeId);
    apiGet<ForecastConfigData>('/demand/forecast-config', { factory, sku_id: skuKey })
      .then((res) => {
        if (!alive) return;
        setFcConfig(res);
        setFcForcedModel(res.preprocessing.forced_model || 'auto');
        setFcStockoutRestore(Boolean(res.preprocessing.stockout_restore));
        setFcOutlier3Sigma(Boolean(res.preprocessing.outlier_3sigma));
        setFcPullforwardPct(Math.round((res.preprocessing.pullforward_ratio ?? 0.15) * 100));
        setFcCiLevel(res.preprocessing.ci_level || 90);
      })
      .catch(() => { /* ignore */ });
    return () => { alive = false; };
  }, [factory, selectedNodeId, refreshTick]);
  async function handleSaveForecastConfig() {
    setFcSaving(true);
    try {
      const skuKey = skuOfNode(selectedNodeId);
      const res = await apiPut<{ snapshot_id: string; config: ForecastConfigData }>('/demand/forecast-config', {
        sku_id: skuKey,
        forced_model: fcForcedModel,
        enable_stockout_restore: fcStockoutRestore,
        enable_outlier_3sigma: fcOutlier3Sigma,
        pullforward_ratio: fcPullforwardPct / 100,
        ci_level: fcCiLevel,
        factory,
        actor: currentUser?.display_name || '需求计划员',
      });
      setFcConfig(res.config);
      refreshAll();
      pushToast('ok', `预测模型与白盒配置已生效（模型：${fcForcedModel === 'auto' ? '多模型自动赛马' : fcForcedModel} · 置信度 ${fcCiLevel}%）`);
    } catch (e: unknown) {
      pushToast('err', `预测配置保存失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setFcSaving(false);
    }
  }

  useEffect(() => {
    if (!overview || !scope || urlIntentHandled.current) return;
    const skuParam = searchParams.get('sku');
    const wkParam = searchParams.get('week');
    const openParam = searchParams.get('open');
    if (wkParam) { const normWk = wkParam.slice(0, 10); const wks = board?.weeks ?? []; setSelectedWeek(wks.length === 0 || wks.includes(normWk) ? normWk : (wks.filter((w) => w <= normWk).slice(-1)[0] || wks[0])); }
    if (openParam === 'ledger') setLedgerOpen(true);
    if (openParam === 'config') setFcConfigOpen(true);
    if (skuParam) {
      const normalized = skuParam.replace(/^(?:spu|sku):/i, '');
      setSelectedSku(normalized);
      setTreeSearch(normalized);
      const targetId = scope.nodes[`spu:${normalized}`]
        ? `spu:${normalized}`
        : scope.nodes[`sku:${normalized}`]
          ? `sku:${normalized}`
          : `spu:${normalized}`;
      setSelectedNodeId(targetId);
      const matchedRow = overview.skus.find((s) => s.sku_id === normalized);
      setExpanded((prev) => {
        const next = new Set(prev);
        next.add('root');
        if (matchedRow?.category) next.add(`cat:${matchedRow.category}`);
        return next;
      });
      urlIntentHandled.current = true;
    }
    if (searchParams.get('openEvents') === '1') {
      urlIntentHandled.current = true;
      void openEvents();
    }
  }, [overview, scope, searchParams, setSelectedSku]);

  useEffect(() => {
    const ac = new AbortController();
    apiGet<NetReqSummary>('/demand/net-requirements', {
      version: version || undefined,
      factory,
      safety_stock_days: ssDays ?? undefined,
      transit_lead_days: transitDays ?? undefined,
    }, { signal: ac.signal })
      .then((res) => {
        if (ac.signal.aborted) return;
        setNetReq(res);
      })
      .catch((e) => {
        if (!ac.signal.aborted && !isAbortError(e)) {
          pushToast('err', `净需求加载失败：${e instanceof Error ? e.message : String(e)}`);
        }
      });
    return () => ac.abort();
  }, [version, factory, ssDays, transitDays, refreshTick, pushToast]);

  useEffect(() => { setManualStamp(''); }, [effectiveVersion]);

  const activeBoard: Board | null = useMemo(() => {
    if (sandbox.active && sandbox.data?.demand_board) {
      return sandbox.data.demand_board as unknown as Board;
    }
    return board;
  }, [sandbox.active, sandbox.data, board]);

  const selectedNode = scope?.nodes[selectedNodeId] || scope?.tree || null;
  const selectedSkuId = skuOfNode(selectedNodeId) || selectedSku;
  const selectedRow = overview?.skus.find((s) => s.sku_id === selectedSkuId) || null;
  const isSkuScope = selectedNode?.level === 'spu' || selectedNode?.level === 'warehouse';
  const scopedRow = isSkuScope ? selectedRow : null;
  const scopedLabel = selectedNode?.level === 'root' ? '集团大盘' : (selectedNode?.label || '集团大盘');
  const scopedUnit = _uom;
  const selectedBlock = activeBoard?.blocks.find((b) => b.week_start === selectedWeek) || activeBoard?.blocks[0] || null;

  const nodeRatio = useMemo(() => {
    if (!selectedNode || !scope) return 1;
    if (selectedNode.level === 'warehouse') {
      const parent = scope.nodes[`spu:${skuOfNode(selectedNode.id)}`];
      return parent && parent.qty > 0 ? selectedNode.qty / parent.qty : 1;
    }
    return 1;
  }, [selectedNode, scope]);

  const nodeFilter = (row: { sku_id: string; category: string }): boolean => {
    if (!selectedNode || selectedNode.level === 'root') return true;
    if (selectedNode.level === 'category') return row.category === selectedNode.label;
    if (selectedNode.level === 'spu' || selectedNode.level === 'warehouse') return row.sku_id === skuOfNode(selectedNode.id);
    return true;
  };

  const anchorWeek = scope?.summary.anchor_week || board?.weeks[0] || asOfDate;
  const anchorYear = Number(anchorWeek.slice(0, 4)) || 2026;
  const customFcWeeks = (scope?.range_meta?.active || scope?.range_meta?.is_custom) && scope.range_meta.forecast_weeks?.length
    ? scope.range_meta.forecast_weeks
    : null;
  const futureWeeks = customFcWeeks || Array.from({ length: futureN }, (_, idx) => addDaysIso(anchorWeek, 7 * idx));
  const activeFutureN = futureWeeks.length;
  const futureWeekSet = new Set(futureWeeks);
  const ledgerRows = overview ? overview.skus.filter((s) => nodeFilter(s)) : [];
  const horizonRows = (scope?.flat_forecast ?? []).filter((r) => futureWeekSet.has(r.week_start) && nodeFilter(r));
  const horizonBySku = new Map<string, number>();
  horizonRows.forEach((r) => horizonBySku.set(r.sku_id, (horizonBySku.get(r.sku_id) ?? 0) + Number(r.current_qty || 0)));
  // 统一未来 N 周（默认 8 周）口径：大盘直接取共识矩阵一致的分块合计（与矩阵合计逐箱一致），
  // 单 SKU / 品类按同源周度明细逐周四舍五入，保证顶部 KPI、共识矩阵与「为什么是这个数」抽屉三处 0 误差。
  let ledgerBase = 0;
  let ledgerFactor = 0;
  let ledgerEvent = 0;
  let ledgerManual = 0;
  let ledgerPull = 0;
  let ledgerTotal = 0;
  const isRootLedger = !selectedNode || selectedNode.level === 'root';
  if (activeBoard && isRootLedger) {
    ledgerBase = activeBoard.blocks.reduce((acc, b) => acc + Number(b.base_qty || 0), 0);
    ledgerFactor = activeBoard.blocks.reduce((acc, b) => acc + Number(b.seasonal_qty || 0), 0);
    ledgerEvent = activeBoard.blocks.reduce((acc, b) => acc + Number(b.activity_qty || 0), 0);
    ledgerManual = activeBoard.blocks.reduce((acc, b) => acc + Number(b.manual_adj_qty || 0), 0);
    ledgerPull = activeBoard.blocks.reduce((acc, b) => acc + Number(b.pullforward_qty || 0), 0);
    ledgerTotal = activeBoard.blocks.reduce((acc, b) => acc + Number(b.consensus_qty || 0), 0);
  } else {
    const perWeek = new Map<string, { base: number; factor: number; activity: number; pull: number; total: number }>();
    horizonRows.forEach((r) => {
      const w = perWeek.get(r.week_start) || { base: 0, factor: 0, activity: 0, pull: 0, total: 0 };
      const curQ = Number(r.current_qty || 0); const baseQ = Number(r.baseline_qty || 0); const evt = Number(r.event_qty || 0);
      w.base += baseQ; w.activity += Math.max(0, evt); w.pull += Math.max(0, -evt); w.total += curQ;
      w.factor += r.factor_qty != null ? Number(r.factor_qty) : (curQ - baseQ - evt);
      perWeek.set(r.week_start, w);
    });
    perWeek.forEach((w) => {
      const bi = Math.round(w.base); const ai = Math.round(w.activity); const pi = Math.round(w.pull); const ti = Math.round(w.total);
      const fi = ti - bi - ai + pi;
      ledgerBase += bi; ledgerFactor += fi; ledgerEvent += ai; ledgerPull += pi; ledgerTotal += ti;
    });
  }
  const ledgerFormulaPlain = `基线 ${fmtNum(ledgerBase, 0)} + 季节/因子 ${fmtSignedQty(ledgerFactor)} + 活动 ${fmtSignedQty(ledgerEvent)}${ledgerManual !== 0 ? ` + 人工调整 ${fmtSignedQty(ledgerManual)}` : ''} − 促后透支 ${fmtNum(ledgerPull, 0)} = ${fmtNum(ledgerTotal, 0)}`;
  const ledgerTop = [...ledgerRows]
    .sort((a, b) => (horizonBySku.get(b.sku_id) ?? 0) - (horizonBySku.get(a.sku_id) ?? 0))
    .slice(0, 3);
  const ledgerAnomalies = [...ledgerRows]
    .filter((s) => s.status !== '停产' && (s.risk_level === '高' || s.pending_events > 0 || (s.wape_with_events ?? s.wape_baseline ?? 0) > 15))
    .sort((a, b) => (b.pending_events * 100 + (b.wape_with_events ?? b.wape_baseline ?? 0)) - (a.pending_events * 100 + (a.wape_with_events ?? a.wape_baseline ?? 0)))
    .slice(0, 3);

  const displayUnit = metric === 'amount' ? '万元' : scopedUnit;

  const chartData = useMemo<ChartPoint[]>(() => {
    if (!scope) return [];
    const amountFactor = metric === 'amount' ? ((selectedNode?.unit_price || scope.summary.avg_price || 0) / 10000) : 1;
    // 若用户选定自由起止日期，直接使用后端返回的真实历史周与延伸预测周；否则按滚动窗口生成连续周
    const weeksHist = (scope.range_meta?.active || scope.range_meta?.is_custom)
      ? (scope.range_meta.hist_weeks || [])
      : Array.from({ length: histN }, (_, idx) => addDaysIso(anchorWeek, -7 * (histN - idx)));
    const weeksFc = (scope.range_meta?.active || scope.range_meta?.is_custom)
      ? (scope.range_meta.forecast_weeks || [])
      : Array.from({ length: futureN }, (_, idx) => addDaysIso(anchorWeek, 7 * idx));

    const histRows = scope.flat_history.filter(nodeFilter);
    const histAllByWeek = new Map<string, number>();
    const histAgg = new Map<string, { actual: number; restored: number }>();
    histRows.forEach((r) => {
      histAllByWeek.set(r.week_start, (histAllByWeek.get(r.week_start) || 0) + r.actual_qty);
      if (!weeksHist.includes(r.week_start)) return;
      const cur = histAgg.get(r.week_start) || { actual: 0, restored: 0 };
      cur.actual += r.actual_qty;
      cur.restored += r.restored_qty;
      histAgg.set(r.week_start, cur);
    });
    const fcRows = scope.flat_forecast.filter(nodeFilter);
    const fcAgg = new Map<string, {
      baseline: number;
      current: number;
      sumHalf: number;
      sumHalfSq: number;
      skuCount: number;
      yoy: number;
      hasYoy: boolean;
    }>();
    fcRows.forEach((r) => {
      if (!weeksFc.includes(r.week_start)) return;
      const cur = fcAgg.get(r.week_start) || {
        baseline: 0, current: 0, sumHalf: 0, sumHalfSq: 0, skuCount: 0, yoy: 0, hasYoy: false,
      };
      cur.baseline += r.baseline_qty;
      cur.current += r.current_qty;
      const center = r.current_qty > 0 ? r.current_qty : r.baseline_qty;
      const loHalf = Math.max(0, center - r.ci_lower);
      const hiHalf = Math.max(0, r.ci_upper - center);
      const symHalf = (loHalf + hiHalf) / 2;
      cur.sumHalf += symHalf;
      cur.sumHalfSq += symHalf * symHalf;
      cur.skuCount += 1;
      if (r.yoy_qty != null) {
        cur.yoy += r.yoy_qty;
        cur.hasYoy = true;
      }
      fcAgg.set(r.week_start, cur);
    });
    const seasonAnchors = scope.season_anchors || {};
    const yoyShiftNotes = scope.yoy_shift_notes || {};
    const skuCategoryMap = new Map((overview?.skus ?? []).map((s) => [s.sku_id, s.category]));
    const activityMatchesNode = (act: Activity): boolean => {
      if (!selectedNode || selectedNode.level === 'root') return true;
      if (selectedNode.level === 'category') return skuCategoryMap.get(act.sku_id) === selectedNode.label;
      if (selectedNode.level === 'spu' || selectedNode.level === 'warehouse') return act.sku_id === skuOfNode(selectedNode.id);
      return true;
    };
    const points: ChartPoint[] = [];
    weeksHist.forEach((ws) => {
      const a = histAgg.get(ws) || { actual: 0, restored: 0 };
      const prevWk = addDaysIso(ws, -364);
      const prevRaw = histAllByWeek.get(prevWk);
      points.push({
        key: ws,
        label: ws,
        phase: 'history',
        actual: Number((a.actual * nodeRatio * amountFactor).toFixed(1)),
        restored: Number((a.restored * nodeRatio * amountFactor).toFixed(1)),
        baseline: null,
        consensus: null,
        band: null,
        upliftBand: null,
        dragBand: null,
        yoy: prevRaw != null && prevRaw > 0 ? Number((prevRaw * nodeRatio * amountFactor).toFixed(1)) : null,
        seasonAnchor: seasonAnchors[ws] ?? null,
        yoyShiftNote: yoyShiftNotes[ws] ?? '',
        eventDelta: 0,
        activityCount: 0,
        activities: [],
      });
    });
    weeksFc.forEach((ws) => {
      const a = fcAgg.get(ws) || {
        baseline: 0, current: 0, sumHalf: 0, sumHalfSq: 0, skuCount: 0, yoy: 0, hasYoy: false,
      };
      const block = activeBoard?.blocks.find((b) => b.week_start === ws);
      const sbRow = sandbox.active && (!selectedNode || selectedNode.level === 'root')
        ? activeBoard?.matrix.find((m) => m.week_start === ws)
        : undefined;
      const effCurrent = sbRow ? sbRow.consensus_qty : a.current;
      const scopedActs = block ? block.activities.filter(activityMatchesNode) : [];
      const incActs = scopedActs.filter((x) => x.included);
      const activityTotal = incActs.reduce((acc, x) => acc + x.delta_qty, 0);
      const baseScaled = Number((a.baseline * nodeRatio * amountFactor).toFixed(1));
      const consScaled = Number((effCurrent * nodeRatio * amountFactor).toFixed(1));
      const upliftBand: [number, number] | null = consScaled >= baseScaled ? [baseScaled, consScaled] : [baseScaled, baseScaled];
      const dragBand: [number, number] | null = consScaled < baseScaled ? [consScaled, baseScaled] : [baseScaled, baseScaled];
      // 组合风险对冲合成（rho=0.20）：单品保持原宽幅；多 SKU 汇总按弱相关方差合成并限制在合理波动带内，避免 80 品简单相加失真
      const rho = 0.2;
      const rawPortfolioHalf = a.skuCount <= 1
        ? a.sumHalf
        : Math.sqrt((1 - rho) * a.sumHalfSq + rho * a.sumHalf * a.sumHalf);
      const maxRelCap = a.skuCount <= 1 ? 0.35 : 0.16;
      const effHalf = Math.min(rawPortfolioHalf, Math.max(0, effCurrent) * maxRelCap);
      const bandLow = Math.max(0, (effCurrent - effHalf) * nodeRatio * amountFactor);
      const bandHigh = Math.max(0, (effCurrent + effHalf) * nodeRatio * amountFactor);
      points.push({
        key: ws,
        label: ws,
        phase: 'forecast',
        actual: null,
        restored: null,
        baseline: baseScaled,
        consensus: consScaled,
        band: [
          Number(bandLow.toFixed(1)),
          Number(bandHigh.toFixed(1)),
        ],
        upliftBand,
        dragBand,
        yoy: a.hasYoy ? Number((a.yoy * nodeRatio * amountFactor).toFixed(1)) : null,
        seasonAnchor: seasonAnchors[ws] ?? null,
        yoyShiftNote: yoyShiftNotes[ws] ?? '',
        eventDelta: Number((activityTotal * nodeRatio * amountFactor).toFixed(1)),
        activityCount: incActs.length,
        activities: scopedActs,
      });
    });
    // 在最后一周历史实绩点（W49 11/30）补写纯绘图衔接点，让基线、共识、差值带与 P10–P90 置信带丝滑展开零断程（Tooltip 仍仅展示历史实绩）
    const lastHistPoint = [...points].reverse().find((p) => p.phase === 'history');
    if (lastHistPoint && lastHistPoint.actual != null) {
      lastHistPoint.baseline = lastHistPoint.actual;
      lastHistPoint.consensus = lastHistPoint.actual;
      lastHistPoint.band = [lastHistPoint.actual, lastHistPoint.actual];
      lastHistPoint.upliftBand = [lastHistPoint.actual, lastHistPoint.actual];
      lastHistPoint.dragBand = [lastHistPoint.actual, lastHistPoint.actual];
    }
    const effGran: EffectiveGranularity = resolveGranularity(granularityChoice, points.length);
    const effAgg: AggregationMode = effGran === 'week' ? 'sum' : aggMode;
    if (effGran === 'week') return points;
    const groups = new Map<string, ChartPoint[]>();
    points.forEach((p) => {
      const gk = effGran === 'quarter' ? quarterKeyOf(p.key) : monthKey(p.key);
      groups.set(gk, [...(groups.get(gk) || []), p]);
    });
    const aggregated = Array.from(groups.entries()).map<ChartPoint>(([gk, rows]) => {
      const bw = rows.length;
      const div = effAgg === 'weekly_avg' ? Math.max(1, bw) : 1;
      const sum = (pick: (p: ChartPoint) => number | null) => rows.reduce((acc, p) => acc + Number(pick(p) || 0), 0) / div;
      const history = rows.every((p) => p.phase === 'history');
      const mBase = history ? null : Number(sum((p) => p.baseline).toFixed(1));
      const mCons = history ? null : Number(sum((p) => p.consensus).toFixed(1));
      const hasYoy = rows.some((p) => p.yoy != null);
      const mAnchor = rows.find((p) => p.seasonAnchor)?.seasonAnchor ?? null;
      const partial = isPartialPeriod(effGran, bw);
      return {
        ...rows[0],
        key: effGran === 'quarter' ? gk : `${gk}-01`,
        label: gk,
        phase: history ? 'history' : 'forecast',
        actual: history ? Number(sum((p) => p.actual).toFixed(1)) : null,
        restored: history ? Number(sum((p) => p.restored).toFixed(1)) : null,
        baseline: mBase,
        consensus: mCons,
        band: history ? null : [Number(sum((p) => p.band?.[0] ?? 0).toFixed(1)), Number(sum((p) => p.band?.[1] ?? 0).toFixed(1))],
        upliftBand: !history && mBase != null && mCons != null ? (mCons >= mBase ? [mBase, mCons] : [mBase, mBase]) : null,
        dragBand: !history && mBase != null && mCons != null ? (mCons < mBase ? [mCons, mBase] : [mBase, mBase]) : null,
        yoy: hasYoy ? Number(sum((p) => p.yoy).toFixed(1)) : null,
        seasonAnchor: mAnchor,
        yoyShiftNote: rows.find((p) => p.yoyShiftNote)?.yoyShiftNote ?? '',
        eventDelta: sum((p) => p.eventDelta),
        activityCount: rows.reduce((acc, p) => acc + p.activityCount, 0),
        activities: rows.flatMap((p) => p.activities || []),
        bucketWeeks: bw,
        isPartial: partial,
      };
    });
    const lastHistBucket = [...aggregated].reverse().find((p) => p.phase === 'history');
    if (lastHistBucket && lastHistBucket.actual != null) {
      lastHistBucket.baseline = lastHistBucket.actual;
      lastHistBucket.consensus = lastHistBucket.actual;
      lastHistBucket.band = [lastHistBucket.actual, lastHistBucket.actual];
      lastHistBucket.upliftBand = [lastHistBucket.actual, lastHistBucket.actual];
      lastHistBucket.dragBand = [lastHistBucket.actual, lastHistBucket.actual];
    }
    return aggregated;
  }, [scope, activeBoard, overview, sandbox.active, selectedNodeId, selectedNode, granularityChoice, aggMode, metric, nodeRatio, histN, futureN, anchorWeek, anchorYear]);

  const isRangeCustom = Boolean(scope?.range_meta?.active || scope?.range_meta?.is_custom);
  const rawHistWeeks = isRangeCustom ? (scope?.range_meta?.hist_weeks?.length ?? histN) : histN;
  const rawFcWeeks = isRangeCustom ? (scope?.range_meta?.forecast_weeks?.length ?? futureN) : futureN;
  const rawWeekSpan = rawHistWeeks + rawFcWeeks;
  const granularity: EffectiveGranularity = resolveGranularity(granularityChoice, rawWeekSpan);
  const effectiveAgg: AggregationMode = granularity === 'week' ? 'sum' : aggMode;

  const histPointCount = chartData.filter((p) => p.phase === 'history').length;
  const totalPointCount = chartData.length;
  const seamFrac = totalPointCount > 1
    ? Math.max(0.04, Math.min(0.96, (Math.max(1, histPointCount) - 0.5) / (totalPointCount - 1)))
    : 0.5;
  const yAxisCfg = useMemo(() => {
    const vals: number[] = [];
    const showBand = !hiddenDemandSeries.has('band');
    const showYoy = !hiddenDemandSeries.has('yoy');
    chartData.forEach((p) => {
      const seriesVals = [
        p.actual,
        p.restored,
        p.consensus,
        p.baseline,
        showBand ? (p.band?.[0] ?? null) : null,
        showBand ? (p.band?.[1] ?? null) : null,
        showYoy ? p.yoy : null,
      ];
      seriesVals.forEach((v) => {
        if (v != null && Number.isFinite(v)) vals.push(Number(v));
      });
    });
    const maxV = vals.length ? Math.max(...vals) : 100;
    const minV = vals.length ? Math.min(...vals) : 0;
    const pad = Math.max((maxV - minV) * 0.12, Math.abs(maxV) * 0.025, 1);
    return buildNiceTicks(zeroBaseline ? 0 : Math.max(0, minV - pad), maxV + pad, 5);
  }, [chartData, hiddenDemandSeries, zeroBaseline]);

  const visibleSkuIds = useMemo(() => {
    if (!overview) return new Set<string>();
    const kw = treeSearch.trim().toLowerCase();
    return new Set(
      overview.skus
        .filter((s) => {
          const wape = s.wape_with_events ?? s.wape_baseline ?? 0;
          if (treeFilter === 'exception' && s.pending_events === 0 && wape <= 15) return false;
          if (treeFilter === 'highbias' && wape <= 15) return false;
          return !kw || `${s.sku_name}${s.sku_id}${s.category}`.toLowerCase().includes(kw);
        })
        .map((s) => s.sku_id),
    );
  }, [overview, treeFilter, treeSearch]);

  if (!overview || !scope || !activeBoard) {
    return loadError
      ? <PageStateBanner error={loadError} errorTitle="销售预测工作台加载失败" onRetry={() => { setLoadError(''); refreshAll(); }} />
      : <div className="empty-state"><div>正在加载销售预测工作台…</div></div>;
  }
  const effectiveBoard = activeBoard;

  const summary = scope.summary;
  const total8 = ledgerTotal;
  const total8AmountWan = (() => {
    if (isRootLedger) {
      const rawQty = horizonRows.reduce((acc, r) => acc + Number(r.current_qty || 0), 0);
      const rawAmt = horizonRows.reduce((acc, r) => {
        const up = scope.nodes[`spu:${r.sku_id}`]?.unit_price || summary.avg_price || 0;
        return acc + Number(r.current_qty || 0) * up;
      }, 0);
      if (rawQty > 0 && rawAmt > 0) {
        return Number(((rawAmt * (ledgerTotal / rawQty)) / 10000).toFixed(1));
      }
    }
    const unitPrice = selectedNode?.unit_price || summary.avg_price || 0;
    return Number(((ledgerTotal * nodeRatio * unitPrice) / 10000).toFixed(1));
  })();
  const ciLabel = ciBandLabel(fcCiLevel);
  const scopeWape = selectedNode?.wape ?? summary.wape_4w;
  const scopeSkuCount = selectedNode?.level === 'category'
    ? selectedNode.children.length
    : selectedNode?.level === 'root' || !selectedNode
      ? summary.sku_count
      : 1;
  const scopePending = selectedNode?.pending_events ?? summary.pending_events;
  const publishedStamp = (meta?.versions ?? []).find((v) => v.version === effectiveVersion)?.published_at || '';
  const stamp = manualStamp || publishedStamp;
  const riskCount = overview.skus.filter((s) => s.pending_events > 0 || (s.wape_with_events ?? s.wape_baseline ?? 0) > 15).length;

  async function refreshBoard() {
    const res = await apiGet<Board>('/demand/consensus', {
      version: version || undefined,
      factory,
      horizon_weeks: futureN,
      start_date: dateStart || undefined,
      end_date: dateEnd || undefined,
    });
    setBoard(res);
    setSelectedWeek((prev) => (prev && res.weeks.includes(prev) ? prev : res.weeks[0] || ''));
  }

  async function handleDecision(activity: Activity, decision: 'adopt' | 'reject') {
    setBusy(activity.event_id);
    try {
      await apiPost<{ new_status: string; total_impact: number }>(`/demand/events/${activity.event_id}/decision`, {
        decision,
        actor: currentUser?.display_name || '需求计划员',
        notes: decision === 'adopt' ? '共识会上纳入预测' : '共识会上忽略，不计入预测',
      });
      await refreshBoard();
      refreshAll();
      pushToast('ok', `${activity.event_id} 已${decision === 'adopt' ? '纳入' : '忽略'}，共识预测已实时重算`);
    } catch (e) {
      pushToast('err', `活动决策失败：${(e as Error).message}`);
    } finally {
      setBusy('');
    }
  }

  function draftWeeks(): string[] {
    return Object.keys(draftCell).filter((wk) => String(draftCell[wk] ?? '').trim() !== '');
  }

  function activeDraftWeek(): string {
    const ws = draftWeeks();
    if (!ws.length) return '';
    if (ws.includes(selectedWeek)) return selectedWeek;
    return ws[0];
  }

  async function runConsensusPreview() {
    if (!effectiveBoard) return;
    const ws = activeDraftWeek();
    if (!ws) {
      pushToast('warn', '请先在矩阵中修改任意周的共识预测草稿');
      return;
    }
    const value = Number(draftCell[ws]);
    if (!Number.isFinite(value) || value < 0) {
      pushToast('warn', '共识预测草稿必须是非负数字');
      return;
    }
    setBusy(`preview-${ws}`);
    try {
      const pv = await apiPost<ConsensusPreview>('/demand/consensus/preview', {
        version: effectiveBoard.version,
        week_start: ws,
        consensus_qty: value,
        sku_id: isSkuScope && selectedSkuId ? selectedSkuId : 'ALL',
      });
      setDraftPreview(pv);
      setSelectedWeek(ws);
      setConfirmFreeze(false);
      setConfirmThreshold(false);
      pushToast('ok', `试算完成（未落库）：人工调整 ${pv.manual_adj_qty >= 0 ? '+' : ''}${fmtNum(pv.manual_adj_qty, 0)} ${_uom}，较系统建议 ${pv.delta_pct_vs_auto >= 0 ? '+' : ''}${pv.delta_pct_vs_auto}%`);
    } catch (e) {
      pushToast('err', `草稿试算失败：${(e as Error).message}`);
    } finally {
      setBusy('');
    }
  }

  async function saveConsensusDraft(weekArg?: string) {
    if (!effectiveBoard) return;
    const ws = weekArg || activeDraftWeek();
    if (!ws) {
      pushToast('warn', '没有待保存的共识草稿');
      return;
    }
    const value = Number(draftCell[ws]);
    if (!Number.isFinite(value) || value < 0) {
      pushToast('warn', '共识预测必须是非负数字');
      return;
    }
    if (!reasonCode || !reasonText.trim()) {
      pushToast('warn', '请先选择原因码并填写原因说明（原因必填，禁止无理由改数）');
      return;
    }
    if (!draftPreview || draftPreview.week_start !== ws) {
      pushToast('warn', '请先点击「试算草稿」核对人工调整拆解与护栏提示，再保存生效');
      return;
    }
    const targetSku = isSkuScope && selectedSkuId ? selectedSkuId : 'ALL';
    setBusy(`cell-${ws}`);
    try {
      const res = await apiPut<Board>('/demand/consensus', {
        version: effectiveBoard.version,
        week_start: ws,
        consensus_qty: value,
        sku_id: targetSku,
        note: `${reasonCode} ${reasonText}`,
        reason_code: reasonCode,
        reason_text: reasonText,
        confirm_freeze: confirmFreeze,
        confirm_threshold: confirmThreshold,
        actor: currentUser?.display_name || '需求计划员',
      });
      setBoard(res);
      setDraftCell((prev) => { const next = { ...prev }; delete next[ws]; return next; });
      setDraftPreview(null);
      setReasonText('');
      refreshAll();
      pushToast('ok', `${targetSku === 'ALL' ? '集团' : targetSku} · ${formatWeekRange(ws, anchorYear)} 共识已保存并留痕，可随时在「变更历史」一键还原`);
      if (historyOpen) void loadConsensusHistory();
    } catch (e) {
      pushToast('err', `共识保存失败：${(e as Error).message}`);
    } finally {
      setBusy('');
    }
  }

  function discardDraft(weekArg?: string) {
    const ws = weekArg || activeDraftWeek();
    setDraftCell((prev) => { const next = { ...prev }; if (ws) delete next[ws]; else return {}; return next; });
    setDraftPreview(null);
    setConfirmFreeze(false);
    setConfirmThreshold(false);
  }

  async function loadConsensusHistory() {
    if (!effectiveBoard) return;
    setHistoryLoading(true);
    try {
      const res = await apiGet<{ items: ConsensusLog[] }>('/demand/consensus/history', { version: effectiveBoard.version, limit: 50 });
      setEditLogs(res.items || []);
    } catch (e) {
      pushToast('err', `变更历史加载失败：${(e as Error).message}`);
    } finally {
      setHistoryLoading(false);
    }
  }

  async function openConsensusHistory() {
    setHistoryOpen(true);
    await loadConsensusHistory();
  }

  async function handleRevertLog(logId: string) {
    setBusy(`revert-${logId}`);
    try {
      const res = await apiPost<Board>('/demand/consensus/revert', { log_id: logId, actor: currentUser?.display_name || '需求计划员' });
      setBoard(res);
      refreshAll();
      await loadConsensusHistory();
      pushToast('ok', `已一键还原变更 ${logId}，共识预测恢复至调整前状态`);
    } catch (e) {
      pushToast('err', `还原失败：${(e as Error).message}`);
    } finally {
      setBusy('');
    }
  }

  async function loadAllActivities() {
    try {
      const rows = await apiGet<Activity[]>('/demand/events', { side: 'all' });
      setAllActivities(rows || []);
    } catch {
      setAllActivities([]);
    }
  }

  async function openActivityManager() {
    setActivityOpen(true);
    setActEditing(null);
    const defaultSku = isSkuScope && selectedSkuId ? selectedSkuId : (overview?.skus.find((x) => x.status !== '停产')?.sku_id || '');
    setActForm({
      event_type: '促销',
      sku_id: defaultSku,
      start_week: effectiveBoard?.weeks[0] || '',
      end_week: effectiveBoard?.weeks[Math.min(2, Math.max(0, (effectiveBoard?.weeks.length || 1) - 1))] || '',
      pct: 10,
      reason: '',
      auto_adopt: true,
    });
    await loadAllActivities();
  }

  function editActivity(a: Activity) {
    setActEditing(a);
    const actWeeks = a.weeks && a.weeks.length > 0 ? new Set(a.weeks.map((w) => w.week_start)) : null;
    const baseSum = (scope?.flat_forecast ?? [])
      .filter((r) => r.sku_id === a.sku_id && (actWeeks ? actWeeks.has(r.week_start) : (r.week_start >= a.start_week && r.week_start <= a.end_week)))
      .reduce((acc, r) => acc + Number(r.baseline_qty || 0), 0);
    const denom = baseSum > 0 ? baseSum : Math.max(1, (a.weeks?.length || 1) * 100);
    setActForm({
      event_type: a.event_type,
      sku_id: a.sku_id,
      start_week: a.start_week,
      end_week: a.end_week,
      pct: Math.round((a.total_impact / denom) * 100),
      reason: a.reason || '',
      auto_adopt: a.status === '已采纳',
    });
  }

  async function submitActivityForm() {
    if (!effectiveBoard) return;
    if (!actForm.sku_id) { pushToast('warn', '请选择活动商品'); return; }
    if (!actForm.start_week || !actForm.end_week || actForm.end_week < actForm.start_week) {
      pushToast('warn', '结束周不得早于开始周');
      return;
    }
    if (!actForm.reason.trim()) { pushToast('warn', '商业活动原因必填（KB-008）'); return; }
    if (!Number.isFinite(actForm.pct) || actForm.pct === 0) { pushToast('warn', '请输入非零的影响幅度'); return; }
    const wks = effectiveBoard.weeks.filter((w) => w >= actForm.start_week && w <= actForm.end_week);
    if (!wks.length) { pushToast('warn', '所选周次区间内没有可用的预测周'); return; }
    const blockByWeek = new Map(effectiveBoard.blocks.map((b) => [b.week_start, b]));
    const skuFcByWeek = new Map(
      (scope?.flat_forecast ?? []).filter((r) => r.sku_id === actForm.sku_id).map((r) => [r.week_start, r]),
    );
    const weekly_deltas = wks.map((w) => {
      const sf = skuFcByWeek.get(w);
      const b = blockByWeek.get(w);
      // 以所选单 SKU 的统计基线为基数（避免拿集团大盘基数放大成超 ±50% 阈值被误转待审核）
      const base = sf && sf.baseline_qty > 0
        ? sf.baseline_qty
        : Math.max(100, b ? (b.base_qty + b.seasonal_qty + b.activity_qty - b.pullforward_qty) / Math.max(1, overview?.skus.length ?? 14) : 300);
      return { week_start: w, delta_qty: Math.round((base * actForm.pct) / 100) };
    });
    setActBusy(true);
    try {
      if (actEditing) {
        await apiPut(`/demand/events/${actEditing.event_id}`, {
          event_type: actForm.event_type,
          reason: actForm.reason,
          weekly_deltas,
          actor: currentUser?.display_name || '需求计划员',
          auto_adopt: actForm.auto_adopt,
        });
        pushToast('ok', `商业活动 ${actEditing.event_id} 已更新（${wks.length} 周），共识预测已重算`);
      } else {
        const res = await apiPost<{ event_id: string; status: string; total_impact: number }>('/demand/events', {
          sku_id: actForm.sku_id,
          event_type: actForm.event_type,
          reason: actForm.reason,
          weekly_deltas,
          owner: currentUser?.display_name || '需求计划员',
          source: '人工建单',
          auto_adopt: actForm.auto_adopt,
        });
        pushToast('ok', `已新建商业活动 ${res.event_id}（${actForm.start_week}~${actForm.end_week}，影响 ${fmtSignedQty(res.total_impact)}），状态 ${res.status}`);
      }
      setActEditing(null);
      await loadAllActivities();
      refreshAll();
    } catch (e) {
      pushToast('err', `活动保存失败：${(e as Error).message}`);
    } finally {
      setActBusy(false);
    }
  }

  async function cancelActivity(a: Activity) {
    setActBusy(true);
    try {
      await apiDelete(`/demand/events/${a.event_id}?actor=${encodeURIComponent(currentUser?.display_name || '需求计划员')}&reason=${encodeURIComponent('人工取消商业活动')}`);
      pushToast('ok', `活动 ${a.event_id} 已取消，不再计入共识预测`);
      await loadAllActivities();
      refreshAll();
    } catch (e) {
      pushToast('err', `活动取消失败：${(e as Error).message}`);
    } finally {
      setActBusy(false);
    }
  }

  async function handleBulkAdjust() {
    if (!effectiveBoard || !Number.isFinite(bulkPct) || Math.abs(bulkPct) < 0.1) {
      pushToast('warn', '请输入非零调整比例（如 +10 或 -5）');
      return;
    }
    const scopeType = selectedNode?.level === 'category' ? 'category' : (isSkuScope ? 'sku' : 'all');
    const scopeVal = selectedNode?.level === 'category' ? selectedNode.label : (isSkuScope ? selectedSkuId : '');
    setBusy('bulk');
    try {
      if (sandbox.active) {
        await runSandboxOp('demand_bulk_adjust', {
          version: effectiveBoard.version,
          scope_type: scopeType,
          scope_value: scopeVal,
          weeks: effectiveBoard.weeks,
          pct: bulkPct,
        });
        pushToast('ok', `沙箱态已完成 ${scopedLabel} ${bulkPct > 0 ? '+' : ''}${bulkPct}% 批量调参`);
        return;
      }
      const res = await apiPost<{ affected_sku_count: number; delta_qty: number; board: Board }>('/demand/bulk-adjust', {
        version: effectiveBoard.version,
        factory,
        scope_type: scopeType,
        scope_value: scopeVal,
        weeks: effectiveBoard.weeks,
        pct: bulkPct,
        actor: currentUser?.display_name || '需求计划员',
      });
      setBoard(res.board);
      refreshAll();
      pushToast('ok', `已对 ${scopedLabel}（${res.affected_sku_count} 个 SKU）按 ${bulkPct > 0 ? '+' : ''}${bulkPct}% 调整，净变动 ${fmtSignedQty(res.delta_qty, _uom)}`);
    } catch (e) {
      pushToast('err', `批量按比例调整失败：${(e as Error).message}`);
    } finally {
      setBusy('');
    }
  }

  async function runPromoPreview(
    skusIn = promoSkus,
    liftIn = promoLiftPct,
    discIn = promoDiscount,
    costIn = promoCost,
  ) {
    if (!effectiveBoard || skusIn.length === 0) {
      setPromoSim(null);
      return;
    }
    setPromoBusy(true);
    try {
      const res = await apiPost<PromoSimResult>('/demand/promo-simulate', {
        version: effectiveBoard.version,
        factory,
        sku_ids: skusIn,
        weeks: effectiveBoard.weeks.slice(0, 2),
        lift_pct: liftIn,
        discount_rate: discIn,
        promo_cost_yuan: costIn,
        promo_name: promoName,
      });
      setPromoSim(res);
    } catch (e) {
      pushToast('err', `促销测算失败：${(e as Error).message}`);
    } finally {
      setPromoBusy(false);
    }
  }

  async function handleApplyPromo() {
    if (!effectiveBoard || promoSkus.length === 0) return;
    setPromoBusy(true);
    try {
      const payload = {
        version: effectiveBoard.version,
        factory,
        sku_ids: promoSkus,
        weeks: effectiveBoard.weeks.slice(0, 2),
        lift_pct: promoLiftPct,
        discount_rate: promoDiscount,
        promo_cost_yuan: promoCost,
        promo_name: promoName,
        actor: currentUser?.display_name || '需求计划员',
      };
      if (sandbox.active) {
        await runSandboxOp('demand_promo_apply', payload);
        setPromoOpen(false);
        pushToast('ok', `已将多 SKU 促销「${promoName}」加入模拟推演沙箱`);
        return;
      }
      const res = await apiPost<PromoSimResult & { board: Board }>('/demand/promo-apply', payload);
      setBoard(res.board);
      setPromoOpen(false);
      refreshAll();
      const incRevYuan = res.summary.incremental_sales_revenue_yuan ?? res.summary.revenue_delta_yuan;
      pushToast('ok', `多 SKU 促销「${promoName}」已应用：增量 +${fmtNum(res.summary.incremental_qty, 0)} ${_uom}，增量销售金额 ${fmtSignedQty(incRevYuan, '元')}`);
    } catch (e) {
      pushToast('err', `应用促销失败：${(e as Error).message}`);
    } finally {
      setPromoBusy(false);
    }
  }

  async function handleSplit() {
    if (!effectiveBoard || !selectedBlock) return;
    setBusy('split');
    try {
      const res = await apiPost<{ total: number; children: { child_key: string; qty: number }[] }>('/demand/consensus/split', {
        version: effectiveBoard.version,
        week_start: selectedBlock.week_start,
        actor: currentUser?.display_name || '需求计划员',
      });
      pushToast('ok', `已按历史占比下拆 ${res.children.length} 个分仓 SKU，合计 ${fmtNum(res.total, 0)} ${_uom}并落库`);
    } catch (e) {
      pushToast('err', `下拆失败：${(e as Error).message}`);
    } finally {
      setBusy('');
    }
  }

  async function handlePublish() {
    if (!effectiveBoard) return;
    setBusy('publish');
    try {
      const woPayload = {
        version: effectiveBoard.version,
        factory,
        safety_stock_days: ssDays ?? netReq?.safety_stock_days ?? 7,
        transit_lead_days: transitDays ?? netReq?.transit_lead_days ?? 2,
        sku_safety_overrides: Object.keys(skuSsOverrides).length ? skuSsOverrides : undefined,
        actor: currentUser?.display_name || '需求计划员',
      };
      if (sandbox.active) {
        await runSandboxOp('demand_generate_wo', woPayload);
        pushToast('ok', '沙箱态已按最新净需求更新待排产工单并重算 APS');
        return;
      }
      const res = await apiPost<{ message: string; pending_order_count: number; total_net_qty: number; aps_otd_pct: number }>(
        '/demand/generate-work-orders',
        woPayload,
      );
      await apiPost<{ receipt_no: string; total_qty: number; message: string }>('/demand/consensus/publish', {
        version: effectiveBoard.version,
        weeks: effectiveBoard.weeks,
        actor: currentUser?.display_name || '需求计划员',
      });
      await refreshBoard();
      refreshAll();
      pushToast('ok', res.message);
    } catch (e) {
      pushToast('err', `发布排产失败：${(e as Error).message}`);
    } finally {
      setBusy('');
    }
  }

  async function handleRunPipeline() {
    if (pipelineBusy) return;
    setPipelineBusy(true);
    try {
      const res = await apiPost<{ version: string; version_name: string; computed_at: string; elapsed_ms: number; sku_count: number }>(
        '/demand/pipeline/run', { trigger_by: '需求工作台智能重算（草稿态）', actor: currentUser.display_name },
      );
      setManualStamp(res.computed_at.replace('T', ' ').slice(0, 19));
      setVersion(res.version);
      refreshAll();
      pushToast('ok', `草稿态重算完成：${res.version_name} · ${res.sku_count} 个 SKU · ${(res.elapsed_ms / 1000).toFixed(1)} 秒`);
    } catch (e) {
      pushToast('err', `智能重算失败：${(e as Error).message}`);
    } finally {
      setPipelineBusy(false);
    }
  }

  async function openEvents() {
    setEventsOpen(true);
    setEventLoading(true);
    try {
      const rows = await apiGet<Activity[]>('/demand/events', { status: '待审核', factory });
      setEventRows(rows);
    } catch {
      setEventRows([]);
    } finally {
      setEventLoading(false);
    }
  }

  async function openForecastBranchPreview(title: string, payload: Record<string, unknown>) {
    setBranchBusy(true);
    try {
      const res = await apiPost<{ branch?: PlanBranchDiffRecord }>('/plan-branches/compute', {
        kind: 'forecast_adjust',
        title,
        payload: { ...payload, factory },
        precision: 'fast',
        owner_role: currentUser?.role || '需求计划员',
        actor: currentUser?.display_name || '需求计划员',
      });
      if (res?.branch) {
        setDemandBranch(res.branch);
      } else {
        pushToast('ok', '已创建待确认分支，请前往决策中心审阅');
      }
    } catch (e) {
      pushToast('err', `生成分支失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setBranchBusy(false);
    }
  }

  function toggleExpand(id: string) {
    setExpanded((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  function selectNode(node: ScopeNode) {
    setSelectedNodeId(node.id);
    const sid = skuOfNode(node.id);
    if (sid) setSelectedSku(sid);
  }

  function openLedgerSku(skuId: string) {
    if (!scope) return;
    const node = Object.values(scope.nodes).find((n) => n.level === 'spu' && skuOfNode(n.id) === skuId);
    if (node) selectNode(node);
    setLedgerOpen(true);
  }

  function renderNode(node: ScopeNode, depth: number): ReactElement | null {
    const kw = treeSearch.trim().toLowerCase();
    const children = node.children || [];
    const childMatch = children.some((c) => `${c.label}${c.sub_label || ''}`.toLowerCase().includes(kw) || (c.children || []).some((cc) => `${cc.label}${cc.sub_label || ''}`.toLowerCase().includes(kw)));
    if (kw && !`${node.label}${node.sub_label || ''}`.toLowerCase().includes(kw) && !childMatch) return null;
    const sid = skuOfNode(node.id);
    if (sid && !visibleSkuIds.has(sid)) return null;
    const isOpen = expanded.has(node.id) || Boolean(kw);
    const isSelected = node.id === selectedNodeId;
    return (
      <div key={node.id} className="v3-tree-branch">
        <div
          className={`v3-tree-node is-${node.level} ${isSelected ? 'is-selected' : ''}`}
          style={{ paddingLeft: `${6 + depth * 13}px` }}
          role="treeitem"
          tabIndex={0}
          aria-selected={isSelected}
          onClick={() => selectNode(node)}
          onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); selectNode(node); } }}
        >
          <button
            type="button"
            className={`v3-tree-toggle ${isOpen ? 'is-open' : ''}`}
            aria-label={isOpen ? '收起' : '展开'}
            onClick={(e) => { e.stopPropagation(); if (children.length) toggleExpand(node.id); }}
          >
            {children.length ? (isOpen ? '▾' : '▸') : '·'}
          </button>
          <span className="v3-tree-label">
            <strong>{node.label}</strong>
            {node.sub_label && <small>{node.sub_label}</small>}
          </span>
          <span className="v3-tree-meta">
            {node.demand_class && <em>{node.demand_class}</em>}
            {node.wape != null && <em>误差 {node.wape}%</em>}
            {node.pending_events > 0 && <i className="v3-red-dot" title={`${node.pending_events} 条待确认活动`} />}
          </span>
        </div>
        {isOpen && children.map((child) => renderNode(child, depth + 1))}
      </div>
    );
  }

  const chartTooltip = ({ active, payload }: { active?: boolean; payload?: { payload?: ChartPoint }[] }) => {
    if (!active || !payload?.length) return null;
    const pt = payload[0]?.payload;
    if (!pt) return null;
    const weekActs = (pt.activities || []).slice(0, 4);
    const digits = metric === 'amount' ? 1 : 0;
    const netLift = pt.consensus != null && pt.baseline != null ? Number((pt.consensus - pt.baseline).toFixed(1)) : null;
    const netLiftPct = netLift != null && pt.baseline && pt.baseline > 0 ? Math.round((netLift / pt.baseline) * 1000) / 10 : null;
    const yoyBase = pt.phase === 'history' ? pt.actual : pt.consensus;
    const yoyPct = yoyBase != null && pt.yoy != null && pt.yoy > 0
      ? Math.round(((yoyBase - pt.yoy) / pt.yoy) * 1000) / 10
      : null;
    const ciWidthPct = pt.band && pt.baseline && pt.baseline > 0
      ? Math.round(((pt.band[1] - pt.band[0]) / pt.baseline) * 100)
      : null;
    const rows: TooltipRow[] = pt.phase === 'history'
      ? [
          { label: '实际销量', value: `${fmtNum(pt.actual, digits)} ${displayUnit}`, color: '#1e293b', bold: true },
          ...(pt.restored != null && pt.actual != null && Math.abs(pt.restored - pt.actual) > 0.5
            ? [{ label: '缺货还原需求', value: `${fmtNum(pt.restored, digits)} ${displayUnit}`, color: '#94a3b8' }]
            : []),
          ...(pt.yoy != null
            ? [{ label: '去年同期实绩', value: `${fmtNum(pt.yoy, digits)} ${displayUnit}${yoyPct != null ? ` (同比 ${yoyPct >= 0 ? '+' : ''}${yoyPct}%)` : ''}`, color: '#0d9488' }]
            : []),
        ]
      : [
          { label: '最终共识预测', value: `${fmtNum(pt.consensus, digits)} ${displayUnit}`, color: '#6d28d9', bold: true },
          ...(netLift != null
            ? [{
                label: netLift >= 0 ? '活动/因子/调整增量' : '促后透支/回落影响',
                value: `${fmtSignedQty(netLift, displayUnit)}${netLiftPct != null ? ` (${netLiftPct >= 0 ? '+' : ''}${netLiftPct}%)` : ''}`,
                color: netLift >= 0 ? '#d97706' : '#0284c7',
                bold: true,
              }]
            : []),
          ...(pt.yoy != null
            ? [{ label: '去年同期实绩 (YoY)', value: `${fmtNum(pt.yoy, digits)} ${displayUnit}${yoyPct != null ? ` (${yoyPct >= 0 ? '+' : ''}${yoyPct}%)` : ''}`, color: '#0d9488' }]
            : []),
          {
            label: `不确定性区间 (${ciLabel})`,
            value: pt.band ? `${fmtNum(pt.band[0], digits)} ~ ${fmtNum(pt.band[1], digits)} ${displayUnit}${ciWidthPct != null ? ` (±${Math.round(ciWidthPct / 2)}%)` : ''}` : '—',
            color: '#818cf8',
          },
          ...weekActs.map((a) => {
            const lbl = a.title || a.reason || a.event_type || '商业活动';
            return {
              label: `⚡ ${lbl.slice(0, 14)}${lbl.length > 14 ? '…' : ''}`,
              value: `${a.delta_qty >= 0 ? '+' : ''}${fmtNum(a.delta_qty, 0)} ${_uom} (${a.status})`,
              color: a.included ? '#d97706' : '#94a3b8',
            };
          }),
        ];
    const badgeParts: string[] = [];
    if (pt.seasonAnchor) badgeParts.push(pt.seasonAnchor.tag);
    if (pt.activityCount > 0) badgeParts.push(`${pt.activityCount} 个活动`);
    const noteParts: string[] = [];
    if (pt.seasonAnchor?.reason) noteParts.push(pt.seasonAnchor.reason);
    if (pt.yoyShiftNote) noteParts.push(pt.yoyShiftNote);
    if (pt.isPartial) {
      badgeParts.unshift(`不完整${granularity === 'quarter' ? '季' : '月'} · 仅含 ${pt.bucketWeeks} 周`);
      if (effectiveAgg === 'sum') {
        noteParts.unshift(`该${granularity === 'quarter' ? '季度' : '自然月'}仅包含 ${pt.bucketWeeks} 周，可切「周均」平滑对比`);
      }
    }
    return (
      <ChartTooltipCard
        theme="light"
        minWidth={302}
        title={
          granularity === 'quarter'
            ? `${pt.label} · ${pt.phase === 'history' ? '历史实绩' : '未来共识'}${effectiveAgg === 'weekly_avg' ? '（周均）' : ''}`
            : `${formatWeekTooltipTitle(pt.key, pt.phase, anchorWeek, granularity, '未来共识')}${effectiveAgg === 'weekly_avg' ? '（周均）' : ''}`
        }
        badge={badgeParts.length ? badgeParts.join(' · ') : undefined}
        badgeTone={pt.isPartial ? 'risk' : (pt.activityCount > 0 ? 'risk' : (pt.seasonAnchor?.tone === 'trough' ? 'neutral' : 'forecast'))}
        rows={rows}
        note={noteParts.length ? noteParts.join('；') : undefined}
        noteTone={pt.isPartial || pt.seasonAnchor?.tone === 'peak' ? 'warn' : 'neutral'}
      />
    );
  };

  const formulaBlock = selectedBlock;
  const selectedActivities = formulaBlock?.activities || [];

  return (
    <div className="v3-demand">
      {showFeatStrip ? <ActiveFeaturesStrip domain="demand_feature" onUpdated={() => refreshAll()} /> : <div style={{ display: 'flex', justifyContent: 'flex-end', marginBottom: 4 }}><button type="button" className="btn btn-xs btn-ghost" onClick={() => setShowFeatStrip(true)}>▸ 展开事件特征与调优配置</button></div>}
      <ForecastBenchmarkStrip benchmark={overview?.benchmark} />
      <FvaAuditCard
        onInspectSku={(sid) => {
          const normalized = sid.replace(/^(?:spu|sku):/i, '');
          setSelectedSku(normalized);
          const targetId = scope?.nodes[`spu:${normalized}`]
            ? `spu:${normalized}`
            : scope?.nodes[`sku:${normalized}`]
              ? `sku:${normalized}`
              : `spu:${normalized}`;
          setSelectedNodeId(targetId);
          const matchedRow = overview?.skus.find((s) => s.sku_id === normalized);
          setExpanded((prev) => {
            const next = new Set(prev);
            next.add('root');
            if (matchedRow?.category) next.add(`cat:${matchedRow.category}`);
            return next;
          });
          setDemandCanvasTab('matrix');
          pushToast('ok', `已切换至「${matchedRow ? `${matchedRow.sku_id} ${matchedRow.sku_name}` : normalized}」单品共识表`);
          window.setTimeout(() => {
            const el =
              document.querySelector('[data-consensus-matrix-card="1"]') ||
              document.querySelector('[data-consensus-gov="1"]') ||
              document.querySelector('[data-demand-tab="matrix"]');
            if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
          }, 80);
        }}
      />
      <DemandScopeHeader
        effectiveVersion={effectiveVersion} activeVersion={activeVersion} effectiveBoard={effectiveBoard} archived={archived}
        isCustomDateRange={isCustomDateRange} rollingWindow={rollingWindow} rawWeekSpan={rawWeekSpan}
        dateStart={dateStart} dateEnd={dateEnd} dateCheck={dateCheck}
        granularityChoice={granularityChoice} granularity={granularity} aggMode={aggMode} metric={metric}
        baseUom={_uom} stamp={stamp} pipelineBusy={pipelineBusy} busy={busy} factory={factory}
        selectedNode={selectedNode} scopeSkuCount={scopeSkuCount} futureN={futureN} activeFutureN={activeFutureN}
        fcConfig={fcConfig} isSkuScope={isSkuScope} selectedSkuId={selectedSkuId}
        total8AmountWan={total8AmountWan} total8={total8} scopeWape={scopeWape} summary={summary} scopePending={scopePending}
        setRollingWindow={setRollingWindow} setDateStart={setDateStart} setDateEnd={setDateEnd}
        setGranularityChoice={setGranularityChoice} setAggMode={setAggMode} setMetric={setMetric}
        setVersion={setVersion} setPromoOpen={setPromoOpen} runPromoPreview={runPromoPreview}
        handleRunPipeline={handleRunPipeline} refreshAll={refreshAll} handlePublish={handlePublish}
        openActivityManager={openActivityManager} openConsensusHistory={openConsensusHistory} openEvents={openEvents}
      />

      <div className="v3-demand-grid">
        <aside className="card v3-tree-card">
          <div className="card-head">
            <h3 className="card-title">商品与层级筛选</h3>
            <span className="v3-count">{visibleSkuIds.size} SKU</span>
          </div>
          <input
            className="text-input v3-tree-search"
            placeholder="搜索商品 / 编码 / 分仓"
            value={treeSearch}
            onChange={(e) => setTreeSearch(e.target.value)}
          />
          <div className="v3-tree-filters">
            <button className={`seg-btn ${treeFilter === 'all' ? 'active' : ''}`} onClick={() => setTreeFilter('all')}>全部</button>
            <button className={`seg-btn ${treeFilter === 'exception' ? 'active' : ''}`} onClick={() => setTreeFilter('exception')}>待处理异常</button>
            <button className={`seg-btn ${treeFilter === 'highbias' ? 'active' : ''}`} onClick={() => setTreeFilter('highbias')}>仅看高偏差</button>
          </div>
          <div className="v3-tree" role="tree">
            {renderNode(scope.tree, 0)}
          </div>
          <div className="v3-tree-foot">
            <span>误差 &gt; 15% 标红 · 红点=待确认活动</span>
            <span>{riskCount} 个异常 SKU</span>
          </div>
        </aside>

        <div className="v125-demand-main">
          <div className="v125-canvas-tabs" role="tablist" aria-label="销售预测主画布视角">
            <button
              type="button"
              role="tab"
              aria-selected={demandCanvasTab === 'curve'}
              className={`v125-canvas-tab ${demandCanvasTab === 'curve' ? 'active' : ''}`}
              data-demand-tab="curve"
              onClick={() => setDemandCanvasTab('curve')}
            >
              预测曲线与模型拆解
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={demandCanvasTab === 'matrix'}
              className={`v125-canvas-tab ${demandCanvasTab === 'matrix' ? 'active' : ''}`}
              data-demand-tab="matrix"
              onClick={() => setDemandCanvasTab('matrix')}
            >
              产销共识矩阵与对账
            </button>
            <span className="v125-canvas-tab-hint">范围：{scopedLabel} · 未来 {activeFutureN} 周</span>
          </div>

          {demandCanvasTab === 'curve' ? (
          <section className="card v3-forecast-card">
          <div className="card-head">
            <div>
              <h3 className="card-title">{isCustomDateRange ? `自定义区间需求预测曲线（${dateStart || '起'} ~ ${dateEnd || '止'}）` : `${DEMAND_WINDOW_LABEL[rollingWindow]}需求预测曲线${granularity !== 'week' ? `（按${granularityLabel(granularity)}${effectiveAgg === 'weekly_avg' ? '周均' : ''}）` : ''}`}</h3>
              <p className="v3-chart-subtitle">历史白区 / 未来浅蓝区 · 默认展示核心 3 层（实际 / 共识 / {ciLabel}）· 单位：{displayUnit} <button type="button" className="btn btn-xs btn-ghost" style={{ marginLeft: 6 }} onClick={() => setZeroBaseline((v) => !v)}>{zeroBaseline ? 'Y轴: 从0起(点击局部放大)' : 'Y轴: 非零局部放大(点击归0)'}</button></p>
            </div>
            <div className="v3-chart-head-tools">
              <button
                type="button"
                className={`btn btn-xs v3-insight-trigger ${(netReq?.pending_order_count ?? 0) > 0 ? 'is-risk' : 'is-zero'}`}
                data-open-demand-netreq="1"
                onClick={() => setNetReqDrawerOpen(true)}
                title="打开净需求与交期倒推、待排产工单池及多级 BOM 半成品建议单"
              >
                ⚠ 净缺口与待排池 <b className="tnum">{netReq?.pending_order_count ?? 0}</b>
              </button>
              <button
                type="button"
                className="btn btn-xs v3-insight-trigger is-ai"
                data-open-demand-ledger="1"
                onClick={() => setLedgerOpen(true)}
                title="打开白盒算账溯源与 Top 异常 SKU 归因"
              >
                ✦ AI 归因溯源
              </button>
              <button
                type="button"
                className="btn btn-xs v3-insight-trigger is-neutral"
                data-open-demand-blocks="1"
                onClick={() => setBlocksDrawerOpen(true)}
                title="打开当前选中周活动与需求构成拆解（Demand Building Blocks）"
              >
                📊 周次构成拆解
              </button>
              <button
                type="button"
                className={`btn btn-xs ${fcConfigOpen ? 'btn-primary' : 'btn-soft'}`}
                data-open-forecast-config="1"
                onClick={() => setFcConfigOpen((v) => !v)}
              >
                {fcConfigOpen ? '收起模型 ▴' : '模型配置 ⚙'}
              </button>
            </div>
          </div>
          {fcConfigOpen && fcConfig && (
            <div className="v3-fc-config-panel" data-forecast-config-panel="1">
              <div className="v3-fc-model-strip">
                <span className="v3-fc-label">
                  当前真实优选模型构成（共 {fcConfig.total_skus_modeled} 款在售商品独立回测择优
                  {(overview?.skus ?? []).filter((x) => x.status === '停产').length > 0
                    ? `，另 ${(overview?.skus ?? []).filter((x) => x.status === '停产').length} 款停产置零`
                    : ''}）：
                </span>
                <div className="v3-fc-model-chips">
                  {fcConfig.model_distribution.map((m) => (
                    <RichHoverCard
                      key={m.model_name}
                      as="span"
                      content={{
                        title: `${m.model_name}（覆盖 ${m.sku_count} 款 · ${m.share_pct}%）`,
                        badge: `平均误差率 ${m.avg_wape_pct}%`,
                        badgeTone: 'ok',
                        subtitle: m.description,
                        bullets: [`代表商品：${m.sample_skus.join('、')}`],
                      }}
                    >
                      <span className="v3-fc-model-chip tnum">
                        <strong>{m.model_name}</strong> {m.sku_count}款 ({m.share_pct}%) · 误差 {m.avg_wape_pct}%
                      </span>
                    </RichHoverCard>
                  ))}
                </div>
              </div>
              <div className="v3-fc-meta-line">
                <span>生效外部因子：<strong>{fcConfig.active_factors.join(' · ')}</strong></span>
                <span>历史预处理：缺货还原 <strong>{fcConfig.cleaning_stats.stockout_restored_records}</strong> 条 · 3σ平滑 <strong>{fcConfig.cleaning_stats.outlier_smoothed_records}</strong> 条 · 去重 <strong>{fcConfig.cleaning_stats.duplicate_filtered_records}</strong> 条</span>
              </div>
              <div className="v3-fc-controls">
                <label className="v3-fc-ctrl">
                  <span>预测模型策略</span>
                  <select className="v3-select" data-fc-model-select="1" value={fcForcedModel} onChange={(e) => setFcForcedModel(e.target.value)}>
                    {fcConfig.available_models.map((opt) => (
                      <option key={opt.value} value={opt.value}>{opt.label}</option>
                    ))}
                  </select>
                </label>
                <label className="v3-fc-ctrl is-check">
                  <input type="checkbox" checked={fcStockoutRestore} onChange={(e) => setFcStockoutRestore(e.target.checked)} />
                  <span>开启缺货销量还原</span>
                </label>
                <label className="v3-fc-ctrl is-check">
                  <input type="checkbox" checked={fcOutlier3Sigma} onChange={(e) => setFcOutlier3Sigma(e.target.checked)} />
                  <span>异常销量尖峰过滤 (3σ)</span>
                </label>
                <label className="v3-fc-ctrl">
                  <span>促后透支回落</span>
                  <input
                    type="number"
                    className="text-input tnum"
                    style={{ width: 62 }}
                    min={0}
                    max={45}
                    step={5}
                    value={fcPullforwardPct}
                    onChange={(e) => setFcPullforwardPct(Math.max(0, Math.min(45, Number(e.target.value) || 0)))}
                  />
                  <em>%</em>
                </label>
                <label className="v3-fc-ctrl">
                  <span>备货置信带</span>
                  <select className="v3-select" value={fcCiLevel} onChange={(e) => setFcCiLevel(Number(e.target.value))}>
                    <option value={80}>80% (P10–P90 紧凑)</option>
                    <option value={90}>90% (P5–P95 标准)</option>
                    <option value={95}>95% (P2–P98 稳健)</option>
                  </select>
                </label>
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  disabled={fcSaving}
                  data-fc-config-save="1"
                  onClick={() => void handleSaveForecastConfig()}
                >
                  {fcSaving ? '重算中…' : '保存预测配置并重算'}
                </button>
              </div>
            </div>
          )}
          <div className="v3-legend" data-demand-legend="1">
            {[
              { key: 'actual', cls: 'is-sales', label: '实际销量' },
              { key: 'restored', cls: 'is-restored', label: '缺货还原需求' },
              { key: 'yoy', cls: 'is-yoy', label: '去年同期 (YoY)' },
              { key: 'consensus', cls: 'is-consensus', label: '最终共识预测' },
              { key: 'uplift', cls: 'is-uplift', label: '活动/调整增量带' },
              { key: 'band', cls: 'is-band', label: `${ciLabel} 不确定性带` },
            ].map((item) => {
              const off = hiddenDemandSeries.has(item.key);
              return (
                <button
                  key={item.key}
                  type="button"
                  className={`v3-legend-btn ${off ? 'is-hidden' : ''}`}
                  data-legend-toggle={item.key}
                  title={off ? `点击显示「${item.label}」` : `点击隐藏「${item.label}」`}
                  onClick={() => toggleDemandSeries(item.key)}
                >
                  <i className={item.cls} />
                  {item.label}
                </button>
              );
            })}
            <span><i className="is-dot" />商业活动</span>
          </div>
          <div className="v3-demand-chart" style={{ '--seam': seamFrac } as CSSProperties}>
            <div className="v3-yaxis-unit">
              单位：{displayUnit}
            </div>

            <ResponsiveContainer width="100%" height="100%">
              <ComposedChart data={chartData} margin={{ top: 40, right: 22, left: 8, bottom: 18 }}>
                <defs>
                  <linearGradient id="demandCiGrad" x1="0" y1="0" x2="1" y2="0">
                    <stop offset="0%" stopColor="#8b5cf6" stopOpacity={0.12} />
                    <stop offset="100%" stopColor="#8b5cf6" stopOpacity={0.26} />
                  </linearGradient>
                  <linearGradient id="demandUpliftGrad" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor="#f59e0b" stopOpacity={0.34} />
                    <stop offset="100%" stopColor="#f59e0b" stopOpacity={0.09} />
                  </linearGradient>
                  <linearGradient id="demandDragGrad" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0%" stopColor="#0284c7" stopOpacity={0.22} />
                    <stop offset="100%" stopColor="#0284c7" stopOpacity={0.07} />
                  </linearGradient>
                </defs>
                <CartesianGrid strokeDasharray="3 3" vertical={false} stroke="#edf2f7" />
                {(() => {
                  const futurePts = chartData.filter((pt) => pt.phase === 'forecast');
                  const lastHist = [...chartData].reverse().find((pt) => pt.phase === 'history');
                  const firstFut = futurePts[0];
                  const lastFut = futurePts[futurePts.length - 1];
                  if (!firstFut || !lastFut) return null;
                  const useAnchorStart = Boolean(lastHist);
                  return (
                    <ReferenceArea
                      x1={useAnchorStart ? lastHist!.label : firstFut.label}
                      x2={lastFut.label}
                      ifOverflow="extendDomain"
                      shape={renderForecastZoneBg({
                        futureCount: futurePts.length,
                        hasBars: false,
                        anchorAtStart: useAnchorStart,
                        label: `未来共识预测（${activeFutureN >= 50 ? '未来 1 年' : `${activeFutureN} 周`}）`,
                      })}
                    />
                  );
                })()}
                {(() => {
                  const demandShowBrush = shouldShowBrush(chartData.length);
                  const visibleHolidays = pickVisibleHolidayIndices(
                    chartData.map((p) => p.seasonAnchor?.short),
                    chartData.length,
                  );
                  const demMaxTicks = granularity === 'month' && chartData.length <= 26 ? 26 : 11;
                  const demandAxisLayout = computeDualLayerAxisLayout(
                    chartData.map((p) => p.key),
                    demMaxTicks,
                  );
                  return (
                    <>
                      {demandAxisLayout.yearBoundaryIndices.map((bi) => (
                        <ReferenceLine
                          key={`dem-yr-sep-${chartData[bi].label}`}
                          x={chartData[bi].label}
                          stroke="#cbd5e1"
                          strokeDasharray="3 3"
                          strokeWidth={1}
                        />
                      ))}
                      <XAxis
                        dataKey="label"
                        tickLine={false}
                        axisLine={{ stroke: '#cbd5e1' }}
                        interval={0}
                        tickMargin={4}
                        height={demandShowBrush ? 64 : 52}
                        padding={{ left: 16, right: 14 }}
                        tick={(tickProps: { x?: number; y?: number; index?: number; payload?: { value?: string } }) => {
                          const tx = Number(tickProps.x ?? 0);
                          const ty = Number(tickProps.y ?? 0);
                          const val = String(tickProps.payload?.value ?? '');
                          const idx = typeof tickProps.index === 'number'
                            ? tickProps.index
                            : chartData.findIndex((p) => p.label === val);
                          const showTick = demandAxisLayout.visibleTickIndices.has(idx);
                          const yearTag = demandAxisLayout.yearAnchorByIndex.get(idx);
                          const pt = idx >= 0 ? chartData[idx] : undefined;
                          const anc = visibleHolidays.has(idx) ? pt?.seasonAnchor : null;
                          if (!showTick && !yearTag && !anc) return <g />;
                          const displayTick = pt
                            ? formatCalendarTickLabel(pt.key, granularity, pt.isPartial ? pt.bucketWeeks : undefined)
                            : val;
                          return (
                            <g transform={`translate(${tx},${ty})`}>
                              {showTick && (
                                <text
                                  x={0}
                                  y={11}
                                  textAnchor="middle"
                                  fill={pt?.isPartial ? '#94a3b8' : '#475569'}
                                  fontSize={10.5}
                                  fontWeight={yearTag ? 600 : 400}
                                  fontStyle={pt?.isPartial ? 'italic' : 'normal'}
                                >
                                  {displayTick}
                                </text>
                              )}
                              {yearTag && (
                                <text
                                  x={0}
                                  y={25}
                                  textAnchor="middle"
                                  fill="#0f172a"
                                  fontSize={10}
                                  fontWeight={700}
                                >
                                  {yearTag}
                                </text>
                              )}
                              {anc && (
                                <text
                                  x={0}
                                  y={yearTag ? 38 : 37}
                                  textAnchor="middle"
                                  fill={anc.tone === 'trough' ? '#0284c7' : '#d97706'}
                                  fontSize={9.5}
                                  fontWeight={700}
                                >
                                  {anc.short}
                                </text>
                              )}
                            </g>
                          );
                        }}
                      />
                    </>
                  );
                })()}
                <YAxis domain={yAxisCfg.domain} ticks={yAxisCfg.ticks} tick={{ fontSize: 10.5, fill: '#64748b' }} tickFormatter={(v: number) => formatQtyAxis(v)} tickLine={false} axisLine={false} width={52} />
                <Tooltip content={chartTooltip} cursor={{ stroke: '#7c3aed', strokeDasharray: '3 3' }} />
                {!hiddenDemandSeries.has('band') && (
                  <Area isAnimationActive={false} type="linear" dataKey="band" name={ciLabel} fill="url(#demandCiGrad)" stroke="none" activeDot={false} />
                )}
                {!hiddenDemandSeries.has('uplift') && (
                  <Area isAnimationActive={false} type="linear" dataKey="upliftBand" name="正向活动/调整增量" fill="url(#demandUpliftGrad)" stroke="none" activeDot={false} />
                )}
                {!hiddenDemandSeries.has('uplift') && (
                  <Area isAnimationActive={false} type="linear" dataKey="dragBand" name="促后透支/回落带" fill="url(#demandDragGrad)" stroke="none" activeDot={false} />
                )}
                {!hiddenDemandSeries.has('yoy') && (
                  <Line isAnimationActive={false} type="monotone" dataKey="yoy" name="去年同期实绩" stroke="#0d9488" strokeWidth={1.6} strokeDasharray="3 4" dot={false} activeDot={{ r: 3.5, fill: '#0d9488', stroke: '#fff', strokeWidth: 1.5 }} connectNulls />
                )}
                {!hiddenDemandSeries.has('actual') && (
                  <Line isAnimationActive={false} type="monotone" dataKey="actual" name="实际销量" stroke="#1e293b" strokeWidth={2.4} dot={false} activeDot={{ r: 4, fill: '#1e293b', stroke: '#fff', strokeWidth: 1.5 }} connectNulls={false} />
                )}
                {!hiddenDemandSeries.has('restored') && (
                  <Line isAnimationActive={false} type="monotone" dataKey="restored" name="缺货还原需求" stroke="#94a3b8" strokeWidth={1.6} strokeDasharray="6 4" dot={false} activeDot={{ r: 3.5, fill: '#94a3b8', stroke: '#fff', strokeWidth: 1.5 }} connectNulls={false} />
                )}
                {!hiddenDemandSeries.has('consensus') && (
                <Line
                  isAnimationActive={false}
                  type="monotone"
                  dataKey="consensus"
                  name="最终共识预测"
                  stroke="#6d28d9"
                  strokeWidth={2.6}
                  activeDot={{ r: 4.5, fill: '#6d28d9', stroke: '#fff', strokeWidth: 1.5 }}
                  dot={(props) => {
                    const point = props.payload as ChartPoint | undefined;
                    const cx = Number(props.cx || 0);
                    const cy = Number(props.cy || 0);
                    const idx = Number(props.index ?? 0);
                    if (!point || point.activityCount <= 0) return <g key={`act-empty-${cx}-${cy}`} />;
                    const dense = chartData.length > 28;
                    const r = dense ? 6.5 : 8.5;
                    const lift = dense ? (idx % 2 === 0 ? 12 : 24) : 16;
                    return (
                      <g
                        key={`act-dot-${point.key}`}
                        className="v3-activity-dot"
                        style={{ cursor: 'pointer' }}
                        onClick={() => {
                          setSelectedWeek(point.key);
                          setLedgerOpen(true);
                        }}
                      >
                        <title>{`${formatCalendarTickLabel(point.key, granularity)}：${point.activityCount} 个商业活动，点击查看构成`}</title>
                        <circle cx={cx} cy={cy - lift} r={r} fill="#f59e0b" stroke="#fff" strokeWidth={dense ? 1.5 : 2} />
                        <text x={cx} y={cy - lift + (dense ? 3 : 3.2)} textAnchor="middle" fill="#fff" fontSize={dense ? 8.5 : 9.5} fontWeight={700}>
                          {point.activityCount}
                        </text>
                      </g>
                    );
                  }}
                />
                )}
                {(() => {
                  const futurePts = chartData.filter((pt) => pt.phase === 'forecast');
                  const lastHist = [...chartData].reverse().find((pt) => pt.phase === 'history');
                  const firstFut = futurePts[0];
                  const lastFut = futurePts[futurePts.length - 1];
                  if (!firstFut || !lastFut) return null;
                  const useAnchorStart = Boolean(lastHist);
                  return (
                    <ReferenceArea
                      x1={useAnchorStart ? lastHist!.label : firstFut.label}
                      x2={lastFut.label}
                      isFront
                      ifOverflow="extendDomain"
                      shape={renderForecastSeamDivider({
                        futureCount: futurePts.length,
                        hasBars: false,
                        anchorAtStart: useAnchorStart,
                        minBadgeX: 78,
                        badgeText: `基准日 ${asOfDate.slice(5)}`,
                        badgeOffsetY: -22,
                      })}
                    />
                  );
                })()}
                {shouldShowBrush(chartData.length) && (
                  <Brush
                    dataKey="label"
                    height={20}
                    stroke="#6d28d9"
                    fill="#f8fafc"
                    travellerWidth={8}
                    tickFormatter={(v: unknown) => formatCalendarTickLabel(String(v ?? ''), granularity)}
                  />
                )}
              </ComposedChart>
            </ResponsiveContainer>
          </div>
          <div className="v3-phase-strip" style={{ '--seam': seamFrac } as CSSProperties}>
            <span className="is-history" style={{ flex: `${Math.max(0.14, seamFrac)} 1 0%`, minWidth: 108 }}>
              {seamFrac < 0.2 ? `历史（${rawHistWeeks}周）` : `历史实绩（近 ${rawHistWeeks} 周）`}
            </span>
            <span className="is-future" style={{ flex: `${Math.max(0.14, 1 - seamFrac)} 1 0%`, minWidth: 112 }}>
              {1 - seamFrac < 0.22 ? `预测（${activeFutureN}周）` : `未来预测与计划（未来 ${activeFutureN} 周）`}
            </span>
          </div>
          <div className="v3-demand-chart-foot">
            <span>当前范围：<strong>{scopedLabel}</strong> · {scopedRow ? `优选模型 ${scopedRow.selected_model || detail?.model_selection?.selected_model || 'LightGBM'}` : '集团组合预测'}</span>
            <span>未来 {activeFutureN} 周共识 <strong>{fmtNum(metric === 'amount' ? total8AmountWan : ledgerTotal, metric === 'amount' ? 1 : 0)} {displayUnit}</strong></span>
          </div>
          </section>
          ) : (
          <DemandConsensusMatrix
            effectiveBoard={effectiveBoard} scope={scope} isSkuScope={isSkuScope}
            selectedSkuId={selectedSkuId} selectedNode={selectedNode} scopedLabel={scopedLabel}
            nodeRatio={nodeRatio} nodeFilter={nodeFilter} baseUom={_uom} fmtSignedQty={fmtSignedQty}
            bulkPct={bulkPct} setBulkPct={setBulkPct} busy={busy} branchBusy={branchBusy} archived={archived}
            matrixAggMode={matrixAggMode} setMatrixAggMode={setMatrixAggMode}
            selectedWeek={selectedWeek} setSelectedWeek={setSelectedWeek}
            draftCell={draftCell} setDraftCell={setDraftCell} draftPreview={draftPreview} setDraftPreview={setDraftPreview}
            chartData={chartData} metric={metric} anchorYear={anchorYear}
            reasonCode={reasonCode} setReasonCode={setReasonCode} reasonText={reasonText} setReasonText={setReasonText}
            confirmFreeze={confirmFreeze} setConfirmFreeze={setConfirmFreeze}
            confirmThreshold={confirmThreshold} setConfirmThreshold={setConfirmThreshold}
            sampleEventHint={_t('sample_event_hint', '例：华东区双旦礼盒团购订单提前锁定，上调未来两周共识')}
            activeDraftWeek={activeDraftWeek} handleBulkAdjust={handleBulkAdjust}
            openForecastBranchPreview={openForecastBranchPreview} setBlocksDrawerOpen={setBlocksDrawerOpen}
            handleSplit={handleSplit} runConsensusPreview={runConsensusPreview}
            saveConsensusDraft={saveConsensusDraft} discardDraft={discardDraft} navigate={navigate}
          />
          )}
        </div>
      </div>

      <DemandNetReqDrawer
        open={netReqDrawerOpen}
        onClose={() => setNetReqDrawerOpen(false)}
        netReq={netReq}
        effectiveBoard={effectiveBoard}
        ssDays={ssDays}
        setSsDays={setSsDays}
        transitDays={transitDays}
        setTransitDays={setTransitDays}
        netReqOnlyPending={netReqOnlyPending}
        setNetReqOnlyPending={setNetReqOnlyPending}
        skuSsOverrides={skuSsOverrides}
        setSkuSsOverrides={setSkuSsOverrides}
        capLotLifecycle={platformCaps?.capabilities?.cap_lot_lifecycle ?? true}
        uom={_uom}
        busy={busy}
        onOpenRules={() => navigate('/config?tab=rules')}
        onPublish={() => { void handlePublish(); }}
      />

      <DemandWeekBlocksDrawer
        open={blocksDrawerOpen}
        onClose={() => setBlocksDrawerOpen(false)}
        formulaBlock={formulaBlock ?? null}
        anchorYear={anchorYear}
        blocks={effectiveBoard.blocks}
        selectedWeek={selectedWeek}
        onSelectWeek={setSelectedWeek}
        selectedActivities={selectedActivities}
        busy={busy}
        fmtSignedQty={fmtSignedQty}
        onDecision={(a, dec) => { void handleDecision(a, dec); }}
      />

      {simState.active && (
        <div className="v3-sim-note">
          全站平行推演中：当前页共识与曲线仍为正式版本，推演结果在顶部橙色横幅统一发布。
          <button className="btn btn-sm btn-soft" onClick={openGlobalSim}>查看推演草稿 →</button>
        </div>
      )}

      <DemandEventsLedgerDrawer
        eventsOpen={eventsOpen}
        onCloseEvents={() => setEventsOpen(false)}
        eventLoading={eventLoading}
        eventRows={eventRows}
        onEventDecision={(a, dec) => {
          void handleDecision(a, dec).then(() => setEventRows((rows) => rows.filter((x) => x.event_id !== a.event_id)));
        }}
        ledgerOpen={ledgerOpen}
        onCloseLedger={() => setLedgerOpen(false)}
        scopedRow={scopedRow ?? null}
        scopedLabel={scopedLabel}
        futureN={futureN}
        activeFutureN={activeFutureN}
        ledgerRows={ledgerRows}
        ledgerBase={ledgerBase}
        ledgerFactor={ledgerFactor}
        ledgerEvent={ledgerEvent}
        ledgerPull={ledgerPull}
        ledgerTotal={ledgerTotal}
        ledgerFormulaPlain={ledgerFormulaPlain}
        scopeWape={scopeWape}
        summaryFva={summary.fva}
        overviewVersion={overview.version}
        firstWeek={effectiveBoard.weeks[0]}
        detail={detail}
        ledgerTop={ledgerTop}
        ledgerAnomalies={ledgerAnomalies}
        horizonBySku={horizonBySku}
        anomalyFilters={effectiveBoard.anomaly_filters ?? []}
        selectedNode={selectedNode ?? null}
        uom={_uom}
        fmtSignedQty={fmtSignedQty}
        onOpenLedgerSku={openLedgerSku}
      />

      <DemandPromoSimModal
        open={promoOpen}
        onClose={() => setPromoOpen(false)}
        skus={overview.skus}
        promoSkus={promoSkus}
        setPromoSkus={setPromoSkus}
        promoSkuSearch={promoSkuSearch}
        setPromoSkuSearch={setPromoSkuSearch}
        promoName={promoName}
        setPromoName={setPromoName}
        promoLiftPct={promoLiftPct}
        setPromoLiftPct={setPromoLiftPct}
        promoDiscount={promoDiscount}
        setPromoDiscount={setPromoDiscount}
        promoCost={promoCost}
        setPromoCost={setPromoCost}
        promoSim={promoSim}
        promoBusy={promoBusy}
        sandboxActive={sandbox.active}
        uom={_uom}
        fmtSignedQty={fmtSignedQty}
        onPreview={(skus, lift, disc, cost) => { void runPromoPreview(skus, lift, disc, cost); }}
        onApply={() => { void handleApplyPromo(); }}
      />

      {/* 共识变更历史与一键还原 */}
      <DemandHistoryModal
        open={historyOpen}
        onClose={() => setHistoryOpen(false)}
        version={effectiveBoard.version}
        loading={historyLoading}
        editLogs={editLogs}
        busy={busy}
        onRevertLog={(logId) => void handleRevertLog(logId)}
      />

      {/* 商业活动与事件全生命周期管理 */}
      <DemandActivityModal
        open={activityOpen}
        onClose={() => setActivityOpen(false)}
        actForm={actForm}
        setActForm={setActForm}
        actEditing={actEditing}
        setActEditing={setActEditing}
        actBusy={actBusy}
        skus={overview?.skus ?? []}
        weeks={effectiveBoard.weeks}
        allActivities={allActivities}
        uom={_uom}
        fmtSignedQty={fmtSignedQty}
        onSubmit={() => void submitActivityForm()}
        onEditActivity={editActivity}
        onCancelActivity={(a) => void cancelActivity(a)}
      />

      <PlanBranchDiffModal
        open={Boolean(demandBranch)}
        branch={demandBranch}
        onClose={() => setDemandBranch(null)}
        onBranchChange={(next) => setDemandBranch(next)}
        onMerged={() => {
          setDemandBranch(null);
          pushToast('ok', '预测调整分支已合并生效');
          refreshAll();
        }}
      />
    </div>
  );
}
