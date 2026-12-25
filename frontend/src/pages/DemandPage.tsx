import { PlanVersionBar } from '../components/PlanVersionBar';
import FvaAuditCard from '../components/FvaAuditCard';
import ActiveFeaturesStrip from '../components/ActiveFeaturesStrip';
import TraceNumber from '../components/TraceNumber';
import PlanBranchDiffModal, { type PlanBranchDiffRecord } from '../components/PlanBranchDiffModal';
import { isAbortError } from '../api/client';
import { useEffect, useMemo, useRef, useState, type CSSProperties, type ReactElement } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import {
  Area, Brush, CartesianGrid, ComposedChart, Line,
  ResponsiveContainer, Tooltip, XAxis, YAxis,
  ReferenceArea, ReferenceLine,
} from 'recharts';
import { apiDelete, apiGet, apiPost, apiPut, exportDownloadUrl, fmtNum } from '../api/client';
import { ChartTooltipCard, TooltipRow, fmtSignedQty as fmtSignedQtyBase, formatQtyAxis } from '../components/ChartUtils';
import { RichHoverCard } from '../components/RichHoverCard';
import { SlideDrawer } from '../components/SlideDrawer';
import { TermTip } from '../components/TermTip';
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
  extractYear,
  formatCalendarTickLabel,
  shouldShowBrush,
  validateDateRange,
  zeroSafe,
} from '../utils/timeSeries';
import { useAppContext, useAsOfDate, useUnitConfig } from '../store/AppContext';
import { formatWeekRange, formatWeekTooltipTitle } from '../utils/weekFormat';

import {
  DEMAND_WINDOW_LABEL,
  activityId,
  addDaysIso,
  buildNiceTicks,
  ciBandLabel,
  monthKey,
  skuOfNode,
  weekLabel,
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
  MatrixRow,
  Metric,
  NetReqSummary,
  PromoSimResult,
  RollingWindow,
  ScopeData,
  ScopeNode,
  SkuDetail,
  TreeFilter,
} from '../components/demand/demandTypes';
import { DemandHistoryModal } from '../components/demand/DemandHistoryModal';
import { DemandActivityModal } from '../components/demand/DemandActivityModal';

export default function DemandPage() {
  const { baseUom: _uom, rateUom: _rateUom } = useUnitConfig();
  const fmtSignedQty = (v: number, unit = _uom) => fmtSignedQtyBase(v, unit);
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const asOfDate = useAsOfDate();
  const {
    meta, version, setVersion, factory, selectedSku, setSelectedSku, refreshTick, refreshAll,
    pushToast, currentUser, simState, openGlobalSim, sandbox, runSandboxOp,
  } = useAppContext();

  const [overview, setOverview] = useState<DemandOverview | null>(null);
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
  const [hiddenDemandSeries, setHiddenDemandSeries] = useState<Set<string>>(() => new Set());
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
  const [promoSkus, setPromoSkus] = useState<string[]>(['SKU-1002', 'SKU-1001']);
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
      .then((res) => { if (!ctrl.signal.aborted) setScope(res); })
      .catch((e) => { if (!isAbortError(e) && !ctrl.signal.aborted) pushToast('err', `商品层级树加载失败：${(e as Error).message}`); });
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
      .catch((e) => { if (!isAbortError(e) && !ctrl.signal.aborted) pushToast('err', `S&OP 共识矩阵加载失败：${(e as Error).message}`); });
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
    if (wkParam) setSelectedWeek(wkParam.slice(0, 10));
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
    let alive = true;
    apiGet<NetReqSummary>('/demand/net-requirements', {
      version: version || undefined,
      factory,
      safety_stock_days: ssDays ?? undefined,
      transit_lead_days: transitDays ?? undefined,
    })
      .then((res) => {
        if (!alive) return;
        setNetReq(res);
        if (ssDays === null && typeof res.safety_stock_days === 'number') {
          setSsDays(res.safety_stock_days);
        }
        if (transitDays === null && typeof res.transit_lead_days === 'number') {
          setTransitDays(res.transit_lead_days);
        }
      })
      .catch(() => {});
    return () => { alive = false; };
  }, [version, factory, ssDays, transitDays, refreshTick]);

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
    const perWeek = new Map<string, { base: number; factor: number; activity: number; pull: number }>();
    horizonRows.forEach((r) => {
      const w = perWeek.get(r.week_start) || { base: 0, factor: 0, activity: 0, pull: 0 };
      w.base += Number(r.baseline_qty || 0);
      w.factor += Number(r.factor_qty ?? Math.max(0, Number(r.current_qty || 0) - Number(r.baseline_qty || 0)));
      // 周度明细 event_qty 为净事件影响（含负向促后透支回落）：拆分列示，保证抽屉逐项可加总闭合
      const evt = Number(r.event_qty || 0);
      w.activity += Math.max(0, evt);
      w.pull += Math.max(0, -evt);
      perWeek.set(r.week_start, w);
    });
    perWeek.forEach((w) => {
      const bi = Math.round(w.base);
      const fi = Math.round(w.factor);
      const ai = Math.round(w.activity);
      const pi = Math.round(w.pull);
      ledgerBase += bi;
      ledgerFactor += fi;
      ledgerEvent += ai;
      ledgerPull += pi;
      ledgerTotal += bi + fi + ai - pi;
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
    return buildNiceTicks(Math.max(0, minV - pad), maxV + pad, 5);
  }, [chartData, hiddenDemandSeries]);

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

  if (!overview || !scope || !activeBoard) return <div className="empty-state"><div>正在加载销售预测工作台…</div></div>;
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
      <ActiveFeaturesStrip domain="demand_feature" onUpdated={() => refreshAll()} />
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
      <section className="v3-demand-versionbar">
        <div className="v3-version-left">
          <span className="pill pill-brand">当前生效版本</span>
          <strong className="tnum">{effectiveVersion || '—'}</strong>
          {effectiveBoard.locked && <span className="v3-lock-pill">🔒 基准只读</span>}
          <select
            className="ctx-select v3-select v3-window-select"
            aria-label="滚动时间区间"
            value={isCustomDateRange ? 'custom' : String(rollingWindow)}
            onChange={(e) => {
              const v = e.target.value;
              if (v === 'custom') return;
              setRollingWindow(Number(v) as RollingWindow);
              setDateStart('');
              setDateEnd('');
            }}
          >
            <option value="52">近2年（历史1年+预测1年）</option>
            <option value="26">未来半年（近 8 + 未来 26 周）</option>
            <option value="13">未来 3 个月（近 4 + 未来 13 周）</option>
            <option value="8">未来 2 个月（近 4 + 未来 8 周）</option>
            <option value="4">未来 1 个月（近 4 + 未来 4 周）</option>
            {isCustomDateRange && (
              <option value="custom">自定义区间（{rawWeekSpan} 周）</option>
            )}
          </select>
          <div className="v3-daterange-group" data-demand-daterange="1" style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
            <input
              type={dateStart ? 'date' : 'text'}
              placeholder="开始日期"
              onFocus={(e) => { e.currentTarget.type = 'date'; }}
              onBlur={(e) => { if (!e.currentTarget.value) e.currentTarget.type = 'text'; }}
              className="text-input"
              aria-label="自定义开始日期"
              title="自定义起止区间：开始日期"
              value={dateStart}
              onChange={(e) => setDateStart(e.target.value)}
              style={{ height: 28, fontSize: 12, padding: '0 6px', width: 112 }}
            />
            <span style={{ color: 'var(--muted)', fontSize: 12 }}>~</span>
            <input
              type={dateEnd ? 'date' : 'text'}
              placeholder="结束日期"
              onFocus={(e) => { e.currentTarget.type = 'date'; }}
              onBlur={(e) => { if (!e.currentTarget.value) e.currentTarget.type = 'text'; }}
              className="text-input"
              aria-label="自定义结束日期"
              title="自定义起止区间：结束日期"
              value={dateEnd}
              onChange={(e) => setDateEnd(e.target.value)}
              style={{ height: 28, fontSize: 12, padding: '0 6px', width: 112 }}
            />
            {isCustomDateRange && (
              <button
                type="button"
                className="btn btn-sm btn-ghost"
                onClick={() => { setDateStart(''); setDateEnd(''); }}
                title="恢复快捷滚动区间"
              >
                恢复滚动
              </button>
            )}
            {!dateCheck.valid && (
              <button
                type="button"
                className="btn btn-xs is-risk"
                data-date-swap-btn="1"
                onClick={() => { const s = dateStart; setDateStart(dateEnd); setDateEnd(s); }}
                title={dateCheck.error}
              >
                日期反向 · 点此对调
              </button>
            )}
          </div>
          <div className="seg-group" data-granularity-group="1">
            <button
              type="button"
              className={`seg-btn ${granularityChoice === 'auto' ? 'active' : ''}`}
              onClick={() => setGranularityChoice('auto')}
            >
              自动{granularityChoice === 'auto' ? `(${granularityLabel(granularity)})` : ''}
            </button>
            <button type="button" className={`seg-btn ${granularityChoice === 'week' ? 'active' : ''}`} onClick={() => setGranularityChoice('week')}>周</button>
            <button type="button" className={`seg-btn ${granularityChoice === 'month' ? 'active' : ''}`} onClick={() => setGranularityChoice('month')}>月</button>
            <button type="button" className={`seg-btn ${granularityChoice === 'quarter' ? 'active' : ''}`} onClick={() => setGranularityChoice('quarter')}>季</button>
          </div>
          {granularity !== 'week' && (
            <div className="seg-group" data-agg-mode-group="1" title="月/季视图可切为「周均」以消除残月与 4/5 周差异">
              <button type="button" className={`seg-btn ${aggMode === 'sum' ? 'active' : ''}`} onClick={() => setAggMode('sum')}>总量</button>
              <button type="button" className={`seg-btn ${aggMode === 'weekly_avg' ? 'active' : ''}`} onClick={() => setAggMode('weekly_avg')}>周均</button>
            </div>
          )}
          <div className="seg-group">
            <button className={`seg-btn ${metric === 'amount' ? 'active' : ''}`} onClick={() => setMetric('amount')}>金额 万元</button>
            <button className={`seg-btn ${metric === 'qty' ? 'active' : ''}`} onClick={() => setMetric('qty')}>数量 {_uom}</button>
          </div>
        </div>
        <div className="v3-demand-actions">
          <span className="v3-updated tnum">上次发布 {stamp ? stamp.replace('T', ' ').slice(5, 16) : '—'}</span>
          <button
            type="button"
            className="btn btn-sm btn-soft"
            onClick={() => {
              setPromoOpen(true);
              void runPromoPreview();
            }}
          >
            多 SKU 临时促销测算
          </button>
          <button className="btn btn-sm" disabled={pipelineBusy} onClick={() => void handleRunPipeline()}>
            {pipelineBusy ? '重算中…' : '智能重算（草稿态）'}
          </button>
          <PlanVersionBar domain="demand" onChanged={() => refreshAll()} />
            <button className="btn btn-sm btn-primary" disabled={busy === 'publish'} onClick={() => void handlePublish()}>
            {busy === 'publish' ? '生成排产中…' : '一键生成/更新生产工单'}
          </button>
          <button type="button" className="btn btn-sm btn-soft" onClick={() => { void openActivityManager(); }} data-open-activity-modal="1">
            + 商业活动管理
          </button>
          <button type="button" className="btn btn-sm btn-soft" onClick={() => { void openConsensusHistory(); }} data-open-consensus-history="1">
            变更历史
          </button>
          <a className="btn btn-sm" href={exportDownloadUrl('forecast', factory, effectiveVersion)}>导出</a>
        </div>
      </section>

      {archived && (
        <div className="banner banner-warn">
          正在查看历史归档版本 {effectiveVersion}，基线只读；切换回当前执行版可继续协同编辑。
          <button className="btn btn-sm" onClick={() => setVersion(activeVersion)}>返回当前执行版</button>
        </div>
      )}

      <section className="v3-scope-strip">
        <div className="v3-scope-item is-wide">
          <span>当前审阅范围</span>
          <strong>{selectedNode?.label || '集团大盘'}</strong>
          <small>{selectedNode?.demand_class || 'ABC-XYZ 全量'} · {scopeSkuCount} 个 SKU</small>
        </div>
        <RichHoverCard
          as="div"
          className="v3-scope-item"
          content={{
            title: `未来 ${futureN} 周共识预测总额`,
            badge: effectiveVersion || 'v1.7',
            formula: '共识预测 = 基础自然需求 + 季节增量 + 已采纳商业活动 − 促后透支回落',
            rows: [
              { label: '统计基线覆盖模型', value: fcConfig ? fcConfig.model_distribution.slice(0, 3).map((m) => `${m.model_name}(${m.sku_count})`).join(' / ') : '多模型自动赛马', tone: 'brand' },
              { label: '历史清洗处理', value: fcConfig ? `断货还原 ${fcConfig.cleaning_stats.stockout_restored_records} 条 · 3σ过滤 ${fcConfig.cleaning_stats.outlier_smoothed_records} 条` : '已开启缺货还原与异常过滤' },
            ],
            footer: '点击下方「模型与算法配置 ⚙」可人工切换模型或调整清洗开关',
          }}
        >
          <span>{isCustomDateRange ? `区间内 ${activeFutureN} 周预测总额` : `未来 ${activeFutureN} 周预测总额`}</span>
          <strong>
            <TraceNumber
              traceRef={isSkuScope && selectedSkuId ? `demand_week:${selectedSkuId}:main` : 'demand_total:all:main'}
              title="点击查看与当前范围 100% 同源的白盒预测公式链"
            >
              {fmtNum(metric === 'amount' ? total8AmountWan : total8, metric === 'amount' ? 1 : 0)} {metric === 'amount' ? '万元' : _uom}
            </TraceNumber>
          </strong>
        </RichHoverCard>
        <RichHoverCard
          as="div"
          className="v3-scope-item"
          content={{
            title: '近 4 周预测误差率',
            badge: `准确度 ${fmtNum(Math.max(0, 100 - scopeWape), 1)}%`,
            badgeTone: scopeWape <= 8 ? 'ok' : 'warn',
            formula: 'WAPE = ∑|实际销量 − 预测销量| ÷ ∑实际销量 × 100%',
            rows: [
              { label: '当前范围误差率', value: `${scopeWape}%`, tone: scopeWape <= 8 ? 'ok' : 'warn' },
              { label: '模型择优口径', value: '严格按时间截断留出回测，未到期未来周不计入' },
            ],
          }}
        >
          <span>近 4 周预测误差 (<TermTip term="WAPE" label="WAPE" />)</span><strong>{scopeWape}%</strong>
        </RichHoverCard>
        <RichHoverCard
          as="div"
          className="v3-scope-item"
          content={{
            title: '预测偏差 (Bias) 诊断',
            badge: summary.bias_state,
            badgeTone: Math.abs(summary.bias_4w) <= 2 ? 'ok' : 'warn',
            formula: 'Bias = ∑(预测销量 − 实际销量) ÷ ∑实际销量 × 100%',
            bullets: [
              '正值（> +2%）说明长期高估，容易导致产多积压与临期风险；',
              '负值（< -2%）说明长期低估，容易导致旺季断货欠单；',
              '±2% 以内为健康无偏状态。',
            ],
          }}
        >
          <span>报高/报低偏差</span><strong className={summary.bias_4w > 2 ? 'is-warn' : summary.bias_4w < -2 ? 'is-risk' : 'is-ok'}>{summary.bias_4w > 0 ? '+' : ''}{summary.bias_4w}% · {summary.bias_state}</strong>
        </RichHoverCard>
        <RichHoverCard
          as="div"
          className="v3-scope-item"
          content={{
            title: '人工干预增值 (FVA)',
            badge: summary.fva != null && summary.fva >= 0 ? '正增益' : '待核验',
            badgeTone: summary.fva != null && summary.fva >= 0 ? 'ok' : 'neutral',
            formula: 'FVA = 纯算法基线 WAPE − 人工协同调整后 WAPE（正值代表人工调得更准）',
            bullets: [
              '用于量化销售/计划团队人工干预是否真正提升了预测准度，避免“越调越偏”。',
            ],
          }}
        >
          <span>事件与共识贡献 (<TermTip term="FVA" label="FVA" />)</span><strong>{summary.fva != null ? `${summary.fva >= 0 ? '+' : ''}${summary.fva} pp` : '待核验'}</strong>
        </RichHoverCard>
        <button type="button" className="v3-scope-item is-action" onClick={() => void openEvents()}>
          <span>待确认商业活动</span><strong>{scopePending} 条 <i>→</i></strong>
        </button>
      </section>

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
              <p className="v3-chart-subtitle">历史白区 / 未来浅蓝区 · 缺货还原 · 最终共识 · {ciLabel} · 商业活动 · 单位：{displayUnit}</p>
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
                        badgeText: '今日',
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
            <span>未来 {activeFutureN} 周共识 <strong>{fmtNum(ledgerTotal, 0)} {displayUnit}</strong></span>
          </div>
          </section>
          ) : (
          <section className="card v3-consensus-card">
        {/* 四项产销对账总览条（共识预测 / 实际排产 APS 回传 / 产销缺口 / 预测满足率）+ 批量按比例调参 */}
        {(() => {
          const rec = effectiveBoard.reconciliation_summary;
          // 单 SKU 范围下，顶部汇总卡 / 缺口 / 满足率严格绑定该单 SKU 数值，禁止混显集团大盘合计
          const scopeCons = effectiveBoard.matrix.reduce((a, r) => {
            if (!isSkuScope) return a + r.consensus_qty;
            const raw = (scope?.flat_forecast ?? [])
              .filter((x) => x.week_start === r.week_start && nodeFilter(x))
              .reduce((acc, x) => acc + Number(x.current_qty || 0), 0);
            return a + Math.round(raw * nodeRatio);
          }, 0);
          const scopeAps = effectiveBoard.matrix.reduce((a, r) => {
            if (!isSkuScope) return a + Number(r.aps_scheduled_qty ?? 0);
            const sid = selectedSkuId;
            return a + Number(effectiveBoard.aps_feedback_by_sku?.[sid]?.[r.week_start] ?? 0) * nodeRatio;
          }, 0);
          const scopeManual = (scope?.flat_forecast ?? [])
            .filter((x) => nodeFilter(x))
            .reduce((acc, x) => {
              const evt = Number(x.event_qty || 0);
              const auto = Number(x.baseline_qty || 0) + Number(x.factor_qty || 0) + Math.max(0, evt) - Math.max(0, -evt);
              return acc + Math.round((Number(x.current_qty || 0) - auto) * nodeRatio);
            }, 0);
          const totalCons = isSkuScope
            ? scopeCons
            : (rec?.total_consensus_qty ?? effectiveBoard.matrix.reduce((a, r) => a + r.consensus_qty, 0));
          const totalAps = isSkuScope
            ? scopeAps
            : (rec?.total_aps_scheduled_qty ?? effectiveBoard.matrix.reduce((a, r) => a + Number(r.aps_scheduled_qty ?? 0), 0));
          const totalGap = rec?.total_supply_gap !== undefined && !isSkuScope ? Number(rec.total_supply_gap) : Math.round(totalAps - totalCons);
          const fulfillPct = rec?.fulfillment_rate_pct && !isSkuScope
            ? Number(rec.fulfillment_rate_pct)
            : (totalCons > 0 ? Math.min(100, Number(((totalAps / totalCons) * 100).toFixed(1))) : 100);
          const totalManual = isSkuScope ? scopeManual : (rec?.total_manual_adj_qty ?? 0);
          return (
            <div className="v3-recon-strip" data-demand-reconciliation="1">
              <div className="v3-recon-cards">
                <div className="v3-recon-card">
                  <span>共识预测（未来 {effectiveBoard.matrix.length} 周）</span>
                  <strong className="tnum" data-recon="consensus">{fmtNum(totalCons, 0)} {_uom}</strong>
                </div>
                <div className="v3-recon-card">
                  <span>可排产出（前2周APS实排 / 3–8周产能估算）</span>
                  <strong className="tnum" data-recon="aps">{fmtNum(totalAps, 0)} {_uom}</strong>
                </div>
                <div className={`v3-recon-card ${(!isSkuScope && rec?.net_gap_after_prebuild != null ? rec.net_gap_after_prebuild > 0 : totalGap < 0) ? 'is-neg' : 'is-ok'}`}>
                  <span>
                    {!isSkuScope && rec?.net_gap_after_prebuild != null ? '备库后净缺口（与总览同源）' : '产销缺口（实排 − 共识）'}
                  </span>
                  <strong className="tnum" data-recon="gap">
                    {!isSkuScope && rec?.net_gap_after_prebuild != null
                      ? `${fmtNum(rec.net_gap_after_prebuild, 0)} ${_uom}`
                      : `${totalGap > 0 ? `+${fmtNum(totalGap, 0)}` : fmtNum(totalGap, 0)} ${_uom}`}
                  </strong>
                  <small className="sub-text">
                    {!isSkuScope && rec?.net_gap_after_prebuild != null
                      ? `实排差 ${fmtNum(totalGap, 0)} · 已提前备库化解 ${fmtNum(rec.prebuild_resolved_units ?? 0, 0)} ${_uom}`
                      : `= ${fmtNum(totalAps, 0)} − ${fmtNum(totalCons, 0)}；人工调整合计 ${fmtSignedQty(totalManual)}`}
                  </small>
                </div>
                <div className={`v3-recon-card ${fulfillPct < 90 ? 'is-neg' : 'is-ok'}`}>
                  <span>预测满足率</span>
                  <strong className="tnum" data-recon="fulfillment">{fmtNum(fulfillPct, 1)}%</strong>
                </div>
              </div>
              <div className="v3-bulk-adjust-bar">
                <span>范围：<strong>{scopedLabel}</strong></span>
                <label className="v3-netreq-field">
                  <span>整体比例调整</span>
                  <input
                    type="number"
                    min={-50}
                    max={100}
                    step={5}
                    value={bulkPct}
                    onChange={(e) => setBulkPct(Number(e.target.value) || 0)}
                    data-bulk-pct-input="1"
                  />
                  <em>%</em>
                </label>
                <button
                  type="button"
                  className="btn btn-sm btn-soft"
                  disabled={busy === 'bulk' || archived}
                  onClick={() => void handleBulkAdjust()}
                  data-bulk-apply-btn="1"
                >
                  {busy === 'bulk' ? '调参中…' : '应用比例调整'}
                </button>
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  disabled={branchBusy || archived}
                  onClick={() => void openForecastBranchPreview(`批量预测调整试算（${scopedLabel} ${bulkPct >= 0 ? '+' : ''}${bulkPct}%）`, { scope_type: selectedNode?.level === 'category' ? 'category' : (isSkuScope ? 'sku' : 'all'), scope_value: isSkuScope ? selectedSkuId : (selectedNode?.level === 'category' ? selectedNode.label : ''), delta_pct: bulkPct })}
                >
                  {branchBusy ? '试算中…' : '生成分支试算影响'}
                </button>
              </div>
            </div>
          );
        })()}

        <div className="card-head" data-consensus-matrix-card="1">
          <div>
            <h3 className="card-title">产销共识调整矩阵（S&amp;OP 需求协同表 · {isSkuScope ? `单 SKU 编辑：${scopedLabel}` : '集团共识编辑'}）</h3>
            <p className="v3-chart-subtitle">点击任意周次切换下方需求构成拆解 · 底部三行实时并列对账「实际排产 / 产销缺口 / 预测满足率」</p>
          </div>
          <div className="v3-consensus-actions">
            <span className="v3-count" data-matrix-version={effectiveBoard.version}>当前版本 {effectiveBoard.version}</span>
            {effectiveBoard.previous_version && <span className="v3-count" data-matrix-compare-version={effectiveBoard.previous_version}>对比基线 {effectiveBoard.previous_version}</span>}
            <button type="button" className="btn btn-xs v3-insight-trigger is-neutral" onClick={() => setBlocksDrawerOpen(true)}>
              📊 选中周拆解
            </button>
            {effectiveBoard.matrix.length > 13 && (
              <div className="seg-group" data-matrix-agg-toggle="1" title="长区间支持按月汇总一屏总览，切按周明细可逐格编辑">
                <button
                  type="button"
                  className={`seg-btn ${(matrixAggMode === 'month' || (matrixAggMode === 'auto' && effectiveBoard.matrix.length >= 26)) ? 'active' : ''}`}
                  onClick={() => setMatrixAggMode('month')}
                >
                  按月汇总
                </button>
                <button
                  type="button"
                  className={`seg-btn ${(matrixAggMode === 'week' || (matrixAggMode === 'auto' && effectiveBoard.matrix.length < 26)) ? 'active' : ''}`}
                  onClick={() => setMatrixAggMode('week')}
                >
                  按周编辑 ({effectiveBoard.matrix.length}周)
                </button>
              </div>
            )}
            <button className="btn btn-sm btn-soft" disabled={busy === 'split'} onClick={() => void handleSplit()}>
              {busy === 'split' ? '拆分中…' : '确认并自动拆分至下级 SKU'}
            </button>
          </div>
        </div>
        {(() => {
          // 单 SKU 范围时，逐周全部行（基线/季节/活动/人工调整/销售目标/共识）严格绑定该 SKU，不混显集团大盘汇总
          const scopedRowOf = (row: MatrixRow) => {
            if (!isSkuScope) {
              return {
                yoy: row.yoy_qty,
                baseline: row.baseline_qty,
                seasonal: row.seasonal_qty ?? 0,
                activity: row.activity_qty,
                manual: row.manual_adj_qty ?? 0,
                salesTarget: row.sales_target_qty,
                cons: row.consensus_qty,
                diff: row.diff_qty,
              };
            }
            const fr = (scope?.flat_forecast ?? []).filter((r) => r.week_start === row.week_start && nodeFilter(r));
            const baseline = Math.round(fr.reduce((a, r) => a + Number(r.baseline_qty || 0), 0) * nodeRatio);
            const seasonal = Math.round(fr.reduce((a, r) => a + Number(r.factor_qty || 0), 0) * nodeRatio);
            const activity = Math.round(fr.reduce((a, r) => a + Number(r.event_qty || 0), 0) * nodeRatio);
            const cons = Math.round(fr.reduce((a, r) => a + Number(r.current_qty || 0), 0) * nodeRatio);
            const manual = cons - (baseline + seasonal + activity);
            const salesTarget = Math.round(cons * 1.02);
            return {
              yoy: null as number | null,
              baseline,
              seasonal,
              activity,
              manual,
              salesTarget,
              cons,
              diff: manual,
            };
          };
          const showMonthlySummary = effectiveBoard.matrix.length > 13 && (matrixAggMode === 'month' || (matrixAggMode === 'auto' && effectiveBoard.matrix.length >= 26));
          if (showMonthlySummary) {
            const monthGroups = new Map<string, MatrixRow[]>();
            effectiveBoard.matrix.forEach((r) => {
              const mk = r.week_start.slice(0, 7);
              monthGroups.set(mk, [...(monthGroups.get(mk) || []), r]);
            });
            const mEntries = Array.from(monthGroups.entries()).map(([mk, rows]) => {
              const scopedRows = rows.map(scopedRowOf);
              const sumScoped = (fn: (s: ReturnType<typeof scopedRowOf>) => number) => scopedRows.reduce((a, s) => a + fn(s), 0);
              const cons = sumScoped((s) => s.cons);
              const apsQ = rows.reduce((a, r) => a + Number(r.aps_scheduled_qty ?? 0), 0);
              const gap = zeroSafe(Math.round(apsQ - cons));
              const pct = cons > 0 ? Math.min(100, Number(((apsQ / cons) * 100).toFixed(1))) : 100;
              return {
                mk,
                year: mk.slice(0, 4),
                label: `${Number(mk.slice(5, 7))}月`,
                weeks: rows.length,
                firstWeek: rows[0].week_start,
                yoy: scopedRows.every((s) => s.yoy == null) ? null : sumScoped((s) => s.yoy ?? 0),
                baseline: sumScoped((s) => s.baseline),
                seasonal: sumScoped((s) => s.seasonal),
                activity: sumScoped((s) => s.activity),
                manual: sumScoped((s) => s.manual),
                salesTarget: sumScoped((s) => s.salesTarget),
                cons,
                diff: sumScoped((s) => s.diff),
                apsQ,
                gap,
                pct,
              };
            });
            const yrSpans: Array<{ yr: string; span: number }> = [];
            mEntries.forEach((m) => {
              const last = yrSpans[yrSpans.length - 1];
              if (last && last.yr === m.year) last.span += 1;
              else yrSpans.push({ yr: m.year, span: 1 });
            });
            return (
              <div className="tbl-wrap v3-matrix-wrap" data-matrix-monthly-summary="1">
                <div className="v3-dense-hint" style={{ marginBottom: 8 }}>
                  当前为未来 {effectiveBoard.matrix.length} 周「按月汇总」总览视图（一屏免横滚）；点击右上角「按周编辑」可切换逐周单元格微调。
                </div>
                <table className="tbl v3-matrix">
                  <thead>
                    <tr className="v3-matrix-year-row">
                      <th className="v3-matrix-label" rowSpan={2}>指标 / 月份</th>
                      {yrSpans.map((ys) => (
                        <th key={ys.yr} colSpan={ys.span} style={{ textAlign: 'center', fontWeight: 700, color: '#0f172a', background: '#f1f5f9', borderBottom: '1px solid #cbd5e1' }}>
                          {ys.yr}年
                        </th>
                      ))}
                    </tr>
                    <tr>
                      {mEntries.map((m) => (
                        <th key={m.mk} onClick={() => { setSelectedWeek(m.firstWeek); setMatrixAggMode('week'); }} title="点击切换至该月按周编辑">
                          {m.label}<small style={{ display: 'block', fontWeight: 400, color: '#94a3b8' }}>{m.weeks}周</small>
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    <tr><td className="v3-matrix-label">去年同期实绩（YoY）</td>{mEntries.map((m) => <td key={m.mk} className="tnum">{m.yoy == null ? '—' : fmtNum(m.yoy, 0)}</td>)}</tr>
                    <tr><td className="v3-matrix-label">系统统计基线预测</td>{mEntries.map((m) => <td key={m.mk} className="tnum">{fmtNum(m.baseline, 0)}</td>)}</tr>
                    <tr><td className="v3-matrix-label">季节 / 因子修正</td>{mEntries.map((m) => <td key={m.mk} className={`tnum ${m.seasonal !== 0 ? 'is-up' : ''}`}>{fmtSignedQty(m.seasonal)}</td>)}</tr>
                    <tr><td className="v3-matrix-label">已确认活动净增量</td>{mEntries.map((m) => <td key={m.mk} className={`tnum ${m.activity !== 0 ? 'is-up' : ''}`}>{fmtSignedQty(m.activity)}</td>)}</tr>
                    <tr className="is-manual-adj"><td className="v3-matrix-label">人工调整（独立行）</td>{mEntries.map((m) => <td key={m.mk} className={`tnum ${m.manual !== 0 ? 'is-up' : ''}`}>{fmtSignedQty(m.manual)}</td>)}</tr>
                    <tr><td className="v3-matrix-label">销售申报目标</td>{mEntries.map((m) => <td key={m.mk} className="tnum">{fmtNum(m.salesTarget, 0)}</td>)}</tr>
                    <tr className="is-consensus"><td className="v3-matrix-label">最终共识预测（月合计）</td>{mEntries.map((m) => <td key={m.mk} className="tnum"><strong>{fmtNum(m.cons, 0)}</strong></td>)}</tr>
                    <tr><td className="v3-matrix-label">较上周发布版变动</td>{mEntries.map((m) => <td key={m.mk} className={`tnum ${m.diff > 0 ? 'is-up' : m.diff < 0 ? 'is-down' : ''}`}>{fmtSignedQty(m.diff)}</td>)}</tr>
                    <tr className="is-aps-feedback"><td className="v3-matrix-label">实际排产（APS 回传）</td>{mEntries.map((m) => <td key={m.mk} className="tnum"><strong>{fmtNum(m.apsQ, 0)}</strong></td>)}</tr>
                    <tr className="is-supply-gap"><td className="v3-matrix-label">产销缺口（实际排产 − 共识）</td>{mEntries.map((m) => <td key={m.mk} className={`tnum ${m.gap < 0 ? 'is-gap-neg' : 'is-gap-ok'}`}>{m.gap > 0 ? `+${fmtNum(m.gap, 0)}` : fmtNum(m.gap, 0)}</td>)}</tr>
                    <tr className="is-fulfill-rate"><td className="v3-matrix-label">预测满足率（实排 ÷ 共识）</td>{mEntries.map((m) => <td key={m.mk} className={`tnum ${m.pct < 85 ? 'is-gap-neg' : m.pct < 96 ? 'is-warn' : 'is-gap-ok'}`}><strong>{fmtNum(m.pct, 1)}%</strong></td>)}</tr>
                  </tbody>
                </table>
              </div>
            );
          }
          const weekYrSpans: Array<{ yr: string; span: number }> = [];
          effectiveBoard.matrix.forEach((row) => {
            const yr = extractYear(row.week_start) || '2026';
            const last = weekYrSpans[weekYrSpans.length - 1];
            if (last && last.yr === yr) last.span += 1;
            else weekYrSpans.push({ yr, span: 1 });
          });
          return (
        <div className="tbl-wrap v3-matrix-wrap">
          <table className="tbl v3-matrix">
            <thead>
              <tr className="v3-matrix-year-row">
                <th className="v3-matrix-label" rowSpan={2}>指标 / 周次</th>
                {weekYrSpans.map((ys) => (
                  <th key={ys.yr} colSpan={ys.span} style={{ textAlign: 'center', fontWeight: 700, color: '#0f172a', background: '#f1f5f9', borderBottom: '1px solid #cbd5e1' }}>
                    {ys.yr}年
                  </th>
                ))}
              </tr>
              <tr>
                {effectiveBoard.matrix.map((row) => (
                  <th key={row.week_start} className={row.week_start === selectedWeek ? 'is-selected' : ''} onClick={() => setSelectedWeek(row.week_start)}>
                    {row.week_label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              <tr>
                <td className="v3-matrix-label">去年同期实绩（YoY）</td>
                {effectiveBoard.matrix.map((row) => {
                  const sc = scopedRowOf(row);
                  return <td key={row.week_start}>{sc.yoy == null ? '—' : fmtNum(sc.yoy, 0)}</td>;
                })}
              </tr>
              <tr>
                <td className="v3-matrix-label">系统统计基线预测</td>
                {effectiveBoard.matrix.map((row) => <td key={row.week_start}>{fmtNum(scopedRowOf(row).baseline, 0)}</td>)}
              </tr>
              <tr>
                <td className="v3-matrix-label">季节 / 因子修正</td>
                {effectiveBoard.matrix.map((row) => {
                  const sv = scopedRowOf(row).seasonal;
                  return <td key={row.week_start} className={sv !== 0 ? 'is-up' : ''}>{fmtSignedQty(sv)}</td>;
                })}
              </tr>
              <tr>
                <td className="v3-matrix-label">已确认活动净增量</td>
                {effectiveBoard.matrix.map((row) => {
                  const av = scopedRowOf(row).activity;
                  return <td key={row.week_start} className={av !== 0 ? 'is-up' : ''}>{fmtSignedQty(av)}</td>;
                })}
              </tr>
              <tr className="is-manual-adj" data-manual-adj-row="1">
                <td className="v3-matrix-label">人工调整（独立行）</td>
                {effectiveBoard.matrix.map((row) => {
                  const mv = scopedRowOf(row).manual;
                  return (
                    <td key={row.week_start} className={mv !== 0 ? 'is-up' : ''} title="人工调整 = 最终共识 − (统计基线 + 季节/因子 + 活动 − 促后透支)">
                      {fmtSignedQty(mv)}
                    </td>
                  );
                })}
              </tr>
              <tr>
                <td className="v3-matrix-label">销售申报目标</td>
                {effectiveBoard.matrix.map((row) => <td key={row.week_start}>{fmtNum(scopedRowOf(row).salesTarget, 0)}</td>)}
              </tr>
              <tr className="is-consensus">
                <td className="v3-matrix-label">
                  {isSkuScope ? `${scopedLabel} 共识预测` : '最终共识预测'} <span className="v3-edit-hint">可编辑</span>
                </td>
                {effectiveBoard.matrix.map((row) => {
                  const fr = (scope?.flat_forecast ?? []).filter((r) => r.week_start === row.week_start && nodeFilter(r));
                  const skuWeekVal = isSkuScope
                    ? Math.round(fr.reduce((acc, r) => acc + r.current_qty, 0) * nodeRatio)
                    : Math.round(row.consensus_qty);
                  const skuManual = isSkuScope
                    ? Math.round(fr.reduce((acc, r) => {
                        const evt = Number(r.event_qty || 0);
                        return acc + Number(r.current_qty || 0) - (Number(r.baseline_qty || 0) + Number(r.factor_qty || 0) + Math.max(0, evt) - Math.max(0, -evt));
                      }, 0) * nodeRatio)
                    : (row.manual_adj_qty ?? 0);
                  return (
                    <td key={row.week_start} className={`${row.week_start === selectedWeek ? 'is-selected' : ''} ${draftCell[row.week_start] != null ? 'is-draft-cell' : ''}`}>
                      <input
                        type="number"
                        className={`v3-cell-input tnum ${draftCell[row.week_start] != null ? 'is-draft' : ''} ${skuManual !== 0 ? 'is-edited' : ''}`}
                        data-consensus-week={row.week_start}
                        value={draftCell[row.week_start] ?? skuWeekVal}
                        onChange={(e) => {
                          const v = e.target.value;
                          setDraftCell((prev) => ({ ...prev, [row.week_start]: v }));
                          setDraftPreview((prev) => (prev && prev.week_start === row.week_start ? null : prev));
                        }}
                        onBlur={() => { if (draftCell[row.week_start] != null) setSelectedWeek(row.week_start); }}
                        onKeyDown={(e) => { if (e.key === 'Enter') { setSelectedWeek(row.week_start); (e.target as HTMLInputElement).blur(); } }}
                        disabled={archived || busy === `cell-${row.week_start}`}
                        title="草稿编辑不会失焦直写；请在矩阵下方填写原因码 → 试算 → 保存生效"
                      />
                      {draftCell[row.week_start] != null && <span className="v3-draft-badge">草稿</span>}
                      {skuManual !== 0 && draftCell[row.week_start] == null && <span className="v3-edit-badge" title={`已生效人工调整 ${fmtSignedQty(skuManual)}`}>已调</span>}
                    </td>
                  );
                })}
              </tr>
              <tr>
                <td className="v3-matrix-label">较上周发布版变动（Diff vs {effectiveBoard.previous_version || 'v0.9'}）</td>
                {effectiveBoard.matrix.map((row) => {
                  if (!isSkuScope) {
                    return <td key={row.week_start} className={row.diff_qty > 0 ? 'is-up' : row.diff_qty < 0 ? 'is-down' : ''}>{fmtSignedQty(row.diff_qty)}</td>;
                  }
                  // 单 SKU 范围：Diff 严格取该 SKU 当前共识 − 系统建议（人工调整额），不混集团大盘
                  const fr = (scope?.flat_forecast ?? []).filter((r) => r.week_start === row.week_start && nodeFilter(r));
                  const curSku = Math.round(fr.reduce((a, r) => a + Number(r.current_qty || 0), 0) * nodeRatio);
                  const autoSku = Math.round(fr.reduce((a, r) => {
                    const evt = Number(r.event_qty || 0);
                    return a + Number(r.baseline_qty || 0) + Number(r.factor_qty || 0) + Math.max(0, evt) - Math.max(0, -evt);
                  }, 0) * nodeRatio);
                  const skuDiff = curSku - autoSku;
                  return <td key={row.week_start} className={skuDiff > 0 ? 'is-up' : skuDiff < 0 ? 'is-down' : ''}>{fmtSignedQty(skuDiff)}</td>;
                })}
              </tr>
              {(() => {
                const scopeApsByWk = (ws: string, row: MatrixRow): number => {
                  if (!selectedNode || selectedNode.level === 'root') {
                    return Number(row.aps_scheduled_qty ?? 0);
                  }
                  if (selectedNode.level === 'category') {
                    return Number(effectiveBoard.aps_feedback_by_cat?.[selectedNode.label]?.[ws] ?? 0);
                  }
                  const sid = skuOfNode(selectedNode.id);
                  return Number(effectiveBoard.aps_feedback_by_sku?.[sid]?.[ws] ?? 0) * nodeRatio;
                };
                const scopeDemByWk = (ws: string, row: MatrixRow): number => {
                  if (!selectedNode || selectedNode.level === 'root') return row.consensus_qty;
                  const pt = chartData.find((c) => c.key === ws && c.phase === 'forecast');
                  if (pt && pt.consensus != null && metric === 'qty') return pt.consensus;
                  const rawSum = scope.flat_forecast
                    .filter((r) => r.week_start === ws && nodeFilter(r))
                    .reduce((acc, r) => acc + r.current_qty, 0);
                  return Math.round(rawSum * nodeRatio);
                };
                return (
                  <>
                    <tr className="is-aps-feedback">
                      <td className="v3-matrix-label">
                        实际排产（APS 回传）
                        <button type="button" className="v3-inline-jump" onClick={() => navigate('/aps')}>去排产 →</button>
                      </td>
                      {effectiveBoard.matrix.map((row) => (
                        <td key={row.week_start} className="tnum">
                          <strong>{fmtNum(scopeApsByWk(row.week_start, row), 0)}</strong>
                        </td>
                      ))}
                    </tr>
                    <tr className="is-supply-gap">
                      <td className="v3-matrix-label">
                        产销缺口（实际排产 − 共识预测）
                        <button type="button" className="v3-inline-jump" onClick={() => navigate('/sop')}>去调拨 →</button>
                      </td>
                      {effectiveBoard.matrix.map((row) => {
                        const gap = zeroSafe(Math.round(scopeApsByWk(row.week_start, row) - scopeDemByWk(row.week_start, row)));
                        return (
                          <td
                            key={row.week_start}
                            className={`tnum ${gap < 0 ? 'is-gap-neg' : 'is-gap-ok'}`}
                            title={gap < 0 ? `供给缺口 ${fmtNum(gap, 0)}，建议前往库存调拨或 APS 加班/提速` : '产能满足共识需求'}
                          >
                            {gap > 0 ? `+${fmtNum(gap, 0)}` : fmtNum(gap, 0)}
                          </td>
                        );
                      })}
                    </tr>
                    <tr className="is-fulfill-rate">
                      <td className="v3-matrix-label">预测满足率（实排 ÷ 共识）</td>
                      {effectiveBoard.matrix.map((row) => {
                        const dem = scopeDemByWk(row.week_start, row);
                        const apsQ = scopeApsByWk(row.week_start, row);
                        const pct = dem > 0 ? Math.min(100, Number(((apsQ / dem) * 100).toFixed(1))) : 100;
                        return (
                          <td key={row.week_start} className={`tnum ${pct < 85 ? 'is-gap-neg' : pct < 96 ? 'is-warn' : 'is-gap-ok'}`}>
                            <strong>{fmtNum(pct, 1)}%</strong>
                          </td>
                        );
                      })}
                    </tr>
                  </>
                );
              })()}
            </tbody>
          </table>
        </div>
          );
        })()}
        {(() => {
          const ws = activeDraftWeek();
          const pv = draftPreview && draftPreview.week_start === ws ? draftPreview : null;
          const row = ws ? effectiveBoard.matrix.find((r) => r.week_start === ws) : undefined;
          // 单 SKU 范围：治理台「当前生效」绑定该 SKU 当周共识，不取集团大盘合计
          const currentQty = ws && isSkuScope
            ? Math.round((scope?.flat_forecast ?? [])
                .filter((r) => r.week_start === ws && nodeFilter(r))
                .reduce((a, r) => a + Number(r.current_qty || 0), 0) * nodeRatio)
            : (row?.consensus_qty ?? 0);
          const draftVal = ws && draftCell[ws] != null ? Number(draftCell[ws]) : null;
          const hasDraft = Boolean(ws);
          return (
            <div className={`v3-consensus-gov ${hasDraft ? 'is-active' : ''}`} data-consensus-gov="1">
              <div className="v3-gov-head">
                <strong>共识编辑治理台</strong>
                {hasDraft ? (
                  <span className="v3-gov-draft-pill">草稿周：{row ? formatWeekRange(ws, anchorYear) : ws} · 当前生效 {fmtNum(currentQty, 0)} {_uom} → 草稿 {draftVal != null && Number.isFinite(draftVal) ? fmtNum(draftVal, 0) : '—'} {_uom}（失焦不直写）</span>
                ) : (
                  <span className="sub-text">在此手工修正预测（必须填原因码 → 试算草稿 → 保存生效）；保存后自动传导至「产销平衡 /sop」重算库存水位与补产缺口（不强改已冻结车间工单；突发急单请走顶部「多因子沙箱」）。</span>
                )}
              </div>
              {hasDraft && (
                <>
                  <div className="v3-gov-form">
                    <label className="v3-gov-field">
                      <span>原因码（必填）</span>
                      <select className="ctx-select" value={reasonCode} onChange={(e) => { setReasonCode(e.target.value); setDraftPreview(null); }}>
                        <option value="PROMO">PROMO · 促销/大促活动</option>
                        <option value="CHANNEL">CHANNEL · 渠道铺货/压货</option>
                        <option value="SUPPLY">SUPPLY · 供给/缺料约束</option>
                        <option value="SEASON">SEASON · 季节/节庆判断修正</option>
                        <option value="NEW_PRODUCT">NEW_PRODUCT · 新品导入/冷启动</option>
                        <option value="OTHER">OTHER · 其他业务判断</option>
                      </select>
                    </label>
                    <label className="v3-gov-field is-grow">
                      <span>原因说明（必填）</span>
                      <input
                        type="text"
                        className="text-input"
                        placeholder="例：华东区双旦礼盒团购订单提前锁定，上调未来两周共识"
                        value={reasonText}
                        onChange={(e) => setReasonText(e.target.value)}
                        data-gov-reason-text="1"
                      />
                    </label>
                    <div className="v3-gov-actions">
                      <button type="button" className="btn btn-sm btn-soft" disabled={busy === `preview-${ws}`} onClick={() => void runConsensusPreview()} data-gov-preview-btn="1">
                        {busy === `preview-${ws}` ? '试算中…' : '① 试算草稿'}
                      </button>
                      <button type="button" className="btn btn-sm btn-soft" disabled={branchBusy} onClick={() => void openForecastBranchPreview(`共识预测调整试算（${isSkuScope ? selectedSkuId : '集团'} · ${ws}）`, { sku_id: isSkuScope && selectedSkuId ? selectedSkuId : 'ALL', week_start: ws, consensus_qty: draftVal ?? currentQty, reason_code: reasonCode, reason_text: reasonText })}>
                        生成分支试算影响
                      </button>
                      <button type="button" className="btn btn-sm btn-primary" disabled={!pv || busy === `cell-${ws}`} onClick={() => void saveConsensusDraft(ws)} data-gov-save-btn="1">
                        {busy === `cell-${ws}` ? '保存中…' : '② 保存生效'}
                      </button>
                      <button type="button" className="btn btn-sm" onClick={() => discardDraft(ws)} data-gov-discard-btn="1">放弃草稿</button>
                    </div>
                  </div>
                  {pv && (
                    <div className="v3-gov-preview" data-consensus-preview="1">
                      <div className="v3-gov-calc-row">
                        <span>系统建议 = 基线 <strong>{fmtNum(pv.baseline_qty, 0)}</strong></span>
                        <span>+ 季节/因子 <strong>{fmtSignedQty(pv.seasonal_qty)}</strong></span>
                        <span>+ 活动 <strong>{fmtSignedQty(pv.activity_qty)}</strong></span>
                        <span>− 促后透支 <strong>{fmtNum(pv.pullforward_qty, 0)}</strong></span>
                        <span>= 系统建议 <strong>{fmtNum(pv.auto_qty, 0)}</strong></span>
                        <span className="is-manual">+ 人工调整 <strong>{fmtSignedQty(pv.manual_adj_qty)}</strong></span>
                        <span>= 草稿共识 <strong>{fmtNum(pv.proposed_consensus_qty, 0)}</strong> {_uom}</span>
                        <span className={Math.abs(pv.delta_pct_vs_auto) > 30 ? 'is-warn' : ''}>较系统建议 {pv.delta_pct_vs_auto >= 0 ? '+' : ''}{pv.delta_pct_vs_auto}%</span>
                      </div>
                      {(pv.frozen || pv.threshold_exceeded) && (
                        <div className="v3-gov-warnings">
                          {pv.warnings.map((w, i) => <div key={i}>⚠ {w}</div>)}
                          <div className="v3-gov-confirm-row">
                            {pv.frozen && (
                              <label><input type="checkbox" checked={confirmFreeze} onChange={(e) => setConfirmFreeze(e.target.checked)} data-confirm-freeze="1" /> 确认在冻结期（{pv.freeze_weeks.join('、')}）内修改并留痕</label>
                            )}
                            {pv.threshold_exceeded && (
                              <label><input type="checkbox" checked={confirmThreshold} onChange={(e) => setConfirmThreshold(e.target.checked)} data-confirm-threshold="1" /> 确认本次大幅越界（±30% 以上）的业务依据</label>
                            )}
                          </div>
                        </div>
                      )}
                      <div className="sub-text">试算不落库；点击「保存生效」后写入生效版本、记录原因码与操作人，刷新后仍持久化，可在「变更历史」一键还原。</div>
                    </div>
                  )}
                </>
              )}
            </div>
          );
        })()}
          </section>
          )}
        </div>
      </div>

      {/* 二层渐进式披露：净需求与交期倒推 + 待排产工单池抽屉 */}
      <SlideDrawer
        open={netReqDrawerOpen}
        onClose={() => setNetReqDrawerOpen(false)}
        title={`净需求与交期倒推 · 待排产工单池（${netReq?.pending_order_count ?? 0} 笔）`}
        subtitle="净缺口测算、可调安全库存/物流提前期、成品待排池与多级 BOM 半成品建议单"
        width={680}
      >
        <div className="v3-drawer-stack">
        {/* 阶段一：净需求与交期倒推可调参数条 */}
        <div className="v3-netreq-bar">
          <div className="v3-netreq-title">
            <strong>净需求与交期倒推</strong>
            <small>净生产需求 = max(0, 共识/实单 − 当前可用库存 + 安全库存) · 最晚完工日 = 客户交期 − 物流提前期</small>
          </div>
          <div className="v3-netreq-controls">
            <label className="v3-netreq-field">
              <span>安全库存水位</span>
              <input
                type="number"
                min={0}
                max={30}
                step={1}
                value={ssDays ?? netReq?.safety_stock_days ?? 7}
                onChange={(e) => setSsDays(Math.max(0, Math.min(30, Number(e.target.value) || 0)))}
              />
              <em>天</em>
            </label>
            <label className="v3-netreq-field">
              <span>物流运输提前期</span>
              <input
                type="number"
                min={0}
                max={10}
                step={1}
                value={transitDays ?? netReq?.transit_lead_days ?? 2}
                onChange={(e) => setTransitDays(Math.max(0, Math.min(10, Number(e.target.value) || 0)))}
              />
              <em>天</em>
            </label>
            <div className="v3-netreq-stat tnum">
              <span>净缺口汇总</span>
              <strong>{fmtNum(netReq?.total_net_qty ?? 0, 0)} {_uom}</strong>
            </div>
            <div className="v3-netreq-stat tnum">
              <span>待排产工单池</span>
              <strong>{netReq?.pending_order_count ?? 0} 笔</strong>
            </div>
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => navigate('/config?tab=rules')}
            >
              计划规则
            </button>

            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={busy === 'publish'}
              onClick={() => void handlePublish()}
            >
              {busy === 'publish' ? '生成中…' : '一键生成/更新生产工单 → APS'}
            </button>
          </div>
        </div>

        {/* 可展开：按 SKU 待生产净需求明细（效期剔除 + WIP/在途 + MOQ/整锅批量成型 + 正式/弹性分层） */}
        {netReq && (
          <div className="v3-netreq-detail-wrap">
            <div className="sub-text" style={{ marginBottom: 6, display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <span>
                已剔除临期库存 <strong>{fmtNum(netReq.total_excluded_near_expiry_qty ?? 0, 0)} {_uom}</strong>，
                成型 <strong>{netReq.formal_mo_count ?? 0} 笔正式工单 (MO)</strong> 与 <strong>{netReq.planned_order_count ?? 0} 笔弹性计划单</strong>（接通 WP-04 安全线与 WP-05 QMS 隔离）。
              </span>
              <div className="seg-group">
                <button type="button" className={`seg-btn ${netReqOnlyPending ? 'active' : ''}`} onClick={() => setNetReqOnlyPending(true)}>
                  仅看有缺口 ({netReq.pending_order_count})
                </button>
                <button type="button" className={`seg-btn ${!netReqOnlyPending ? 'active' : ''}`} onClick={() => setNetReqOnlyPending(false)}>
                  全部 SKU ({netReq.items.length})
                </button>
              </div>
            </div>
            <table className="tbl v3-compact-tbl">
              <thead>
                <tr>
                  <th>SKU</th>
                  <th>主产线</th>
                  <th className="num">2周毛需求</th>
                  <th className="num">效期可用(剔临期)</th>
                  <th className="num">在制(<TermTip term="WIP" label="WIP" />)/在途</th>
                  <th className="num">安全库存(可调)</th>
                  <th className="num">净缺口 → 批量成型</th>
                  <th>分层投放 / 跨仓建议</th>
                  <th>BOM 齐套门禁</th>
                  <th>最晚完工 / APS 回写 <TermTip term="ATP" label="ATP" /></th>
                </tr>
              </thead>
              <tbody>
                {(netReqOnlyPending ? netReq.items.filter((x) => (x.planned_order_qty ?? x.net_qty) > 0) : netReq.items).map((it) => {
                  const effSs = skuSsOverrides[it.sku_id] ?? it.safety_stock_qty;
                  const wip = it.wip_and_transit_qty ?? 0;
                  const effNet = Math.max(0, Math.round(it.gross_qty - it.available_inv - wip + effSs));
                  const plannedQty = it.planned_order_qty ?? effNet;
                  const isFormal = (it.order_tier || '').includes('正式');
                  const atp = effectiveBoard.atp_feedback_by_sku?.[it.sku_id];
                  const kitOk = !it.qms_blocked && (it.kitting_status || '齐套') === '齐套';
                  return (
                    <tr key={it.sku_id}>
                      <td><strong>{it.sku_name}</strong> <small className="tnum">{it.sku_id}</small></td>
                      <td>{it.main_line}</td>
                      <td className="num tnum">{fmtNum(it.gross_qty, 0)}</td>
                      <td className="num tnum">
                        {fmtNum(it.available_inv, 0)}
                        {(it.excluded_near_expiry_qty ?? 0) > 0 && (
                          <small style={{ color: '#c2410c', display: 'block' }}>剔临期 {fmtNum(it.excluded_near_expiry_qty, 0)}</small>
                        )}
                      </td>
                      <td className="num tnum">{fmtNum(wip, 0)}</td>
                      <td className="num">
                        <div style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}>
                          <input
                            type="number"
                            className="v3-cell-input tnum"
                            style={{ width: 68 }}
                            min={0}
                            step={50}
                            value={effSs}
                            onChange={(e) => setSkuSsOverrides((prev) => ({ ...prev, [it.sku_id]: Math.max(0, Number(e.target.value) || 0) }))}
                          />
                          <TraceNumber traceRef={`safety_stock:${it.sku_id}:main`}>
                            <span className={`pill ${it.ss_source === 'manual' ? 'pill-warn' : 'pill-info'}`} style={{ fontSize: 9.5, padding: '0 4px' }}>
                              {it.ss_source === 'manual' ? '手工' : '模型'}
                            </span>
                          </TraceNumber>
                        </div>
                      </td>
                      <td className={`num tnum ${effNet > 0 ? 'is-gap-neg' : 'is-gap-ok'}`}>
                        <strong>{fmtNum(plannedQty, 0)} {_uom}</strong>
                        {plannedQty !== effNet && <small style={{ display: 'block', color: '#64748b' }}>净 {fmtNum(effNet, 0)}</small>}
                      </td>
                      <td>
                        <span className={`pill ${effNet <= 0 ? 'pill-ok' : isFormal ? 'pill-brand' : 'pill-neutral'}`}>
                          {effNet <= 0 ? '库存充足' : it.order_tier || '正式生产工单 (MO)'}
                        </span>
                        {it.drp_transfer_hint && <small style={{ display: 'block', color: '#1d4ed8' }}>{it.drp_transfer_hint}</small>}
                      </td>
                      <td>
                        <span className={`pill ${kitOk ? 'pill-ok' : 'pill-risk'}`} title={it.shortage_detail || '原料齐套'}>
                          {it.kitting_status || '齐套'}
                        </span>
                      </td>
                      <td className="tnum">
                        <strong>{(it.latest_finish_date || '').slice(5)}</strong>
                        {atp && (atp.latest_atp_date || atp.latest_finish_date) && (
                          <small
                            style={{
                              display: 'block',
                              color: (atp.late_mo_count ?? 0) > 0 || atp.on_time === false ? '#b91c1c' : '#047857',
                            }}
                            data-atp-sku={it.sku_id}
                          >
                            ATP {(atp.latest_atp_date || atp.latest_finish_date || '').slice(5)}
                          </small>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>

            {(netReq.semi_finished_orders?.length ?? 0) > 0 && (
              <div style={{ marginTop: 12 }} data-semi-finished-pool="1">
                <div className="sub-text" style={{ marginBottom: 6 }}>
                  <strong>多级 BOM 关键半成品建议工单池（共 {netReq.semi_finished_orders?.length} 笔）</strong>
                  · 自动拆解前道加工/配料工序并预留质检静置缓冲
                </div>
                <table className="tbl v3-compact-tbl">
                  <thead>
                    <tr>
                      <th>半成品建议单</th>
                      <th>成品 SKU</th>
                      <th>前道工序</th>
                      <th>产线</th>
                      <th className="num">建议量</th>
                      <th className="num">质检静置缓冲</th>
                      <th>要求完工日</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(netReq.semi_finished_orders ?? []).slice(0, 8).map((sf, idx) => (
                      <tr key={sf.sfg_code || sf.semi_mo_id || `sf-${idx}`}>
                        <td className="tnum"><strong>{sf.sfg_code || sf.semi_mo_id}</strong></td>
                        <td>{sf.parent_sku_id} {sf.parent_sku_name}</td>
                        <td><span className="pill pill-info">{sf.stage_name}</span></td>
                        <td>{sf.line_code || sf.main_line}</td>
                        <td className="num tnum"><strong>{fmtNum(sf.planned_qty ?? sf.qty ?? 0, 0)} {sf.unit || _uom}</strong></td>
                        <td className="num tnum">{sf.qc_hold_hours} h</td>
                        <td className="tnum">{sf.due_date}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
        )}


        </div>
      </SlideDrawer>

      {/* 二层渐进式披露：当前选中周活动与需求构成拆解抽屉 */}
      <SlideDrawer
        open={blocksDrawerOpen}
        onClose={() => setBlocksDrawerOpen(false)}
        title="当前选中周活动与需求构成拆解（Demand Building Blocks）"
        subtitle={formulaBlock ? `${formatWeekRange(formulaBlock.week_start, anchorYear)} · 共识会口径` : '点击共识表任意周次即可切换'}
        width={580}
      >
        <div className="v3-drawer-stack">
        {formulaBlock && (
          <div style={{ display: 'flex', justifyContent: 'flex-end', marginBottom: 4 }}>
            <span className={`v3-closed-pill ${formulaBlock.formula_closed ? 'is-ok' : 'is-risk'}`}>
              {formulaBlock.formula_closed ? '✓ 等式严格闭合' : '× 等式存在尾差'}
            </span>
          </div>
        )}
        {formulaBlock ? (
          <div className="v3-blocks-grid">
            <div className="v3-formula-side">
              <div className="v3-formula">
                <div className="v3-formula-term is-base"><span>基础自然需求</span><strong>{fmtNum(formulaBlock.base_qty, 0)}</strong></div>
                <b>+</b>
                <div className="v3-formula-term is-season"><span>季节性系数</span><strong>{fmtSignedQty(formulaBlock.seasonal_qty)}</strong></div>
                <b>+</b>
                <div className="v3-formula-term is-activity"><span>已确认商业活动</span><strong>{fmtSignedQty(formulaBlock.activity_qty)}</strong></div>
                <b>+</b>
                <div className="v3-formula-term is-manual"><span>人工调整</span><strong>{fmtSignedQty(formulaBlock.manual_adj_qty ?? 0)}</strong></div>
                <b>−</b>
                <div className="v3-formula-term is-pull"><span>促后透支</span><strong>{fmtNum(formulaBlock.pullforward_qty, 0)}</strong></div>
                <b>=</b>
                <div className="v3-formula-term is-total"><span>共识预测</span><strong>{fmtNum(formulaBlock.consensus_qty, 0)}</strong></div>
              </div>
              <div className="v3-formula-note">
                <span>等式：{formulaBlock.formula}</span>
                <span>人工编辑共识独立落入「人工调整」行，不污染统计基线与季节/活动口径，等式恒等闭合。</span>
              </div>
              <div className="v3-week-tabs">
                {effectiveBoard.blocks.map((b) => (
                  <button key={b.week_start} className={`v3-week-tab ${b.week_start === selectedWeek ? 'active' : ''}`} onClick={() => setSelectedWeek(b.week_start)}>
                    {b.week_label}
                  </button>
                ))}
              </div>
            </div>
            <div className="v3-activity-side">
              <div className="v3-activity-head">
                <strong>当周商业活动明细</strong>
                <span>{selectedActivities.length} 条 · 纳入后实时重算</span>
              </div>
              <div className="v3-activity-list">
                {selectedActivities.map((a) => (
                  <div className={`v3-activity-item ${a.included ? 'is-included' : a.ignored ? 'is-ignored' : ''}`} key={activityId(a)}>
                    <div className="v3-activity-main">
                      <span className="v3-activity-type">{a.event_type}</span>
                      <strong>{a.reason || a.event_type}</strong>
                      <small>{a.sku_name} · {a.event_id} · 来源 {a.source || '—'}</small>
                    </div>
                    <span className={`v3-activity-delta ${a.delta_qty >= 0 ? 'is-up' : 'is-down'}`}>{fmtSignedQty(a.delta_qty)}</span>
                    <div className="v3-activity-actions">
                      <button type="button" className="btn btn-sm btn-primary" disabled={busy === a.event_id || a.included || a.ignored} onClick={() => void handleDecision(a, 'adopt')}>
                        {a.included ? '已纳入' : '纳入预测'}
                      </button>
                      <button type="button" className="btn btn-sm" disabled={busy === a.event_id || a.ignored} onClick={() => void handleDecision(a, 'reject')}>
                        {a.ignored ? '已忽略' : '忽略'}
                      </button>
                    </div>
                  </div>
                ))}
                {!selectedActivities.length && <div className="empty-state">当周无商业活动，需求构成仅含基础自然需求与季节性。</div>}
              </div>
            </div>
          </div>
        ) : <div className="empty-state">请选择周次</div>}
      
        </div>
      </SlideDrawer>

      {simState.active && (
        <div className="v3-sim-note">
          全站平行推演中：当前页共识与曲线仍为正式版本，推演结果在顶部橙色横幅统一发布。
          <button className="btn btn-sm btn-soft" onClick={openGlobalSim}>查看推演草稿 →</button>
        </div>
      )}

      <SlideDrawer open={eventsOpen} onClose={() => setEventsOpen(false)} title="待确认商业活动" subtitle={`需求侧待审 ${eventRows.length} 条 · 产线超载/缺料等供给侧异常不在本清单`} width={520}>
        <div className="v3-event-drawer">
          {eventLoading ? <div className="empty-state">加载中…</div> : eventRows.length === 0 ? <div className="empty-state">暂无待确认需求侧活动</div> : eventRows.map((a) => (
            <div className="v3-event-drawer-item" key={a.event_id}>
              <div className="v3-event-drawer-head"><span className="pill pill-warn">{a.event_type}</span><strong>{a.event_id}</strong><span>{fmtSignedQty(a.total_impact)}</span></div>
              <div className="v3-event-drawer-sku">{a.sku_name} · {a.sku_id} · {a.owner || '—'}</div>
              <p>{a.reason}</p>
              <div className="v3-event-drawer-actions">
                <button className="btn btn-sm btn-primary" onClick={() => void handleDecision(a, 'adopt').then(() => setEventRows((rows) => rows.filter((x) => x.event_id !== a.event_id)))}>纳入预测</button>
                <button className="btn btn-sm" onClick={() => void handleDecision(a, 'reject').then(() => setEventRows((rows) => rows.filter((x) => x.event_id !== a.event_id)))}>忽略</button>
              </div>
            </div>
          ))}
        </div>
      </SlideDrawer>

      <SlideDrawer open={ledgerOpen} onClose={() => setLedgerOpen(false)} title={scopedRow ? `${scopedRow.sku_name} · 为什么是这个数` : `${scopedLabel} · 为什么是这个数`} subtitle={scopedRow ? `${scopedRow.sku_id} · ${scopedRow.category} · 未来 ${futureN} 周` : `${ledgerRows.length} 个 SKU 聚合 · 未来 ${futureN} 周 · 分层级汇总`} width={500}>
        {scopedRow ? (
          <div className="v3-ledger">
            <div className="v3-ledger-head">
              <div><span>历史统计基线</span><strong>{fmtNum(ledgerBase, 0)}</strong></div>
              <div><span>季节与因子贡献</span><strong>{fmtSignedQty(ledgerFactor)}</strong></div>
              <div><span>已采纳商业活动</span><strong>{fmtSignedQty(ledgerEvent)}</strong></div>
              <div className="is-pull"><span>促后透支（回落）</span><strong>{ledgerPull > 0 ? `−${fmtNum(ledgerPull, 0)}` : '0'}</strong></div>
              <div className="is-total"><span>最终预测</span><strong>{fmtNum(ledgerTotal, 0)} {_uom}</strong></div>
            </div>
            <div className="v3-ledger-formula">{ledgerFormulaPlain}（未来 {activeFutureN} 周 · 与顶部 KPI、共识矩阵合计一致）</div>
            <div className="v3-ledger-meta">
              <span>优选模型 <strong>{scopedRow.selected_model || 'LightGBM'}</strong></span>
              <span>预测误差 (<TermTip term="WAPE" label="WAPE" />) <strong>{scopedRow.wape_with_events ?? scopedRow.wape_baseline ?? '—'}%</strong></span>
              <span>人工贡献 (<TermTip term="FVA" label="FVA" />) <strong>{scopedRow.fva != null ? `${scopedRow.fva >= 0 ? '+' : ''}${scopedRow.fva} pt` : '待核验'}</strong></span>
            </div>
            <div className="v3-ledger-section">
              <h4>历史异常峰值过滤与缺货还原记录（白盒清洗审计）</h4>
              {(detail?.anomaly_filter_log ?? []).length ? (
                <div className="v3-anom-list">
                  {(detail?.anomaly_filter_log ?? []).filter((a) => a.is_duplicate || Math.abs(Number(a.raw_qty) - Number(a.actual_qty)) > 0.5).slice(0, 6).map((a, idx) => (
                    <div key={`${a.week_start}-${idx}`} className="v3-anom-row">
                      <span className="tnum">{a.week_start}</span>
                      <span className="pill pill-warn">{a.is_duplicate ? '重复去重' : a.stockout_days > 0 ? `缺货${a.stockout_days}天还原` : a.quality_flag}</span>
                      <small>{a.anomaly_note}{a.is_duplicate ? '（聚合时已剔除重复记录）' : `（原 ${fmtNum(a.raw_qty, 0)} → 实 ${fmtNum(a.actual_qty, 0)} ${_uom}）`}</small>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="v3-ledger-note">该商品近期无异常峰值或重复脏单，建模直接使用全量净销量。</div>
              )}
            </div>
            <div className="v3-ledger-note">历史区间与标题分栏展示：数据版本 {overview.version} · 影响周 {effectiveBoard.weeks[0] ? `${weekLabel(effectiveBoard.weeks[0])} 起` : '—'}；工厂停机、设备检修与原料缺料属于供应侧问题，不会写入需求预测。</div>
          </div>
        ) : (
          <div className="v3-ledger">
            <div className="v3-ledger-head">
              <div><span>历史统计基线</span><strong>{fmtNum(ledgerBase, 0)}</strong></div>
              <div><span>季节与因子贡献</span><strong>{fmtSignedQty(ledgerFactor)}</strong></div>
              <div><span>已采纳商业活动</span><strong>{fmtSignedQty(ledgerEvent)}</strong></div>
              <div className="is-pull"><span>促后透支（回落）</span><strong>{ledgerPull > 0 ? `−${fmtNum(ledgerPull, 0)}` : '0'}</strong></div>
              <div className="is-total"><span>聚合最终预测</span><strong>{fmtNum(ledgerTotal, 0)}</strong></div>
            </div>
            <div className="v3-ledger-formula">{ledgerFormulaPlain}（未来 {activeFutureN} 周）</div>
            <div className="v3-ledger-meta">
              <span>审阅范围 <strong>{scopedLabel}</strong></span>
              <span>SKU <strong>{ledgerRows.length}</strong></span>
              <span>预测误差 (<TermTip term="WAPE" label="WAPE" />) <strong>{scopeWape}%</strong></span>
              <span>人工贡献 (<TermTip term="FVA" label="FVA" />) <strong>{summary.fva != null ? `${summary.fva >= 0 ? '+' : ''}${summary.fva} pt` : '待核验'}</strong></span>
            </div>
            <div className="v3-ledger-section">
              <h4>Top 3 贡献 SKU</h4>
              <div className="v3-ledger-list">
                {ledgerTop.map((s) => (
                  <button type="button" className="v3-ledger-row" key={`top-${s.sku_id}`} onClick={() => openLedgerSku(s.sku_id)}>
                    <span className="v3-ledger-sku"><strong>{s.sku_name}</strong><small>{s.sku_id} · {s.category}</small></span>
                    <span className="v3-ledger-value">{fmtNum(horizonBySku.get(s.sku_id) ?? s.current_12w, 0)}<em>{s.demand_class}</em></span>
                    <i>查看 →</i>
                  </button>
                ))}
              </div>
            </div>
            <div className="v3-ledger-section">
              <h4>Top 3 异常 SKU</h4>
              <div className="v3-ledger-list">
                {ledgerAnomalies.length ? ledgerAnomalies.map((s) => (
                  <button type="button" className="v3-ledger-row is-warn" key={`risk-${s.sku_id}`} onClick={() => openLedgerSku(s.sku_id)}>
                    <span className="v3-ledger-sku"><strong>{s.sku_name}</strong><small>{s.risk_reason}</small></span>
                    <span className="v3-ledger-value">{s.wape_with_events ?? s.wape_baseline ?? 0}%<em>误差</em></span>
                    <i>查看 →</i>
                  </button>
                )) : <div className="empty-state">当前范围无高偏差异常 SKU</div>}
              </div>
            </div>
            <div className="v3-ledger-section">
              <h4>历史异常峰值过滤与清洗明细（全盘）</h4>
              {(effectiveBoard.anomaly_filters ?? []).length ? (
                <div className="v3-anom-list">
                  {(effectiveBoard.anomaly_filters ?? []).slice(0, 6).map((a, idx) => (
                    <div key={`${a.week_start}-${a.sku_id}-${idx}`} className="v3-anom-row">
                      <span className="tnum">{a.week_start}</span>
                      <strong>{a.sku_name || a.sku_id}</strong>
                      <small>{a.anomaly_note}（原 {fmtNum(a.raw_qty, 0)} → {fmtNum(a.actual_qty, 0)} {_uom}）</small>
                    </div>
                  ))}
                </div>
              ) : (
                <div className="v3-ledger-note">历史数据清洗通过，无未过滤的异常尖峰。</div>
              )}
            </div>
            <div className="v3-ledger-note">聚合口径：先由 SPU 共识预测汇总到{selectedNode?.level === 'category' ? '品类' : '集团'}，贡献排名按未来 {activeFutureN} 周预测总量；异常按待审活动数与预测误差降序。点击任意 SKU 可下钻查看白盒账单。</div>
          </div>
        )}
      </SlideDrawer>

      {/* 多 SKU 批量临时促销测算弹窗（实时联动销售金额与库存水位） */}
      {promoOpen && (
        <div className="modal-backdrop" onClick={() => setPromoOpen(false)}>
          <div className="modal-card v3-promo-modal" style={{ maxWidth: 780 }} onClick={(e) => e.stopPropagation()}>
            <div className="modal-head">
              <div>
                <strong>多 SKU 批量临时促销测算（实时联动销售金额与库存水位）</strong>
                <small style={{ display: 'block', color: '#64748b', marginTop: 2 }}>
                  勾选参与大促的商品并调节拉升幅度与折扣，实时查看销售金额增减、促销 ROI 与安全库存预警
                </small>
              </div>
              <button type="button" className="link-btn" onClick={() => setPromoOpen(false)}>关闭</button>
            </div>
            <div className="modal-body">
              <div className="v3-promo-grid">
                <div className="v3-promo-skus">
                  <div className="v3-promo-sec-title">1. 勾选参与促销 SKU（已选 {promoSkus.length} 个）</div>
                  <input
                    type="text"
                    className="text-input"
                    style={{ width: '100%', marginBottom: 6, height: 28, fontSize: 12 }}
                    placeholder="搜索全部在售 SKU 名称 / 编码 / 品类…"
                    value={promoSkuSearch}
                    onChange={(e) => setPromoSkuSearch(e.target.value)}
                  />
                  <div className="v3-promo-sku-list" style={{ maxHeight: 280, overflowY: 'auto' }}>
                    {overview.skus
                      .filter((s) => s.status !== '停产')
                      .filter((s) => {
                        const kw = promoSkuSearch.trim().toLowerCase();
                        if (!kw) return true;
                        return `${s.sku_id} ${s.sku_name} ${s.category}`.toLowerCase().includes(kw);
                      })
                      .map((s) => {
                      const checked = promoSkus.includes(s.sku_id);
                      return (
                        <label key={s.sku_id} className={`v3-promo-sku-item ${checked ? 'is-on' : ''}`}>
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={(e) => {
                              const next = e.target.checked
                                ? [...promoSkus, s.sku_id]
                                : promoSkus.filter((id) => id !== s.sku_id);
                              setPromoSkus(next);
                              void runPromoPreview(next, promoLiftPct, promoDiscount, promoCost);
                            }}
                          />
                          <span><strong>{s.sku_name}</strong> <small>{s.sku_id} · {s.category}</small></span>
                        </label>
                      );
                    })}
                  </div>
                </div>
                <div className="v3-promo-params">
                  <div className="v3-promo-sec-title">2. 促销参数与实时财务/库存联动</div>
                  <div className="sim-form-grid">
                    <label className="sim-field">
                      <span>活动名称</span>
                      <input type="text" value={promoName} onChange={(e) => setPromoName(e.target.value)} />
                    </label>
                    <label className="sim-field">
                      <span>销量拉升幅度（%）</span>
                      <input
                        type="number"
                        min={-30}
                        max={200}
                        step={5}
                        value={promoLiftPct}
                        onChange={(e) => {
                          const v = Number(e.target.value) || 0;
                          setPromoLiftPct(v);
                          void runPromoPreview(promoSkus, v, promoDiscount, promoCost);
                        }}
                      />
                    </label>
                    <label className="sim-field">
                      <span>促销折扣（如 0.92 = 92折）</span>
                      <input
                        type="number"
                        min={0.5}
                        max={1}
                        step={0.02}
                        value={promoDiscount}
                        onChange={(e) => {
                          const v = Number(e.target.value) || 0.92;
                          setPromoDiscount(v);
                          void runPromoPreview(promoSkus, promoLiftPct, v, promoCost);
                        }}
                      />
                    </label>
                    <label className="sim-field">
                      <span>活动费用预算（元）</span>
                      <input
                        type="number"
                        min={0}
                        step={1000}
                        value={promoCost}
                        onChange={(e) => {
                          const v = Number(e.target.value) || 0;
                          setPromoCost(v);
                          void runPromoPreview(promoSkus, promoLiftPct, promoDiscount, v);
                        }}
                      />
                    </label>
                  </div>

                  {promoSim && (
                    <>
                      <div className="v3-promo-kpis">
                        <div>
                          <span>预计增量销量</span>
                          <strong className="tnum">+{fmtNum(promoSim.summary.incremental_qty, 0)} {_uom}</strong>
                        </div>
                        <div>
                          <span>预计增量销售金额</span>
                          {(() => {
                            const incRev = promoSim.summary.incremental_sales_revenue_yuan ?? promoSim.summary.revenue_delta_yuan;
                            return (
                              <strong className={`tnum ${incRev >= 0 ? 'is-gap-ok' : 'is-gap-neg'}`}>
                                {fmtSignedQty(incRev, '元')}
                              </strong>
                            );
                          })()}
                        </div>
                        <div>
                          <span>促销 ROI</span>
                          <strong className="tnum">{promoSim.summary.promo_roi}x</strong>
                        </div>
                        <div>
                          <span>安全库存预警</span>
                          <strong className={`tnum ${promoSim.summary.safety_stock_breach_count > 0 ? 'is-gap-neg' : 'is-gap-ok'}`}>
                            {promoSim.summary.safety_stock_breach_count} SKU
                          </strong>
                        </div>
                      </div>
                      <div className="tbl-wrap" style={{ maxHeight: 190, overflowY: 'auto' }}>
                        <table className="tbl v3-compact-tbl">
                          <thead>
                            <tr>
                              <th>SKU</th>
                              <th className="num">增量({_uom})</th>
                              <th className="num">增量销售金额(元)</th>
                              <th className="num"><TermTip term="DOS" label="DOS" /> 变化</th>
                              <th>库存水位</th>
                            </tr>
                          </thead>
                          <tbody>
                            {promoSim.sku_impacts.map((imp) => {
                              const skuIncRev = imp.sales_revenue_delta_yuan ?? (imp.unit_price ? Math.round(imp.delta_qty * imp.unit_price) : imp.revenue_delta_yuan ?? 0);
                              return (
                              <tr key={imp.sku_id}>
                                <td><strong>{imp.sku_name}</strong></td>
                                <td className="num tnum">+{fmtNum(imp.delta_qty, 0)}</td>
                                <td className="num tnum">{fmtSignedQty(skuIncRev, '元')}</td>
                                <td className="num tnum">{imp.dos_before}d → {imp.dos_after}d</td>
                                <td>
                                  <span className={`pill ${imp.breaches_safety_stock ? 'pill-risk' : 'pill-ok'}`}>
                                    {imp.breaches_safety_stock ? '跌破安全库存' : '水位安全'}
                                  </span>
                                </td>
                              </tr>
                              );
                            })}
                          </tbody>
                        </table>
                      </div>
                    </>
                  )}
                </div>
              </div>
            </div>
            <div className="modal-foot">
              <button type="button" className="btn btn-ghost" onClick={() => setPromoOpen(false)}>取消</button>
              <button
                type="button"
                className="btn btn-primary"
                disabled={promoBusy || promoSkus.length === 0}
                onClick={() => void handleApplyPromo()}
                data-promo-apply-btn="1"
              >
                {promoBusy ? '测算/应用中…' : sandbox.active ? '应用促销至模拟沙箱' : '确认应用促销至预测'}
              </button>
            </div>
          </div>
        </div>
      )}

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