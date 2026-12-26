import AltBomModal from '../components/AltBomModal';
import ApsExecutionDrawer from '../components/ApsExecutionDrawer';
import ApsEnterpriseConstraintsPanel from '../components/ApsEnterpriseConstraintsPanel';
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import ExecutablePlanModal from '../components/ExecutablePlanModal';
import TraceNumber from '../components/TraceNumber';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { apiDelete, apiGet, apiPost, apiPut, fmtNum } from '../api/client';
import {
  AddBackupLineModal,
  type ApsJob,
  CreateDowntimeModal,
  CreateWoModal,
  type DailyCalendarCell,
  type DailyPlanRow,
  DailyShiftModal,
  type DispatchSheetData,
  type LineLoad,
  MergeWoModal,
  ParallelAddSkuModal,
  SafetyStockBalanceModal,
  type SafetyStockBalanceBoard,
  type ShortageAllocationBoard,
  ShortageAllocationModal,
  SkuRateModal,
  type TimelineBlock,
} from '../components/ApsInterventionModals';
import { LockIcon } from '../components/Icons';
import { PlanVersionBar } from '../components/PlanVersionBar';
import { RichHoverCard, type RichHoverContent } from '../components/RichHoverCard';
import { SlideDrawer } from '../components/SlideDrawer';
import { TermTip } from '../components/TermTip';
import { useAppContext, useAsOfDate, useFactoryLabel, useUnitConfig, useTerminology } from '../store/AppContext';
import { downloadCsv } from '../utils/csv';
import {
  DEFAULT_HORIZON_DAYS,
  LANE_ITEM_H,
  LANE_ROW_PAD,
  LANE_ROW_STRIDE,
  QUICK_HORIZONS,
  compareLineCode,
  computeLiveRipple,
  computeVisualSegments,
  formatLineDisplay,
  formatShiftClock,
  getJobTone,
  isJobInFreezeZone,
  isJobQmsHeld,
  layoutLaneItems,
  shiftShortLabel,
  toneLabel,
  tonePill,
} from '../components/aps/apsHelpers';
import type {
  AiRecommendation,
  ApsOverviewV3,
  ImpactNotice,
  LiveRippleResult,
  MesSyncResult,
  PeggingTraceData,
  PlacedBlock,
  RegeneratePreview,
} from '../components/aps/apsTypes';
import { ApsKpiCards } from '../components/aps/ApsKpiCards';
import ActiveFeaturesStrip from '../components/ActiveFeaturesStrip';
import { ApsPeggingDrawer } from '../components/aps/ApsPeggingDrawer';
import { ApsEquipmentDowntimeModal } from '../components/aps/ApsEquipmentDowntimeModal';
import { ApsDispatchModal } from '../components/aps/ApsDispatchModal';

export default function ApsPage() {
  const { baseUom: _uom, rateUom: _rateUom } = useUnitConfig();
  const _t = useTerminology();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const {
    meta, factory, refreshTick, refreshAll, currentUser, pushToast,
    simState, applySimApsOverride,
    sandbox, startSandbox, startEventSandbox, runSandboxOp, undoSandboxOp,
  } = useAppContext();
  const asOfDate = useAsOfDate();
  const factoryLabel = useFactoryLabel();

  const [highlightMoId, setHighlightMoId] = useState<string>('');
  const [directEditMode, setDirectEditMode] = useState<boolean>(true);
  const [peakToggleBusy, setPeakToggleBusy] = useState<boolean>(false);
  const [peakPreview, setPeakPreview] = useState<{
    branch_id: string;
    base_load_pct: number;
    projected_load_pct: number;
    projected_mo_delta: number;
  } | null>(null);
  const [bdStageBusy, setBdStageBusy] = useState<boolean>(false);
  const [bdStageEta, setBdStageEta] = useState<number>(6);
  const [bdStageNote, setBdStageNote] = useState<string>('');
  const [wipInputQty, setWipInputQty] = useState<number>(0);
  const [wipBusy, setWipBusy] = useState<boolean>(false);
  const [ganttFocusMode, setGanttFocusMode] = useState<boolean>(false);
  const [regenModalOpen, setRegenModalOpen] = useState<boolean>(false);
  const [regenPreview, setRegenPreview] = useState<RegeneratePreview | null>(null);
  const [regenLoading, setRegenLoading] = useState<boolean>(false);
  const [regenMode, setRegenMode] = useState<'keep_locked' | 'clear_manual' | 'sync_demand_full'>('keep_locked');
  const [optimizingSeq, setOptimizingSeq] = useState<boolean>(false);
  const [rippleMoIds, setRippleMoIds] = useState<Set<string>>(() => new Set());
  const [smartBatchBusy, setSmartBatchBusy] = useState<boolean>(false);
  const [smartBatchOpen, setSmartBatchOpen] = useState<boolean>(false);
  const [autonomyZones, setAutonomyZones] = useState<{
    green: { today_count: number; headline: string };
    yellow: { pending_count: number };
    red: { alert_count: number };
  } | null>(null);

  const [data, setData] = useState<ApsOverviewV3 | null>(null);
  const [loading, setLoading] = useState<boolean>(true);
  const [recomputing, setRecomputing] = useState<boolean>(false);
  const [syncingMes, setSyncingMes] = useState<boolean>(false);
  const [mesNotice, setMesNotice] = useState<MesSyncResult | null>(null);
  const [impactNotice, setImpactNotice] = useState<ImpactNotice | null>(null);
  const [opBusy, setOpBusy] = useState<boolean>(false);

  const [search, setSearch] = useState<string>('');
  const [lineFocusFilter, setLineFocusFilter] = useState<string>('all');
  const [onlyAbnormal, setOnlyAbnormal] = useState<boolean>(false);
  const [expandedLines, setExpandedLines] = useState<Set<string>>(() => new Set());
  const [draggingMoId, setDraggingMoId] = useState<string | null>(null);
  const draggingMoRef = useRef<string | null>(null);
  const dragGrabOffsetPxRef = useRef<number>(0);
  const dragJobDurationHRef = useRef<number>(4);
  const pointerDragRef = useRef<{
    moId: string;
    job: ApsJob;
    originLine: string;
    startX: number;
    startY: number;
    grabOffsetPx: number;
    started: boolean;
  } | null>(null);
  const suppressClickMoRef = useRef<string | null>(null);
  const rafMoveRef = useRef<number | null>(null);
  const liveRippleRef = useRef<LiveRippleResult | null>(null);
  const [liveRipple, setLiveRipple] = useState<LiveRippleResult | null>(null);
  const [dragSnapStep, setDragSnapStep] = useState<'free' | '30m' | '1h' | 'snap_prev'>('free');

  const [selectedMoId, setSelectedMoId] = useState<string | null>(null);
  const [woTab, setWoTab] = useState<'overview' | 'material' | 'process' | 'adjust'>('overview');
  const [poolOpen, setPoolOpen] = useState<boolean>(false);
  const [moreToolsOpen, setMoreToolsOpen] = useState<boolean>(false);
  const [foodEconOpen, setFoodEconOpen] = useState<boolean>(false);
  const [foodEconLoading, setFoodEconLoading] = useState<boolean>(false);
  const [applyingAltKey, setApplyingAltKey] = useState<string | null>(null);
  const [foodEconData, setFoodEconData] = useState<{
    alt_bom?: {
      unlockable_count?: number;
      total_extra_cost_yuan?: number;
      options?: Array<{
        mo_id: string;
        sku_id?: string;
        sku_name: string;
        plan_qty?: number;
        primary_material_id: string;
        primary_material_name: string;
        alt_material_id: string;
        alt_material_name: string;
        unit_cost_delta_yuan?: number;
        total_cost_delta_yuan: number;
        unlock_status: string;
        quality_note?: string;
      }>;
      applied_approvals?: Array<{
        mo_id: string;
        sku_name: string;
        primary_material_name: string;
        alt_material_name: string;
        extra_cost_yuan: number;
        actor: string;
        applied_at: string;
      }>;
    };
    tou_energy?: {
      tariff_yuan_per_kwh?: { valley: number; flat: number; peak: number };
      high_energy_lines?: string[];
      valley_shifted_jobs?: number;
      high_energy_total_kwh?: number;
      valley_shifted_kwh?: number;
      estimated_weekly_saving_yuan?: number;
      summary_note?: string;
    };
  } | null>(null);

  const loadFoodEconomics = async () => {
    setFoodEconLoading(true);
    try {
      const res = await apiGet<typeof foodEconData>(`/aps/food-economics?factory=${encodeURIComponent(factory || 'all')}`);
      setFoodEconData(res);
    } catch (e) {
      pushToast('warn', `加载峰谷电价与替代 BOM 测算失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setFoodEconLoading(false);
    }
  };

  const handleApplyAltBomUnlock = async (op: {
    mo_id: string;
    primary_material_id: string;
    alt_material_id: string;
    primary_material_name: string;
    alt_material_name: string;
  }) => {
    const key = `${op.mo_id}-${op.primary_material_id}`;
    setApplyingAltKey(key);
    try {
      await apiPost('/aps/alt-bom/apply', {
        mo_id: op.mo_id,
        primary_material_id: op.primary_material_id,
        alt_material_id: op.alt_material_id,
        actor: currentUser?.display_name || '张厂长',
      });
      pushToast('ok', `已批准工单 ${op.mo_id} 采纳替代料「${op.alt_material_name}」并解锁排产`);
      await loadFoodEconomics();
      refreshAll();
    } catch (e) {
      pushToast('err', `解锁失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setApplyingAltKey(null);
    }
  };

  const handleExportAltBomCsv = () => {
    const opts = foodEconData?.alt_bom?.options || [];
    const applied = foodEconData?.alt_bom?.applied_approvals || [];
    if (!opts.length && !applied.length) {
      pushToast('warn', '当前暂无缺料替代料审批项可导出');
      return;
    }
    const stamp = new Date().toISOString().slice(0, 10);
    const rows = [
      ['状态', '工单号', '商品名称', '缺料原物料', '建议/已批替代料', '额外成本(元)', `单${_uom}增量成本(元)`, '质量/审批说明'],
      ...opts.map((o) => [
        '待审批解锁', o.mo_id, o.sku_name, o.primary_material_name, o.alt_material_name,
        o.total_cost_delta_yuan, o.unit_cost_delta_yuan ?? 0, o.quality_note || o.unlock_status,
      ]),
      ...applied.map((a) => [
        '已批准解锁', a.mo_id, a.sku_name, a.primary_material_name, a.alt_material_name,
        a.extra_cost_yuan, 0, `${a.actor} 于 ${a.applied_at} 批准`,
      ]),
    ];
    downloadCsv(rows, `采购缺料与替代料审批单-${stamp}.csv`);
    pushToast('ok', `已导出 ${opts.length + applied.length} 条采购缺料与替代料审批单`);
  };
  const [aiRecsOpen, setAiRecsOpen] = useState<boolean>(false);
  const [editLine, setEditLine] = useState<string>('');
  const [editDueDate, setEditDueDate] = useState<string>('');
  const [editQty, setEditQty] = useState<number>(0);
  const [editLocked, setEditLocked] = useState<boolean>(false);
  const [editOverlapPct, setEditOverlapPct] = useState<number>(35);
  const [editStationSlot, setEditStationSlot] = useState<number>(1);
  const [editManualNote, setEditManualNote] = useState<string>('');
  const [partialFirstQty, setPartialFirstQty] = useState<number>(0);
  const [partialBackDue, setPartialBackDue] = useState<string>('');
  const [partialReason, setPartialReason] = useState<string>('');
  const [savingMove, setSavingMove] = useState<boolean>(false);
  const [runningRecId, setRunningRecId] = useState<string>('');

  // 工艺与日产能、检修编辑、4大干预、拆单
  const [capDrawerOpen, setCapDrawerOpen] = useState<boolean>(false);
  const [capDraft, setCapDraft] = useState<Record<string, string>>({});
  const [savingCapLine, setSavingCapLine] = useState<string>('');
  const [editingMaint, setEditingMaint] = useState<TimelineBlock | null>(null);
  const [maintDate, setMaintDate] = useState<string>('');
  const [maintHours, setMaintHours] = useState<number>(4);
  const [degradeSpeedPct, setDegradeSpeedPct] = useState<number>(70);
  const [extendDeltaH, setExtendDeltaH] = useState<number>(2);
  const [savingMaint, setSavingMaint] = useState<boolean>(false);

  const [intervening, setIntervening] = useState<string>('');
  const [expEta, setExpEta] = useState<string>('');
  const [donorMo, setDonorMo] = useState<string>('');
  const [altMatId, setAltMatId] = useState<string>('M-003');
  const [splitQty, setSplitQty] = useState<number>(0);
  const [splitTargetLine, setSplitTargetLine] = useState<string>('');
  const [splitTargetDue, setSplitTargetDue] = useState<string>('');
  const [overrideReason, setOverrideReason] = useState<string>('');

  // 新增全维度人为干预弹窗状态
  const [shiftModalTarget, setShiftModalTarget] = useState<{ lineCode: string; lineName: string; cell: DailyCalendarCell } | null>(null);
  const [rateModalTarget, setRateModalTarget] = useState<{ skuId: string; skuName: string; lineCode: string; lineName: string; currentRate: number } | null>(null);
  const [addLineOpen, setAddLineOpen] = useState<boolean>(false);
  const [createDtOpen, setCreateDtOpen] = useState<boolean>(false);
  const [createWoOpen, setCreateWoOpen] = useState<boolean>(false);
  const [mergeWoOpen, setMergeWoOpen] = useState<boolean>(false);
  const [shortageOpen, setShortageOpen] = useState<boolean>(false);
  const [shortageBoard, setShortageBoard] = useState<ShortageAllocationBoard | null>(null);
  const [shortageLoading, setShortageLoading] = useState<boolean>(false);
  const [parallelAddLine, setParallelAddLine] = useState<{ lineCode: string; lineName: string } | null>(null);
  const [ssBalanceOpen, setSsBalanceOpen] = useState<boolean>(false);
  const [ssBalanceBoard, setSsBalanceBoard] = useState<SafetyStockBalanceBoard | null>(null);
  const [ssBalanceLoading, setSsBalanceLoading] = useState<boolean>(false);
  const [applyingRecId, setApplyingRecId] = useState<string>('');
  const [ganttZoom, setGanttZoom] = useState<'day' | 'shift' | 'hour'>('shift');
  const [horizonDaysState, setHorizonDaysState] = useState<number>(DEFAULT_HORIZON_DAYS);
  const [ganttStart, setGanttStart] = useState<string>('');
  const [ganttEnd, setGanttEnd] = useState<string>('');
  const [execPlanOpen, setExecPlanOpen] = useState<boolean>(false);
  const [execLoopOpen, setExecLoopOpen] = useState<boolean>(false);
  const [enterpriseConstraintsOpen, setEnterpriseConstraintsOpen] = useState<boolean>(false);
  const [altBomOpen, setAltBomOpen] = useState<boolean>(false);

  // 车间生产计划指令单 & 仓库领料弹窗
  const [dispatchOpen, setDispatchOpen] = useState<boolean>(false);
  const [dispatchDate, setDispatchDate] = useState<string>('all');
  const [dispatchLine, setDispatchLine] = useState<string>('all');
  const [dispatchTab, setDispatchTab] = useState<'daily' | 'dispatch' | 'picking' | 'expedite'>('daily');
  const [dispatchData, setDispatchData] = useState<DispatchSheetData | null>(null);
  const [dispatchLoading, setDispatchLoading] = useState<boolean>(false);

  const loadOverview = useCallback(() => {
    let alive = true;
    setLoading(true);
    apiGet<ApsOverviewV3>('/aps/overview', {
      factory,
      horizon_days: horizonDaysState,
      start_date: ganttStart || undefined,
      end_date: ganttEnd || undefined,
    })
      .then((res) => {
        if (alive) {
          setData(res);
          if (ganttStart || ganttEnd) {
            pushToast('ok', `已切换排程区间 ${res.start_date} ~ ${res.end_date || res.day_labels?.[res.day_labels.length - 1]?.date || ''}（${res.horizon_days} 天窗口）`);
          }
        }
      })
      .catch((e: unknown) => {
        if (alive) pushToast('err', `智能排产加载失败：${e instanceof Error ? e.message : '未知错误'}`);
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => { alive = false; };
  }, [factory, horizonDaysState, ganttStart, ganttEnd, pushToast]);

  useEffect(() => {
    return loadOverview();
  }, [loadOverview, refreshTick]);

  // 当交互式模拟沙箱激活时，整个 APS 视图实时切换为沙箱内存库求解结果
  const effectiveData: ApsOverviewV3 | null = useMemo(() => {
    if (sandbox.active && sandbox.data?.aps_overview) {
      return sandbox.data.aps_overview as unknown as ApsOverviewV3;
    }
    return data;
  }, [sandbox.active, sandbox.data, data]);

  const plan = effectiveData?.active_plan;
  const freezeDays = effectiveData?.freeze_days ?? 3;
  const horizonDays = effectiveData?.horizon_days ?? horizonDaysState;
  const dayLabels = useMemo(() => (effectiveData?.day_labels ?? []).slice(0, horizonDays), [effectiveData, horizonDays]);

  const activeSim = simState.active && simState.result && !simState.result.needs_clarification ? simState.result : null;
  const simItems = useMemo<ApsJob[] | null>(() => {
    if (sandbox.active) return null;
    const raw = (simState.apsDraftEdited?.items ?? activeSim?.aps_draft?.items) as unknown;
    return Array.isArray(raw) && raw.length > 0 ? (raw as ApsJob[]) : null;
  }, [sandbox.active, simState.apsDraftEdited, activeSim]);
  const simLineSummary = useMemo<LineLoad[] | null>(() => {
    if (sandbox.active) return null;
    const raw = (simState.apsDraftEdited?.line_summary ?? activeSim?.aps_draft?.line_summary) as unknown;
    return Array.isArray(raw) && raw.length > 0 ? (raw as LineLoad[]) : null;
  }, [sandbox.active, simState.apsDraftEdited, activeSim]);
  const isLegacySimMode = Boolean(!sandbox.active && activeSim && simItems);

  const lines = useMemo(() => {
    const raw = simLineSummary ?? plan?.line_summary ?? [];
    return [...raw].sort((a, b) => compareLineCode(a.line_code, b.line_code));
  }, [simLineSummary, plan]);
  const displayedLines = useMemo(
    () => (lineFocusFilter === 'all' ? lines : lines.filter((l) => l.line_code === lineFocusFilter)),
    [lines, lineFocusFilter],
  );
  const allJobs = useMemo(() => simItems ?? plan?.items ?? [], [simItems, plan]);
  const shiftHoursPerDay = Number(effectiveData?.effective_constraints?.shift?.hours_per_day || allJobs[0]?.axis_hours_per_day || 12);
  const cleaningBlocks = useMemo(() => plan?.cleaning_blocks ?? [], [plan]);
  const maintBlocks = useMemo(() => {
    const base = plan?.maint_blocks ?? [];
    if (!isLegacySimMode || !activeSim || !Array.isArray(activeSim.maint_blocks) || !activeSim.maint_blocks.length) return base;
    const hpd = shiftHoursPerDay;
    const startIso = effectiveData?.start_date || asOfDate;
    const extra: TimelineBlock[] = activeSim.maint_blocks.map((mb) => {
      const sd = String(mb.start_date || startIso).slice(0, 10);
      const dayDiff = Math.max(0, Math.min(horizonDays - 1, Math.round((Date.parse(sd) - Date.parse(startIso)) / 86400000)));
      return {
        line_code: String(mb.line_code || ''),
        start_hour: dayDiff * hpd,
        hours: Number(mb.hours || 4),
        type: 'maint',
        label: String(mb.label || '沙箱停机检修'),
      };
    });
    return [...base, ...extra];
  }, [plan, isLegacySimMode, activeSim, allJobs, effectiveData?.start_date, horizonDays]);

  const dailyCalMatrix = effectiveData?.daily_calendar_matrix ?? {};
  const skuRowsByLine = effectiveData?.sku_rows_by_line ?? {};
  const skuLineRates = effectiveData?.sku_line_rates ?? {};
  const liveUndoStack = effectiveData?.undo_stack ?? [];
  const canUndo = sandbox.active ? (sandbox.data?.ops_count ?? 0) > 0 : liveUndoStack.length > 0;
  const lastUndoLabel = sandbox.active
    ? (sandbox.data?.ops?.[sandbox.data.ops.length - 1]?.label ?? '')
    : (liveUndoStack[0]?.action_label ?? '');

  const simChangedIds = useMemo(() => {
    const set = new Set<string>();
    if (!activeSim) return set;
    allJobs.forEach((j) => {
      if (j.is_sandbox_new || j.is_sandbox_modified) set.add(j.mo_id);
    });
    return set;
  }, [activeSim, allJobs]);

  const visibleJobs = useMemo(() => {
    const kw = search.trim().toLowerCase();
    return allJobs.filter((j) => {
      if (lineFocusFilter !== 'all' && j.line_code !== lineFocusFilter) return false;
      if (onlyAbnormal) {
        const abn =
          j.status === '缺料待排'
          || j.status === '排不下'
          || j.kitting_status === '缺料'
          || j.kitting_status === '部分齐套'
          || isJobQmsHeld(j)
          || j.on_time === false;
        if (!abn) return false;
      }
      if (!kw) return true;
      return `${j.mo_id}${j.sku_id}${j.sku_name}${j.line_code}${j.line_name}`.toLowerCase().includes(kw);
    });
  }, [allJobs, lineFocusFilter, onlyAbnormal, search]);

  useEffect(() => {
    setLineFocusFilter('all');
  }, [factory]);

  const selectedJob = useMemo(
    () => (selectedMoId ? allJobs.find((j) => j.mo_id === selectedMoId) ?? null : null),
    [allJobs, selectedMoId],
  );

  useEffect(() => {
    if (!selectedJob) return;
    setEditLine(selectedJob.line_code);
    setEditDueDate(selectedJob.due_date);
    setSplitQty(Math.max(50, Math.round(selectedJob.plan_qty * 0.5)));
    setWipInputQty(Number((selectedJob as unknown as Record<string, unknown>).completed_qty || 0));
    setSplitTargetLine(selectedJob.line_code);
    setSplitTargetDue(selectedJob.due_date);
    const donors = effectiveData?.traffic_meta?.[selectedJob.mo_id]?.donor_candidates ?? [];
    setDonorMo(donors[0]?.mo_id || '');
    setOverrideReason('');
  }, [selectedJob, effectiveData?.traffic_meta]);

  const [peggingTrace, setPeggingTrace] = useState<PeggingTraceData | null>(null);
  const [peggingLoading, setPeggingLoading] = useState(false);
  const [selectedRescueId, setSelectedRescueId] = useState<string | null>(null);
  const [rescueBusyId, setRescueBusyId] = useState<string | null>(null);
  const [unfreezeOpen, setUnfreezeOpen] = useState(false);
  const [unfreezeReason, setUnfreezeReason] = useState('');
  const [unfreezeBusy, setUnfreezeBusy] = useState(false);
  const dragInFlightRef = useRef(false);

  useEffect(() => {
    if (!selectedJob?.mo_id) {
      setPeggingTrace(null);
      setSelectedRescueId(null);
      return;
    }
    let alive = true;
    setPeggingLoading(true);
    setSelectedRescueId(null);
    apiGet<typeof peggingTrace>(`/aps/work-orders/${encodeURIComponent(selectedJob.mo_id)}/pegging-trace?horizon_days=${horizonDays}`)
      .then((res) => { if (alive) setPeggingTrace(res); })
      .catch(() => { if (alive) setPeggingTrace(null); })
      .finally(() => { if (alive) setPeggingLoading(false); });
    return () => { alive = false; };
  }, [selectedJob?.mo_id, horizonDays]);

  useEffect(() => {
    if (!effectiveData?.line_capacities) return;
    const next: Record<string, string> = {};
    effectiveData.line_capacities.forEach((lc) => {
      next[lc.line_code] = String(Math.round(lc.daily_capacity_cases));
    });
    setCapDraft(next);
  }, [effectiveData?.line_capacities]);

  const loadDispatchSheet = useCallback((dateVal: string, lineVal = dispatchLine) => {
    if (sandbox.active && effectiveData) {
      // 在模拟沙箱态下直接按当前沙箱排程即时生成车间按日计划指令单与累加扣减领料单
      const curFreezeMode = effectiveData?.policy_ui?.freeze_mode || meta?.policy_ui?.freeze_mode || 'hybrid';
      const resolveFacName = (fc?: string) => factoryLabel(fc);
      const schedJobs = allJobs.filter((j) => j.status === '已排产');
      const rows: DailyPlanRow[] = [];
      const scopedJobs = schedJobs
        .filter((j) => (lineVal === 'all' || j.line_code === lineVal) && (dateVal === 'all' || j.start_date === dateVal))
        .sort((a, b) => {
          const dCmp = String(a.start_date || '').localeCompare(String(b.start_date || ''));
          if (dCmp !== 0) return dCmp;
          const lCmp = compareLineCode(a.line_code, b.line_code);
          if (lCmp !== 0) return lCmp;
          return String(a.mo_id || '').localeCompare(String(b.mo_id || ''));
        });
      const dispRows = scopedJobs.map((j) => ({
        mo_id: j.mo_id,
        factory_code: j.factory_code || 'DG',
        workshop_name: `${resolveFacName(j.factory_code)}·包装生产车间`,
        line_code: j.line_code,
        line_name: formatLineDisplay(j.line_code, j.line_name),
        start_date: j.start_date,
        due_date: j.due_date,
        sku_id: j.sku_id,
        sku_name: j.sku_name,
        plan_qty: Math.round(j.plan_qty),
        plan_hours: j.plan_hours,
        is_frozen: isJobInFreezeZone(j, freezeDays, curFreezeMode),
        check_status: j.check_status || 'green',
      }));
      schedJobs.forEach((j) => {
        if (lineVal !== 'all' && j.line_code !== lineVal) return;
        const sd = j.start_day ?? 0;
        const ed = j.end_day ?? sd;
        const span = Math.max(1, ed - sd + 1);
        const moFrozen = isJobInFreezeZone(j, freezeDays, curFreezeMode);
        const lineDisp = formatLineDisplay(j.line_code, j.line_name);
        for (let d = sd; d <= Math.min(horizonDays - 1, ed); d += 1) {
          const pDate = dayLabels[d]?.date || j.start_date;
          if (dateVal !== 'all' && pDate !== dateVal) continue;
          const cal = (dailyCalMatrix[j.line_code] || []).find((c) => c.day_idx === d);
          rows.push({
            plan_date: pDate,
            day_label: `D${d + 1}`,
            workshop_name: `${resolveFacName(j.factory_code)}·生产车间`,
            line_code: j.line_code,
            line_name: lineDisp,
            shift_label: cal?.shift_mode || 'standard',
            day_cap_hours: cal?.cap_hours ?? shiftHoursPerDay,
            day_load_pct: cal?.load_pct ?? 0,
            mo_id: j.mo_id,
            sku_id: j.sku_id,
            sku_name: j.sku_name,
            daily_qty: Math.round(j.plan_qty / span),
            daily_hours: Number((j.plan_hours / span).toFixed(1)),
            net_rate: skuLineRates[`${j.sku_id}@${j.line_code}`]?.net_rate ?? j.net_rate ?? 60,
            setup_note: d === sd && j.setup_hours > 0 ? `${j.setup_type || '换线'} ${j.setup_hours}h` : '连产免换线',
            due_date: j.due_date,
            is_frozen: moFrozen,
            check_status: j.check_status || 'green',
          });
        }
      });
      rows.sort((a, b) => {
        const dCmp = a.plan_date.localeCompare(b.plan_date);
        if (dCmp !== 0) return dCmp;
        const lCmp = compareLineCode(a.line_code, b.line_code);
        if (lCmp !== 0) return lCmp;
        return a.mo_id.localeCompare(b.mo_id);
      });

      // 沙箱模式同样按 (start_date, 自然产线序, mo_id) 累加扣减在库余额生成真实领料单
      const remainingOh: Record<string, number> = {};
      const sbPickingRows: DispatchSheetData['picking_rows'] = [];
      const seenMats = new Set<string>();
      scopedJobs.forEach((j) => {
        const lineDisp = formatLineDisplay(j.line_code, j.line_name);
        const bomList = (j.bom_losses && j.bom_losses.length > 0)
          ? j.bom_losses.map((b) => ({
              material_id: b.material_id,
              material_name: b.material_name,
              unit: b.unit || 'kg',
              required_qty: Number((b.need_with_loss ?? b.standard_need ?? j.plan_qty * (b.usage_per_unit || 0.5)).toFixed(1)),
              on_hand: Number((b.on_hand ?? 0).toFixed(1)),
              stage_name: b.unit === 'kg' || b.unit === 'L' ? '前道配料' : '后道包装',
            }))
          : (effectiveData.bom_eta_map?.[j.mo_id] || []).map((be) => ({
              material_id: be.material_id,
              material_name: be.material_name,
              unit: be.unit || '套',
              required_qty: Number(Math.max(1, Math.round(j.plan_qty)).toFixed(1)),
              on_hand: be.status === '齐套' ? Number(Math.max(1, Math.round(j.plan_qty * 1.2)).toFixed(1)) : 0,
              stage_name: '主辅料齐套',
            }));
        bomList.forEach((b) => {
          seenMats.add(b.material_id);
          if (!(b.material_id in remainingOh)) {
            remainingOh[b.material_id] = Math.max(0, b.on_hand);
          }
          const remBefore = remainingOh[b.material_id];
          let status = '库存充足';
          if (remBefore + 1e-6 >= b.required_qty) {
            remainingOh[b.material_id] = Number(Math.max(0, remBefore - b.required_qty).toFixed(1));
          } else {
            const gap = Number(Math.max(0, b.required_qty - remBefore).toFixed(1));
            remainingOh[b.material_id] = 0;
            status = `缺料(缺口 ${gap}${b.unit})`;
          }
          sbPickingRows.push({
            mo_id: j.mo_id,
            line_name: lineDisp,
            start_date: j.start_date,
            stage_name: b.stage_name,
            sku_id: j.sku_id,
            sku_name: j.sku_name,
            material_id: b.material_id,
            material_name: b.material_name,
            required_qty: b.required_qty,
            unit: b.unit,
            on_hand: b.on_hand,
            status,
          });
        });
      });

      setDispatchData({
        factory,
        target_date: dateVal,
        line_code: lineVal,
        available_dates: dayLabels.map((d) => d.date),
        available_lines: lines.map((l) => ({ line_code: l.line_code, line_name: formatLineDisplay(l.line_code, l.line_name) })),
        summary: {
          total_orders: dispRows.length,
          total_daily_rows: rows.length,
          total_qty: Math.round(dispRows.reduce((a, b) => a + b.plan_qty, 0)),
          total_hours: Number(dispRows.reduce((a, b) => a + b.plan_hours, 0).toFixed(1)),
          total_materials: seenMats.size,
        },
        daily_plan_rows: rows,
        dispatch_rows: dispRows,
        picking_rows: sbPickingRows,
      });
      return;
    }
    setDispatchLoading(true);
    apiGet<DispatchSheetData>('/aps/dispatch-sheet', { factory, target_date: dateVal, line_code: lineVal })
      .then((res) => setDispatchData(res))
      .catch((e: unknown) => pushToast('err', `车间生产计划单加载失败：${e instanceof Error ? e.message : '未知错误'}`))
      .finally(() => setDispatchLoading(false));
  }, [factory, dispatchLine, sandbox.active, effectiveData, allJobs, horizonDays, dayLabels, dailyCalMatrix, skuLineRates, lines, pushToast]);

  const loadShortageBoard = useCallback(() => {
    setShortageLoading(true);
    apiGet<ShortageAllocationBoard>('/aps/shortage-allocation', { factory })
      .then((res) => setShortageBoard(res))
      .catch((e: unknown) => pushToast('err', `缺货分货方案加载失败：${e instanceof Error ? e.message : '未知错误'}`))
      .finally(() => setShortageLoading(false));
  }, [factory, pushToast]);

  const loadSsBalanceBoard = useCallback(() => {
    setSsBalanceLoading(true);
    apiGet<SafetyStockBalanceBoard>('/aps/safety-stock-balance', { factory })
      .then((res) => setSsBalanceBoard(res))
      .catch((e: unknown) => pushToast('err', `安全库存平衡板加载失败：${e instanceof Error ? e.message : '未知错误'}`))
      .finally(() => setSsBalanceLoading(false));
  }, [factory, pushToast]);

  function toggleExpandLine(lineCode: string) {
    setExpandedLines((prev) => {
      const next = new Set(prev);
      if (next.has(lineCode)) next.delete(lineCode);
      else next.add(lineCode);
      return next;
    });
  }

  function toggleExpandAll() {
    if (expandedLines.size >= lines.length && lines.length > 0) {
      setExpandedLines(new Set());
    } else {
      setExpandedLines(new Set(lines.map((l) => l.line_code)));
    }
  }

  // ---------------- 全维度人为干预处理器（自动适配正式版 / 模拟沙箱） ----------------
  async function handleUndo() {
    if (!canUndo || opBusy) return;
    setOpBusy(true);
    try {
      if (sandbox.active) {
        await undoSandboxOp();
        return;
      }
      const res = await apiPost<{ undone_snapshot_id: string; detail: string; overview: ApsOverviewV3 }>('/aps/undo', {
        factory,
        actor: currentUser.display_name,
      });
      setData(res.overview);
      refreshAll();
      pushToast('ok', `已撤销上一步操作：${res.detail}`);
    } catch (e: unknown) {
      pushToast('err', `撤销失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOpBusy(false);
    }
  }

  async function handleDragMove(
    moId: string,
    targetLineCode: string,
    targetDate: string,
    dayIdx: number,
    targetStartHour = 0,
  ) {
    if (dragInFlightRef.current) return;
    const job = allJobs.find((j) => j.mo_id === moId);
    if (!job) return;
    const curFreezeMode = effectiveData?.policy_ui?.freeze_mode || meta?.policy_ui?.freeze_mode || 'hybrid';
    if (isJobInFreezeZone(job, freezeDays, curFreezeMode) || job.is_locked) {
      pushToast('warn', `🔒 ${moId} 处于硬冻结区或已手工锁单，禁止拖拽`);
      return;
    }
    const allowGapInsert = effectiveData?.policy_ui?.allow_freeze_gap_insert ?? meta?.policy_ui?.allow_freeze_gap_insert ?? false;
    const blockFreezeDrop =
      dayIdx < freezeDays &&
      (curFreezeMode === 'fixed_days' || (curFreezeMode === 'hybrid' && !allowGapInsert));
    if (blockFreezeDrop) {
      pushToast('warn', `🔒 目标日期 ${targetDate}（D${dayIdx + 1}）位于前 ${freezeDays} 天硬冻结区，禁止拖入（可在「配置与排障中心 → 计划与排程规则 → 排程冻结、工艺衔接与选线」开启“允许冻结期空闲产能槽插单”或切为“按工单状态冻结”）`);
      return;
    }
    dragInFlightRef.current = true;
    setOpBusy(true);
    try {
      const payload = {
        mo_id: moId,
        target_line_code: targetLineCode,
        target_start_date: targetDate,
        target_start_hour: targetStartHour,
        factory,
        actor: currentUser.display_name,
      };
      if (sandbox.active) {
        const sbRes = await runSandboxOp('aps_drag_move', payload);
        if (sbRes) {
          const realRate = skuLineRates[`${job.sku_id}@${targetLineCode}`]?.net_rate ?? job.net_rate ?? 60;
          const oldH = Number((job.plan_hours ?? 0).toFixed(1));
          const newH = targetLineCode === job.line_code
            ? oldH
            : Number(Math.max(1.5, job.plan_qty / Math.max(realRate, 1)).toFixed(1));
          pushToast(
            'ok',
            `沙箱态已精确排入 ${moId} → ${targetLineCode}（${targetDate} ${formatShiftClock(targetStartHour)}），按节拍 ${realRate} ${_rateUom} 重算工时 ${oldH}h → ${newH}h`,
          );
        }
        return;
      }
      const res = await apiPost<{
        mo_id: string;
        from_line: string;
        to_line: string;
        target_start_date: string;
        old_hours: number;
        new_hours: number;
        new_rate: number;
        conflict_warnings?: string[];
        squeezed_orders: { mo_id: string; sku_name: string; line_code: string; from_start: string; to_start: string; became_late: boolean }[];
        overview: ApsOverviewV3;
      }>(`/aps/work-orders/${moId}/drag-move`, payload);
      setData(res.overview);
      refreshAll();
      if (res.conflict_warnings?.length) {
        pushToast('warn', `⚠ 已移至 ${res.to_line}（${res.target_start_date} ${formatShiftClock(targetStartHour)}），存在约束预警：${res.conflict_warnings[0]}`);
      } else {
        pushToast(
          'ok',
          `已精确排入 ${moId} → ${res.to_line}（${res.target_start_date} ${formatShiftClock(targetStartHour)}），按节拍 ${res.new_rate} ${_rateUom} 重算工时 ${res.old_hours}h → ${res.new_hours}h`,
        );
      }
      if (res.squeezed_orders?.length) {
        setImpactNotice({
          title: `拖拽调产 ${moId} 导致 ${res.squeezed_orders.length} 笔工单顺延/受挤占`,
          items: res.squeezed_orders.map((s) => ({
            mo_id: s.mo_id,
            sku_name: s.sku_name,
            line_code: s.line_code,
            detail: `${s.from_start || '待排'} → ${s.to_start || '排不下'}${s.became_late ? '（转为延期）' : ''}`,
            became_late: s.became_late,
          })),
        });
      }
    } catch (e: unknown) {
      pushToast('warn', `拖拽调产被拦截：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      dragInFlightRef.current = false;
      setOpBusy(false);
    }
  }

  async function handleSupervisorUnfreeze(moId: string) {
    const reasonClean = unfreezeReason.trim();
    if (!reasonClean) {
      pushToast('warn', '请填写主管临时解冻授权原因');
      return;
    }
    setUnfreezeBusy(true);
    try {
      const res = await apiPost<{
        mo_id: string;
        unfrozen: boolean;
        reason: string;
        overview: ApsOverviewV3;
      }>(`/aps/orders/${encodeURIComponent(moId)}/unfreeze`, {
        reason: reasonClean,
        factory,
        horizon_days: horizonDaysState,
        actor: currentUser.display_name,
      });
      if (res.overview) setData(res.overview);
      setUnfreezeOpen(false);
      setUnfreezeReason('');
      refreshAll();
      pushToast('ok', `🔓 主管已授权临时解冻 ${moId}，现在可直接拖拽改排（已写入治理审计）`);
    } catch (e: unknown) {
      pushToast('err', `临时解冻失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setUnfreezeBusy(false);
    }
  }

  async function handleExecuteRescueOption(opt: {
    option_id: string;
    title: string;
    feasible: boolean;
    extra_cost_yuan: number;
    saved_hours: number;
    action_params: Record<string, unknown>;
  }) {
    if (!selectedJob || !opt.feasible) return;
    setSelectedRescueId(opt.option_id);
    setRescueBusyId(opt.option_id);
    try {
      const ap = opt.action_params || {};
      const fallbackDate = flexDayOptions[0]?.date || selectedJob.start_date || effectiveData?.start_date || asOfDate;
      if (opt.option_id === 'double_shift') {
        const targetLine = String(ap.line_code || selectedJob.line_code);
        const planDate = String(ap.plan_date || ap.date || fallbackDate).slice(0, 10);
        const calPayload = {
          line_code: targetLine,
          plan_date: planDate,
          shift_mode: String(ap.shift_mode || 'double_shift'),
          base_hours: Number(ap.base_hours || 16),
          overtime_hours: Number(ap.overtime_hours || 0),
          is_off: false,
          notes: `一键救火：${selectedJob.mo_id} 本线开双班抢产`,
          factory,
          actor: currentUser.display_name,
        };
        if (sandbox.active) {
          await runSandboxOp('aps_daily_calendar', calPayload);
        } else {
          const res = await apiPut<{ delta_hours: number; overview: ApsOverviewV3 }>(
            `/aps/lines/${encodeURIComponent(targetLine)}/daily-calendar`,
            calPayload,
          );
          if (res.overview) setData(res.overview);
        }
        pushToast('ok', `⚡ 已执行「${opt.title}」：${targetLine} ${planDate} 开启双班，排程与负荷已实时刷新`);
      } else if (opt.option_id === 'alt_line') {
        const targetLine = String(ap.target_line_code || ap.target_line || '');
        if (!targetLine) throw new Error('缺少目标替代产线编码');
        const rawDate = String(ap.target_start_date || ap.date || fallbackDate).slice(0, 10);
        const rawIdx = dayLabels.findIndex((d) => d.date === rawDate);
        const safeDate = rawIdx >= 0 && rawIdx < freezeDays && flexDayOptions[0]?.date ? flexDayOptions[0].date : rawDate;
        const movePayload = {
          mo_id: selectedJob.mo_id,
          target_line_code: targetLine,
          target_start_date: safeDate,
          factory,
          actor: currentUser.display_name,
        };
        if (sandbox.active) {
          await runSandboxOp('aps_drag_move', movePayload);
        } else {
          const res = await apiPost<{ overview: ApsOverviewV3 }>(
            `/aps/work-orders/${encodeURIComponent(selectedJob.mo_id)}/drag-move`,
            movePayload,
          );
          if (res.overview) setData(res.overview);
        }
        pushToast('ok', `⚡ 已执行「${opt.title}」：${selectedJob.mo_id} 已切换至 ${targetLine}（${safeDate}）`);
      } else if (opt.option_id === 'subcontract') {
        const subRes = await apiPost<{ sub_mo_id?: string; vendor_name?: string }>('/aps/subcontract/orders', {
          vendor_code: String(ap.vendor_code || 'SUB-DG-PACK'),
          sku_id: String(ap.sku_id || selectedJob.sku_id),
          sku_name: String(ap.sku_name || selectedJob.sku_name),
          qty: Number(ap.qty || Math.max(1, Math.round(selectedJob.plan_qty * 0.5))),
          dispatch_date: String(ap.dispatch_date || fallbackDate).slice(0, 10),
          source_mo_id: String(ap.source_mo_id || selectedJob.mo_id),
          notes: `一键救火：${selectedJob.mo_id} 拆单委外分流`,
        });
        await loadOverview();
        pushToast('ok', `⚡ 已下发委外救火单 ${subRes?.sub_mo_id || ''}（${opt.title}），厂内负荷已释放`);
      }
      refreshAll();
      const freshTrace = await apiGet<typeof peggingTrace>(`/aps/work-orders/${encodeURIComponent(selectedJob.mo_id)}/pegging-trace?horizon_days=${horizonDays}`);
      setPeggingTrace(freshTrace);
    } catch (e: unknown) {
      pushToast('err', `执行救火方案失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setRescueBusyId(null);
    }
  }

  async function handleSaveDailyShift(payload: {
    line_code: string;
    plan_date: string;
    shift_mode: string;
    base_hours: number;
    overtime_hours: number;
    is_off: boolean;
    notes: string;
  }) {
    setOpBusy(true);
    try {
      if (sandbox.active) {
        const res = await runSandboxOp('aps_daily_calendar', payload);
        if (res) {
          setShiftModalTarget(null);
          pushToast('ok', `沙箱态已更新 ${payload.line_code} ${payload.plan_date} 班次与加班设置`);
        }
        return;
      }
      const res = await apiPut<{ delta_hours: number; overview: ApsOverviewV3 }>(
        `/aps/lines/${payload.line_code}/daily-calendar`,
        { ...payload, factory, actor: currentUser.display_name },
      );
      setData(res.overview);
      setShiftModalTarget(null);
      refreshAll();
      pushToast('ok', `${payload.line_code} ${payload.plan_date} 班次已更新（产能变动 ${res.delta_hours >= 0 ? '+' : ''}${res.delta_hours}h），负荷与加班成本已重算`);
    } catch (e: unknown) {
      pushToast('err', `班次/加班更新失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOpBusy(false);
    }
  }

  async function handleSaveDailyShiftBatch(payload: {
    line_code: string;
    plan_dates: string[];
    shift_mode: string;
    base_hours: number;
    overtime_hours: number;
    is_off: boolean;
    notes: string;
  }) {
    setOpBusy(true);
    try {
      if (sandbox.active) {
        const res = await runSandboxOp('aps_daily_calendar_batch', payload);
        if (res) {
          setShiftModalTarget(null);
          pushToast('ok', `沙箱态已批量更新 ${payload.line_code} 共 ${payload.plan_dates.length} 天班次与加班`);
        }
        return;
      }
      const res = await apiPut<{ updated_days: number; overview: ApsOverviewV3 }>(
        `/aps/lines/${payload.line_code}/daily-calendar-batch`,
        { ...payload, factory, actor: currentUser.display_name },
      );
      setData(res.overview);
      setShiftModalTarget(null);
      refreshAll();
      pushToast('ok', `已批量更新 ${payload.line_code} 共 ${res.updated_days} 天班次与加班（支持单次撤销整批回退）`);
    } catch (e: unknown) {
      pushToast('err', `批量排班失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOpBusy(false);
    }
  }

  async function handleSaveSkuRate(payload: { sku_id: string; line_code: string; net_rate: number }) {
    setOpBusy(true);
    try {
      if (sandbox.active) {
        const res = await runSandboxOp('aps_sku_rate', payload);
        if (res) {
          setRateModalTarget(null);
          pushToast('ok', `沙箱态已调整 ${payload.sku_id}@${payload.line_code} 节拍为 ${payload.net_rate} ${_rateUom}，工单条宽已实时更新`);
        }
        return;
      }
      const res = await apiPut<{ updated_mos: string[]; net_rate: number; overview: ApsOverviewV3 }>('/aps/sku-rates', {
        ...payload,
        factory,
        actor: currentUser.display_name,
      });
      setData(res.overview);
      setRateModalTarget(null);
      refreshAll();
      pushToast('ok', `${payload.sku_id}@${payload.line_code} 节拍已调至 ${res.net_rate} ${_rateUom}，已重算 ${res.updated_mos.length} 笔工单条宽`);
    } catch (e: unknown) {
      pushToast('err', `SKU 节拍调整失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOpBusy(false);
    }
  }

  async function handleAddBackupLine(payload: {
    line_name: string;
    factory_code: string;
    category: string;
    hours_per_day: number;
    workdays_per_wk: number;
    net_rate: number;
    changeover_min: number;
  }) {
    setOpBusy(true);
    try {
      if (sandbox.active) {
        const res = await runSandboxOp('aps_create_line', payload);
        if (res) {
          setAddLineOpen(false);
          pushToast('ok', `沙箱态已启用备用产线「${payload.line_name}」并加入排程`);
        }
        return;
      }
      const created = await apiPost<{ line_code: string; line_name: string }>('/aps/lines', {
        ...payload,
        actor: currentUser.display_name,
      });
      const ov = await apiGet<ApsOverviewV3>('/aps/overview', { factory, horizon_days: horizonDaysState });
      setData(ov);
      setAddLineOpen(false);
      refreshAll();
      pushToast('ok', `已启用备用产线 ${created.line_code}（${created.line_name}），立即可参与排程与跨线拖拽分流`);
    } catch (e: unknown) {
      pushToast('err', `新增备用产线失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOpBusy(false);
    }
  }

  async function handleCreateDowntime(payload: {
    line_code: string;
    down_type: string;
    event_category: 'PM' | 'BD' | 'PdM';
    source: string;
    start_date: string;
    impact_h: number;
    reason: string;
  }) {
    setOpBusy(true);
    try {
      if (sandbox.active) {
        const res = await runSandboxOp('aps_downtime_create', payload);
        if (res) {
          setCreateDtOpen(false);
          pushToast('ok', `沙箱态已登记 ${payload.line_code} ${payload.down_type}（${payload.impact_h}h），已按真实设备语义重排`);
        }
        return;
      }
      const res = await apiPost<{
        downtime_id: number;
        event_category?: string;
        pushed_orders: { mo_id: string; sku_name: string; from: string; to: string }[];
        overview: ApsOverviewV3;
      }>('/aps/downtime', { ...payload, factory, actor: currentUser.display_name });
      setData(res.overview);
      setCreateDtOpen(false);
      refreshAll();
      const catTag = payload.event_category === 'BD' ? '今日突发报修' : payload.event_category === 'PdM' ? '预测隐患预警' : '计划检修';
      pushToast('ok', `已登记 ${payload.line_code} ${catTag}（${payload.start_date} · ${payload.impact_h}h），影响顺延 ${res.pushed_orders.length} 笔工单`);
      if (res.pushed_orders.length) {
        setImpactNotice({
          title: `${payload.line_code} 新增${catTag}（${payload.impact_h}h）导致 ${res.pushed_orders.length} 笔工单顺延`,
          items: res.pushed_orders.map((p) => ({
            mo_id: p.mo_id,
            sku_name: p.sku_name,
            line_code: payload.line_code,
            detail: `${p.from || '原排期'} → ${p.to}`,
          })),
        });
      }
    } catch (e: unknown) {
      pushToast('err', `登记停机/预警失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOpBusy(false);
    }
  }

  async function handleDowntimeLifecycle(
    action: 'early_recovery' | 'extend_ettr' | 'degrade_speed' | 'convert_pdm_to_pm',
    extra: { delta_hours?: number; actual_hours?: number; degraded_speed_pct?: number; target_date?: string; impact_h?: number } = {},
  ) {
    if (!editingMaint || !editingMaint.id) return;
    setSavingMaint(true);
    try {
      const payload = {
        downtime_id: editingMaint.id,
        action,
        delta_hours: extra.delta_hours ?? extendDeltaH,
        actual_hours: extra.actual_hours,
        degraded_speed_pct: extra.degraded_speed_pct ?? degradeSpeedPct,
        target_date: extra.target_date ?? maintDate,
        impact_h: extra.impact_h,
        factory,
        actor: currentUser.display_name,
      };
      if (sandbox.active) {
        const res = await runSandboxOp('aps_downtime_lifecycle', payload);
        if (res) {
          setEditingMaint(null);
          pushToast('ok', `沙箱态已完成设备处置（${action}），甘特图产能与工单已实时重排`);
        }
        return;
      }
      const res = await apiPost<{ summary: string; overview: ApsOverviewV3 }>(
        `/aps/downtime/${editingMaint.id}/lifecycle`,
        payload,
      );
      setData(res.overview);
      setEditingMaint(null);
      refreshAll();
      pushToast('ok', res.summary || '设备状态处置完成并已重排');
    } catch (e: unknown) {
      pushToast('err', `设备状态处置失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setSavingMaint(false);
    }
  }

  async function handleDeleteMaint() {
    if (!editingMaint || !editingMaint.id) return;
    setSavingMaint(true);
    try {
      if (sandbox.active) {
        const res = await runSandboxOp('aps_downtime_delete', { downtime_id: editingMaint.id });
        if (res) {
          setEditingMaint(null);
          pushToast('ok', `沙箱态已取消检修窗口 #${editingMaint.id}，释放产能为急单让路`);
        }
        return;
      }
      const res = await apiDelete<{ overview: ApsOverviewV3 }>(
        `/aps/downtime/${editingMaint.id}?factory=${encodeURIComponent(factory)}&actor=${encodeURIComponent(currentUser.display_name)}`,
      );
      setData(res.overview);
      setEditingMaint(null);
      refreshAll();
      pushToast('ok', `已删除检修窗口（${editingMaint.line_code}），产能已释放并刷新甘特图`);
    } catch (e: unknown) {
      pushToast('err', `取消检修失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setSavingMaint(false);
    }
  }

  async function handleCreateManagedWo(payload: {
    sku_id: string;
    line_code: string;
    qty: number;
    due_date: string;
    priority: string;
    is_urgent_insert: boolean;
    pinned_start_date: string;
  }) {
    setOpBusy(true);
    try {
      if (sandbox.active) {
        const res = await runSandboxOp('aps_wo_create', payload);
        if (res) {
          setCreateWoOpen(false);
          const sq = (res.last_op_summary?.squeezed_orders ?? []) as { mo_id: string; sku_name: string; from_date?: string; to_date?: string; became_late?: boolean }[];
          pushToast('ok', `沙箱态已${payload.is_urgent_insert ? '急单插队' : '新增工单'} ${payload.sku_id} (${payload.qty} ${_uom})，受挤占 ${sq.length} 笔`);
          if (sq.length) {
            setImpactNotice({
              title: `沙箱急单插队挤占 ${sq.length} 笔现有工单`,
              items: sq.map((s) => ({
                mo_id: s.mo_id,
                sku_name: s.sku_name,
                detail: `${s.from_date || ''} → ${s.to_date || ''}${s.became_late ? '（延期预警）' : ''}`,
                became_late: s.became_late,
              })),
            });
          }
        }
        return;
      }
      const res = await apiPost<{
        mo_id: string;
        sku_name: string;
        squeezed_orders: { mo_id: string; sku_name: string; line_code: string; from_date: string; to_date: string; became_late: boolean }[];
        overview: ApsOverviewV3;
      }>('/aps/work-orders/manage', { ...payload, factory, actor: currentUser.display_name });
      setData(res.overview);
      setCreateWoOpen(false);
      refreshAll();
      pushToast('ok', `已${payload.is_urgent_insert ? '急单插队' : '新增工单'} ${res.mo_id}（${res.sku_name} ${payload.qty} ${_uom}），影响 ${res.squeezed_orders.length} 笔工单`);
      if (res.squeezed_orders.length) {
        setImpactNotice({
          title: `急单插队 ${res.mo_id} 挤占了 ${res.squeezed_orders.length} 笔现有工单`,
          items: res.squeezed_orders.map((s) => ({
            mo_id: s.mo_id,
            sku_name: s.sku_name,
            line_code: s.line_code,
            detail: `${s.from_date} → ${s.to_date}${s.became_late ? '（转为延期风险）' : ''}`,
            became_late: s.became_late,
          })),
        });
      }
    } catch (e: unknown) {
      pushToast('err', `新增工单/急单插队失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOpBusy(false);
    }
  }

  async function handleSplitWo() {
    if (!selectedJob) return;
    if (splitQty <= 0 || splitQty >= selectedJob.plan_qty) {
      pushToast('warn', `首批数量须在 1 ~ ${Math.round(selectedJob.plan_qty - 1)} ${_uom}之间`);
      return;
    }
    setOpBusy(true);
    try {
      const payload = {
        mo_id: selectedJob.mo_id,
        split_qty: splitQty,
        target_line_code: splitTargetLine,
        target_due_date: splitTargetDue,
        factory,
        actor: currentUser.display_name,
      };
      if (sandbox.active) {
        const res = await runSandboxOp('aps_wo_split', payload);
        if (res) {
          pushToast('ok', `沙箱态已拆单 ${selectedJob.mo_id}（首批 ${splitQty} ${_uom} + 尾批分流至 ${splitTargetLine}）`);
        }
        return;
      }
      const res = await apiPost<{ new_mo_id: string; qty_1: number; qty_2: number; overview: ApsOverviewV3 }>(
        `/aps/work-orders/${selectedJob.mo_id}/split`,
        payload,
      );
      setData(res.overview);
      refreshAll();
      pushToast('ok', `拆单完成：${selectedJob.mo_id} (${res.qty_1} ${_uom}) + 新工单 ${res.new_mo_id} (${res.qty_2} ${_uom} → ${splitTargetLine})`);
    } catch (e: unknown) {
      pushToast('err', `拆单失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOpBusy(false);
    }
  }

  async function handleCancelWo() {
    if (!selectedJob) return;
    setOpBusy(true);
    try {
      if (sandbox.active) {
        const res = await runSandboxOp('aps_wo_cancel', { mo_id: selectedJob.mo_id, reason: '沙箱取消工单' });
        if (res) {
          setSelectedMoId(null);
          pushToast('ok', `沙箱态已取消工单 ${selectedJob.mo_id} 并释放产能`);
        }
        return;
      }
      const res = await apiDelete<{ cancelled_mo_id: string; overview: ApsOverviewV3 }>(
        `/aps/work-orders/${selectedJob.mo_id}?factory=${encodeURIComponent(factory)}&actor=${encodeURIComponent(currentUser.display_name)}`,
      );
      setData(res.overview);
      setSelectedMoId(null);
      refreshAll();
      pushToast('ok', `已取消工单 ${res.cancelled_mo_id}，产能已释放（支持一键撤销 Undo）`);
    } catch (e: unknown) {
      pushToast('err', `取消工单失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOpBusy(false);
    }
  }

  async function handleMergeWo(payload: { mo_ids: string[]; target_due_date: string }) {
    setOpBusy(true);
    try {
      if (sandbox.active) {
        const res = await runSandboxOp('aps_wo_merge', payload);
        if (res) {
          setMergeWoOpen(false);
          pushToast('ok', `沙箱态已合并 ${payload.mo_ids.length} 笔同 SKU 工单`);
        }
        return;
      }
      const res = await apiPost<{ kept_mo_id: string; total_qty: number; overview: ApsOverviewV3 }>('/aps/work-orders/merge', {
        ...payload,
        factory,
        actor: currentUser.display_name,
      });
      setData(res.overview);
      setMergeWoOpen(false);
      refreshAll();
      pushToast('ok', `合单完成：合并为 ${res.kept_mo_id}（合计 ${fmtNum(res.total_qty, 0)} ${_uom}），换线损耗已减少`);
    } catch (e: unknown) {
      pushToast('err', `合单失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOpBusy(false);
    }
  }

  async function handleSaveShortageAlloc(payload: {
    sku_id: string;
    allocations: { channel_name: string; priority_rank: number; share_pct: number }[];
  }) {
    setOpBusy(true);
    try {
      if (sandbox.active) {
        const res = await runSandboxOp('aps_shortage_allocation', payload);
        if (res) {
          setShortageOpen(false);
          pushToast('ok', `沙箱态已保存 ${payload.sku_id} 渠道优先分货策略`);
        }
        return;
      }
      const res = await apiPut<{ allocation_board: ShortageAllocationBoard }>('/aps/shortage-allocation', {
        ...payload,
        factory,
        actor: currentUser.display_name,
      });
      setShortageBoard(res.allocation_board);
      refreshAll();
      pushToast('ok', `已保存 ${payload.sku_id} 缺货渠道优先分货策略（保谁、欠谁已落库）`);
    } catch (e: unknown) {
      pushToast('err', `分货策略保存失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOpBusy(false);
    }
  }

  async function handleSaveLineCapacity(lineCode: string) {
    const val = Number(capDraft[lineCode]);
    if (!Number.isFinite(val) || val <= 0) {
      pushToast('warn', `请输入有效的日产能${_uom}数`);
      return;
    }
    setSavingCapLine(lineCode);
    try {
      if (sandbox.active) {
        const res = await runSandboxOp('aps_line_capacity', { line_code: lineCode, daily_capacity_cases: val });
        if (res) pushToast('ok', `沙箱态已更新 ${lineCode} 日产能为 ${fmtNum(val, 0)} ${_uom}/天`);
        return;
      }
      const res = await apiPut<{ old_daily_capacity: number; new_daily_capacity: number; overview: ApsOverviewV3 }>(
        `/aps/lines/${lineCode}/capacity`,
        { daily_capacity_cases: val, factory, actor: currentUser.display_name },
      );
      setData(res.overview);
      refreshAll();
      pushToast('ok', `${lineCode} 日产能已调整：${fmtNum(res.old_daily_capacity, 0)} → ${fmtNum(res.new_daily_capacity, 0)} ${_uom}/天，甘特图条宽与 OTD 已重算`);
    } catch (e: unknown) {
      pushToast('err', `日产能更新失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setSavingCapLine('');
    }
  }

  async function handleSaveMaint() {
    if (!editingMaint || !editingMaint.id) {
      setEditingMaint(null);
      return;
    }
    setSavingMaint(true);
    try {
      if (sandbox.active) {
        const res = await runSandboxOp('aps_downtime_update', {
          downtime_id: editingMaint.id,
          start_date: maintDate,
          impact_h: maintHours,
        });
        if (res) {
          setEditingMaint(null);
          pushToast('ok', `沙箱态已调整检修窗口至 ${maintDate}（${maintHours}h）`);
        }
        return;
      }
      const res = await apiPut<{ overview: ApsOverviewV3 }>(`/aps/downtime/${editingMaint.id}`, {
        start_date: maintDate,
        impact_h: maintHours,
        factory,
        actor: currentUser.display_name,
      });
      setData(res.overview);
      setEditingMaint(null);
      refreshAll();
      pushToast('ok', `检修窗口已调整至 ${maintDate}（${maintHours}h），产线可用工时与甘特图已刷新`);
    } catch (e: unknown) {
      pushToast('err', `检修窗口调整失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setSavingMaint(false);
    }
  }

  async function handleIntervene(
    action: 'expedite_po' | 'borrow_shared_material' | 'use_alternate' | 'split_or_overtime' | 'yellow_override',
    extra?: { overtime_hours?: number; split_qty?: number },
  ) {
    if (!selectedJob) return;
    setIntervening(action);
    try {
      const payload = {
        mo_id: selectedJob.mo_id,
        action,
        new_eta_date: expEta,
        donor_mo_id: donorMo,
        material_id: altMatId,
        split_qty: extra?.split_qty ?? 0,
        overtime_hours: extra?.overtime_hours ?? 0,
        reason: overrideReason,
        factory,
        actor: currentUser.display_name,
      };
      if (sandbox.active) {
        const res = await runSandboxOp('aps_wo_intervene', payload);
        if (res) pushToast('ok', `沙箱态已执行工单干预（${action}）`);
        return;
      }
      const res = await apiPost<{ receipt: string; overview: ApsOverviewV3 }>(
        `/aps/work-orders/${selectedJob.mo_id}/intervene`,
        payload,
      );
      setData(res.overview);
      refreshAll();
      pushToast('ok', `人工干预已生效并写入审计日志（回执 ${res.receipt}）`);
    } catch (e: unknown) {
      pushToast('err', `干预执行失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setIntervening('');
    }
  }

  async function handleApplyRecommendation(rec: AiRecommendation) {
    setApplyingRecId(rec.id);
    try {
      if (sandbox.active) {
        const ops = rec.ops ?? [];
        if (ops.length === 0) {
          pushToast('info', '该建议需前往库存健康或人工配置页执行');
          return;
        }
        let appliedCnt = 0;
        for (const op of ops) {
          const okRes = await runSandboxOp(op.op_type, { ...(op.payload ?? {}), horizon_days: horizonDaysState });
          if (okRes) appliedCnt += 1;
        }
        if (appliedCnt > 0) {
          pushToast('ok', `已在沙箱试算应用「${rec.tag}」（${appliedCnt} 项操作），请在顶部对比 KPI 后点击「转正生效」`);
        }
        return;
      }
      const res = await apiPost<{ improvement: { otd_before_pct: number; otd_after_pct: number; risk_before: number; risk_after: number; setup_cip_before_h: number; setup_cip_after_h: number; overtime_cost_before: number; overtime_cost_after: number }; overview: ApsOverviewV3; snapshot_id: string }>(
        '/aps/recommendations/apply',
        { rec_id: rec.id, factory, actor: currentUser.display_name, horizon_days: horizonDaysState },
      );
      setData(res.overview);
      refreshAll();
      const im = res.improvement;
      pushToast(
        'ok',
        `已应用「${rec.tag}」：准时交付率 ${im.otd_before_pct}% → ${im.otd_after_pct}%，交付风险 ${im.risk_before} → ${im.risk_after} 笔，换线/CIP ${im.setup_cip_before_h}h → ${im.setup_cip_after_h}h（快照 ${res.snapshot_id} 可回滚）`,
      );
    } catch (e) {
      pushToast('err', `应用推荐失败：${(e as Error).message}`);
    } finally {
      setApplyingRecId('');
    }
  }

  function shiftGanttStart(deltaDays: number) {
    const base = new Date(`${ganttStart || effectiveData?.start_date || asOfDate}T00:00:00`);
    base.setDate(base.getDate() + deltaDays);
    const nextStart = base.toISOString().slice(0, 10);
    setGanttStart(nextStart);
    if (ganttEnd) {
      const endBase = new Date(`${nextStart}T00:00:00`);
      endBase.setDate(endBase.getDate() + horizonDaysState - 1);
      setGanttEnd(endBase.toISOString().slice(0, 10));
    }
  }

  function applyQuickHorizon(days: number) {
    setHorizonDaysState(days);
    setGanttEnd('');
  }

  function handleDateRangeChange(nextStart: string, nextEnd: string) {
    setGanttStart(nextStart);
    setGanttEnd(nextEnd);
    const effStart = nextStart || effectiveData?.start_date || '';
    if (effStart && nextEnd) {
      const d1 = new Date(`${effStart}T00:00:00`);
      const d2 = new Date(`${nextEnd}T00:00:00`);
      if (!Number.isNaN(d1.getTime()) && !Number.isNaN(d2.getTime()) && d2 >= d1) {
        const span = Math.round((d2.getTime() - d1.getTime()) / 86400000) + 1;
        setHorizonDaysState(Math.max(3, Math.min(60, span)));
      }
    }
  }

  function handleExportDispatchCsv() {
    if (!dispatchData) return;
    const stamp = new Date().toISOString().slice(0, 10);
    if (dispatchTab === 'daily') {
      const rows: (string | number)[][] = [
        ['计划日期', '日序', '车间', '产线编码', '产线名称', '当日班次', '工单号', 'SKU编码', '商品名称', `当日计划产量(${_uom})`, '当日工时(h)', `节拍(${_rateUom})`, '换线/CIP说明', '承诺交期', '冻结状态'],
        ...(dispatchData.daily_plan_rows ?? []).map((r) => [
          r.plan_date, r.day_label, r.workshop_name, r.line_code, r.line_name, r.shift_label,
          r.mo_id, r.sku_id, r.sku_name, r.daily_qty, r.daily_hours, r.net_rate, r.setup_note, r.due_date,
          r.is_frozen ? '冻结执行' : '弹性计划',
        ]),
      ];
      downloadCsv(rows, `车间按日生产计划指令单-${dispatchDate}-${stamp}.csv`);
    } else if (dispatchTab === 'dispatch') {
      const rows: (string | number)[][] = [
        ['车间', '产线', '排产日期', '承诺交期', '工单号', 'SKU编码', '商品名称', `计划量(${_uom})`, '工时(h)', '校验状态'],
        ...dispatchData.dispatch_rows.map((r) => [
          r.workshop_name, r.line_name, r.start_date, r.due_date, r.mo_id, r.sku_id, r.sku_name, r.plan_qty, r.plan_hours, r.check_status,
        ]),
      ];
      downloadCsv(rows, `车间工单派工汇总-${dispatchDate}-${stamp}.csv`);
    } else {
      const rows: (string | number)[][] = [
        ['排产日期', '产线', '工单号', 'SKU编码', '商品名称', '物料编码', '物料名称', '需领用量', '单位', '当前在库', '库存状态'],
        ...dispatchData.picking_rows.map((r) => [
          r.start_date, r.line_name, r.mo_id, r.sku_id, r.sku_name, r.material_id, r.material_name, r.required_qty, r.unit, r.on_hand, r.status,
        ]),
      ];
      downloadCsv(rows, `仓库领料清单-${dispatchDate}-${stamp}.csv`);
    }
    pushToast('ok', '已导出车间生产计划单 CSV');
  }

  function handleExportDispatchXlsx() {
    const qs = new URLSearchParams({
      factory,
      target_date: dispatchDate,
      line_code: dispatchLine,
    });
    const url = `/api/v1/aps/dispatch-sheet/export?${qs.toString()}`;
    const a = document.createElement('a');
    a.href = url;
    a.download = `车间生产计划指令单-${dispatchDate}.xlsx`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    pushToast('ok', '已开始下载车间生产计划指令单 Excel (.xlsx)');
  }

  const routeFocusHandled = useRef<string>('');
  useEffect(() => {
    const moParam = searchParams.get('mo') || searchParams.get('highlight');
    const skuParam = searchParams.get('sku');
    const focusParam = searchParams.get('focus');
    const weekParam = searchParams.get('week');
    const lineParam = searchParams.get('line');
    if (skuParam) {
      setSearch(skuParam);
    }
    if (lineParam) {
      setLineFocusFilter(lineParam);
      setExpandedLines((prev) => new Set([...prev, lineParam]));
    }
    if (weekParam && /^\d{4}-\d{2}-\d{2}$/.test(weekParam)) {
      setGanttStart(weekParam);
    }
    const focusKey = `${focusParam || ''}|${weekParam || ''}|${lineParam || ''}|${moParam || ''}`;
    if ((focusParam === 'capacity' || lineParam || weekParam) && routeFocusHandled.current !== focusKey) {
      routeFocusHandled.current = focusKey;
      const parts: string[] = [];
      if (lineParam) parts.push(`产线 ${lineParam}`);
      if (weekParam) parts.push(`起始周 ${weekParam}`);
      pushToast('info', `已定位至${parts.length ? parts.join(' · ') : '产能缺口处置'}：可点击日负荷格调班/加班，或进沙箱测算外协`);
    }
    if (moParam && allJobs.length > 0) {
      const target = allJobs.find((j) => j.mo_id.toUpperCase() === moParam.toUpperCase());
      if (target) {
        setSelectedMoId(target.mo_id);
        setHighlightMoId(target.mo_id);
        setExpandedLines((prev) => new Set([...prev, target.line_code]));
      }
    }
  }, [searchParams, allJobs, pushToast]);

  const bottleneckLine = useMemo(() => {
    if (!lines.length) return null;
    const tb = effectiveData?.bottleneck_line;
    if (tb) {
      const hit = lines.find((l) => l.line_code === tb.line_code);
      if (hit) return hit;
    }
    return lines.reduce((best, cur) => (cur.load_pct > best.load_pct ? cur : best), lines[0]);
  }, [lines, effectiveData]);

  const shortageJobs = useMemo(
    () => allJobs.filter((j) => j.status === '缺料待排' || j.kitting_status === '缺料'),
    [allJobs],
  );

  const qmsBlockedCount = useMemo(
    () => allJobs.filter(isJobQmsHeld).length,
    [allJobs],
  );

  const abnormalPool = useMemo(
    () => allJobs.filter(
      (j) => j.status === '缺料待排'
        || j.status === '排不下'
        || j.kitting_status === '缺料'
        || j.kitting_status === '部分齐套'
        || isJobQmsHeld(j)
        || j.on_time === false,
    ),
    [allJobs],
  );

  const totalSetupAndCip = useMemo(() => {
    const s = Number(plan?.setup_hours ?? 0);
    const c = Number(plan?.cip_hours ?? 0);
    return Number((s + c).toFixed(1));
  }, [plan]);

  const flexDayOptions = useMemo(() => dayLabels.slice(freezeDays), [dayLabels, freezeDays]);

  async function handleTogglePeakStress(enable: boolean) {
    setPeakToggleBusy(true);
    try {
      if (enable) {
        const res = await apiPost<{
          branch_id: string;
          base_load_pct: number;
          projected_load_pct: number;
          projected_mo_delta: number;
        }>('/aps/load-profile/toggle', { enable: true, preview_only: true, actor: currentUser.display_name });
        setPeakPreview(res);
        pushToast(
          'ok',
          `已生成旺季压测预览分支 ${res.branch_id}（正式库工单未修改），请在顶部确认栏选择是否合并演练`,
        );
        return;
      }
      await apiPost('/aps/load-profile/toggle', { enable: false, actor: currentUser.display_name });
      setPeakPreview(null);
      await loadOverview();
      pushToast('ok', '🟢 已 100% 无损还原至常态平稳基线');
    } catch (e) {
      pushToast('err', `切换负荷模式失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setPeakToggleBusy(false);
    }
  }

  async function handleConfirmPeakPreviewMerge() {
    if (!peakPreview) return;
    setPeakToggleBusy(true);
    try {
      await apiPost(`/plan-branches/${encodeURIComponent(peakPreview.branch_id)}/merge`, {
        actor: currentUser.display_name,
      });
      setPeakPreview(null);
      await loadOverview();
      pushToast('ok', '🔥 已合并进入旺季满载演练模式（85%–95%），可随时一键还原常态基线');
    } catch (e) {
      pushToast('err', `合并压测分支失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setPeakToggleBusy(false);
    }
  }

  async function handleCancelPeakPreview() {
    if (!peakPreview) return;
    const bid = peakPreview.branch_id;
    setPeakPreview(null);
    try {
      await apiPost(`/plan-branches/${encodeURIComponent(bid)}/reject`, {
        reason: '取消旺季压测预览，维持正式基线不变',
        actor: currentUser.display_name,
      });
    } catch {
      // 忽略取消回执异常
    }
    pushToast('ok', '已取消预览，正式库工单零变更');
  }

  async function handleAdvanceBdStage(downtimeId: number, stage: string, etaH: number, note: string) {
    setBdStageBusy(true);
    try {
      await apiPost(`/aps/downtimes/${downtimeId}/stage`, {
        stage,
        confirmed_hours: etaH,
        actual_hours: stage === 'T3_RESOLVED' ? etaH : undefined,
        note,
      });
      await loadOverview();
      setEditingMaint((prev) => (prev ? ({ ...prev, confirm_stage: stage, impact_h: etaH } as typeof prev) : prev));
      pushToast(
        'ok',
        stage === 'T3_RESOLVED'
          ? '✅ 已推进至 T3 修复完工，实测维修耗时已自动回写历史 MTTR 档案'
          : `✅ 故障进度已推进至 ${stage}（预计修复 ${etaH}h）`,
      );
    } catch (e) {
      pushToast('err', `推进故障阶段失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setBdStageBusy(false);
    }
  }

  async function handleSaveDirectWip(moId: string, qty: number, planQty: number) {
    setWipBusy(true);
    try {
      const clamped = Math.max(0, Math.min(planQty, qty));
      const status = clamped >= planQty ? '已完工' : clamped > 0 ? '生产中' : '未开工';
      await apiPost(`/aps/work-orders/${encodeURIComponent(moId)}/wip-progress`, {
        completed_qty: clamped,
        wip_status: status,
      });
      await loadOverview();
      pushToast('ok', `⚡ 已更新 ${moId} 现场 WIP 报工：${clamped}/${planQty}（${Math.round((clamped / Math.max(1, planQty)) * 100)}%）`);
    } catch (e) {
      pushToast('err', `WIP 报工失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setWipBusy(false);
    }
  }

  async function handleDirectSplitWip(moId: string) {
    setWipBusy(true);
    try {
      const res = await apiPost<Record<string, unknown>>(`/aps/work-orders/${encodeURIComponent(moId)}/split-wip`, {});
      await loadOverview();
      pushToast('ok', `✂️ 已按 WIP 拆单续排：生成已完工结案单 ${String(res?.done_mo_id || `${moId}-DONE`)}，剩余未完工量已重排`);
    } catch (e) {
      pushToast('err', `按 WIP 拆单失败：${e instanceof Error ? e.message : String(e)}`);
    } finally {
      setWipBusy(false);
    }
  }

  function handleSelectJob(job: ApsJob) {
    setSelectedMoId(job.mo_id);
    setWoTab('overview');
    setEditQty(Math.round(job.plan_qty));
    setEditLocked(Boolean(job.is_locked));
    setEditOverlapPct(Math.round((job.overlap_ratio ?? 0.35) * 100));
    setEditStationSlot(Math.max(1, job.station_slot ?? 1));
    setEditManualNote(job.manual_override_note || '');
    setPartialFirstQty(Math.max(50, Math.round((job.plan_qty * 0.7) / 50) * 50));
    setPartialBackDue(dayLabels[Math.min(dayLabels.length - 1, freezeDays + 3)]?.date || job.due_date);
    setPartialReason('');
    const jobAlts = effectiveData?.material_alternates ?? [];
    const jobBoms = (effectiveData?.bom_eta_map?.[job.sku_id] ?? []);
    const shortHit = jobAlts.find((a) =>
      jobBoms.some((b) => b.material_id === a.material_id && (b.status !== '齐套' || (job.shortage_detail || '').includes(b.material_id) || (job.shortage_detail || '').includes(b.material_name))),
    );
    if (shortHit) setAltMatId(shortHit.material_id);
    else if (jobAlts[0]) setAltMatId(jobAlts[0].material_id);
    // 冻结区提示已在抽屉顶部固定展示，不再弹出右下角 Toast 遮挡抽屉底部信息
  }

  async function handleSaveLineCalendarPolicy(payload: {
    line_code: string;
    continuous_ops: boolean;
    rest_weekday: number;
    parallel_stations: number;
  }) {
    setOpBusy(true);
    try {
      if (sandbox.active) {
        const res = await runSandboxOp('aps_line_calendar_policy', payload);
        if (res) {
          setShiftModalTarget(null);
          pushToast('ok', `沙箱态已更新 ${payload.line_code} 独立周期班制（不影响其他产线）`);
        }
        return;
      }
      const res = await apiPut<{ mode_label: string; overview: ApsOverviewV3 }>(
        `/aps/lines/${payload.line_code}/calendar-policy`,
        { ...payload, factory, actor: currentUser.display_name },
      );
      setData(res.overview);
      setShiftModalTarget(null);
      refreshAll();
      pushToast('ok', `${payload.line_code} 已切换为「${res.mode_label}」（仅作用于本产线，支持一键撤销）`);
    } catch (e: unknown) {
      pushToast('err', `更新单线班制失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOpBusy(false);
    }
  }

  async function handleParallelAddSku(payload: {
    line_code: string;
    sku_id: string;
    plan_date: string;
    qty: number;
    station_slot: number;
    overlap_ratio: number;
    ss_borrow_qty: number;
    replenish_date: string;
    due_date: string;
    note: string;
  }) {
    setOpBusy(true);
    try {
      if (sandbox.active) {
        const res = await runSandboxOp('aps_parallel_add', payload);
        if (res) {
          setParallelAddLine(null);
          setExpandedLines((prev) => new Set([...prev, payload.line_code]));
          pushToast('ok', `沙箱态已在 ${payload.line_code} 工位${payload.station_slot} 并排添加 ${payload.sku_id}`);
        }
        return;
      }
      const res = await apiPost<{
        mo_id: string;
        replenish_mo_id: string;
        ss_borrow_qty: number;
        overview: ApsOverviewV3;
      }>(`/aps/lines/${payload.line_code}/parallel-add`, { ...payload, factory, actor: currentUser.display_name });
      setData(res.overview);
      setParallelAddLine(null);
      setExpandedLines((prev) => new Set([...prev, payload.line_code]));
      refreshAll();
      pushToast(
        'ok',
        `已同线并排添加 ${res.mo_id}${res.ss_borrow_qty > 0 ? `（借安全库存 ${res.ss_borrow_qty}${_uom}，自动生成回补单 ${res.replenish_mo_id}）` : ''}`,
      );
    } catch (e: unknown) {
      pushToast('err', `同线并排添加 SKU 失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOpBusy(false);
    }
  }

  async function handleSaveOverlapAndStation() {
    if (!selectedJob) return;
    setOpBusy(true);
    try {
      const payload = {
        mo_id: selectedJob.mo_id,
        overlap_ratio: editOverlapPct / 100,
        station_slot: editStationSlot,
        manual_override_note: editManualNote,
        factory,
        actor: currentUser.display_name,
      };
      if (sandbox.active) {
        const res = await runSandboxOp('aps_wo_overlap', payload);
        if (res) pushToast('ok', `沙箱态已更新 ${selectedJob.mo_id} 多工序重叠 ${editOverlapPct}% · 工位${editStationSlot}`);
        return;
      }
      const res = await apiPut<{ overview: ApsOverviewV3 }>(`/aps/work-orders/${selectedJob.mo_id}/overlap`, payload);
      setData(res.overview);
      refreshAll();
      pushToast('ok', `已更新 ${selectedJob.mo_id}：前道→后道重叠 ${editOverlapPct}% · 并发工位 ${editStationSlot}`);
    } catch (e: unknown) {
      pushToast('err', `调整多工序重叠失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOpBusy(false);
    }
  }

  async function handleApplySsBalance(
    adjustments: { mo_id: string; borrow_qty: number; replenish_date: string; reason: string }[],
  ) {
    setOpBusy(true);
    try {
      if (sandbox.active) {
        const res = await runSandboxOp('aps_ss_borrow_balance', { adjustments });
        if (res) {
          setSsBalanceOpen(false);
          pushToast('ok', `沙箱态已执行 ${adjustments.length} 笔安全库存蓄水池借用平衡并生成淡日回补单`);
        }
        return;
      }
      const res = await apiPost<{
        applied_count: number;
        total_borrowed_qty: number;
        total_hours_freed: number;
        created_replenish_mos: string[];
        overview: ApsOverviewV3;
      }>('/aps/safety-stock-balance/apply', { adjustments, factory, actor: currentUser.display_name });
      setData(res.overview);
      setSsBalanceOpen(false);
      refreshAll();
      pushToast(
        'ok',
        `已借用安全库存 ${fmtNum(res.total_borrowed_qty, 0)} ${_uom}（释放 ${res.total_hours_freed}h 产线负荷），自动生成 ${res.created_replenish_mos.length} 笔淡日回补单`,
      );
    } catch (e: unknown) {
      pushToast('err', `安全库存平衡执行失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOpBusy(false);
    }
  }

  async function handleApplyPartialDelivery() {
    if (!selectedJob) return;
    setOpBusy(true);
    try {
      const payload = {
        mo_id: selectedJob.mo_id,
        first_batch_qty: partialFirstQty,
        backorder_due_date: partialBackDue,
        reason: partialReason,
        factory,
        actor: currentUser.display_name,
      };
      if (sandbox.active) {
        const res = await runSandboxOp('aps_partial_delivery', payload);
        if (res) pushToast('ok', `沙箱态已分批保发 ${selectedJob.mo_id}：首批 ${partialFirstQty} ${_uom} + 尾批滚结`);
        return;
      }
      const res = await apiPost<{
        backorder_mo_id: string;
        first_batch_qty: number;
        backorder_qty: number;
        overview: ApsOverviewV3;
      }>(`/aps/work-orders/${selectedJob.mo_id}/partial-delivery`, payload);
      setData(res.overview);
      refreshAll();
      pushToast('ok', `分批交付完成：首批先发 ${res.first_batch_qty} ${_uom}保不断货，尾批 ${res.backorder_mo_id} (${res.backorder_qty} ${_uom}) 已滚结`);
    } catch (e: unknown) {
      pushToast('err', `分批交付失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOpBusy(false);
    }
  }

  async function handleSaveQtyLock() {
    if (!selectedJob) return;
    if (!Number.isFinite(editQty) || editQty <= 0) {
      pushToast('warn', `计划数量须大于 0 ${_uom}`);
      return;
    }
    setOpBusy(true);
    try {
      const payload = {
        mo_id: selectedJob.mo_id,
        new_qty: editQty,
        is_locked: editLocked,
        factory,
        actor: currentUser.display_name,
      };
      if (sandbox.active) {
        const res = await runSandboxOp('aps_wo_qty_lock', payload);
        if (res) {
          pushToast('ok', `沙箱态已更新 ${selectedJob.mo_id}：数量 ${editQty} ${_uom} · ${editLocked ? '已锁单防重排' : '已解锁'}`);
        }
        return;
      }
      const res = await apiPut<{ overview: ApsOverviewV3 }>(`/aps/work-orders/${selectedJob.mo_id}/qty-lock`, payload);
      setData(res.overview);
      refreshAll();
      pushToast('ok', `已更新 ${selectedJob.mo_id}：数量 ${editQty} ${_uom} · ${editLocked ? '已锁单' : '未锁定'}，工时与排程已重算`);
    } catch (e: unknown) {
      pushToast('err', `更新工单数量/锁单失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOpBusy(false);
    }
  }

  async function handleEnableAltFromDispatch(materialId: string) {
    setOpBusy(true);
    try {
      if (sandbox.active) {
        const res = await runSandboxOp('sop_toggle_alternate', { material_id: materialId, enable: true });
        if (res) pushToast('ok', `沙箱态已启用 ${materialId} 替代料并重新校验齐套`);
        return;
      }
      await apiPost('/sop/materials-v3/alternate-toggle', {
        material_id: materialId,
        enable: true,
        actor: currentUser.display_name,
      });
      loadDispatchSheet(dispatchDate, dispatchLine);
      const refreshed = await apiGet<ApsOverviewV3>('/aps/overview', { factory, horizon_days: horizonDaysState });
      setData(refreshed);
      refreshAll();
      pushToast('ok', `已一键启用 ${materialId} 替代料，缺料拦截工单已自动解锁并重排`);
    } catch (e: unknown) {
      pushToast('err', `启用替代料失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOpBusy(false);
    }
  }

  async function handleRecompute(modeOverride?: 'keep_locked' | 'clear_manual' | 'sync_demand_full', runInSandbox = false) {
    const effMode = modeOverride || regenMode;
    setRecomputing(true);
    try {
      if (runInSandbox || sandbox.active) {
        if (!sandbox.active) {
          const started = await startSandbox(false);
          if (!started) return;
        }
        const res = await runSandboxOp('aps_regenerate', { mode: effMode, horizon_days: horizonDaysState });
        if (res) {
          setRegenModalOpen(false);
          pushToast('ok', `沙箱已按最新实况生成新排产（对比交付率 ${res.comparison.formal.otd_pct}% → ${res.comparison.sandbox.otd_pct}%，满意后一键转正）`);
        }
        return;
      }
      const updated = await apiPost<ApsOverviewV3>('/aps/recompute', {
        factory,
        horizon_days: horizonDaysState,
        mode: effMode,
        actor: currentUser.display_name,
      });
      setData(updated);
      setRegenModalOpen(false);
      refreshAll();
      const rs = updated.regenerate_summary;
      pushToast(
        'ok',
        rs
          ? `已按最新实况重排（${rs.mode_label}）：准时交付率 ${rs.otd_before}% → ${rs.otd_after}%${rs.cleared_manual_pins > 0 ? `，清理手拖 ${rs.cleared_manual_pins} 单` : ''}（支持一键撤销）`
          : `14 天最优排程重算完成：准时交付率 ${updated.active_plan.otd_pct}%`,
      );
    } catch (e: unknown) {
      pushToast('err', `按最新实况重新生成失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setRecomputing(false);
    }
  }

  async function openRegenerateModal() {
    const defMode = effectiveData?.policy_ui?.default_regenerate_mode || meta?.policy_ui?.default_regenerate_mode || 'keep_locked';
    setRegenMode(defMode);
    setRegenModalOpen(true);
    setRegenLoading(true);
    try {
      const prev = await apiGet<RegeneratePreview>('/aps/regenerate-preview', { factory, horizon_days: horizonDaysState });
      setRegenPreview(prev);
    } catch {
      setRegenPreview(null);
    } finally {
      setRegenLoading(false);
    }
  }

  async function handleOptimizeSequence() {
    const apsEditModeNow = effectiveData?.policy_ui?.aps_edit_mode || meta?.policy_ui?.aps_edit_mode || 'protected_with_override';
    const canEditNow = sandbox.active || apsEditModeNow === 'direct_edit' || (apsEditModeNow === 'protected_with_override' && directEditMode);
    setOptimizingSeq(true);
    try {
      if (!canEditNow) {
        const started = await startSandbox(false);
        if (!started) return;
        const res = await runSandboxOp('aps_optimize_sequence', { horizon_days: horizonDaysState });
        if (res) {
          pushToast('ok', `已自动切入隔离沙箱完成「一键少换线/少洗线智能排顺」，请在顶部核对换线耗时与交付率对比后决定是否转正`);
        }
        return;
      }
      if (sandbox.active) {
        const res = await runSandboxOp('aps_optimize_sequence', { horizon_days: horizonDaysState });
        if (res) {
          pushToast('ok', `沙箱已完成「一键少换线/少洗线智能排顺」，换线/CIP 损耗已压缩`);
        }
        return;
      }
      const updated = await apiPost<ApsOverviewV3>('/aps/optimize-sequence', {
        factory,
        horizon_days: horizonDaysState,
        actor: currentUser.display_name,
      });
      setData(updated);
      refreshAll();
      const sq = updated.sequence_summary;
      const movedIds = new Set(
        (updated.active_plan?.items ?? []).filter((j) => !j.is_frozen && !j.is_locked).map((j) => j.mo_id),
      );
      setRippleMoIds(movedIds);
      window.setTimeout(() => setRippleMoIds(new Set()), 4500);
      pushToast(
        'ok',
        sq
          ? `${sq.mode_label}完成：换线/CIP ${sq.setup_before_hours}h → ${sq.setup_after_hours}h（节省 ${sq.saved_hours}h ≈ 释放 ${fmtNum(sq.est_extra_cases, 0)} ${_uom}产能）`
          : '智能少换线排顺已完成',
      );
    } catch (e: unknown) {
      pushToast('err', `智能排顺失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setOptimizingSeq(false);
    }
  }

  async function handleSyncMes() {
    setSyncingMes(true);
    try {
      const res = await apiPost<MesSyncResult>('/aps/sync-mes', {
        factory,
        horizon_days: horizonDaysState,
        actor: currentUser.display_name,
      });
      setMesNotice(res);
      pushToast(res.mode === 'shadow' ? 'warn' : 'ok', res.message);
    } catch (e: unknown) {
      pushToast('err', `同步下发 MES 失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setSyncingMes(false);
    }
  }

  async function handleSaveMove() {
    if (!selectedJob) return;
    if (isJobInFreezeZone(selectedJob, freezeDays)) {
      pushToast('warn', '冻结期工单不可直接移动');
      return;
    }
    setSavingMove(true);
    try {
      if (sandbox.active) {
        const res = await runSandboxOp('aps_drag_move', {
          mo_id: selectedJob.mo_id,
          target_line_code: editLine,
          target_start_date: flexDayOptions[0]?.date || editDueDate,
          target_due_date: editDueDate,
        });
        if (res) {
          setSelectedMoId(null);
          pushToast('ok', `沙箱态已改线/移日 ${selectedJob.mo_id} → ${editLine} · 交期 ${editDueDate}`);
        }
        return;
      }
      if (isLegacySimMode) {
        const res = await applySimApsOverride({
          mo_id: selectedJob.mo_id,
          line_code: editLine,
          start_date: editDueDate,
          due_date: editDueDate,
        });
        if (res) {
          setSelectedMoId(null);
          pushToast('ok', `推演态已重排 ${selectedJob.mo_id} → ${editLine} · ${editDueDate}`);
        }
        return;
      }
      await apiPost(`/aps/work-orders/${selectedJob.mo_id}/move`, {
        new_line_code: editLine,
        new_due_date: editDueDate,
        actor: currentUser.display_name,
      });
      pushToast('ok', `已调整 ${selectedJob.mo_id} 至 ${editLine} · 交期 ${editDueDate}`);
      const refreshed = await apiGet<ApsOverviewV3>('/aps/overview', { factory, horizon_days: horizonDaysState });
      setData(refreshed);
      refreshAll();
    } catch (e: unknown) {
      pushToast('err', `改线/移日失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setSavingMove(false);
    }
  }

  async function handleTriggerSim(prompt: string, recId?: string) {
    if (recId) setRunningRecId(recId);
    try {
      await startEventSandbox(prompt);
    } finally {
      if (recId) setRunningRecId('');
    }
  }

  const apsPolicyUi = effectiveData?.policy_ui || meta?.policy_ui;
  const apsEditMode = apsPolicyUi?.aps_edit_mode || 'protected_with_override';
  const freezeMode = apsPolicyUi?.freeze_mode || 'hybrid';
  const allowFreezeGapInsert = apsPolicyUi?.allow_freeze_gap_insert ?? false;
  const changeoverMode = apsPolicyUi?.changeover_mode || 'allergen_cip';
  const enableSsBorrowPool = apsPolicyUi?.enable_ss_borrow_pool ?? true;
  const canEditGantt = sandbox.active || apsEditMode === 'direct_edit' || (apsEditMode === 'protected_with_override' && directEditMode);
  const woDiffByMo = useMemo(() => {
    const map = new Map<string, { before_start?: string; after_start?: string; before_line?: string; after_line?: string; change_summary?: string }>();
    const mods = sandbox.data?.wo_diff?.modified || [];
    for (const m of mods) {
      if (m?.mo_id) map.set(String(m.mo_id), m);
    }
    return map;
  }, [sandbox.data?.wo_diff]);
  const freezeBadgeText =
    freezeMode === 'order_status'
      ? '按工单状态冻结（仅锁已下达单）'
      : freezeMode === 'fixed_days'
        ? `硬冻结 D1–D${freezeDays}`
        : `冻结 D1–D${freezeDays} · 混合模式${allowFreezeGapInsert ? '（空槽可插）' : ''}`;
  const seqBtnLabel =
    changeoverMode === 'color_scent_clean'
      ? '✨ 一键少清罐排顺'
      : changeoverMode === 'mold_tooling'
        ? '✨ 一键少换模排顺'
        : '✨ 一键少洗线排顺';

  async function ensureEditableAndRun(actionLabel: string, fn: () => void) {
    if (canEditGantt) {
      fn();
      return;
    }
    const started = await startSandbox(false);
    if (started) {
      pushToast('info', `当前为正式防误触保护态，已为您自动进入隔离沙箱执行「${actionLabel}」（改乱可一键放弃，满意后再转正）`);
      fn();
    }
  }

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'z' && !e.shiftKey) {
        const tag = (e.target as HTMLElement | null)?.tagName || '';
        if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
        if (canUndo && !opBusy) {
          e.preventDefault();
          void handleUndo();
        }
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [canUndo, opBusy]);

  if (loading && !effectiveData) {
    return <div className="empty-state"><div>正在求解 14 天有限产能双层车间甘特图…</div></div>;
  }

  const freezePct = (freezeDays / horizonDays) * 100;
  const overloadedDays = plan?.overloaded_days_count ?? 0;

  function startPointerJobDrag(e: React.PointerEvent<HTMLDivElement>, job: ApsJob, frozen: boolean) {
    if (e.button !== 0) return;
    if ((e.target as HTMLElement | null)?.closest('button')) return;
    const barRect = e.currentTarget.getBoundingClientRect();
    const grabOffsetPx = Math.max(0, Math.min(barRect.width, e.clientX - barRect.left));
    pointerDragRef.current = {
      moId: job.mo_id,
      job,
      originLine: job.line_code,
      startX: e.clientX,
      startY: e.clientY,
      grabOffsetPx,
      started: false,
    };
    const cleanup = () => {
      window.removeEventListener('pointermove', onMove);
      window.removeEventListener('pointerup', onUp);
      window.removeEventListener('pointercancel', onCancel);
      if (rafMoveRef.current !== null) {
        cancelAnimationFrame(rafMoveRef.current);
        rafMoveRef.current = null;
      }
    };
    const onMove = (ev: PointerEvent) => {
      const pd = pointerDragRef.current;
      if (!pd) return;
      const dist = Math.hypot(ev.clientX - pd.startX, ev.clientY - pd.startY);
      if (!pd.started) {
        if (dist < 5) return;
        if (frozen) {
          pointerDragRef.current = null;
          cleanup();
          pushToast('warn', `🔒 ${job.mo_id} 位于前 ${freezeDays} 天冻结区，禁止拖拽`);
          return;
        }
        if (!canEditGantt) {
          pointerDragRef.current = null;
          cleanup();
          pushToast('info', '🔒 正式排产已开启防误触保护：请点击顶栏「进入沙箱调产」自由拖拽（改乱可一键放弃）');
          return;
        }
        pd.started = true;
        draggingMoRef.current = pd.moId;
        dragGrabOffsetPxRef.current = pd.grabOffsetPx;
        dragJobDurationHRef.current = Math.max(0.75, pd.job.duration_hours || pd.job.plan_hours || 4);
        setDraggingMoId(pd.moId);
      }
      const cx = ev.clientX;
      const cy = ev.clientY;
      if (rafMoveRef.current !== null) return;
      rafMoveRef.current = requestAnimationFrame(() => {
        rafMoveRef.current = null;
        const active = pointerDragRef.current;
        if (!active || !active.started) return;
        const els = document.elementsFromPoint(cx, cy);
        const trackEl = els.find((el) => el instanceof HTMLElement && el.dataset.trackLine) as HTMLElement | undefined;
        if (!trackEl) return;
        const targetLine = trackEl.dataset.trackLine || '';
        const rect = trackEl.getBoundingClientRect();
        if (!targetLine || rect.width <= 0) return;
        const trackJobs = visibleJobs.filter(
          (j) => j.line_code === targetLine && j.axis_start_hour !== null && j.status !== '缺料待排' && j.status !== '排不下',
        );
        const trackHpd = trackJobs[0]?.axis_hours_per_day || 12;
        const trackTotalH = horizonDays * trackHpd;
        const trackMaints = maintBlocks.filter((m) => m.line_code === targetLine);
        const rawLeftPx = cx - rect.left - active.grabOffsetPx;
        const relX = Math.max(0, Math.min(0.999, rawLeftPx / rect.width));
        const res = computeLiveRipple({
          draggedJob: active.job,
          targetLineCode: targetLine,
          rawAxisHour: relX * trackTotalH,
          lineJobs: trackJobs,
          maintBlocks: trackMaints,
          dayLabels,
          hoursPerDay: trackHpd,
          totalAxisH: trackTotalH,
          freezeDays,
          freezeMode,
          allowFreezeGapInsert,
          dragSnapStep,
          changeoverMode,
        });
        liveRippleRef.current = res;
        setLiveRipple((cur) =>
          cur &&
          cur.lineCode === res.lineCode &&
          cur.date === res.date &&
          cur.startHour === res.startHour &&
          cur.rippleCount === res.rippleCount &&
          cur.isForbidden === res.isForbidden
            ? cur
            : res,
        );
      });
    };
    const finishDrag = (commit: boolean) => {
      const pd = pointerDragRef.current;
      const lr = liveRippleRef.current;
      pointerDragRef.current = null;
      draggingMoRef.current = null;
      dragGrabOffsetPxRef.current = 0;
      liveRippleRef.current = null;
      setDraggingMoId(null);
      setLiveRipple(null);
      cleanup();
      if (pd?.started) {
        suppressClickMoRef.current = pd.moId;
        window.setTimeout(() => {
          if (suppressClickMoRef.current === pd.moId) suppressClickMoRef.current = null;
        }, 120);
        if (commit && lr && lr.date) {
          if (lr.isForbidden) {
            pushToast('warn', `🔒 ${lr.forbiddenReason || '冻结区禁落，已自动回弹'}`);
          } else {
            void handleDragMove(pd.moId, lr.lineCode, lr.date, lr.dayIdx, lr.startHour);
          }
        }
      }
    };
    const onUp = () => finishDrag(true);
    const onCancel = () => finishDrag(false);
    window.addEventListener('pointermove', onMove);
    window.addEventListener('pointerup', onUp);
    window.addEventListener('pointercancel', onCancel);
  }

  function renderTrackBlocks(
    blocks: PlacedBlock[],
    lineCode: string,
    trackHeight: number,
    hpd = 12,
    totalAxisH = horizonDays * 12,
    _trackJobs: ApsJob[] = [],
    lineMaints: TimelineBlock[] = [],
  ) {
    const activePreview = liveRipple && liveRipple.lineCode === lineCode ? liveRipple : null;
    return (
      <div
        className={`v3-gantt-track ${draggingMoId ? 'is-drag-active' : ''}`}
        data-track-line={lineCode}
        style={{ height: `${trackHeight}px` }}
      >
        <div className="v3-track-freeze-bg" style={{ width: `${freezePct}%` }} />
        <div className="v3-track-freeze-line" style={{ left: `${freezePct}%` }} />

        {/* 连续时间轴背景刻度（按天分隔 + 周日休斜纹，不再按整天格子硬截断） */}
        <div className="v3-track-grid" style={{ gridTemplateColumns: `repeat(${horizonDays}, minmax(${horizonDays > 21 ? 46 : 0}px, 1fr))` }}>
          {dayLabels.map((d, idx) => {
            const isFrz = idx < freezeDays && (freezeMode === 'fixed_days' || (freezeMode === 'hybrid' && !allowFreezeGapInsert));
            return (
              <div
                key={d.date}
                data-drop-line={lineCode}
                data-drop-date={d.date}
                className={`v3-track-cell ${d.is_weekend ? 'is-wknd' : ''} ${isFrz ? 'is-frz' : ''}`}
              />
            );
          })}
        </div>

        {/* v15.2 弹性换线/CIP 前缀实时指示 + 连续时间轴实时落点虚影与推挤计数 */}
        {activePreview && activePreview.elasticCip.widthPct > 0 && !activePreview.isForbidden && (
          <div
            className={`v152-elastic-cip is-${activePreview.elasticCip.kind}`}
            data-gantt-elastic-cip="1"
            style={{
              left: `${activePreview.elasticCip.leftPct}%`,
              width: `${activePreview.elasticCip.widthPct}%`,
            }}
            title={activePreview.elasticCip.label}
          >
            {activePreview.elasticCip.kind === 'cip' ? 'CIP' : '换'}
          </div>
        )}
        {activePreview && (
          <div
            className={`v149-drop-preview ${activePreview.isForbidden ? 'is-forbidden' : ''}`}
            data-gantt-drop-preview="1"
            style={{
              left: `${activePreview.leftPct}%`,
              width: `${activePreview.widthPct}%`,
            }}
          >
            <span className="v149-drop-badge tnum">
              {activePreview.isForbidden
                ? `🔒 ${activePreview.forbiddenReason || `冻结区禁落 (${activePreview.date.slice(5)})`}`
                : `${activePreview.date.slice(5)} ${activePreview.clockStart}→${activePreview.clockEnd} · ${activePreview.elasticCip.label}${
                    activePreview.rippleCount > 0 ? ` · 推挤 ${activePreview.rippleCount} 单` : ''
                  }${
                    activePreview.gapHours !== null ? ` · 空档 +${activePreview.gapHours}h` : ''
                  }`}
            </span>
          </div>
        )}

        {/* v13.3 甘特图原位虚影对比（展示被挤动工单的原排日期槽位） */}
        {Array.from(woDiffByMo.entries()).map(([moId, diff]) => {
          if (!diff.before_start || !diff.after_start || diff.before_start === diff.after_start) return null;
          if (diff.before_line && diff.before_line !== lineCode) return null;
          const bIdx = dayLabels.findIndex((d) => d.date === diff.before_start);
          const aIdx = dayLabels.findIndex((d) => d.date === diff.after_start);
          if (bIdx < 0) return null;
          const shiftDays = aIdx >= 0 ? aIdx - bIdx : 1;
          const leftPct = (bIdx / Math.max(1, horizonDays)) * 100;
          const widthPct = Math.max(5.5, (1 / Math.max(1, horizonDays)) * 92);
          return (
            <div
              key={`ghost-${moId}`}
              className="v133-ghost-bar"
              data-gantt-ghost={moId}
              style={{
                left: `${leftPct}%`,
                width: `${widthPct}%`,
                top: `${LANE_ROW_PAD}px`,
                height: `${LANE_ITEM_H}px`,
              }}
              title={`原位虚影：${moId} 原排 ${diff.before_start}，现已顺延至 ${diff.after_start}（${shiftDays > 0 ? `+${shiftDays}` : shiftDays} 天），点击定位工单`}
              onClick={() => setSelectedMoId(moId)}
            >
              <span>原位 {diff.before_start.slice(5)} ({shiftDays > 0 ? `+${shiftDays}天` : `${shiftDays}天`})</span>
            </div>
          );
        })}

        {/* 严格非重叠布局块（检修 / 换线与CIP / 可拖拽工单条） */}
        {blocks.map((blk) => {
          const topPx = LANE_ROW_PAD + blk.subLane * LANE_ROW_STRIDE;
          if (blk.kind === 'maint' && blk.maint) {
            const mb = blk.maint;
            const evCat = mb.event_category || (mb.down_type?.includes('预警') ? 'PdM' : mb.down_type?.includes('故障') ? 'BD' : 'PM');
            const evStatus = mb.status || 'active';
            const clsTone =
              evStatus === 'degraded'
                ? 'is-degraded'
                : evCat === 'BD'
                  ? 'is-bd'
                  : evCat === 'PdM'
                    ? 'is-pdm'
                    : 'is-pm';
            const shortTxt =
              evStatus === 'degraded'
                ? `降速${mb.degraded_speed_pct ?? 70}%`
                : evCat === 'BD'
                  ? (() => {
                      const stg = String((mb as unknown as Record<string, unknown>).confirm_stage || 'T0_REPORTED');
                      const tag = stg === 'T3_RESOLVED' ? 'T3完' : stg === 'T2_PARTS_WAIT' ? 'T2件' : stg === 'T1_TRIAGED' ? 'T1诊' : 'T0报';
                      return `故障·${tag}`;
                    })()
                  : evCat === 'PdM'
                    ? '预警'
                    : '检修';
            const dtHover: RichHoverContent = {
              title: `${mb.line_code} · ${evCat === 'BD' ? '现场突发故障 (BD)' : evCat === 'PdM' ? '设备预测预警 (PdM)' : '计划检修 (PM)'}`,
              badge: evStatus === 'degraded' ? `带病降速 ${mb.degraded_speed_pct ?? 70}%` : evCat === 'PdM' ? '不阻断排产' : `停机 ${mb.impact_h ?? mb.hours}h`,
              badgeTone: evCat === 'BD' ? 'risk' : evCat === 'PdM' || evStatus === 'degraded' ? 'warn' : 'neutral',
              subtitle: mb.label,
              rows: [
                { label: '日期', value: mb.start_date || '—' },
                { label: '数据来源', value: mb.source || (evCat === 'BD' ? 'MES/Andon 实时报修' : evCat === 'PdM' ? 'IoT 传感器预警' : 'CMMS 维保计划') },
                {
                  label: '产能影响',
                  value:
                    evCat === 'PdM'
                      ? '0h（预警态，尚未停机）'
                      : evStatus === 'degraded'
                        ? `产线按 ${mb.degraded_speed_pct ?? 70}% 节拍降速运行`
                        : `硬性停机 ${mb.impact_h ?? mb.hours}h`,
                  tone: evCat === 'BD' ? 'risk' : evCat === 'PdM' ? 'ok' : 'warn',
                },
              ],
              footer:
                evCat === 'BD'
                  ? '点击打开实时故障处置台：支持提前修好恢复开机 / 延长 ETTR / 转为带病降速运行'
                  : evCat === 'PdM'
                    ? '点击可一键转为计划检修（PM）、带病降速扛急单或忽略预警'
                    : '点击可推迟日期、缩短时长或取消计划检修（为急单让路）',
            };
            return (
              <RichHoverCard key={blk.key} content={dtHover} width={340} as="div" className="v3-gantt-job-wrap">
                <button
                  type="button"
                  className={`v3-gantt-maint ${clsTone}`}
                  data-maint-id={mb.id ?? ''}
                  data-maint-cat={evCat}
                  data-maint-status={evStatus}
                  style={{
                    left: `${blk.leftPct}%`,
                    width: `${blk.widthPct}%`,
                    top: `${topPx}px`,
                    height: `${LANE_ITEM_H}px`,
                  }}
                  onClick={() => {
                    if (!mb.id) return;
                    setEditingMaint(mb);
                    setMaintDate(mb.start_date || effectiveData?.start_date || '');
                    setMaintHours(mb.impact_h || mb.hours || 4);
                    setDegradeSpeedPct(mb.degraded_speed_pct && mb.degraded_speed_pct < 100 ? mb.degraded_speed_pct : 70);
                    setExtendDeltaH(2);
                    setBdStageEta(Number(mb.impact_h || mb.hours || 6));
                    setBdStageNote('');
                  }}
                >
                  {shortTxt}
                </button>
              </RichHoverCard>
            );
          }
          if (blk.kind === 'cip' && blk.cip) {
            const cb = blk.cip;
            const isCip = cb.type === 'cip';
            return (
              <div
                key={blk.key}
                className={`v3-gantt-cip ${isCip ? 'is-cip' : ''}`}
                style={{
                  left: `${blk.leftPct}%`,
                  width: `${blk.widthPct}%`,
                  top: `${topPx + 3}px`,
                  height: `${LANE_ITEM_H - 6}px`,
                }}
                title={`${cb.label}（${cb.hours}h）· ${cb.rule || '换线工艺'} · 前置工单 ${cb.mo_id || ''}`}
              >
                {isCip ? 'CIP' : '换'}
              </div>
            );
          }
          if (blk.kind === 'job' && blk.job) {
            const job = blk.job;
            const frozen = isJobInFreezeZone(job, freezeDays);
            const tone = getJobTone(job, freezeDays, simChangedIds.has(job.mo_id));
            const isSel = selectedMoId === job.mo_id;
            const isUltraNarrow = blk.widthPct < 4.6;
            const isNarrow = blk.widthPct < 7.5;
            const tlStatus = job.check_status || (tone === 'late' || tone === 'shortage' ? 'red' : 'green');
            const jobHover: RichHoverContent = {
              title: `${job.mo_id} · ${job.sku_name}`,
              badge: job.freeze_broken_by_downtime ? '⚡故障穿透重排' : frozen ? '冻结锁定' : tone === 'late' ? '交期风险' : tone === 'shortage' ? '缺料拦截' : '正常排产',
              badgeTone: job.freeze_broken_by_downtime ? 'warn' : frozen ? 'neutral' : tone === 'late' || tone === 'shortage' ? 'risk' : 'ok',
              subtitle: `${job.sku_id} · ${job.line_name}（工位 ${job.station_slot ?? 1} · 流水重叠 ${Math.round((job.overlap_ratio ?? 0.35) * 100)}%）`,
              rows: [
                {
                  label: '排程起止时刻',
                  value: `${job.start_date?.slice(5) || '—'} ${job.clock_start || '08:00'} → ${job.end_date?.slice(5) || '—'} ${job.clock_end || '—'}`,
                  tone: 'brand',
                },
                {
                  label: '生产数量与工时',
                  value: `${fmtNum(job.plan_qty, 0)} ${_uom} · 净加工 ${fmtNum(job.plan_hours, 1)}h${(job.setup_hours ?? 0) > 0 ? ` + 换线/CIP ${fmtNum(job.setup_hours ?? 0, 2)}h` : ''}`,
                },
                {
                  label: '承诺交期 / 齐套',
                  value: `${job.due_date || '—'} · ${job.kitting_status}`,
                  tone: job.on_time && job.kitting_status === '齐套' ? 'ok' : 'risk',
                },
                ...(job.pegging
                  ? [
                      {
                        label: '实单 / 预测占比',
                        value: `实单 ${Math.round((job.pegging as { real_order_ratio_pct?: number }).real_order_ratio_pct ?? (100 - (job.pegging.forecast_ratio_pct ?? 0)))}% (${fmtNum(job.pegging.order_qty_sum, 0)} ${_uom}) · 预测 ${Math.round(job.pegging.forecast_ratio_pct ?? 0)}% (${fmtNum(job.pegging.forecast_fill_qty, 0)} ${_uom})`,
                      },
                    ]
                  : []),
                ...(job.prev_mo_id || job.next_mo_id
                  ? [
                      {
                        label: '同线前后接续',
                        value: `${job.prev_mo_id ? `接 ${job.prev_mo_id}(${job.prev_sku_name?.slice(0, 6) || ''})` : '本线首单'} → 本单${job.next_mo_id ? ` → ${job.next_mo_id}` : ''}`,
                      },
                    ]
                  : []),
                ...(job.continuation_from_prev_day
                  ? [{ label: '跨日连续生产', value: '与前日同 SKU 续产（免重洗 0h）', tone: 'ok' as const }]
                  : []),
                ...((job.ss_borrow_qty ?? 0) > 0
                  ? [{ label: '安全库存借用', value: `已借 ${fmtNum(job.ss_borrow_qty ?? 0, 0)} ${_uom}（${job.ss_replenish_date} 淡日回补）`, tone: 'warn' as const }]
                  : []),
                ...(job.overproduction_expiry_risk
                  ? [{ label: '防超产临期预警', value: `预计售罄 ${job.sellout_days_est} 天，建议拆小批防滞销`, tone: 'warn' as const }]
                  : []),
              ],
              bullets: [
                ...(job.root_cause_detail ? [`异常归因：${job.root_cause_detail}`] : []),
                ...(job.manual_override_note ? [`人工经验备注：${job.manual_override_note}`] : []),
              ],
              footer: frozen
                ? `前 ${freezeDays} 天硬冻结区保护 · 点击查看工单白盒详情`
                : canEditGantt
                  ? '沙箱/编辑已解锁 · 支持直接拖拽改日/换线 · 点击打开详情与分批微调'
                  : '🔒 正式发布防误触只读态 · 点顶栏「进入沙箱调产」即可拖拽改日/跨线 · 点击查看工单详情',
            };
            const rippled = activePreview ? activePreview.rippledJobs[job.mo_id] : undefined;
            const effLeftPct = rippled ? rippled.leftPct : blk.leftPct;
            const effWidthPct = rippled ? rippled.widthPct : blk.widthPct;
            const visualSegs = rippled
              ? rippled.segments
              : computeVisualSegments(
                  Number(job.axis_start_hour ?? 0),
                  Math.max(0.75, Number(job.duration_hours || job.plan_hours || 4)),
                  dayLabels,
                  hpd,
                  lineMaints,
                  totalAxisH,
                );
            const isSplitBar = visualSegs.length > 1;
            return (
              <RichHoverCard
                key={blk.key}
                content={jobHover}
                width={350}
                as="div"
                className="v3-gantt-job-wrap"
              >
                <div
                  role="button"
                  tabIndex={0}
                  data-mo-id={job.mo_id}
                  data-sku-id={job.sku_id}
                  data-line-code={job.line_code}
                  data-frozen={frozen ? '1' : '0'}
                  data-freeze-broken={job.freeze_broken_by_downtime ? '1' : '0'}
                  data-editable={canEditGantt && !frozen ? '1' : '0'}
                  data-split-segments={isSplitBar ? String(visualSegs.length) : '1'}
                  className={`v3-gantt-job is-${tone} ${(job.order_type === 'planned_forecast' || String(job.mo_id).startsWith('PL-')) ? 'is-planned-forecast' : ''} ${isNarrow ? 'is-narrow' : ''} ${isUltraNarrow ? 'is-ultra-narrow' : ''} ${!canEditGantt && !frozen ? 'is-readonly' : ''} ${rippleMoIds.has(job.mo_id) ? 'is-ripple' : ''} ${rippled ? 'is-live-rippled' : ''} ${isSplitBar ? 'is-split-bar' : ''} ${isSel ? 'is-selected' : ''} ${highlightMoId === job.mo_id ? 'v3-deep-highlight' : ''} ${draggingMoId === job.mo_id ? 'is-dragging' : ''}`}
                  style={{
                    left: `${effLeftPct}%`,
                    width: `${effWidthPct}%`,
                    top: `${topPx}px`,
                    height: `${LANE_ITEM_H}px`,
                  }}
                  onPointerDown={(e) => startPointerJobDrag(e, job, frozen)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault();
                      handleSelectJob(job);
                    }
                  }}
                  onClick={() => {
                    if (suppressClickMoRef.current === job.mo_id) {
                      suppressClickMoRef.current = null;
                      return;
                    }
                    handleSelectJob(job);
                  }}
                >
                  {isSplitBar && (
                    <>
                      <span className="v152-split-bridge" style={{ left: 0, right: 0 }} aria-hidden="true" />
                      {visualSegs.map((seg, si) => {
                        const relLeft = ((seg.leftPct - effLeftPct) / Math.max(0.5, effWidthPct)) * 100;
                        const relW = (seg.widthPct / Math.max(0.5, effWidthPct)) * 100;
                        return (
                          <span
                            key={`seg-${si}`}
                            className="v152-split-seg"
                            aria-hidden="true"
                            style={{
                              left: `${Math.max(0, Math.min(99, relLeft))}%`,
                              width: `${Math.max(2, Math.min(100 - Math.max(0, relLeft), relW))}%`,
                            }}
                          />
                        );
                      })}
                    </>
                  )}
                  <i className={`v3-tl-dot is-${tlStatus}`} aria-label={`状态灯:${tlStatus}`} />
                  {rippled && (
                    <span className="v152-ripple-delta tnum" title={`实时推挤预览：松手后预计顺延 +${rippled.deltaHours}h`}>
                      +{rippled.deltaHours}h
                    </span>
                  )}
                  {tone === 'locked' && <LockIcon size={10} />}
                  {(job.order_type === 'planned_forecast' || String(job.mo_id).startsWith('PL-')) && (
                    <span className="v3-v5-tag" style={{ background: '#eff6ff', color: '#1d4ed8', border: '1px dashed #60a5fa', fontWeight: 700 }} title="月度预测滚动预排单（未下发车间，可自由拖拽调整）">预排</span>
                  )}
                  {tone === 'sim' && <span className="v3-sim-badge">沙箱</span>}
                  {(() => {
                    const diffItem = woDiffByMo.get(job.mo_id);
                    const movedDate = diffItem && diffItem.before_start && diffItem.after_start && diffItem.before_start !== diffItem.after_start;
                    if (movedDate) {
                      return (
                        <span
                          className="v3-v5-tag"
                          data-gantt-shifted={job.mo_id}
                          style={{ background: '#fef3c7', color: '#92400e', border: '1px solid #f59e0b', fontWeight: 700 }}
                          title={`故障/沙箱级联挪单：原排 ${diffItem.before_start} → 现排 ${diffItem.after_start}`}
                        >
                          挪 {String(diffItem.before_start).slice(5)}→{String(diffItem.after_start).slice(5)}
                        </span>
                      );
                    }
                    if (job.freeze_broken_by_downtime) {
                      return (
                        <span
                          className="v3-v5-tag"
                          data-gantt-shifted={job.mo_id}
                          style={{ background: '#fee2e2', color: '#991b1b', border: '1px solid #f87171', fontWeight: 700 }}
                          title="受突发故障影响穿透冻结区顺延"
                        >
                          故障顺延
                        </span>
                      );
                    }
                    return null;
                  })()}
                  {blk.widthPct >= 10 && Number((job as unknown as Record<string, unknown>).transfer_batch_saved_h || 0) > 0 && (
                    <span
                      className="v3-v5-tag"
                      style={{ background: '#ecfdf5', color: '#065f46', border: '1px solid #6ee7b7' }}
                      title={`BOM 转运批搭接节省提前期 ${Number((job as unknown as Record<string, unknown>).transfer_batch_saved_h).toFixed(1)}h`}
                    >
                      搭接-{Number((job as unknown as Record<string, unknown>).transfer_batch_saved_h).toFixed(1)}h
                    </span>
                  )}
                  {(() => {
                    const rec = job as unknown as Record<string, unknown>;
                    const qmsQty = Number(rec.qms_quarantined_qty || 0);
                    const qmsItem = String(rec.qms_quarantined_item || '');
                    const subQty = Number(rec.subcontract_linked_qty || 0);
                    const subVendor = String(rec.subcontract_vendor || '');
                    return (
                      <>
                        {qmsQty > 0 && (
                          <span
                            className="v3-v5-tag"
                            data-gantt-qms-hold={job.mo_id}
                            style={{ background: '#f3e8ff', color: '#6b21a8', border: '1px solid #c084fc', fontWeight: 700 }}
                            title={`QMS 质量隔离扣料提醒：${qmsItem} 当前隔离 ${qmsQty}`}
                          >
                            {blk.widthPct >= 6 ? '🧪QMS' : '🧪'}
                          </span>
                        )}
                        {subQty > 0 && blk.widthPct >= 8 && (
                          <span
                            className="v3-v5-tag"
                            data-gantt-subcontract={job.mo_id}
                            style={{ background: '#ccfbf1', color: '#115e59', border: '1px solid #2dd4bf', fontWeight: 700 }}
                            title={`关联委外分流：${subVendor}（${subQty} ${_uom}）`}
                          >
                            🏭委外
                          </span>
                        )}
                      </>
                    );
                  })()}
                  {blk.widthPct >= 7.5 && (job.station_slot ?? 1) >= 2 && <span className="v3-v5-tag is-slot">工位{job.station_slot}</span>}
                  {blk.widthPct >= 7.5 && (job.ss_borrow_qty ?? 0) > 0 && <span className="v3-v5-tag is-ss">借库</span>}
                  {blk.widthPct >= 7.5 && (job.partial_deliver_qty ?? 0) > 0 && <span className="v3-v5-tag is-bo">分批</span>}
                  {blk.widthPct >= 7.5 && job.overproduction_expiry_risk && <span className="v3-v5-tag is-ss">防超产</span>}
                  {blk.widthPct >= 7.5 && job.replenish_warning && <span className="v3-repl-badge">待补采</span>}
                  {Number((job as unknown as Record<string, unknown>).wip_pct || 0) > 0 && (
                    <span
                      className="v135-wip-bar"
                      data-gantt-wip={job.mo_id}
                      style={{ width: `${Math.min(100, Number((job as unknown as Record<string, unknown>).wip_pct || 0))}%` }}
                      title={`现场已完工 ${Number((job as unknown as Record<string, unknown>).completed_qty || 0)} / ${job.plan_qty} (${Number((job as unknown as Record<string, unknown>).wip_pct || 0)}%)`}
                    />
                  )}
                                    {!isUltraNarrow && (
                    <span className={`v3-job-txt ${isNarrow ? 'is-compact' : ''}`}>
                      {isNarrow
                        ? job.sku_id.replace(/^SKU-/, '')
                        : `${job.sku_id} ${job.sku_name}${job.clock_start ? ` (${fmtNum(job.plan_hours, 1)}h)` : ''}`}
                    </span>
                  )}
                </div>
              </RichHoverCard>
            );
          }
          return null;
        })}
      </div>
    );
  }

  useEffect(() => {
    let active = true;
    apiGet<{
      green: { today_count: number; headline: string };
      yellow: { pending_count: number };
      red: { alert_count: number };
    }>('/autonomy/zone-summary', { factory })
      .then((res) => {
        if (active) setAutonomyZones(res);
      })
      .catch(() => {
        if (active) setAutonomyZones(null);
      });
    return () => {
      active = false;
    };
  }, [factory, refreshTick]);

  async function handleApplySmartBatching() {
    setSmartBatchBusy(true);
    try {
      const res = await apiPost<{ message: string; overview?: ApsOverviewV3 }>('/aps/smart-batching/apply', {
        factory,
        horizon_days: horizonDaysState,
        apply_absorptions: true,
        apply_splits: true,
        apply_campaigns: true,
        actor: currentUser.display_name,
      });
      if (res.overview) setData(res.overview);
      refreshAll();
      pushToast('ok', res.message || '已完成智能拆批、绿区吸收与跨线同工艺拼单');
    } catch (e: unknown) {
      pushToast('err', `智能拆批执行失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally {
      setSmartBatchBusy(false);
    }
  }

  const wb = effectiveData?.kpi_whitebox;
  const riskLate = wb?.otd.late ?? plan?.late_jobs ?? 0;
  const riskOverflow = wb?.otd.overflow ?? plan?.overflow_jobs ?? 0;
  const riskShortage = wb?.otd.shortage ?? shortageJobs.length;
  const riskOther = wb?.otd.other ?? 0;
  const riskTotal = riskLate + riskOverflow + riskShortage + riskOther;
  const costWb = effectiveData?.cost_breakdown ?? wb?.cost;
  const isPeakStressActive = effectiveData?.active_plan?.enterprise_constraints?.load_profile?.mode === 'peak_stress';

  return (
    <div className={`v3-aps ${ganttFocusMode ? 'is-gantt-focus' : ''}`}>
      {peakPreview && (
        <div
          role="status"
          data-testid="v15-peak-preview-bar"
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: 12,
            flexWrap: 'wrap',
            padding: '8px 14px',
            marginBottom: 8,
            borderRadius: 8,
            background: '#fffbeb',
            border: '1px solid #fcd34d',
            fontSize: 12.5,
            color: '#92400e',
          }}
        >
          <span>
            🧪 <strong>旺季满载压测预览分支 {peakPreview.branch_id}</strong>（正式库工单未改动）：负荷预计 {peakPreview.base_load_pct.toFixed(1)}% → {peakPreview.projected_load_pct.toFixed(1)}%（模拟新增 {peakPreview.projected_mo_delta} 单 + 1 起故障）
          </span>
          <div style={{ display: 'flex', gap: 8 }}>
            <button type="button" className="btn btn-xs" disabled={peakToggleBusy} onClick={() => void handleCancelPeakPreview()}>
              取消预览（正式库未改动）
            </button>
            <button type="button" className="btn btn-xs btn-primary" disabled={peakToggleBusy} onClick={() => void handleConfirmPeakPreviewMerge()}>
              {peakToggleBusy ? '合并中…' : '确认合并进压测演练'}
            </button>
          </div>
        </div>
      )}
      {!peakPreview && isPeakStressActive && (
        <div
          role="status"
          data-testid="v15-peak-active-banner"
          style={{
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'space-between',
            gap: 12,
            flexWrap: 'wrap',
            padding: '8px 14px',
            marginBottom: 8,
            borderRadius: 8,
            background: '#fef2f2',
            border: '1px solid #fca5a5',
            fontSize: 12.5,
            color: '#991b1b',
          }}
        >
          <span>
            🔥 <strong>当前处于旺季满载压测模式（负荷 85%–95%）</strong> · 全站排程已切换至压测态，演练完成后请及时还原常态平稳基线。
          </span>
          <button
            type="button"
            className="btn btn-xs btn-primary"
            disabled={peakToggleBusy}
            onClick={() => void handleTogglePeakStress(false)}
          >
            {peakToggleBusy ? '还原中…' : '还原常态平稳基线'}
          </button>
        </div>
      )}
      {/* 顶部单行紧凑命令栏（专注甘特图模式下自动隐藏） */}
      {!ganttFocusMode && (
      <div className="v3-aps-topbar v1417-aps-topbar">
        <div className="v3-aps-meta v1417-aps-meta">
          <span
            className={`v3-version-pill ${sandbox.active ? 'is-sandbox' : canEditGantt ? 'is-direct' : 'is-protected'}`}
            data-aps-edit-badge={sandbox.active ? 'sandbox' : canEditGantt ? 'direct' : 'protected'}
            title={
              sandbox.active
                ? '沙箱调产中（可拖拽 · 改乱一键放弃）'
                : canEditGantt
                  ? '正式版直改模式（每次改动留撤销快照）'
                  : '正式排产（防误触只读 · 点沙箱自由调）'
            }
          >
            {sandbox.active ? '🧪 沙箱调产中' : canEditGantt ? '🔓 正式直改' : '🔒 正式只读'}
          </span>
          <span className="v3-freeze-pill" data-aps-freeze-pill="1">
            <LockIcon size={11} /> {freezeBadgeText}
          </span>
          {overloadedDays > 0 && (
            <span className="pill pill-risk tnum">⚠ {overloadedDays}日超载</span>
          )}
        </div>

        <div className="v3-aps-actions v1417-aps-actions">
          {!sandbox.active && (
            <button
              type="button"
              className="btn btn-xs btn-sim-entry"
              data-aps-enter-sandbox="1"
              onClick={() => void startSandbox(false)}
              title="克隆当前正式排程到隔离沙箱：自由拖拽/拆合单/加班对比，改乱一键放弃，满意后转正"
            >
              🧪 沙箱调产
            </button>
          )}
          <button
            type="button"
            className="btn btn-xs btn-soft"
            data-open-regenerate-modal="1"
            disabled={recomputing || opBusy}
            onClick={() => void openRegenerateModal()}
            title="按当前最新需求、库存、班次、故障与节拍重新生成排产"
          >
            🔄 重排
          </button>
          <button
            type="button"
            className="btn btn-xs"
            data-open-create-wo="1"
            onClick={() => void ensureEditableAndRun('新增/急单插队', () => setCreateWoOpen(true))}
          >
            + 急单插队
          </button>
          <button
            type="button"
            className="btn btn-xs"
            disabled={!canUndo || opBusy}
            title={canUndo ? `撤销：${lastUndoLabel}（快捷键 Ctrl+Z）` : '暂无可撤销操作'}
            data-aps-undo-btn="1"
            onClick={() => { void handleUndo(); }}
          >
            ↩ 撤销
          </button>
          <button
            type="button"
            className="btn btn-xs btn-primary"
            data-open-exec-plan="1"
            onClick={() => setExecPlanOpen(true)}
            title="生成可直接下发车间的可执行生产计划表并导出 Excel"
          >
            📋 可执行计划表
          </button>
          <PlanVersionBar domain="aps" onChanged={() => void loadOverview()} />

          <div className="v3-aps-more-wrap">
            <button
              type="button"
              className={`btn btn-xs ${moreToolsOpen ? 'btn-soft' : ''}`}
              data-aps-more-tools="1"
              onClick={() => setMoreToolsOpen((v) => !v)}
              title="展开合批、BOM替代料、执行闭环、旺季压测、硬约束等高级工具"
            >
              ⚙ 更多工具 {moreToolsOpen ? '▴' : '▾'}
            </button>
            {moreToolsOpen && (
              <div className="v3-aps-more-menu" data-aps-more-menu="1" onMouseLeave={() => setMoreToolsOpen(false)}>
                <div className="v3-aps-more-group">
                  <span className="v3-aps-more-title">常用高级排程</span>
                  <button
                    type="button"
                    className="v3-aps-more-item"
                    data-open-exec-loop="1"
                    onClick={() => { setMoreToolsOpen(false); setExecLoopOpen(true); }}
                  >
                    ⚙️ 执行闭环校准（MES 节拍偏差）
                  </button>
                  <button
                    type="button"
                    className="v3-aps-more-item"
                    onClick={() => { setMoreToolsOpen(false); setAltBomOpen(true); }}
                  >
                    🔄 多级 BOM 与替代料
                  </button>
                  <button
                    type="button"
                    className="v3-aps-more-item"
                    data-testid="aps-consolidate-batches-btn"
                    disabled={opBusy || sandbox.active}
                    onClick={async () => {
                      setMoreToolsOpen(false);
                      setOpBusy(true);
                      try {
                        const res = await apiPost<{
                          merged_groups: number;
                          removed_orders: number;
                          topped_up_orders: number;
                          added_prebuild_qty: number;
                          saved_changeover_hours: number;
                          overview: ApsOverviewV3;
                        }>('/aps/consolidate-batches', {
                          factory,
                          merge_window_days: 7,
                          min_batch_qty: 800,
                          top_up_small: true,
                          actor: currentUser.display_name,
                        });
                        setData(res.overview);
                        refreshAll();
                        pushToast(
                          'ok',
                          `🔗 已完成合批与同工艺连排：合并 ${res.merged_groups} 组（减碎单 ${res.removed_orders} 笔，省换线约 ${res.saved_changeover_hours}h），小单提前备库上浮 ${res.topped_up_orders} 笔（+${fmtNum(res.added_prebuild_qty, 0)} ${_uom}）`,
                        );
                      } catch (e: unknown) {
                        pushToast('err', `合批失败：${e instanceof Error ? e.message : '未知错误'}`);
                      } finally {
                        setOpBusy(false);
                      }
                    }}
                  >
                    🔗 小单合批 / 同工艺联排
                  </button>
                  {(() => {
                    const lpMode = String((effectiveData?.active_plan as unknown as { enterprise_constraints?: { load_profile?: { mode?: string } } })?.enterprise_constraints?.load_profile?.mode || 'normal');
                    const isPeak = lpMode === 'peak_stress';
                    return (
                      <button
                        type="button"
                        className="v3-aps-more-item"
                        data-testid="v135-peak-toggle-btn"
                        disabled={peakToggleBusy || sandbox.active}
                        onClick={() => { setMoreToolsOpen(false); void handleTogglePeakStress(!isPeak); }}
                      >
                        {peakToggleBusy ? '切换中…' : isPeak ? '🔥 退出旺季满载压测（还原基线）' : '🔥 旺季满载压测 (85–95%)'}
                      </button>
                    );
                  })()}
                  <button
                    type="button"
                    className="v3-aps-more-item"
                    data-testid="v13-constraints-btn"
                    onClick={() => { setMoreToolsOpen(false); setEnterpriseConstraintsOpen(true); }}
                  >
                    🛡️ 高级硬约束与闭环（副资源 / 暂存 / 委外）
                  </button>
                </div>
                <div className="v3-aps-more-group">
                  <span className="v3-aps-more-title">排程微调与异常处置</span>
                  {changeoverMode !== 'none' && (
                    <button
                      type="button"
                      className="v3-aps-more-item"
                      data-optimize-sequence-btn="1"
                      disabled={optimizingSeq || opBusy}
                      onClick={() => { setMoreToolsOpen(false); void handleOptimizeSequence(); }}
                    >
                      {optimizingSeq ? '排顺中…' : seqBtnLabel}
                    </button>
                  )}
                  {!sandbox.active && apsEditMode === 'protected_with_override' && (
                    <button
                      type="button"
                      className="v3-aps-more-item"
                      data-aps-direct-edit-toggle="1"
                      onClick={() => {
                        setMoreToolsOpen(false);
                        const next = !directEditMode;
                        setDirectEditMode(next);
                        pushToast(
                          next ? 'warn' : 'ok',
                          next
                            ? '已临时解锁正式版直接拖拽编辑（建议大幅调产仍优先使用「进入沙箱调产」，避免误操作）'
                            : '已恢复正式排产只读防误触保护',
                        );
                      }}
                    >
                      {directEditMode ? '🔒 锁回正式版只读' : '🔓 临时解锁直改正式版'}
                    </button>
                  )}
                  <button type="button" className="v3-aps-more-item" data-open-merge-wo="1" onClick={() => { setMoreToolsOpen(false); void ensureEditableAndRun('合单', () => setMergeWoOpen(true)); }}>
                    工单合单
                  </button>
                  <button type="button" className="v3-aps-more-item" data-open-add-line="1" onClick={() => { setMoreToolsOpen(false); void ensureEditableAndRun('新增备用产线', () => setAddLineOpen(true)); }}>
                    + 新增备用产线
                  </button>
                  <button type="button" className="v3-aps-more-item" data-open-create-dt="1" onClick={() => { setMoreToolsOpen(false); void ensureEditableAndRun('新增故障/检修', () => setCreateDtOpen(true)); }}>
                    + 新增检修/故障
                  </button>
                </div>
                <div className="v3-aps-more-group">
                  <span className="v3-aps-more-title">库存、产能与规则</span>
                  {enableSsBorrowPool && (
                    <button
                      type="button"
                      className="v3-aps-more-item"
                      data-open-ss-balance="1"
                      onClick={() => {
                        setMoreToolsOpen(false);
                        void ensureEditableAndRun('安全库存平衡池', () => {
                          setSsBalanceOpen(true);
                          loadSsBalanceBoard();
                        });
                      }}
                    >
                      安全库存平衡池
                    </button>
                  )}
                  <button
                    type="button"
                    className="v3-aps-more-item"
                    data-open-shortage="1"
                    onClick={() => {
                      setMoreToolsOpen(false);
                      setShortageOpen(true);
                      loadShortageBoard();
                    }}
                  >
                    缺货分货看板
                  </button>
                  <button type="button" className="v3-aps-more-item" onClick={() => { setMoreToolsOpen(false); setCapDrawerOpen(true); }}>
                    日产能与班次明细
                  </button>
                  <button
                    type="button"
                    className="v3-aps-more-item"
                    data-open-food-econ="1"
                    onClick={() => {
                      setMoreToolsOpen(false);
                      setFoodEconOpen(true);
                      void loadFoodEconomics();
                    }}
                  >
                    ⚡ 峰谷电价与替代BOM测算
                  </button>
                  <button type="button" className="v3-aps-more-item" onClick={() => { setMoreToolsOpen(false); navigate('/config?tab=rules'); }}>
                    排程计划规则配置
                  </button>
                </div>
                <div className="v3-aps-more-group">
                  <span className="v3-aps-more-title">车间下发与协同</span>
                  <button
                    type="button"
                    className="v3-aps-more-item"
                    data-open-dispatch="1"
                    onClick={() => {
                      setMoreToolsOpen(false);
                      setDispatchOpen(true);
                      loadDispatchSheet(dispatchDate, dispatchLine);
                    }}
                  >
                    车间生产计划单
                  </button>
                  {!sandbox.active && (
                    <button type="button" className="v3-aps-more-item" disabled={syncingMes} onClick={() => { setMoreToolsOpen(false); void handleSyncMes(); }}>
                      {syncingMes ? '下发中…' : '下发至 MES 执行'}
                    </button>
                  )}
                </div>
              </div>
            )}
          </div>
        </div>
      </div>
      )}

            {/* 挤占/顺延影响提示横幅 */}
      {impactNotice && (
        <div className="banner banner-warn v3-impact-alert" data-impact-notice="1">
          <div>
            <strong>⚠ {impactNotice.title}</strong>
            <div className="v3-impact-list">
              {impactNotice.items.slice(0, 5).map((it) => (
                <span key={it.mo_id} className={`v3-impact-chip ${it.became_late ? 'is-late' : ''}`}>
                  {it.mo_id} ({it.sku_name}): {it.detail}
                </span>
              ))}
            </div>
          </div>
          <button type="button" className="btn btn-xs" onClick={() => setImpactNotice(null)}>知道了</button>
        </div>
      )}

      {/* Shadow Mode / MES 下发回执横幅 */}
      {mesNotice && (
        <div className={`banner ${mesNotice.mode === 'shadow' ? 'banner-warn' : 'banner-ok'} v3-sim-notice`}>
          <span>
            <strong>{mesNotice.mode === 'shadow' ? 'Shadow Mode 影子保护提示' : 'MES 下发成功'}</strong> · {mesNotice.message}
          </span>
          <button className="btn btn-xs" onClick={() => setMesNotice(null)}>关闭提示</button>
        </div>
      )}

      {/* 顶部 4 项核心指标（紧凑单行指标带，悬停支持白盒溯源，专注模式下自动隐藏） */}
      {!ganttFocusMode && (
      <>
      <ActiveFeaturesStrip domain="aps_constraint" onUpdated={() => void loadOverview()} />
      {(() => {
        const sb = effectiveData?.smart_batching_summary;
        const sbCounts = sb?.counts;
        const hasSb = Boolean(sbCounts && (sbCounts.absorbed_count > 0 || sbCounts.split_count > 0 || sbCounts.campaign_count > 0));
        if (!hasSb && !autonomyZones) return null;
        return (
          <div className="v152-smart-batch-strip" data-testid="v152-smart-batch-strip">
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, flexWrap: 'wrap' }}>
              {hasSb && sbCounts && (
                <>
                  <strong>智能合批与拆批建议</strong>
                  <span className="pill pill-ok tnum">🟢 绿区可吸收 {sbCounts.absorbed_count} 笔（{fmtNum(sbCounts.absorbed_qty_total, 0)} {_uom}）</span>
                  <span className="pill pill-info tnum">✂️ 产线上限拆批 {sbCounts.split_count} 单</span>
                  <span className="pill pill-warn tnum">🔗 跨线同工艺拼单 {sbCounts.campaign_count} 组（省 {fmtNum(sbCounts.saved_setup_hours, 1)}h）</span>
                </>
              )}
              {autonomyZones && (
                <button
                  type="button"
                  className="btn btn-xs btn-soft"
                  style={{ borderColor: '#cbd5e1', color: '#0f172a' }}
                  onClick={() => navigate('/decisions')}
                  title={autonomyZones.green.headline}
                >
                  分级自治：🟢 静默 {autonomyZones.green.today_count} · 🟡 待批 {autonomyZones.yellow.pending_count} · 🔴 预警 {autonomyZones.red.alert_count} →
                </button>
              )}
            </div>
            {hasSb && sb && (
              <div style={{ display: 'flex', alignItems: 'center', gap: 6 }}>
                <button type="button" className="btn btn-xs" onClick={() => setSmartBatchOpen((v) => !v)}>
                  {smartBatchOpen ? '收起明细 ▲' : '查看明细 ▼'}
                </button>
                <button
                  type="button"
                  className="btn btn-xs btn-primary"
                  disabled={smartBatchBusy}
                  onClick={() => void ensureEditableAndRun('智能拆批与同工艺拼单', () => void handleApplySmartBatching())}
                >
                  {smartBatchBusy ? '执行中…' : '⚡ 执行智能拆批与同工艺拼单'}
                </button>
              </div>
            )}
            {smartBatchOpen && sb && (
              <div style={{ width: '100%', paddingTop: 6, borderTop: '1px dashed #bae6fd', display: 'flex', flexDirection: 'column', gap: 4, fontSize: 11.5 }}>
                {sb.buffer_absorptions.slice(0, 5).map((a) => (
                  <div key={`ab-${a.mo_id}`}>🟢 <strong>{a.mo_id}</strong> {a.sku_name}：{a.original_qty} → {a.scheduled_qty} {_uom}（吸收 {a.absorbed_qty} {_uom}）· {a.reason}</div>
                ))}
                {sb.lot_splits.slice(0, 5).map((sp) => (
                  <div key={`sp-${sp.mo_id}`}>✂️ <strong>{sp.mo_id}</strong> {sp.sku_name}：{sp.primary_qty} + {sp.split_qty} {_uom} · {sp.reason}</div>
                ))}
                {sb.cross_line_campaigns.slice(0, 5).map((c) => (
                  <div key={`cmp-${c.campaign_id}`}>🔗 {c.summary}</div>
                ))}
              </div>
            )}
          </div>
        );
      })()}
      <ApsKpiCards
        plan={plan}
        wb={wb}
        costWb={costWb}
        lineRiskSummary={effectiveData?.line_risk_summary}
        allJobs={allJobs}
        shortageJobs={shortageJobs}
        lines={lines}
        bottleneckLine={bottleneckLine}
        riskLate={riskLate}
        riskOverflow={riskOverflow}
        riskShortage={riskShortage}
        riskOther={riskOther}
        riskTotal={riskTotal}
        overloadedDays={overloadedDays}
        totalSetupAndCip={totalSetupAndCip}
        sandboxActive={sandbox.active}
        qmsBlockedCount={qmsBlockedCount}
        onNavigateMaterial={() => navigate('/sop?tab=material')}
        onNavigateQms={() => navigate('/inventory?tab=qms')}
      />
      </>
      )}

      {/* 14 天双层可展开车间甘特图（产线 ▸ 多 SKU） */}
      <div className="card v3-gantt-card">
        <div className="v3-gantt-head v149-gantt-head">
          <div className="v149-gantt-head-top v1417-gantt-head-top">
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <h3
                style={{ margin: 0, fontSize: 14 }}
                title="每条产线为连续时间轨道 · 支持自由落点保留工序间休息/缓冲空档（08:00–20:00）· 拖拽时实时显示时刻与前单间距"
              >
                {horizonDays} 天排程甘特图
              </h3>
              <button
                type="button"
                className={`btn btn-xs ${ganttFocusMode ? 'btn-primary' : 'btn-soft'}`}
                data-aps-focus-toggle="1"
                onClick={() => setGanttFocusMode((v) => !v)}
                title={ganttFocusMode ? '恢复顶部工具栏与 KPI 指标带' : '隐藏顶部工具栏与指标带，最大化甘特图可视高度'}
              >
                {ganttFocusMode ? '✕ 退出专注' : '⛶ 专注甘特图'}
              </button>
            </div>
            <div className="v149-gantt-head-right">
              <button
                type="button"
                className="btn btn-xs v3-insight-trigger is-risk"
                data-open-pool="1"
                onClick={() => setPoolOpen(true)}
                title="打开待排产与异常工单池：缺料拦截、产能溢出与交期风险逐单处理"
              >
                ⚠ 异常池 <b className="tnum">{abnormalPool.length}</b>
              </button>
              <button
                type="button"
                className="btn btn-xs v3-insight-trigger is-ai"
                data-open-ai-recs="1"
                onClick={() => setAiRecsOpen(true)}
                title="打开 AI 智能排程调度推荐：瓶颈加班、换线/CIP 聚团与替代料解锁"
              >
                ✦ AI 建议 <b className="tnum">{(effectiveData?.ai_recommendations ?? []).length}</b>
              </button>
              <label className="sop-risk-check">
                <input type="checkbox" checked={onlyAbnormal} onChange={(e) => setOnlyAbnormal(e.target.checked)} />
                仅看异常
              </label>
              {lineFocusFilter !== 'all' && (
                <button
                  type="button"
                  className="pill pill-info"
                  style={{ cursor: 'pointer', border: 'none' }}
                  onClick={() => setLineFocusFilter('all')}
                  title="点击清除精确产线筛选"
                >
                  产线: {lineFocusFilter} ×
                </button>
              )}
              {(search || onlyAbnormal || lineFocusFilter !== 'all') && (
                <button
                  type="button"
                  className="btn btn-xs btn-soft"
                  data-aps-reset-filter="1"
                  onClick={() => {
                    setSearch('');
                    setOnlyAbnormal(false);
                    setLineFocusFilter('all');
                  }}
                >
                  重置筛选
                </button>
              )}
              <input
                className="text-input v3-queue-search"
                placeholder="搜工单号 / SKU / 产线"
                title="搜工单号 / SKU / 产线"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
            </div>
          </div>
          <div className="v149-gantt-head-controls">
            <div className="v149-gantt-head-left">
              <span className="v149-snap-label">缩放</span>
              <div className="seg-group" data-gantt-zoom="1" title="甘特图时间缩放：天 / 班次（2小时刻度）/ 小时（1小时刻度）">
                {(['day', 'shift', 'hour'] as const).map((z) => (
                  <button key={z} type="button" className={`seg-btn ${ganttZoom === z ? 'active' : ''}`} onClick={() => setGanttZoom(z)} data-gantt-zoom-btn={z}>
                    {z === 'day' ? '天' : z === 'shift' ? '班次' : '小时'}
                  </button>
                ))}
              </div>
              <span className="v149-snap-label">视界</span>
              <div className="seg-group" data-gantt-horizon-presets="1" title="快捷排程视界天数">
                {QUICK_HORIZONS.map((d) => (
                  <button
                    key={d}
                    type="button"
                    className={`seg-btn ${horizonDays === d && !ganttEnd ? 'active' : ''}`}
                    onClick={() => applyQuickHorizon(d)}
                    data-horizon-btn={d}
                  >
                    {d}天
                  </button>
                ))}
              </div>
              <span className="v149-snap-label">拖拽落点</span>
              <div className="seg-group" data-gantt-snap-mode="1" title="控制拖拽放手时的对齐方式：自由15分可精确保留工序间1小时休息间隔；紧贴前单则自动衔接上一工单末尾">
                {([
                  ['free', '自由15分'],
                  ['30m', '30分'],
                  ['1h', '1小时'],
                  ['snap_prev', '紧贴前单'],
                ] as const).map(([key, label]) => (
                  <button
                    key={key}
                    type="button"
                    className={`seg-btn ${dragSnapStep === key ? 'active' : ''}`}
                    onClick={() => setDragSnapStep(key)}
                    data-snap-btn={key}
                  >
                    {label}
                  </button>
                ))}
              </div>
            </div>
            <div className="v149-gantt-head-right">
              <div className="v3-gantt-cal" data-gantt-calendar="1">
                <button type="button" className="btn btn-xs" onClick={() => shiftGanttStart(-7)} data-gantt-pan="prev">◀ 前7天</button>
                <input
                  type="date"
                  className="text-input v3-date-input"
                  aria-label="甘特起始日"
                  value={ganttStart || effectiveData?.start_date || ''}
                  onChange={(e) => handleDateRangeChange(e.target.value, ganttEnd)}
                  data-gantt-start-input="1"
                />
                <span className="sub-text" style={{ margin: '0 2px' }}>~</span>
                <input
                  type="date"
                  className="text-input v3-date-input"
                  aria-label="甘特截止日"
                  value={ganttEnd || effectiveData?.end_date || dayLabels[dayLabels.length - 1]?.date || ''}
                  onChange={(e) => handleDateRangeChange(ganttStart || effectiveData?.start_date || '', e.target.value)}
                  data-gantt-end-input="1"
                />
                <button type="button" className="btn btn-xs" onClick={() => shiftGanttStart(7)} data-gantt-pan="next">后7天 ▶</button>
                {(ganttStart || ganttEnd || horizonDaysState !== DEFAULT_HORIZON_DAYS) && (
                  <button
                    type="button"
                    className="btn btn-xs btn-soft"
                    onClick={() => { setGanttStart(''); setGanttEnd(''); setHorizonDaysState(DEFAULT_HORIZON_DAYS); }}
                  >
                    回基准周
                  </button>
                )}
              </div>
              <button type="button" className="btn btn-xs btn-soft" data-expand-all-btn="1" onClick={toggleExpandAll}>
                {expandedLines.size >= lines.length && lines.length > 0 ? '全部收起 ▴' : '展开全部 SKU ▾'}
              </button>
            </div>
          </div>
        </div>

        {/* 图例 */}
        <div className="v3-gantt-legend">
          <span><i className="v3-lg is-locked" />冻结锁定 (D1–D{freezeDays} 禁拖拽)</span>
          <span><i className="v3-lg is-normal" />正常排产（可拖拽换日/换线）</span>
          <span><i className="v3-lg is-late" />预计延期</span>
          <span><i className="v3-lg is-overflow" />产能溢出（排不下）</span>
          <span><i className="v3-lg is-shortage" />缺料拦截</span>
          <span><i className="v3-lg is-cip" />换线 / <TermTip term="CIP" label={_t('changeover_label', 'CIP 清洗换型')} /></span>
          <span><i className="v3-lg is-maint" />检修 / 故障（<TermTip term="MTTR" label="MTTR" /> · 点击删改）</span>
          <span><TermTip term="QMS" label="QMS" /> 隔离 / <TermTip term="WIP" label="WIP" /> 报工</span>
          <span className="v3-lg-pill is-overload">红格 = 当日多 SKU 耗能超上限</span>
        </div>

        <div
          className={`v3-gantt-wrap zoom-${ganttZoom} ${horizonDays > 21 ? 'is-wide-horizon' : ''} ${draggingMoId ? 'is-dragging-active is-pointer-dragging' : ''}`}
          data-gantt-zoom-level={ganttZoom}
          style={{ '--gantt-canvas-w': ganttZoom === 'hour' ? `${Math.max(1200, horizonDays * 210)}px` : ganttZoom === 'shift' ? `${Math.max(1080, horizonDays * 130)}px` : '100%' } as CSSProperties}
        >
          {/* 分区横幅：硬冻结区 vs 弹性排程区 */}
          <div className="v3-gantt-zone-row">
            <div className="v3-gantt-lane-col">产线 ▸ SKU 与负荷</div>
            <div className="v3-gantt-zone-track">
              {freezePct > 0 && (
                <div className="v3-zone-frozen" style={{ width: `${Math.min(100, freezePct)}%` }}>
                  <LockIcon size={11} /> 硬冻结区 (D1–D{Math.min(freezeDays, horizonDays)} · 防误触锁定)
                </div>
              )}
              {freezePct < 100 && (
                <div className="v3-zone-flex" style={{ width: `${Math.max(0, 100 - freezePct)}%` }}>
                  弹性排程区 (D{freezeDays + 1}–D{horizonDays} · 拖拽换日/跨产线 · 点击日负荷格调加班/双班)
                </div>
              )}
            </div>
          </div>

          {/* 14 天日期表头 */}
          <div className="v3-gantt-days-row">
            <div className="v3-gantt-lane-col is-sub">{Array.from(new Set(lines.map((l) => factoryLabel(l.factory_code)))).join(' / ') || '全厂产线'}（{lines.length} 线）</div>
            <div className="v3-gantt-days-grid" style={{ gridTemplateColumns: `repeat(${horizonDays}, minmax(${horizonDays > 21 ? 46 : 0}px, 1fr))` }}>
              {dayLabels.map((d, idx) => (
                <div
                  key={d.date}
                  className={`v3-gantt-day-cell ${idx < freezeDays ? 'is-frozen-day' : ''} ${d.is_weekend ? 'is-wknd' : ''}`}
                >
                  <strong>D{idx + 1}{(idx === 0 || (idx > 0 && d.date.slice(0, 4) !== dayLabels[idx - 1].date.slice(0, 4))) ? <em style={{ marginLeft: 3, fontSize: 9.5, fontStyle: 'normal', color: '#1d4ed8', background: '#eff6ff', padding: '0 3px', borderRadius: 3 }}>{d.date.slice(0, 4)}</em> : null}</strong>
                  <span>{d.date.slice(5).replace('-', '/')}</span>
                  {ganttZoom === 'shift' && (
                    <em className="v3-zoom-sub is-shift">
                      <span title="上午班 08:00–14:00">上午</span>
                      <span title="下午班 14:00–20:00">下午</span>
                    </em>
                  )}
                  {ganttZoom === 'hour' && (
                    <em className="v3-zoom-sub is-hour">
                      <span>08</span><span>10</span><span>12</span><span>14</span><span>16</span><span>18</span><span>20</span>
                    </em>
                  )}
                </div>
              ))}
            </div>
          </div>

          {/* 各产线双层泳道（父行：产线汇总 + 日产能条；子行：展开后的独立 SKU 行） */}
          {displayedLines.map((line) => {
            const lineJobs = visibleJobs.filter(
              (j) => j.line_code === line.line_code && j.axis_start_hour !== null && j.status !== '缺料待排' && j.status !== '排不下',
            );
            const hpd = lineJobs[0]?.axis_hours_per_day || 12;
            const totalAxisH = horizonDays * hpd;
            const lineCips = cleaningBlocks.filter((b) => b.line_code === line.line_code);
            const lineMaints = maintBlocks.filter((b) => b.line_code === line.line_code);
            const layout = layoutLaneItems(lineJobs, lineCips, lineMaints, totalAxisH, 46);
            const isExpanded = expandedLines.has(line.line_code);
            const skuRows = skuRowsByLine[line.line_code] ?? [];
            const dayCells = dailyCalMatrix[line.line_code] ?? [];
            const lineHasOverload = dayCells.some((c) => c.is_overloaded);

            return (
              <div key={line.line_code} className="v3-gantt-line-group" data-line-group={line.line_code}>
                <div className={`v3-gantt-lane ${lineHasOverload ? 'is-line-overloaded' : ''}`} data-line={line.line_code}>
                  <div className="v3-gantt-lane-col is-line">
                    <div className="v3-lane-name">
                      <button
                        type="button"
                        className="v3-line-expand-btn"
                        data-expand-line={line.line_code}
                        title={isExpanded ? '收起 SKU 子行' : `展开查看 ${skuRows.length} 个独立 SKU 子行`}
                        onClick={() => toggleExpandLine(line.line_code)}
                      >
                        {isExpanded ? '▾' : '▸'}
                      </button>
                      <strong className="v3-line-title" title={line.line_name}>{line.line_name}</strong>
                      <span className={`tnum ${line.load_pct >= 90 || lineHasOverload ? 'is-risk-txt' : ''}`}>{line.load_pct}%</span>
                    </div>
                    <div className="v3-wh-sat-track">
                      <div
                        className="v3-wh-sat-fill"
                        style={{
                          width: `${Math.min(100, line.load_pct)}%`,
                          background: line.load_pct >= 90 || lineHasOverload ? '#ef4444' : line.load_pct >= 75 ? '#f59e0b' : '#10b981',
                        }}
                      />
                    </div>
                    <div className="v3-lane-sub-stack">
                      <small className="tnum v3-lane-stat-line">
                        {line.job_count}单 · {skuRows.length} SKU · {fmtNum(line.scheduled_hours, 0)}/{fmtNum(line.available_hours, 0)}h
                      </small>
                      <div className="v3-lane-pill-row">
                        <button
                          type="button"
                          className="v3-mini-line-pill"
                          data-line-cal-pill={line.line_code}
                          title="点击设置本产线独立班制（人休机不停 / 单线错峰轮休）"
                          onClick={() => {
                            const sampleCell = dayCells[freezeDays] || dayCells[0];
                            if (sampleCell) setShiftModalTarget({ lineCode: line.line_code, lineName: line.line_name, cell: sampleCell });
                          }}
                        >
                          {line.continuous_ops || line.rest_weekday === -1 ? '7天连轴' : line.rest_weekday === 2 ? '周三休' : line.rest_weekday === 1 ? '周二休' : '周日休'}
                        </button>
                        <button
                          type="button"
                          className="v3-mini-line-pill is-add"
                          data-parallel-add-line={line.line_code}
                          title={`向 ${line.line_name} 同日并排添加多 SKU 与多工序并发`}
                          onClick={() => void ensureEditableAndRun(`${line.line_name} 同线并排SKU`, () => setParallelAddLine({ lineCode: line.line_code, lineName: line.line_name }))}
                        >
                          +并排SKU
                        </button>
                      </div>
                    </div>
                  </div>

                  <div className="v3-gantt-track-col">
                    {/* 14天产线×日期容量上限与多SKU汇总负荷条（点击任意格调节班次/加班/停线） */}
                    <div className="v3-gantt-daily-strip" style={{ gridTemplateColumns: `repeat(${horizonDays}, minmax(${horizonDays > 21 ? 46 : 0}px, 1fr))` }}>
                      {dayLabels.map((dl, idx) => {
                        const cell = dayCells[idx] || {
                          day_idx: idx,
                          plan_date: dl.date,
                          shift_mode: dl.is_weekend ? 'weekend_off' : 'standard',
                          is_custom: false,
                          is_off: dl.is_weekend,
                          base_hours: dl.is_weekend ? 0 : 8,
                          overtime_hours: 0,
                          downtime_hours: 0,
                          cap_hours: dl.is_weekend ? 0 : 8,
                          used_hours: 0,
                          used_qty: 0,
                          sku_count: 0,
                          load_pct: 0,
                          is_overloaded: false,
                        };
                        const slicePalette = ['#2563eb', '#0d9488', '#7c3aed', '#0284c7', '#059669'];
                        const cellSlices = cell.slices ?? [];
                        const dayHover: RichHoverContent = {
                          title: `${line.line_name} · ${dl.date}（D${idx + 1}）`,
                          badge: cell.is_overloaded
                            ? `超载 ${cell.load_pct}%`
                            : cell.is_off
                              ? cell.shift_mode === 'shutdown'
                                ? '已停线'
                                : '默认轮休'
                              : `负荷 ${cell.load_pct}%`,
                          badgeTone: cell.is_overloaded ? 'risk' : cell.is_off ? 'neutral' : cell.load_pct >= 85 ? 'warn' : 'ok',
                          subtitle: cell.is_off
                            ? '当日未排班（点击此格可单日开班/加班或调整单线连轴周期）'
                            : `正班 ${cell.base_hours}h + 加班 ${cell.overtime_hours}h${cell.downtime_hours > 0 ? ` − 停机 ${cell.downtime_hours}h` : ''} = 上限 ${cell.cap_hours}h`,
                          timelineHeader:
                            cellSlices.length > 0
                              ? `当日小时级排布明细（已排 ${cell.used_hours}h / 上限 ${cell.cap_hours}h · ${cell.sku_count} 个 SKU 共 ${fmtNum(cell.used_qty, 0)} ${_uom}）`
                              : undefined,
                          timelineTotalHours: Math.max(cell.cap_hours || 8, cell.used_hours || 8),
                          timelineSegments: cellSlices.map((sl, si) => ({
                            label:
                              sl.kind === 'run'
                                ? `${sl.sku_id} ${sl.sku_name}${sl.station_slot >= 2 ? ` [工位${sl.station_slot}]` : ''}`
                                : `${sl.sku_name}${sl.setup_type ? ` (${sl.setup_type})` : ''}`,
                            startClock: sl.start_clock,
                            endClock: sl.end_clock,
                            hours: sl.hours,
                            qty: sl.qty,
                            color:
                              sl.kind === 'downtime'
                                ? '#ef4444'
                                : sl.kind === 'cip'
                                  ? '#f59e0b'
                                  : sl.kind === 'setup'
                                    ? '#94a3b8'
                                    : slicePalette[si % slicePalette.length],
                          })),
                          rows:
                            cellSlices.length === 0
                              ? [
                                  { label: '当日可用产能上限', value: `${cell.cap_hours} h` },
                                  { label: '已排占用工时', value: `${cell.used_hours} h（空闲可承接插单/回补）`, tone: 'ok' },
                                ]
                              : [
                                  {
                                    label: '剩余可用工时',
                                    value: `${fmtNum(Math.max(0, cell.cap_hours - cell.used_hours), 1)} h`,
                                    tone: cell.is_overloaded ? 'risk' : 'ok',
                                  },
                                ],
                          footer: '点击此格可调节当日班次（单班/双班/三班/加班/停线）或单线人休机不停',
                        };
                        return (
                          <RichHoverCard key={dl.date} content={dayHover} width={370} as="div" className="v3-daily-cell-wrap">
                            <button
                              type="button"
                              data-day-cell={`${line.line_code}-${dl.date}`}
                              className={`v3-gantt-daily-cell tnum ${cell.is_overloaded ? 'is-overloaded' : ''} ${cell.is_off ? 'is-off' : ''} ${cell.is_custom ? 'is-custom' : ''}`}
                              onClick={() => void ensureEditableAndRun(`${line.line_name} ${dl.date} 班次加班`, () => setShiftModalTarget({ lineCode: line.line_code, lineName: line.line_name, cell }))}
                            >
                              {shiftShortLabel(cell)}
                            </button>
                          </RichHoverCard>
                        );
                      })}
                    </div>

                    {renderTrackBlocks(layout.blocks, line.line_code, layout.trackHeight, hpd, totalAxisH, lineJobs, lineMaints)}
                  </div>
                </div>

                {/* 展开后的独立 SKU 子行（Y 轴第二层） */}
                {isExpanded && (
                  skuRows.length > 0 ? (
                    skuRows.map((sr) => {
                      const skuJobs = lineJobs.filter((j) => j.sku_id === sr.sku_id);
                      const skuMoSet = new Set(skuJobs.map((j) => j.mo_id));
                      const skuCips = lineCips.filter((cb) => cb.mo_id && skuMoSet.has(cb.mo_id));
                      const skuLayout = layoutLaneItems(skuJobs, skuCips, [], totalAxisH, 42);
                      return (
                        <div
                          key={`${line.line_code}-${sr.sku_id}`}
                          className="v3-gantt-lane v3-gantt-sku-row"
                          data-sku-row={`${line.line_code}-${sr.sku_id}`}
                        >
                          <div className="v3-gantt-lane-col is-sku-child">
                            <div className="v3-sku-child-head">
                              <span className="v3-sku-branch">└</span>
                              <strong title={`${sr.sku_id} ${sr.sku_name}`}>{sr.sku_name}</strong>
                              <button
                                type="button"
                                className="btn btn-xs v3-rate-chip-btn"
                                data-rate-btn={`${line.line_code}-${sr.sku_id}`}
                                title={`调整该 SKU 在此产线的独立工艺节拍（${_rateUom}）`}
                                onClick={() =>
                                  setRateModalTarget({
                                    skuId: sr.sku_id,
                                    skuName: sr.sku_name,
                                    lineCode: line.line_code,
                                    lineName: line.line_name,
                                    currentRate: sr.net_rate,
                                  })
                                }
                              >
                                {fmtNum(sr.net_rate, 0)}{_rateUom} ⚙
                              </button>
                            </div>
                            <small className="tnum">
                              {sr.sku_id} · {sr.job_count}单 · {fmtNum(sr.total_qty, 0)}{_uom} · {fmtNum(sr.total_hours, 1)}h
                            </small>
                          </div>
                          <div className="v3-gantt-track-col">
                            {renderTrackBlocks(skuLayout.blocks, line.line_code, skuLayout.trackHeight, hpd, totalAxisH, lineJobs, lineMaints)}
                            {skuJobs.length > 0 && (
                              <div className="v3-sku-continuity-bar" data-sku-continuity="1">
                                {skuJobs.slice(0, 3).map((sj) => {
                                  const contTail =
                                    (sj.station_slot ?? 1) >= 2
                                      ? `∥ 工位${sj.station_slot}并排`
                                      : sj.prev_mo_id
                                        ? `↳ 接 ${sj.prev_mo_id}${sj.setup_hours && sj.setup_hours > 0 ? ` (+${fmtNum(sj.setup_hours, 1)}h洗)` : ' (免洗)'}`
                                        : '本线首单';
                                  const fullTitle = `${sj.mo_id} ${sj.start_date?.slice(5)} ${sj.clock_start || '08:00'}→${sj.clock_end || '—'} (${fmtNum(sj.plan_hours, 1)}h) · ${contTail}`;
                                  return (
                                    <span key={`cont-${sj.mo_id}`} className="v3-cont-chip tnum" title={fullTitle}>
                                      <strong>{sj.mo_id}</strong> {sj.start_date?.slice(5)} {sj.clock_start || '08:00'}→{sj.clock_end || '—'} ({fmtNum(sj.plan_hours, 1)}h) · {contTail}
                                    </span>
                                  );
                                })}
                              </div>
                            )}
                            {skuJobs[0]?.stage_segments && skuJobs[0].stage_segments.length > 0 && (
                              <div className="v3-stage-overlap-strip" data-stage-segments="1" title="前道加工 → 冷却/质检静置 → 灌装/包装 多工序流水重叠进度（点击工单可人工微调重叠比例）">
                                <span className="v3-stage-label">多工序重叠 {Math.round((skuJobs[0].overlap_ratio ?? 0.35) * 100)}%</span>
                                <div className="v3-stage-bars" aria-hidden="true">
                                  {skuJobs[0].stage_segments.map((seg) => (
                                    <div
                                      key={`${skuJobs[0].mo_id}-st-${seg.step_no}`}
                                      className={`v3-stage-bar is-${seg.tone}`}
                                      style={{ left: `${seg.start_pct}%`, width: `${Math.min(100 - seg.start_pct, seg.width_pct)}%` }}
                                    />
                                  ))}
                                </div>
                                <div className="v3-stage-legend">
                                  {skuJobs[0].stage_segments.map((seg) => (
                                    <span key={`leg-${skuJobs[0].mo_id}-${seg.step_no}`} className={`v3-stage-pill is-${seg.tone} tnum`}>
                                      <i />{seg.step_no}.{seg.stage_name} {seg.hours}h
                                    </span>
                                  ))}
                                </div>
                              </div>
                            )}
                          </div>
                        </div>
                      );
                    })
                  ) : (
                    <div className="v3-gantt-lane v3-gantt-sku-row is-empty-sku">
                      <div className="v3-gantt-lane-col is-sku-child">
                        <small>└ 该产线当前暂无工单，可将其他产线工单直接拖拽至此分流</small>
                      </div>
                      <div className="v3-gantt-track-col">
                        {renderTrackBlocks([], line.line_code, 38, hpd, totalAxisH, lineJobs, lineMaints)}
                      </div>
                    </div>
                  )
                )}
              </div>
            );
          })}

        </div>
      </div>

      {/* 异常工单池与 AI 建议改用右侧抽屉：主画布只聚焦甘特图，页面不再向下堆叠 */}
      <SlideDrawer
        open={poolOpen}
        title={`待排产与异常工单池（${abnormalPool.length} 笔）`}
        subtitle="缺料拦截（KB-010）、产能溢出及交期延期风险工单，逐单查看或去齐套处理"
        width={740}
        onClose={() => setPoolOpen(false)}
      >
        <div className="card v3-aps-pool v3-drawer-card">
          <div className="v3-panel-head">
            <div>
              <h3>待排产与异常工单池（{abnormalPool.length} 笔）</h3>
              <small>包含缺料拦截（KB-010）、产能溢出及交期延期风险工单</small>
            </div>
          </div>
          <div className="tbl-wrap">
            <table className="tbl v3-compact-tbl">
              <colgroup>
                <col style={{ width: '35%' }} />
                <col style={{ width: '11%' }} />
                <col style={{ width: '10%' }} />
                <col style={{ width: '24%' }} />
                <col style={{ width: '20%' }} />
              </colgroup>
              <thead>
                <tr>
                  <th>工单号 / 商品 / 产线</th>
                  <th className="num">计划量</th>
                  <th>交期</th>
                  <th>状态</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {abnormalPool.map((j) => {
                  const tone = getJobTone(j, freezeDays, simChangedIds.has(j.mo_id));
                  return (
                    <tr key={j.mo_id}>
                      <td className="v3-pool-main-cell">
                        <strong>{j.sku_name}</strong>
                        <div
                          className="v3-cell-sub v3-pool-sub tnum"
                          title={`${j.mo_id} · ${j.line_name} · ${j.shortage_detail || j.reason || '需人工评估'}`}
                        >
                          {j.mo_id} · {j.line_name} · {j.shortage_detail || j.reason || '需人工评估'}
                        </div>
                      </td>
                      <td className="num tnum">{fmtNum(j.plan_qty, 0)} {_uom}</td>
                      <td className="tnum">{j.due_date.slice(5)}</td>
                      <td><span className={tonePill(tone)}>{toneLabel(tone)}</span></td>
                      <td>
                        <div className="v3-inline-acts">
                          <button className="btn btn-xs" data-drawer-keep-open="1" onClick={() => { setPoolOpen(false); handleSelectJob(j); }}>详情</button>
                          {(j.kitting_status === '缺料' || j.status === '缺料待排') && (
                            <button className="btn btn-xs" onClick={() => { setPoolOpen(false); navigate('/sop?tab=material'); }}>去齐套</button>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
                {!abnormalPool.length && (
                  <tr>
                    <td colSpan={5} className="v3-empty-inline">当前 14 天排程无异常阻塞工单</td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      </SlideDrawer>

      <SlideDrawer
        open={aiRecsOpen}
        title={`AI 智能排程调度推荐（${effectiveData?.ai_recommendations?.length ?? 0} 条）`}
        subtitle="一键拉起平行推演对比准时交付率、清洗换型省时与预计销售金额变化；建议应用自动拍快照可回滚"
        width={560}
        onClose={() => setAiRecsOpen(false)}
      >
        <div className="card v3-aps-ai v3-drawer-card">
          <div className="v3-panel-head">
            <div>
              <h3>AI 智能排程调度推荐</h3>
              <small>一键拉起平行推演对比准时交付率、清洗换型省时与预计销售金额变化</small>
            </div>
          </div>
          <div className="v3-rec-list">
            {(effectiveData?.ai_recommendations ?? []).map((rec) => (
              <div key={rec.id} className="v3-rec-card" data-rec-id={rec.id} data-rec-line={rec.line_code || ''}>
                <div className="v3-rec-top">
                  <span className={`pill ${rec.level === 'risk' ? 'pill-risk' : rec.level === 'warn' ? 'pill-warn' : 'pill-info'}`}>
                    {rec.tag}
                  </span>
                  <div className="v3-inline-acts">
                    <button
                      type="button"
                      className="btn btn-primary btn-xs"
                      disabled={applyingRecId === rec.id || (rec.ops?.length ?? 0) === 0}
                      onClick={() => { void handleApplyRecommendation(rec); }}
                      data-rec-apply={rec.id}
                      title={(rec.ops?.length ?? 0) === 0 ? '该建议需前往库存健康人工处置' : sandbox.active ? '在当前沙箱中试算应用，确认 KPI 后一键转正' : '直接应用到当前排程（自动拍快照可回滚）'}
                    >
                      {applyingRecId === rec.id ? '应用中…' : sandbox.active ? '沙箱试算应用' : '一键应用到草稿'}
                    </button>
                    <button
                      type="button"
                      className="btn btn-soft btn-xs"
                      disabled={runningRecId === rec.id}
                      onClick={() => { void handleTriggerSim(rec.scenario_prompt, rec.id); }}
                    >
                      {runningRecId === rec.id ? '推演中…' : '拉起推演'}
                    </button>
                  </div>
                </div>
                <strong className="v3-rec-title">{rec.title}</strong>
                <p className="v3-rec-impact">{rec.impact}</p>
                {(rec.before_after?.length ?? 0) > 0 && (
                  <div className="v3-rec-compare" data-rec-compare={rec.id}>
                    {rec.before_after?.map((b, i) => (
                      <div key={i} className="v3-rec-compare-row">
                        <span>{b.label}</span>
                        <em className="tnum">{b.before}</em>
                        <i>→</i>
                        <strong className="tnum">{b.after}</strong>
                      </div>
                    ))}
                  </div>
                )}
                {(rec.target_mo_ids?.length ?? 0) > 0 && (
                  <div className="v3-rec-mos">覆盖工单：{rec.target_mo_ids?.join('、')}</div>
                )}
              </div>
            ))}
          </div>
        </div>
      </SlideDrawer>

      {/* 右侧工单详情与干预抽屉：参考成熟 APS 的「摘要头 + 页签分区 + 渐进展开」结构 */}
      <SlideDrawer
        open={Boolean(selectedJob)}
        nonBlocking
        width={560}
        title={selectedJob ? `工单详情 · ${selectedJob.mo_id}` : '工单详情'}
        subtitle={selectedJob ? `${selectedJob.sku_name}（${selectedJob.sku_id}）· ${selectedJob.line_name}` : ''}
        onClose={() => setSelectedMoId(null)}
      >
        {selectedJob && (() => {
          const frozen = isJobInFreezeZone(selectedJob, freezeDays);
          const tone = getJobTone(selectedJob, freezeDays, simChangedIds.has(selectedJob.mo_id));
          const bomEntries = effectiveData?.bom_eta_map?.[selectedJob.mo_id] ?? [];
          const tMeta = effectiveData?.traffic_meta?.[selectedJob.mo_id];
          const tlStatus = selectedJob.check_status || tMeta?.check_status || (tone === 'late' || tone === 'shortage' ? 'red' : 'green');
          const tlIssues = selectedJob.check_issues || tMeta?.check_issues || [];
          const donors = tMeta?.donor_candidates ?? [];
          const allLineCodes = lines.map((l) => l.line_code);
          const curSkuRate = skuLineRates[`${selectedJob.sku_id}@${selectedJob.line_code}`]?.net_rate ?? selectedJob.net_rate ?? 60;
          const bomOkCount = bomEntries.filter((b) => b.status === '齐套').length;
          const bomShortCount = bomEntries.filter((b) => b.status !== '齐套').length;
          const routeOps = selectedJob.route_operations ?? [];
          const pegging = selectedJob.pegging;
          const woTabs: { key: 'overview' | 'material' | 'process' | 'adjust'; label: string; badge?: string; alert?: boolean }[] = [
            { key: 'overview', label: '概览' },
            { key: 'material', label: '物料与齐套', badge: bomEntries.length ? `${bomOkCount}/${bomEntries.length}` : undefined, alert: bomShortCount > 0 || selectedJob.kitting_status === '缺料' },
            { key: 'process', label: '工艺与资源', badge: routeOps.length ? `${routeOps.length} 道` : undefined },
            { key: 'adjust', label: '调整与干预' },
          ];
          return (
            <div className="v3-wo-drawer v3-wo-v2">
              {/* 摘要头：一屏看清工单是谁、要做多少、什么时候做、卡在哪 */}
              <div className="v3-wo-hero">
                <div className="v3-wo-hero-top">
                  <span className={tonePill(tone)}>{toneLabel(tone)}</span>
                  <span className={`v3-tl-pill is-${tlStatus}`}>
                    {tlStatus === 'green' ? '● 绿灯通过' : tlStatus === 'yellow_override' ? '● 黄灯特批放行' : '● 红灯预警'}
                  </span>
                  {frozen && <span className="pill pill-warn">🔒 D1–D{freezeDays} 冻结锁定</span>}
                  {selectedJob.kitting_status === '缺料' && <span className="pill pill-risk">缺料拦截</span>}
                  {selectedJob.kitting_status === '部分齐套' && <span className="pill pill-warn">部分齐套</span>}
                  {(() => {
                    const qQty = Number((selectedJob as unknown as Record<string, unknown>).qms_quarantined_qty || 0);
                    const qItem = String((selectedJob as unknown as Record<string, unknown>).qms_quarantined_item || '');
                    return qQty > 0 ? (
                      <span className="pill pill-risk" title={qItem || '受 QMS 质量隔离影响'}>
                        🧪 QMS 隔离 {fmtNum(qQty, 0)}
                      </span>
                    ) : null;
                  })()}
                  {selectedJob.replenish_warning && <span className="pill pill-info" title={selectedJob.replenish_warning}>安全库存补位</span>}
                </div>
                <div className="v3-wo-kpis">
                  <div><span>计划量</span><strong className="tnum">{fmtNum(selectedJob.plan_qty, 0)} <small> {_uom}</small></strong></div>
                  <div><span>净排程工时</span><strong className="tnum">{fmtNum(selectedJob.plan_hours, 1)} <small>h</small></strong></div>
                  <div><span>排程窗口 → 承诺交期</span><strong className="tnum">{selectedJob.start_date || '待排'} <i>→</i> {selectedJob.due_date.slice(5)}</strong></div>
                  <div><span>本线标准节拍</span><strong className="tnum">{fmtNum(curSkuRate, 1)} <small>{_rateUom}</small></strong></div>
                </div>
                <div className="v3-wo-hero-foot">
                  <span>{selectedJob.line_name}</span>
                  <span>换线 / <TermTip term="CIP" label="CIP" /> {fmtNum(selectedJob.setup_hours, 2)} h</span>
                  <span>齐套 {bomOkCount}/{bomEntries.length || '—'} 项</span>
                  <TraceNumber traceRef={`wo_schedule:${selectedJob.mo_id}:main`}>
                    <span>🔍 公式链</span>
                  </TraceNumber>
                </div>
              </div>

              {/* v13.3 工单级白盒因果追溯（Pegging & Root Cause）+ 一键救火试算 */}
              <div
                data-testid="v135-wip-panel"
                style={{
                  marginBottom: 10,
                  padding: '10px 12px',
                  background: '#f0fdf4',
                  border: '1px solid #86efac',
                  borderRadius: 8,
                  fontSize: 12,
                }}
              >
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                  <strong style={{ color: '#166534' }}>⚡ 现场 <TermTip term="WIP" label="WIP" /> 完工报工与故障拆单续排</strong>
                  <span style={{ color: '#15803d', fontWeight: 700 }}>
                    {Number((selectedJob as unknown as Record<string, unknown>).completed_qty || 0)} / {selectedJob.plan_qty}（{Number((selectedJob as unknown as Record<string, unknown>).wip_pct || 0)}%）
                  </span>
                </div>
                <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                  <input
                    type="number"
                    data-testid="v135-wip-qty-input"
                    min={0}
                    max={selectedJob.plan_qty}
                    value={wipInputQty}
                    onChange={(e) => setWipInputQty(Number(e.target.value) || 0)}
                    style={{ width: 84, padding: '3px 6px', border: '1px solid #86efac', borderRadius: 4, background: '#fff' }}
                  />
                  {[0.25, 0.5, 0.75].map((r) => (
                    <button
                      key={r}
                      type="button"
                      className="btn btn-sm"
                      style={{ fontSize: 11, padding: '2px 6px' }}
                      onClick={() => setWipInputQty(Math.round(selectedJob.plan_qty * r))}
                    >
                      {Math.round(r * 100)}%
                    </button>
                  ))}
                  <button
                    type="button"
                    className="btn btn-sm btn-primary"
                    data-testid="v135-wip-save-btn"
                    disabled={wipBusy}
                    onClick={() => void handleSaveDirectWip(selectedJob.mo_id, wipInputQty, selectedJob.plan_qty)}
                  >
                    保存报工
                  </button>
                  <button
                    type="button"
                    className="btn btn-sm"
                    data-testid="v135-wip-split-btn"
                    disabled={wipBusy || Number((selectedJob as unknown as Record<string, unknown>).completed_qty || 0) <= 0}
                    onClick={() => void handleDirectSplitWip(selectedJob.mo_id)}
                    title="将已完工部分生成 -DONE 结案单，仅对剩余未完工量重新排产"
                  >
                    ✂️ 按 WIP 拆单续排
                  </button>
                </div>
              </div>
              <ApsPeggingDrawer
                selectedJob={selectedJob}
                peggingTrace={peggingTrace}
                peggingLoading={peggingLoading}
                selectedRescueId={selectedRescueId}
                rescueBusyId={rescueBusyId}
                onExecuteRescue={(opt) => void handleExecuteRescueOption(opt)}
              />

              {/* 冻结 / 异常提醒压缩为紧凑条，不打断主信息 */}
              <div className="v3-wo-alerts">
                {frozen && (
                  <div className="v3-wo-alert is-warn" style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                    <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, width: '100%' }}>
                      <div>
                        <strong>冻结区保护</strong>{' '}
                        <span>该工单已进入前 {freezeDays} 天冻结区，禁止拖拽、拆单或取消。</span>
                      </div>
                      {(currentUser.role === '管理层' || currentUser.role === '排程主管') && !unfreezeOpen && (
                        <button
                          type="button"
                          className="btn btn-xs btn-primary"
                          data-unfreeze-btn="1"
                          onClick={() => {
                            setUnfreezeOpen(true);
                            setUnfreezeReason('');
                          }}
                        >
                          🔓 主管授权临时解冻
                        </button>
                      )}
                    </div>
                    {unfreezeOpen && (currentUser.role === '管理层' || currentUser.role === '排程主管') && (
                      <div style={{ display: 'flex', gap: 6, alignItems: 'center', width: '100%' }}>
                        <input
                          type="text"
                          className="text-input"
                          data-unfreeze-reason="1"
                          placeholder="请输入临时解冻授权原因（如：VIP 急单插队调整）"
                          value={unfreezeReason}
                          onChange={(e) => setUnfreezeReason(e.target.value)}
                          style={{ flex: 1, fontSize: 12 }}
                        />
                        <button
                          type="button"
                          className="btn btn-xs btn-primary"
                          data-unfreeze-confirm="1"
                          disabled={unfreezeBusy}
                          onClick={() => void handleSupervisorUnfreeze(selectedJob.mo_id)}
                        >
                          {unfreezeBusy ? '解冻中…' : '确认解冻'}
                        </button>
                        <button
                          type="button"
                          className="btn btn-xs btn-soft"
                          onClick={() => setUnfreezeOpen(false)}
                        >
                          取消
                        </button>
                      </div>
                    )}
                  </div>
                )}
                {tlIssues.length > 0 && (
                  <div className="v3-wo-alert is-warn">
                    <strong>排程校验</strong>
                    <span>{tlIssues.join('；')}</span>
                  </div>
                )}
                {(selectedJob.conflict_reasons?.length ?? 0) > 0 && (
                  <div className="v3-wo-alert is-risk" data-wo-conflicts="1">
                    <strong>约束冲突</strong>
                    <span>{selectedJob.conflict_reasons?.join('；')}</span>
                  </div>
                )}
                {selectedJob.replenish_warning && (
                  <div className="v3-wo-alert is-info">
                    <strong>补采提示</strong>
                    <span>{selectedJob.replenish_warning}</span>
                  </div>
                )}
                {(() => {
                  const qQty = Number((selectedJob as unknown as Record<string, unknown>).qms_quarantined_qty || 0);
                  const qItem = String((selectedJob as unknown as Record<string, unknown>).qms_quarantined_item || '');
                  return qQty > 0 ? (
                    <div className="v3-wo-alert is-risk" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                      <div>
                        <strong>🧪 QMS 质量隔离拦截</strong>{' '}
                        <span>{qItem || '关联物料'} 隔离 {fmtNum(qQty, 0)}，放行前禁止开工投料。</span>
                      </div>
                      <button type="button" className="btn btn-xs btn-soft" onClick={() => navigate('/inventory?tab=qms')}>
                        去质检放行 →
                      </button>
                    </div>
                  ) : null;
                })()}
              </div>

              <div className="v3-wo-tabs" role="tablist" data-wo-tabs="1">
                {woTabs.map((t) => (
                  <button
                    key={t.key}
                    type="button"
                    role="tab"
                    aria-selected={woTab === t.key}
                    className={`v3-wo-tab ${woTab === t.key ? 'is-active' : ''}`}
                    data-wo-tab={t.key}
                    onClick={() => setWoTab(t.key)}
                  >
                    {t.label}
                    {t.badge && <em className={t.alert ? 'is-alert' : ''}>{t.badge}</em>}
                  </button>
                ))}
              </div>

              {woTab === 'overview' && (
                <div className="v3-wo-tabpane" data-wo-pane="overview">
                  <div className="v3-wo-cards">
                    <div className="v3-wo-card" data-wo-pegging="1">
                      <div className="v3-wo-card-head"><h4>订单覆盖与需求来源 (<TermTip term="Pegging" label="Pegging" />)</h4>{pegging && <span className="pill pill-neutral">{pegging.demand_source}</span>}</div>
                      {pegging ? (
                        <>
                          <div className="v3-wo-cover">
                            <div>
                              <strong className="tnum">{fmtNum(pegging.order_qty_sum, 0)} {_uom}</strong>
                              <span>实单覆盖</span>
                            </div>
                            <div>
                              <strong className="tnum">{fmtNum(pegging.forecast_fill_qty, 0)} {_uom}</strong>
                              <span>预测补位（{pegging.forecast_ratio_pct}%）</span>
                            </div>
                            <div className="v3-wo-cover-bar"><i style={{ width: `${Math.max(4, Math.min(100, 100 - Number(pegging.forecast_ratio_pct || 0)))}%` }} /></div>
                          </div>
                          {pegging.semi_finished && (
                            <div className="v3-peg-link">⛓ 上游半成品：<strong>{pegging.semi_finished.upstream_mo_id}</strong>（完工 {pegging.semi_finished.upstream_end}）→ 本工单</div>
                          )}
                          {pegging.orders.length > 0 ? (
                            <table className="tbl v3-compact-tbl v3-wo-mini-tbl">
                              <thead><tr><th>客户订单</th><th>客户 / 渠道</th><th className="num">数量</th><th>交期</th></tr></thead>
                              <tbody>
                                {pegging.orders.slice(0, 4).map((o) => (
                                  <tr key={o.order_id}>
                                    <td className="tnum">{o.order_id}</td>
                                    <td>{o.customer} · {o.channel}</td>
                                    <td className="num tnum">{fmtNum(o.qty, 0)} {_uom}</td>
                                    <td className="tnum">{o.due_date.slice(5)}</td>
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          ) : <div className="sub-text">无关联客户订单，按预测补位生产</div>}
                          <div className="sub-text" style={{ marginTop: 4 }}>下游：{pegging.downstream}</div>
                        </>
                      ) : <div className="sub-text">该工单暂无 <TermTip term="Pegging" label="Pegging" /> 数据</div>}
                    </div>

                    <div className="v3-wo-card">
                      <div className="v3-wo-card-head"><h4>齐套与工艺速览</h4></div>
                      <div className="v3-wo-summary-row">
                        <button type="button" className="v3-wo-sum-card" onClick={() => setWoTab('material')}>
                          <span>物料齐套</span>
                          <strong className="tnum">{bomEntries.length ? `${bomOkCount} / ${bomEntries.length}` : '—'}</strong>
                          <small className={bomShortCount > 0 ? 'is-risk-txt' : 'is-ok-txt'}>{bomShortCount > 0 ? `${bomShortCount} 项缺料待处理` : '关键物料齐套'}</small>
                        </button>
                        <button type="button" className="v3-wo-sum-card" onClick={() => setWoTab('process')}>
                          <span>工艺路线</span>
                          <strong className="tnum">{routeOps.length || '—'} <small>道工序</small></strong>
                          <small>{routeOps.length ? routeOps.map((o) => o.op_name).slice(0, 2).join(' → ') + (routeOps.length > 2 ? ' → …' : '') : '未配置路线'}</small>
                        </button>
                      </div>
                      <div className="v3-wo-meta-list">
                        <div><span>主机设备</span><strong>{selectedJob.equipment || '—'}</strong></div>
                        <div><span>班次</span><strong>{selectedJob.shift_plan || '标准班 08:00–20:00（12h）'}</strong></div>
                        <div><span>冷却静置 / QA Hold</span><strong className="tnum">{fmtNum(selectedJob.cooling_hold_hours ?? 0, 1)}h / {fmtNum(selectedJob.qa_hold_hours ?? 0, 1)}h</strong></div>
                        <div><span>班组 / 模具</span><strong className="tnum">{selectedJob.staff_count ?? '—'} 人 · {selectedJob.mold_count ?? '—'} 套</strong></div>
                      </div>
                      <div className="v3-wo-card-acts">
                        <button type="button" className="btn btn-soft btn-xs" onClick={() => setWoTab('process')}>查看工艺与资源 →</button>
                        <button type="button" className="btn btn-xs" onClick={() => setWoTab('adjust')}>调整 / 干预 →</button>
                      </div>
                    </div>
                  </div>
                </div>
              )}

              {woTab === 'material' && (
                <div className="v3-wo-tabpane" data-wo-pane="material">
                  <div className="v3-wo-card">
                    <div className="v3-wo-card-head">
                      <h4>BOM 齐套状态与原料到货 ETA</h4>
                      <span className={`pill ${bomShortCount > 0 ? 'pill-risk' : 'pill-ok'}`}>{bomShortCount > 0 ? `${bomShortCount} 项缺料` : '全部齐套'}</span>
                    </div>
                    <div className="v3-bom-list">
                      {bomEntries.length === 0 && <div className="sub-text">暂无 BOM 齐套明细</div>}
                      {bomEntries.map((b) => (
                        <div key={b.material_id} className="v3-bom-item">
                          <div>
                            <strong>{b.material_name}</strong>
                            <small>{b.material_id} · 在途 {fmtNum(b.in_transit, 0)} {b.unit}</small>
                          </div>
                          <div className="v3-bom-right">
                            <span className={`pill ${b.status === '齐套' ? 'pill-ok' : 'pill-risk'}`}>{b.status}</span>
                            <small className="tnum">ETA {b.eta_date}</small>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>

                  {(selectedJob.bom_losses?.length ?? 0) > 0 && (
                    <div className="v3-wo-card" data-wo-bom-loss="1">
                      <div className="v3-wo-card-head">
                        <h4>BOM 标准损耗率与缺口</h4>
                        <span className="pill pill-neutral tnum">标准损耗合计 {fmtNum(selectedJob.bom_loss_total_qty ?? 0, 2)} 单位</span>
                      </div>
                      <table className="tbl v3-compact-tbl">
                        <thead><tr><th>物料</th><th className="num">单耗</th><th className="num">损耗率</th><th className="num">含损耗需求</th><th className="num">缺口 / ETA</th></tr></thead>
                        <tbody>
                          {selectedJob.bom_losses?.map((b) => (
                            <tr key={b.material_id}>
                              <td><strong>{b.material_name}</strong><div className="v3-cell-sub">{b.material_id} · {b.supplier}</div></td>
                              <td className="num tnum">{b.usage_per_unit} {b.unit}</td>
                              <td className="num tnum">{b.scrap_rate_pct}%</td>
                              <td className="num tnum">{fmtNum(b.standard_need, 2)} {b.unit}</td>
                              <td className="num tnum">
                                <span className={b.gap_qty > 0 ? 'is-risk-txt' : 'is-ok-txt'}>{fmtNum(b.gap_qty, 2)} {b.unit}</span>
                                <div className="v3-cell-sub">ETA {b.eta_date || '已齐套'}</div>
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}

                  {(tlStatus === 'red' || selectedJob.kitting_status === '缺料' || selectedJob.on_time === false) && (
                    <div className="v3-intervene-box">
                      <h5>异常处置（写入审计日志）</h5>
                      <div className="v3-int-row">
                        <span>1) 催采购提前到货</span>
                        <div className="v3-int-ctrl">
                          <input type="date" className="text-input" value={expEta} onChange={(e) => setExpEta(e.target.value)} />
                          <button type="button" className="btn btn-xs btn-primary" disabled={intervening !== ''} onClick={() => { void handleIntervene('expedite_po'); }}>催采转绿</button>
                        </div>
                      </div>
                      <div className="v3-int-row">
                        <span>2) 挪用远期公用料</span>
                        <div className="v3-int-ctrl">
                          <select className="v3-select" value={donorMo} onChange={(e) => setDonorMo(e.target.value)}>
                            {donors.map((d) => <option key={d.mo_id} value={d.mo_id}>{d.mo_id} · {d.sku_name} ({d.due_date.slice(5)})</option>)}
                          </select>
                          <button type="button" className="btn btn-xs btn-primary" disabled={intervening !== '' || !donorMo} onClick={() => { void handleIntervene('borrow_shared_material'); }}>借调转绿</button>
                        </div>
                      </div>
                      <div className="v3-int-row">
                        <span>3) 启用已审批替代料</span>
                        <div className="v3-int-ctrl">
                          {(() => {
                            const allAlts = effectiveData?.material_alternates ?? [];
                            const shortMatIds = new Set(
                              bomEntries
                                .filter((b) => b.status !== '齐套' || (selectedJob.shortage_detail || '').includes(b.material_id) || (selectedJob.shortage_detail || '').includes(b.material_name))
                                .map((b) => b.material_id),
                            );
                            const matchedAlts = allAlts.filter((a) => shortMatIds.has(a.material_id));
                            const altOpts = matchedAlts.length > 0 ? matchedAlts : allAlts;
                            const effectiveAltVal = altOpts.some((a) => a.material_id === altMatId) ? altMatId : (altOpts[0]?.material_id || '');
                            return (
                              <>
                                <select
                                  className="v3-select"
                                  value={effectiveAltVal}
                                  onChange={(e) => setAltMatId(e.target.value)}
                                  data-alt-mat-select="1"
                                >
                                  {altOpts.length > 0 ? (
                                    altOpts.map((a) => (
                                      <option key={`${a.material_id}-${a.alt_material_id}`} value={a.material_id}>
                                        {shortMatIds.has(a.material_id) ? '★ ' : ''}
                                        {a.material_id} → {a.alt_material_name} ({a.alt_material_id})
                                      </option>
                                    ))
                                  ) : (
                                    <option value="">当前工单暂无已审批替代料</option>
                                  )}
                                </select>
                                <button
                                  type="button"
                                  className="btn btn-xs btn-primary"
                                  disabled={intervening !== '' || !effectiveAltVal}
                                  onClick={() => {
                                    if (effectiveAltVal !== altMatId) setAltMatId(effectiveAltVal);
                                    void handleIntervene('use_alternate');
                                  }}
                                >
                                  启用替代料
                                </button>
                              </>
                            );
                          })()}
                        </div>
                      </div>
                      <div className="v3-int-row is-override">
                        <span>4) 黄灯特批放行</span>
                        <div className="v3-int-ctrl">
                          <input type="text" className="text-input" placeholder="填写特批放行原因" value={overrideReason} onChange={(e) => setOverrideReason(e.target.value)} />
                          <button type="button" className="btn btn-xs" disabled={intervening !== ''} onClick={() => { void handleIntervene('yellow_override'); }}>黄灯放行</button>
                        </div>
                      </div>
                    </div>
                  )}
                </div>
              )}

              {woTab === 'process' && (
                <div className="v3-wo-tabpane" data-wo-pane="process">
                  <div className="v3-wo-card" data-wo-food-route="1">
                    <div className="v3-wo-card-head">
                      <h4>工艺路线与硬等待</h4>
                      <span className="pill pill-neutral">{routeOps.length} 道工序</span>
                    </div>
                    {routeOps.length > 0 ? (
                      <div className="v3-route-chain">
                        {routeOps.map((op, idx) => (
                          <div key={`${selectedJob.mo_id}-op-${op.op_seq}`} className={`v3-route-op ${op.is_hard_wait ? 'is-wait' : ''}`}>
                            <span className="v3-route-seq">{op.op_seq}</span>
                            <div>
                              <strong>{op.op_name}</strong>
                              <small>{op.is_hard_wait ? `硬等待 ${op.wait_after_hours}h（未满足禁止转序）` : `加工 ${op.duration_hours}h`} · {op.resource}</small>
                            </div>
                            {idx < routeOps.length - 1 && <i>→</i>}
                          </div>
                        ))}
                      </div>
                    ) : <div className="sub-text">暂无工艺路线</div>}
                  </div>

                  <div className="v3-wo-card">
                    <div className="v3-wo-card-head"><h4>资源与约束</h4></div>
                    <div className="v3-wo-kpis is-four">
                      <div><span>冷却静置硬等待</span><strong className="tnum">{fmtNum(selectedJob.cooling_hold_hours ?? 0, 1)} <small>h</small></strong></div>
                      <div><span>QA 质检放行 Hold</span><strong className="tnum">{fmtNum(selectedJob.qa_hold_hours ?? 0, 1)} <small>h</small></strong></div>
                      <div><span>班组人数（早/中班）</span><strong className="tnum">{selectedJob.staff_count ?? '—'} <small>人</small></strong></div>
                      <div><span>模具 / 工装套数</span><strong className="tnum">{selectedJob.mold_count ?? '—'} <small>套</small></strong></div>
                    </div>
                    <div className="v3-route-constraint-line">主机设备：{selectedJob.equipment || '—'} · 班次：{selectedJob.shift_plan || '标准班 08:00–20:00（12h）'} · 工艺来源：{selectedJob.route_source || '食品通用工艺模板'}</div>
                    <div className="v3-wo-card-acts">
                      <button
                        type="button"
                        className="btn btn-sm btn-soft"
                        onClick={() => setRateModalTarget({ skuId: selectedJob.sku_id, skuName: selectedJob.sku_name, lineCode: selectedJob.line_code, lineName: selectedJob.line_name, currentRate: curSkuRate })}
                      >
                        ⚙ 调整本 SKU × 产线节拍（当前 {fmtNum(curSkuRate, 1)} {_rateUom}）
                      </button>
                    </div>
                  </div>
                </div>
              )}

              {woTab === 'adjust' && (
                <div className="v3-wo-tabpane" data-wo-pane="adjust">
                  {frozen ? (
                    <div className="v3-wo-alert is-warn">
                      <strong>冻结区已锁定</strong>
                      <span>该工单处于前 {freezeDays} 天硬冻结区，仅可查看，不可改量、拆单、换线或取消。</span>
                    </div>
                  ) : (
                    <>
                      <details className="v3-wo-fold" data-wo-fold="qty">
                        <summary>
                          <span><b>计划量与锁单</b><small>当前 {fmtNum(selectedJob.plan_qty, 0)} {_uom} · {editLocked ? '已锁单' : '未锁单'}</small></span>
                          <em>改量 / 锁定</em>
                        </summary>
                        <div className="v3-wo-fold-body">
                          <div className="v3-wo-form">
                            <label>
                              <span>工单计划量（{_uom}）</span>
                              <input type="number" className="text-input tnum" min={50} step={50} data-wo-edit-qty="1" value={editQty} onChange={(e) => setEditQty(Number(e.target.value) || 0)} />
                            </label>
                            <label className="v3-wo-check">
                              <input type="checkbox" data-wo-edit-lock="1" checked={editLocked} onChange={(e) => setEditLocked(e.target.checked)} />
                              <span>手工锁单（重排时固定位置不移动）</span>
                            </label>
                          </div>
                          <div className="v3-wo-edit-acts">
                            <button type="button" className="btn btn-sm btn-soft" disabled={opBusy} data-wo-save-qty-lock="1" onClick={() => { void handleSaveQtyLock(); }}>
                              {opBusy ? '重算中…' : '保存改量 / 锁单状态'}
                            </button>
                          </div>
                        </div>
                      </details>

                      <details className="v3-wo-fold" data-wo-fold="overlap">
                        <summary>
                          <span><b>多工序重叠与同线并位</b><small>重叠 {editOverlapPct}% · 工位 {editStationSlot}</small></span>
                          <em>人工微调</em>
                        </summary>
                        <div className="v3-wo-fold-body">
                          {selectedJob.stage_segments && selectedJob.stage_segments.length > 0 && (
                            <div className="v3-stage-waterfall" data-drawer-stage-waterfall="1">
                              {selectedJob.stage_segments.map((seg) => (
                                <div key={`drw-st-${seg.step_no}`} className="v3-wf-row">
                                  <div className="v3-wf-meta">
                                    <span className={`v3-wf-dot is-${seg.tone}`} />
                                    <span className="v3-wf-name">{seg.step_no}. {seg.stage_name}</span>
                                    <strong className="v3-wf-hrs tnum">{seg.hours}h</strong>
                                  </div>
                                  <div className="v3-wf-track">
                                    <div className={`v3-wf-bar is-${seg.tone}`} style={{ left: `${seg.start_pct}%`, width: `${Math.max(12, Math.min(100 - seg.start_pct, seg.width_pct))}%` }} />
                                  </div>
                                </div>
                              ))}
                            </div>
                          )}
                          <div className="v3-wo-form">
                            <label>
                              <span>前道→后道重叠转批比例：{editOverlapPct}%</span>
                              <input type="range" min={0} max={80} step={5} data-wo-overlap-slider="1" value={editOverlapPct} onChange={(e) => setEditOverlapPct(Number(e.target.value))} />
                            </label>
                            <label>
                              <span>同线并发工位</span>
                              <select className="v3-select" value={editStationSlot} onChange={(e) => setEditStationSlot(Number(e.target.value))}>
                                <option value={1}>工位 1（主通道）</option>
                                <option value={2}>工位 2（并行通道）</option>
                                <option value={3}>工位 3（并行通道）</option>
                              </select>
                            </label>
                          </div>
                          <label className="v3-wo-field-col">
                            <span>人工经验备注</span>
                            <input type="text" className="text-input" placeholder="如：2号封口机刚调好，前道熬完第一锅即并行包装" value={editManualNote} onChange={(e) => setEditManualNote(e.target.value)} />
                          </label>
                          <div className="v3-wo-edit-acts">
                            <button type="button" className="btn btn-sm btn-soft" disabled={opBusy} data-wo-save-overlap="1" onClick={() => { void handleSaveOverlapAndStation(); }}>保存重叠 / 工位</button>
                          </div>
                        </div>
                      </details>

                      <details className="v3-wo-fold" data-wo-fold="partial">
                        <summary>
                          <span><b>分批保发</b><small>首批 {partialFirstQty > 0 ? `${fmtNum(partialFirstQty, 0)} ${_uom}` : '—'} · 尾批 {partialBackDue || '—'}</small></span>
                          <em>生成尾单</em>
                        </summary>
                        <div className="v3-wo-fold-body">
                          <div className="v3-wo-form">
                            <label>
                              <span>首批保发{_uom}数（余量转尾批欠单）</span>
                              <input type="number" className="text-input tnum" min={50} max={Math.max(50, selectedJob.plan_qty - 50)} step={50} data-partial-first-qty="1" value={partialFirstQty} onChange={(e) => setPartialFirstQty(Number(e.target.value) || 0)} />
                            </label>
                            <label>
                              <span>尾批补发交期</span>
                              <select className="v3-select" value={partialBackDue} onChange={(e) => setPartialBackDue(e.target.value)}>
                                {flexDayOptions.map((d, idx) => <option key={d.date} value={d.date}>D{freezeDays + idx + 1} · {d.date}</option>)}
                              </select>
                            </label>
                          </div>
                          <label className="v3-wo-field-col">
                            <span>客户沟通备注</span>
                            <input type="text" className="text-input" placeholder="如：已与商超确认先发首批保货架不断货" value={partialReason} onChange={(e) => setPartialReason(e.target.value)} />
                          </label>
                          <div className="v3-wo-edit-acts">
                            <button type="button" className="btn btn-sm btn-soft" disabled={opBusy || partialFirstQty <= 0 || partialFirstQty >= selectedJob.plan_qty} data-partial-submit="1" onClick={() => { void handleApplyPartialDelivery(); }}>确认分批保发（生成 -BO 尾单）</button>
                          </div>
                        </div>
                      </details>

                      <details className="v3-wo-fold" data-wo-fold="move">
                        <summary>
                          <span><b>换线 / 改交期</b><small>当前 {selectedJob.line_name} · 交期 {selectedJob.due_date.slice(5)}</small></span>
                          <em>重排</em>
                        </summary>
                        <div className="v3-wo-fold-body">
                          <div className="v3-wo-form">
                            <label>
                              <span>目标产线</span>
                              <select className="v3-select" value={editLine} onChange={(e) => setEditLine(e.target.value)}>
                                {(() => {
                                  const curLineObj = lines.find((x) => x.line_code === selectedJob.line_code);
                                  const curCat = (curLineObj as { category?: string } | undefined)?.category || '';
                                  const ratesMap = effectiveData?.sku_line_rates ?? {};
                                  const scored = allLineCodes.map((lc) => {
                                    const lObj = lines.find((x) => x.line_code === lc);
                                    const rateEntry = ratesMap[`${selectedJob.sku_id}@${lc}`];
                                    const sameCat = Boolean(curCat && (lObj as { category?: string } | undefined)?.category === curCat);
                                    const compat = lc === selectedJob.line_code || Boolean(rateEntry) || sameCat;
                                    return { lc, lName: lObj?.line_name || lc, compat, rate: rateEntry?.net_rate };
                                  });
                                  scored.sort((a, b) => Number(b.compat) - Number(a.compat) || a.lc.localeCompare(b.lc));
                                  return scored.map((opt) => (
                                    <option key={opt.lc} value={opt.lc}>
                                      {opt.lName} ({opt.lc}) {opt.compat ? (opt.rate ? `· ✓ 兼容 ${fmtNum(opt.rate, 1)}${_rateUom}` : '· ✓ 工艺兼容') : '· ⚠ 跨品类需评估'}
                                    </option>
                                  ));
                                })()}
                              </select>
                            </label>
                            <label>
                              <span>目标交期（D{freezeDays + 1}–D{horizonDays}）</span>
                              <select className="v3-select" value={editDueDate} onChange={(e) => setEditDueDate(e.target.value)}>
                                {!flexDayOptions.some((d) => d.date === editDueDate) && <option value={editDueDate}>{editDueDate}（当前交期）</option>}
                                {flexDayOptions.map((d, idx) => <option key={d.date} value={d.date}>D{freezeDays + idx + 1} · {d.date}</option>)}
                              </select>
                            </label>
                          </div>
                          <div className="v3-wo-edit-acts">
                            <button type="button" className="btn btn-primary btn-sm" disabled={savingMove} onClick={() => { void handleSaveMove(); }}>{savingMove ? '保存重排中…' : '保存换线 / 移日'}</button>
                          </div>
                        </div>
                      </details>

                      <details className="v3-wo-fold" data-wo-fold="split">
                        <summary>
                          <span><b>拆单与取消</b><small>分批跨线生产或取消工单</small></span>
                          <em>风险操作</em>
                        </summary>
                        <div className="v3-wo-fold-body">
                          <div className="v3-wo-form">
                            <label>
                              <span>首批量（{_uom}，剩余自动拆为尾单）</span>
                              <input type="number" className="text-input tnum" min={50} max={Math.max(50, selectedJob.plan_qty - 50)} step={50} value={splitQty} data-split-qty-input="1" onChange={(e) => setSplitQty(Number(e.target.value) || 0)} />
                            </label>
                            <label>
                              <span>尾单分流产线</span>
                              <select className="v3-select" value={splitTargetLine} onChange={(e) => setSplitTargetLine(e.target.value)}>
                                {(() => {
                                  const curLineObj = lines.find((x) => x.line_code === selectedJob.line_code);
                                  const curCat = (curLineObj as { category?: string } | undefined)?.category || '';
                                  const ratesMap = effectiveData?.sku_line_rates ?? {};
                                  const scored = allLineCodes.map((lc) => {
                                    const lObj = lines.find((x) => x.line_code === lc);
                                    const rateEntry = ratesMap[`${selectedJob.sku_id}@${lc}`];
                                    const sameCat = Boolean(curCat && (lObj as { category?: string } | undefined)?.category === curCat);
                                    const compat = lc === selectedJob.line_code || Boolean(rateEntry) || sameCat;
                                    return { lc, lName: lObj?.line_name || lc, compat, rate: rateEntry?.net_rate };
                                  });
                                  scored.sort((a, b) => Number(b.compat) - Number(a.compat) || a.lc.localeCompare(b.lc));
                                  return scored.map((opt) => (
                                    <option key={opt.lc} value={opt.lc}>
                                      {opt.lName} ({opt.lc}) {opt.compat ? (opt.rate ? `· ✓ 兼容 ${fmtNum(opt.rate, 1)}${_rateUom}` : '· ✓ 工艺兼容') : '· ⚠ 跨品类需评估'}
                                    </option>
                                  ));
                                })()}
                              </select>
                            </label>
                            <label>
                              <span>尾单交期</span>
                              <select className="v3-select" value={splitTargetDue} onChange={(e) => setSplitTargetDue(e.target.value)}>
                                {!flexDayOptions.some((d) => d.date === splitTargetDue) && <option value={splitTargetDue}>{splitTargetDue}</option>}
                                {flexDayOptions.map((d, idx) => <option key={d.date} value={d.date}>D{freezeDays + idx + 1} · {d.date}</option>)}
                              </select>
                            </label>
                          </div>
                          <div className="v3-wo-edit-acts" style={{ justifyContent: 'space-between' }}>
                            <button type="button" className="btn btn-sm btn-soft" disabled={opBusy} data-wo-split-btn="1" onClick={() => { void handleSplitWo(); }}>✂ 确认拆单</button>
                            <button type="button" className="btn btn-sm btn-danger" disabled={opBusy} data-wo-cancel-btn="1" onClick={() => { void handleCancelWo(); }}>取消此工单</button>
                          </div>
                        </div>
                      </details>
                    </>
                  )}
                </div>
              )}
            </div>
          );
        })()}
      </SlideDrawer>

      {/* 工艺与日产能设置抽屉 */}
      <SlideDrawer
        open={capDrawerOpen}
        title="产线日产能基准设置"
        subtitle={`调整各产线标准日产能（${_uom}/天）后，实时重算工单耗时与甘特图条宽`}
        width={480}
        onClose={() => setCapDrawerOpen(false)}
      >
        <div className="v3-cap-list">
          {(effectiveData?.line_capacities ?? []).map((lc) => (
            <div key={lc.line_code} className="v3-cap-row" data-cap-line={lc.line_code}>
              <div>
                <strong>{lc.line_name}</strong>
                <small className="tnum">当前节拍 {fmtNum(lc.net_rate, 1)} {_rateUom} · {lc.hours_per_day}h/天 · {lc.workdays_per_wk}天/周</small>
              </div>
              <div className="v3-cap-ctrl">
                <input
                  type="number"
                  className="text-input tnum"
                  min={100}
                  max={20000}
                  step={50}
                  value={capDraft[lc.line_code] ?? String(Math.round(lc.daily_capacity_cases))}
                  onChange={(e) => setCapDraft((prev) => ({ ...prev, [lc.line_code]: e.target.value }))}
                />
                <span>{_uom}/天</span>
                <button
                  type="button"
                  className="btn btn-xs btn-primary"
                  disabled={savingCapLine === lc.line_code}
                  onClick={() => { void handleSaveLineCapacity(lc.line_code); }}
                >
                  {savingCapLine === lc.line_code ? '重算中…' : '保存重算'}
                </button>
              </div>
            </div>
          ))}
        </div>
      </SlideDrawer>

      {/* V6.1 设备停机/预警三态管控弹窗（严格区分 PM 计划检修 / BD 今日突发故障 / PdM 预测隐患预警） */}
      <ApsEquipmentDowntimeModal
        editingMaint={editingMaint}
        onClose={() => setEditingMaint(null)}
        maintDate={maintDate}
        setMaintDate={setMaintDate}
        maintHours={maintHours}
        setMaintHours={setMaintHours}
        savingMaint={savingMaint}
        bdStageBusy={bdStageBusy}
        bdStageEta={bdStageEta}
        setBdStageEta={setBdStageEta}
        bdStageNote={bdStageNote}
        setBdStageNote={setBdStageNote}
        extendDeltaH={extendDeltaH}
        setExtendDeltaH={setExtendDeltaH}
        degradeSpeedPct={degradeSpeedPct}
        setDegradeSpeedPct={setDegradeSpeedPct}
        onDeleteMaint={() => void handleDeleteMaint()}
        onSaveMaint={() => void handleSaveMaint()}
        onAdvanceBdStage={(dtId, st, eta, note) => void handleAdvanceBdStage(dtId, st, eta, note)}
        onDowntimeLifecycle={(act, extra) => void handleDowntimeLifecycle(act, extra)}
      />

      {/* 按产线 × 日期调节班次与加班弹窗（支持单日 + 批量多日排班 + 单线独立不停机/轮休策略） */}
      <DailyShiftModal
        open={Boolean(shiftModalTarget)}
        lineCode={shiftModalTarget?.lineCode || ''}
        lineName={shiftModalTarget?.lineName || ''}
        cell={shiftModalTarget?.cell || null}
        dayLabels={dayLabels}
        currentContinuousOps={Boolean(lines.find((l) => l.line_code === shiftModalTarget?.lineCode)?.continuous_ops)}
        currentRestWeekday={lines.find((l) => l.line_code === shiftModalTarget?.lineCode)?.rest_weekday ?? 6}
        currentParallelStations={lines.find((l) => l.line_code === shiftModalTarget?.lineCode)?.parallel_stations ?? 1}
        busy={opBusy}
        onClose={() => setShiftModalTarget(null)}
        onSubmit={(p) => { void handleSaveDailyShift(p); }}
        onSubmitBatch={(p) => { void handleSaveDailyShiftBatch(p); }}
        onSubmitLinePolicy={(p) => { void handleSaveLineCalendarPolicy(p); }}
      />

      {/* V5.0 同线并排添加多 SKU & 多工序并发弹窗 */}
      <ParallelAddSkuModal
        open={Boolean(parallelAddLine)}
        lineCode={parallelAddLine?.lineCode || ''}
        lineName={parallelAddLine?.lineName || ''}
        skus={effectiveData?.available_skus ?? []}
        dayLabels={dayLabels}
        freezeDays={freezeDays}
        dailyCapCases={
          effectiveData?.line_capacities?.find((c) => c.line_code === parallelAddLine?.lineCode)?.daily_capacity_cases ?? 900
        }
        dayUsedCasesByDate={Object.fromEntries(
          (dailyCalMatrix[parallelAddLine?.lineCode || ''] ?? []).map((c) => [c.plan_date, c.used_qty]),
        )}
        busy={opBusy}
        onClose={() => setParallelAddLine(null)}
        onSubmit={(p) => { void handleParallelAddSku(p); }}
      />

      {/* V5.0 安全库存蓄水池平衡弹窗（削峰填谷 + 人工拍板 + 自动淡日回补） */}
      <SafetyStockBalanceModal
        open={ssBalanceOpen}
        board={ssBalanceBoard}
        loading={ssBalanceLoading}
        busy={opBusy}
        onClose={() => setSsBalanceOpen(false)}
        onApply={(adj) => { void handleApplySsBalance(adj); }}
      />

      {/* SKU × 产线独立工艺节拍调整弹窗 */}
      <SkuRateModal
        open={Boolean(rateModalTarget)}
        skuId={rateModalTarget?.skuId || ''}
        skuName={rateModalTarget?.skuName || ''}
        lineCode={rateModalTarget?.lineCode || ''}
        lineName={rateModalTarget?.lineName || ''}
        currentRate={rateModalTarget?.currentRate || 60}
        busy={opBusy}
        onClose={() => setRateModalTarget(null)}
        onSubmit={(p) => { void handleSaveSkuRate(p); }}
      />

      {/* 新增 / 启用备用产线弹窗 */}
      <AddBackupLineModal
        open={addLineOpen}
        busy={opBusy}
        onClose={() => setAddLineOpen(false)}
        onSubmit={(p) => { void handleAddBackupLine(p); }}
      />

      {/* 新增突发故障 / 检修弹窗 */}
      <CreateDowntimeModal
        open={createDtOpen}
        lines={lines}
        dayLabels={dayLabels}
        busy={opBusy}
        onClose={() => setCreateDtOpen(false)}
        onSubmit={(p) => { void handleCreateDowntime(p); }}
      />

      {/* 新增工单 / 急单插队弹窗 */}
      <CreateWoModal
        open={createWoOpen}
        skus={effectiveData?.available_skus ?? []}
        lines={lines}
        dayLabels={dayLabels}
        freezeDays={freezeDays}
        busy={opBusy}
        onClose={() => setCreateWoOpen(false)}
        onSubmit={(p) => { void handleCreateManagedWo(p); }}
      />

      {/* 同 SKU 合单弹窗 */}
      <MergeWoModal
        open={mergeWoOpen}
        jobs={allJobs}
        freezeDays={freezeDays}
        busy={opBusy}
        onClose={() => setMergeWoOpen(false)}
        onSubmit={(p) => { void handleMergeWo(p); }}
      />

      {/* 产能不足缺货渠道优先分货弹窗 */}
      <ShortageAllocationModal
        open={shortageOpen}
        board={shortageBoard}
        loading={shortageLoading}
        busy={opBusy}
        onClose={() => setShortageOpen(false)}
        onSave={(p) => { void handleSaveShortageAlloc(p); }}
      />

      {/* 环节三：车间可执行「按日 × 产线 × SKU 生产计划指令单」& 仓库领料弹窗 */}
      <ApsDispatchModal
        open={dispatchOpen}
        onClose={() => setDispatchOpen(false)}
        dispatchTab={dispatchTab}
        setDispatchTab={setDispatchTab}
        dispatchData={dispatchData}
        dispatchLoading={dispatchLoading}
        dispatchDate={dispatchDate}
        setDispatchDate={setDispatchDate}
        dispatchLine={dispatchLine}
        setDispatchLine={setDispatchLine}
        lines={lines}
        uom={_uom}
        rateUom={_rateUom}
        opBusy={opBusy}
        onReloadSheet={(d, l) => loadDispatchSheet(d, l)}
        onExportCsv={handleExportDispatchCsv}
        onExportXlsx={handleExportDispatchXlsx}
        onLocateAbnormal={(moId, lineCode) => {
          setDispatchOpen(false);
          setSelectedMoId(moId);
          setHighlightMoId(moId);
          setExpandedLines((prev) => new Set([...prev, lineCode]));
        }}
        onEnableAlt={(materialId) => void handleEnableAltFromDispatch(materialId)}
      />

      {/* 「按当前最新实况重新生成排产」智能 3 档重排弹窗 */}
      {regenModalOpen && (
        <div className="modal-mask" onClick={() => setRegenModalOpen(false)}>
          <div className="modal-card v3-regen-modal" data-regenerate-modal="1" onClick={(e) => e.stopPropagation()}>
            <div className="modal-head">
              <div>
                <h3>🔄 按当前最新实况重新生成 14 天排产</h3>
                <small>同步最新需求、三仓库存、设备故障、班次加班与节拍配置；改乱了无需狂点撤销，一键清爽重算</small>
              </div>
              <button type="button" className="btn btn-xs" onClick={() => setRegenModalOpen(false)}>关闭</button>
            </div>
            <div className="modal-body">
              <div className="v3-regen-stats">
                {regenLoading ? (
                  <div className="sub-text">正在汇总最新工厂实况快照…</div>
                ) : regenPreview ? (
                  <>
                    <div className="v3-regen-stat"><span>冻结区保护</span><strong className="tnum">{regenPreview.frozen_count} 单</strong></div>
                    <div className="v3-regen-stat"><span>人工锁单/手拖</span><strong className="tnum">{regenPreview.pinned_manual_count} 单</strong></div>
                    <div className="v3-regen-stat"><span>故障/检修事件</span><strong className="tnum">{regenPreview.active_downtime_count} 项</strong></div>
                    <div className="v3-regen-stat"><span>缺料拦截</span><strong className="tnum is-risk-txt">{regenPreview.shortage_wo_count} 单</strong></div>
                    <div className="v3-regen-stat"><span>最新待产净需求</span><strong className="tnum">{fmtNum(regenPreview.pending_net_demand_cases, 0)} {_uom}</strong></div>
                    <div className="v3-regen-stat"><span>当前选线策略</span><strong>{regenPreview.line_selection_label}</strong></div>
                  </>
                ) : null}
              </div>

              <div className="v3-regen-opt-list">
                <label className={`v3-regen-opt ${regenMode === 'keep_locked' ? 'is-active' : ''}`} data-regen-mode="keep_locked">
                  <input type="radio" name="regenMode" checked={regenMode === 'keep_locked'} onChange={() => setRegenMode('keep_locked')} />
                  <div>
                    <div className="v3-regen-opt-head">
                      <strong>🛡️ 保留冻结区与人工锁单 · 按最新实况局部重排</strong>
                      <span className="pill pill-ok">推荐默认</span>
                    </div>
                    <small>不动前 {freezeDays} 天冻结区与手工勾选「锁单」的工单，同步最新 SKU 节拍、班次日历、故障与齐套后重排其余弹性单。</small>
                  </div>
                </label>

                <label className={`v3-regen-opt ${regenMode === 'clear_manual' ? 'is-active' : ''}`} data-regen-mode="clear_manual">
                  <input type="radio" name="regenMode" checked={regenMode === 'clear_manual'} onChange={() => setRegenMode('clear_manual')} />
                  <div>
                    <div className="v3-regen-opt-head">
                      <strong>🧹 清空全部人工拖拽 · 恢复系统最优初稿</strong>
                      <span className="pill pill-brand">告别狂点撤销</span>
                    </div>
                    <small>保留前 {freezeDays} 天冻结区，一键清除所有非冻结区手拖锚点与并排改动，用当前有效产能与节拍从头算出干净最优排程。</small>
                  </div>
                </label>

                <label className={`v3-regen-opt ${regenMode === 'sync_demand_full' ? 'is-active' : ''}`} data-regen-mode="sync_demand_full">
                  <input type="radio" name="regenMode" checked={regenMode === 'sync_demand_full'} onChange={() => setRegenMode('sync_demand_full')} />
                  <div>
                    <div className="v3-regen-opt-head">
                      <strong>🚀 同步最新需求与三仓库存 · 重建弹性工单并全线精排</strong>
                      <span className="pill pill-warn">全链路刷新</span>
                    </div>
                    <small>先按最新共识预测 + 客户实单 + 效期可用现货 + 安全库存重算净需求并补齐 D{freezeDays + 1}–D{horizonDays} 弹性工单，再全线精排并回传供需。</small>
                  </div>
                </label>
              </div>
            </div>
            <div className="modal-foot" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
              <span className="sub-text">所有重排均自动留存快照，随时支持一键回滚或 Ctrl+Z 撤销</span>
              <div style={{ display: 'flex', gap: 8 }}>
                <button
                  type="button"
                  className="btn btn-sm btn-primary"
                  data-regen-sandbox-btn="1"
                  disabled={recomputing}
                  onClick={() => void handleRecompute(regenMode, true)}
                >
                  {recomputing ? '沙箱生成中…' : '🧪 在沙箱生成并对比（推荐）'}
                </button>
                <button
                  type="button"
                  className="btn btn-sm btn-soft"
                  data-regen-direct-btn="1"
                  disabled={recomputing}
                  onClick={() => void handleRecompute(regenMode, false)}
                >
                  {recomputing ? '生成中…' : sandbox.active ? '应用到当前沙箱' : '⚡ 直接重排并生效'}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
      <SlideDrawer
        open={foodEconOpen}
        onClose={() => setFoodEconOpen(false)}
        title="峰谷电价节能账单与替代 BOM 测算"
        subtitle="针对烘焙/油炸/冷链等高能耗产线做谷电排程测算，并对缺料工单评估包材/原料替代成本与销售金额影响"
        width={680}
      >
        {foodEconLoading && !foodEconData ? (
          <div className="empty-state">正在测算峰谷电价与替代 BOM 成本…</div>
        ) : !foodEconData ? (
          <div className="empty-state">暂无测算数据，请稍后重试。</div>
        ) : (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
            <div className="card" data-tou-energy-card="1" style={{ padding: '12px 14px' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 8 }}>
                <strong>⚡ 峰谷电价排程节能账单（周度估算）</strong>
                <span className="pill pill-ok tnum">
                  预计周省电费 ¥{fmtNum(foodEconData.tou_energy?.estimated_weekly_saving_yuan ?? 0, 0)}
                </span>
              </div>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', fontSize: 12, marginBottom: 8 }}>
                <span className="pill pill-info tnum">
                  谷电 ¥{foodEconData.tou_energy?.tariff_yuan_per_kwh?.valley ?? 0.45}/kWh
                </span>
                <span className="pill pill-neutral tnum">
                  平电 ¥{foodEconData.tou_energy?.tariff_yuan_per_kwh?.flat ?? 0.85}/kWh
                </span>
                <span className="pill pill-warn tnum">
                  峰电 ¥{foodEconData.tou_energy?.tariff_yuan_per_kwh?.peak ?? 1.35}/kWh
                </span>
                <span className="sub-text tnum">
                  谷电避峰工单 {foodEconData.tou_energy?.valley_shifted_jobs ?? 0} 单 · 转移电量 {fmtNum(foodEconData.tou_energy?.valley_shifted_kwh ?? 0, 0)} kWh
                </span>
              </div>
              {foodEconData.tou_energy?.summary_note && (
                <div className="sub-text">{foodEconData.tou_energy.summary_note}</div>
              )}
            </div>

            <div className="card" data-alt-bom-table="1" style={{ padding: '12px 14px' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8, marginBottom: 8 }}>
                <div>
                  <strong>📦 缺料工单替代 BOM / 包材替换测算</strong>
                  <span className="sub-text tnum" style={{ marginLeft: 8 }}>
                    可解锁 {foodEconData.alt_bom?.unlockable_count ?? 0} 单 · 预计增加成本 ¥{fmtNum(foodEconData.alt_bom?.total_extra_cost_yuan ?? 0, 0)}
                  </span>
                </div>
                <button
                  type="button"
                  className="btn btn-xs btn-soft"
                  data-export-alt-bom-csv="1"
                  onClick={handleExportAltBomCsv}
                >
                  导出采购审批单 (CSV)
                </button>
              </div>
              {(foodEconData.alt_bom?.options?.length ?? 0) === 0 ? (
                <div className="sub-text">当前筛选工厂下暂无需要替代料解锁的缺料工单。</div>
              ) : (
                <table className="tbl v3-compact-tbl" style={{ width: '100%', tableLayout: 'fixed' }}>
                  <colgroup>
                    <col style={{ width: '19%' }} />
                    <col style={{ width: '27%' }} />
                    <col style={{ width: '13%' }} />
                    <col style={{ width: '13%' }} />
                    <col style={{ width: '28%' }} />
                  </colgroup>
                  <thead>
                    <tr>
                      <th>工单 / SKU</th>
                      <th>缺料 → 建议替代料</th>
                      <th className="num">额外成本</th>
                      <th className="num">单{_uom}增量成本</th>
                      <th>操作与说明</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(foodEconData.alt_bom?.options || []).map((op, idx) => {
                      const rowKey = `${op.mo_id}-${op.primary_material_id}`;
                      return (
                        <tr key={`${rowKey}-${idx}`}>
                          <td>
                            <strong>{op.mo_id}</strong>
                            <div className="v3-cell-sub">{op.sku_name}</div>
                          </td>
                          <td>
                            <span>{op.primary_material_name}</span>
                            <div className="v3-cell-sub" style={{ whiteSpace: 'normal', wordBreak: 'break-word' }}>→ {op.alt_material_name}</div>
                          </td>
                          <td className="num tnum">¥{fmtNum(op.total_cost_delta_yuan, 0)}</td>
                          <td className="num tnum">¥{fmtNum(op.unit_cost_delta_yuan ?? 0, 2)}/{_uom}</td>
                          <td>
                            <button
                              type="button"
                              className="btn btn-xs btn-primary"
                              data-apply-alt-bom={op.mo_id}
                              disabled={applyingAltKey === rowKey}
                              onClick={() => void handleApplyAltBomUnlock(op)}
                            >
                              {applyingAltKey === rowKey ? '解锁中…' : '采纳替代料解锁'}
                            </button>
                            {op.quality_note && <div className="v3-cell-sub" style={{ marginTop: 3, whiteSpace: 'normal', wordBreak: 'break-word', lineHeight: 1.35 }}>{op.quality_note}</div>}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}

              {(foodEconData.alt_bom?.applied_approvals?.length ?? 0) > 0 && (
                <div data-alt-bom-applied-list="1" style={{ marginTop: 12, paddingTop: 10, borderTop: '1px solid #e2e8f0' }}>
                  <div style={{ fontSize: 12, fontWeight: 600, color: '#15803d', marginBottom: 6 }}>
                    已批准替代料解锁留痕（持久化落库）
                  </div>
                  {(foodEconData.alt_bom?.applied_approvals || []).map((a, idx) => (
                    <div key={`${a.mo_id}-${idx}`} className="sub-text" style={{ marginBottom: 3 }}>
                      ✓ <strong>{a.mo_id}</strong>（{a.sku_name}）：{a.primary_material_name} → {a.alt_material_name}（+¥{fmtNum(a.extra_cost_yuan, 0)}） · {a.actor} · {a.applied_at}
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}
      </SlideDrawer>
      <ExecutablePlanModal open={execPlanOpen} onClose={() => setExecPlanOpen(false)} factory={factory} />
      <AltBomModal open={altBomOpen} onClose={() => setAltBomOpen(false)} />
      <ApsExecutionDrawer open={execLoopOpen} onClose={() => setExecLoopOpen(false)} />
      <ApsEnterpriseConstraintsPanel open={enterpriseConstraintsOpen} onClose={() => setEnterpriseConstraintsOpen(false)} factory={factory} onMutated={() => void loadOverview()} />
    </div>
  );
}
