import AltBomModal from '../components/AltBomModal';
import ApsExecutionDrawer from '../components/ApsExecutionDrawer';
import ApsEnterpriseConstraintsPanel from '../components/ApsEnterpriseConstraintsPanel';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ScheduleReadinessBanner } from '../components/common/ScheduleReadinessBanner';
import ExecutablePlanModal from '../components/ExecutablePlanModal';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { apiDelete, apiGet, apiPost, apiPut, fmtNum, isAbortError } from '../api/client';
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
import { useAppContext, useAsOfDate, useFactoryLabel, useUnitConfig, useTerminology } from '../store/AppContext';
import { downloadCsv } from '../utils/csv';
import {
  DEFAULT_HORIZON_DAYS,
  compareLineCode,
  formatLineDisplay,
  formatShiftClock,
  isJobInFreezeZone,
  isJobQmsHeld,
} from '../components/aps/apsHelpers';
import type {
  AiRecommendation,
  ApsOverviewV3,
  FoodEconData,
  ImpactNotice,
  LiveRippleResult,
  MesSyncResult,
  PeggingTraceData,
  PlacedBlock,
  RegeneratePreview,
  ScheduleProofPack,
} from '../components/aps/apsTypes';
import { ApsCapacitySettingsDrawer } from '../components/aps/ApsCapacitySettingsDrawer';
import { ApsCompactKpiRibbon } from '../components/aps/ApsCompactKpiRibbon';
import { ApsExceptionAiDrawer } from '../components/aps/ApsExceptionAiDrawer';
import { ApsFoodEconDrawer } from '../components/aps/ApsFoodEconDrawer';
import { ApsGanttShell } from '../components/aps/ApsGanttShell';
import { ApsGanttSwimlanes } from '../components/aps/ApsGanttSwimlanes';
import { ApsGanttTrackBlocks } from '../components/aps/ApsGanttTrackBlocks';
import { createStartPointerJobDrag } from '../components/aps/apsPointerDrag';
import { ApsHeaderToolbar } from '../components/aps/ApsHeaderToolbar'; import { ApsBatchActionBar } from '../components/aps/ApsBatchActionBar';
import { ApsKpiCards } from '../components/aps/ApsKpiCards';
import { ApsRegenerateModal } from '../components/aps/ApsRegenerateModal';
import { ApsWorkOrderDrawer } from '../components/aps/ApsWorkOrderDrawer';
import ActiveFeaturesStrip from '../components/ActiveFeaturesStrip';
import { ApsEquipmentDowntimeModal } from '../components/aps/ApsEquipmentDowntimeModal';
import { ApsDispatchModal } from '../components/aps/ApsDispatchModal';
import CtpEvaluatorModal from '../components/aps/CtpEvaluatorModal';

export default function ApsPage() {
  const { baseUom: _uom, rateUom: _rateUom } = useUnitConfig();
  const _t = useTerminology();
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const {
    meta, factory, refreshTick, refreshAll, currentUser, pushToast, setActiveEntity,
    simState, applySimApsOverride,
    sandbox, startSandbox, startEventSandbox, runSandboxOp, undoSandboxOp, setSandboxComposerOpen, platformCaps,
  } = useAppContext();
  const isFoodPack = (platformCaps?.active_pack_id || 'fmcg_food') === 'fmcg_food';
  const changeoverShort = _t('changeover_short_label', '换线/CIP');
  const asOfDate = useAsOfDate();
  const factoryLabel = useFactoryLabel();

  const [highlightMoId, setHighlightMoId] = useState<string>(''); const [highlightLineCode, setHighlightLineCode] = useState<string>(''); const [freezeDragNotice, setFreezeDragNotice] = useState<{ reason: string; actionPath: string; moId?: string } | null>(null); const [selectedMoIds, setSelectedMoIds] = useState<string[]>([]); const [redoStack, setRedoStack] = useState<Array<{ mo_id: string; line_code: string; start_date: string }>>([]);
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
  const [summaryExpanded, setSummaryExpanded] = useState<boolean>(false);
  const [groupByProcess, setGroupByProcess] = useState<boolean>(false);
  const [regenModalOpen, setRegenModalOpen] = useState<boolean>(false);
  const [regenPreview, setRegenPreview] = useState<RegeneratePreview | null>(null);
  const [regenLoading, setRegenLoading] = useState<boolean>(false);
  const [regenMode, setRegenMode] = useState<'keep_locked' | 'clear_manual' | 'sync_demand_full'>('keep_locked');
  const [optimizingSeq, setOptimizingSeq] = useState<boolean>(false);
  const [rippleMoIds, setRippleMoIds] = useState<Set<string>>(() => new Set());
  const [smartBatchBusy, setSmartBatchBusy] = useState<boolean>(false);
  const [smartBatchOpen, setSmartBatchOpen] = useState<boolean>(false);
  const [ctpOpen, setCtpOpen] = useState<boolean>(false);
  const [firmPlannedBusy, setFirmPlannedBusy] = useState<boolean>(false);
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
  const [recomputeReceipt, setRecomputeReceipt] = useState<ApsOverviewV3['regenerate_summary'] | null>(null); const [onlyRecomputeChanged, setOnlyRecomputeChanged] = useState<boolean>(false);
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
  const [foodEconData, setFoodEconData] = useState<FoodEconData | null>(null);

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
  const [loadError, setLoadError] = useState<string>('');

  const loadOverview = useCallback(() => {
    const ac = new AbortController();
    setLoading(true); setLoadError('');
    apiGet<ApsOverviewV3>('/aps/overview', {
      factory,
      horizon_days: horizonDaysState,
      start_date: ganttStart || undefined,
      end_date: ganttEnd || undefined,
    }, { signal: ac.signal })
      .then((res) => {
        if (!ac.signal.aborted) {
          setData(res);
          if (ganttStart || ganttEnd) {
            pushToast('ok', `已切换排程区间 ${res.start_date} ~ ${res.end_date || res.day_labels?.[res.day_labels.length - 1]?.date || ''}（${res.horizon_days} 天窗口）`);
          }
        }
      })
      .catch((e: unknown) => {
        if (!ac.signal.aborted && !isAbortError(e)) { const m = e instanceof Error ? e.message : '未知错误'; setLoadError(m); pushToast('err', `智能排产加载失败：${m}`); }
      })
      .finally(() => {
        if (!ac.signal.aborted) setLoading(false);
      });
    return () => { ac.abort(); };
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
  const draggedJobObj = useMemo(
    () => (draggingMoId ? allJobs.find((j) => j.mo_id === draggingMoId) ?? null : null),
    [draggingMoId, allJobs],
  );
  const dragCompatRates = useMemo(() => {
    const m = new Map<string, number>();
    if (!draggedJobObj) return m;
    const rawRates = effectiveData?.sku_line_rates ?? {};
    const prefix = `${draggedJobObj.sku_id}@`;
    Object.entries(rawRates).forEach(([k, v]) => {
      if (k.startsWith(prefix) && v && Number(v.net_rate || 0) > 0) {
        m.set(String(v.line_code), Number(v.net_rate));
      }
    });
    return m;
  }, [draggedJobObj, effectiveData]);
  const linesOrderedForGantt = useMemo(() => {
    if (!groupByProcess) return displayedLines;
    return [...displayedLines].sort((a, b) => {
      const fa = String(a.primary_process_name || a.category || a.line_name || '综合');
      const fb = String(b.primary_process_name || b.category || b.line_name || '综合');
      if (fa !== fb) return fa.localeCompare(fb, 'zh-CN');
      return compareLineCode(a.line_code, b.line_code);
    });
  }, [displayedLines, groupByProcess]);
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
  }, [plan, isLegacySimMode, activeSim, shiftHoursPerDay, effectiveData?.start_date, asOfDate, horizonDays]);

  const dailyCalMatrix = effectiveData?.daily_calendar_matrix ?? {};
  const skuRowsByLine = effectiveData?.sku_rows_by_line ?? {};
  const skuLineRates = effectiveData?.sku_line_rates ?? {};
  const liveUndoStack = effectiveData?.undo_stack ?? [];
  const sandboxOpsCount = sandbox.data?.ops_count ?? sandbox.data?.ops?.length ?? 0;
  const canUndo = sandbox.active ? sandboxOpsCount > 0 : liveUndoStack.length > 0;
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
    const chgSet = onlyRecomputeChanged && recomputeReceipt?.moved_mo_ids?.length ? new Set(recomputeReceipt.moved_mo_ids) : null;
    return allJobs.filter((j) => {
      if (chgSet && !chgSet.has(j.mo_id)) return false;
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
  }, [allJobs, lineFocusFilter, onlyAbnormal, search, onlyRecomputeChanged, recomputeReceipt]);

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
              material_id: b.material_id, material_name: b.material_name, unit: b.unit || 'kg',
              required_qty: Number((b.need_with_loss ?? b.standard_need ?? 0).toFixed(1)),
              on_hand: Number((b.on_hand ?? 0).toFixed(1)),
              stage_name: b.unit === 'kg' || b.unit === 'L' ? '前道配料' : '后道包装',
              has_exact_qty: true, raw_status: '',
            }))
          : (effectiveData.bom_eta_map?.[j.mo_id] || []).map((be) => ({
              material_id: be.material_id, material_name: be.material_name, unit: be.unit || '套',
              required_qty: 0, on_hand: 0, stage_name: '主辅料齐套',
              has_exact_qty: false, raw_status: be.status || '待核查',
            }));
        bomList.forEach((b) => {
          seenMats.add(b.material_id);
          let status = b.raw_status || '待核查';
          if (b.has_exact_qty) {
            if (!(b.material_id in remainingOh)) remainingOh[b.material_id] = Math.max(0, b.on_hand);
            const remBefore = remainingOh[b.material_id];
            if (remBefore + 1e-6 >= b.required_qty) {
              remainingOh[b.material_id] = Number(Math.max(0, remBefore - b.required_qty).toFixed(1));
              status = '库存充足';
            } else {
              const gap = Number(Math.max(0, b.required_qty - remBefore).toFixed(1));
              remainingOh[b.material_id] = 0;
              status = `缺料(缺口 ${gap}${b.unit})`;
            }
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
  async function handleUndo(confirmFormal = false) {
    if (!canUndo || opBusy) return;
    if (confirmFormal && !sandbox.active && !window.confirm(`确认撤销主线计划上一步操作「${lastUndoLabel || '最近快照'}」？\n（仅撤销最近一次已生效改动，不会误回滚被拦截的操作）`)) return;
    setOpBusy(true);
    try {
      if (sandbox.active) { await undoSandboxOp(); return; }
      const res = await apiPost<{ undone_snapshot_id: string; detail: string; overview: ApsOverviewV3 }>('/aps/undo', { factory, actor: currentUser.display_name });
      setData(res.overview); setImpactNotice(null); setRecomputeReceipt(null); setOnlyRecomputeChanged(false); refreshAll();
      pushToast('ok', `已撤销上一步操作：${res.detail}`);
    } catch (e: unknown) {
      pushToast('err', `撤销失败：${e instanceof Error ? e.message : '未知错误'}`);
    } finally { setOpBusy(false); }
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
          pushToast('ok', `沙箱态已精确排入 ${moId} → ${targetLineCode}（${targetDate} ${formatShiftClock(targetStartHour)}），按节拍 ${realRate} ${_rateUom} 重算工时 ${oldH}h → ${newH}h`, { label: '撤销', onClick: () => void handleUndoRef.current() });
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
        pushToast('warn', `⚠ 已移至 ${res.to_line}（${res.target_start_date} ${formatShiftClock(targetStartHour)}），存在约束预警：${res.conflict_warnings[0]}`, { label: '撤销', onClick: () => void handleUndoRef.current(false) });
      } else {
        pushToast('ok', `已精确排入 ${moId} → ${res.to_line}（${res.target_start_date} ${formatShiftClock(targetStartHour)}），按节拍 ${res.new_rate} ${_rateUom} 重算工时 ${res.old_hours}h → ${res.new_hours}h`, { label: '撤销', onClick: () => void handleUndoRef.current(false) });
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
        proof_pack?: ScheduleProofPack;
        overview: ApsOverviewV3;
      }>('/aps/work-orders/manage', { ...payload, factory, actor: currentUser.display_name });
      setData(res.overview);
      setCreateWoOpen(false);
      refreshAll();
      pushToast('ok', `已${payload.is_urgent_insert ? '急单插队' : '新增工单'} ${res.mo_id}（${res.sku_name} ${payload.qty} ${_uom}），影响 ${res.squeezed_orders.length} 笔工单`);
      if (res.proof_pack || res.squeezed_orders.length) {
        setImpactNotice({
          title: `${payload.is_urgent_insert ? '急单插队' : '新增工单'} ${res.mo_id}（波及 ${res.squeezed_orders.length} 笔现有工单）`,
          items: res.squeezed_orders.map((s) => ({
            mo_id: s.mo_id, sku_name: s.sku_name, line_code: s.line_code,
            detail: `${s.from_date} → ${s.to_date}${s.became_late ? '（转为延期风险）' : ''}`,
            became_late: s.became_late,
          })),
          proofPack: res.proof_pack,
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
      setLineFocusFilter(lineParam); setHighlightLineCode(lineParam);
      setExpandedLines((prev) => new Set([...prev, lineParam]));
      window.setTimeout(() => { document.querySelector<HTMLElement>(`[data-line="${lineParam}"]`)?.scrollIntoView({ behavior: 'smooth', block: 'center' }); }, 220);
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
        setSelectedMoId(target.mo_id); setHighlightMoId(target.mo_id);
        setExpandedLines((prev) => new Set([...prev, target.line_code]));
        setActiveEntity({ type: 'mo', id: target.mo_id, label: `${target.mo_id} (${target.sku_name})` });
        window.setTimeout(() => { const el = document.querySelector<HTMLElement>(`[data-mo-id="${target.mo_id}"]`); if (el) { el.scrollIntoView({ behavior: 'smooth', block: 'center', inline: 'center' }); el.classList.add('aps-mo-pulse'); } }, 180);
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

  const blockingRiskPool = useMemo(
    () => allJobs.filter(
      (j) => j.status === '缺料待排'
        || j.status === '排不下'
        || j.on_time === false,
    ),
    [allJobs],
  );
  const watchPool = useMemo(
    () => {
      const blockingIds = new Set(blockingRiskPool.map((x) => x.mo_id));
      return allJobs.filter(
        (j) => !blockingIds.has(j.mo_id)
          && (j.kitting_status === '部分齐套' || isJobQmsHeld(j)),
      );
    },
    [allJobs, blockingRiskPool],
  );
  const abnormalPool = useMemo(
    () => [...blockingRiskPool, ...watchPool],
    [blockingRiskPool, watchPool],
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
      const res = await apiPost<{ created_lot_id?: string; lot_qc_status?: string; remaining_hours?: number }>(`/aps/work-orders/${encodeURIComponent(moId)}/wip-progress`, {
        completed_qty: clamped,
        wip_status: status,
      });
      await loadOverview();
      const lotMsg = res?.created_lot_id ? ` · 自动入待放行批 ${res.created_lot_id}（剩 ${res.remaining_hours ?? 0}h）` : '';
      pushToast('ok', `⚡ 已更新 ${moId} 现场 WIP 报工：${clamped}/${planQty}（${Math.round((clamped / Math.max(1, planQty)) * 100)}%）${lotMsg}`);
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
    if ((window.event as MouseEvent | undefined)?.shiftKey || (window.event as MouseEvent | undefined)?.ctrlKey || (window.event as MouseEvent | undefined)?.metaKey) { setSelectedMoIds((prev) => prev.includes(job.mo_id) ? prev.filter((x) => x !== job.mo_id) : [...prev, job.mo_id]); return; } setSelectedMoId(job.mo_id); setActiveEntity({ type: 'mo', id: job.mo_id, label: `${job.mo_id} (${job.sku_name})` });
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
      const res = await apiPut<{ before_hours?: number; after_hours?: number; saved_hours?: number; after_end?: string; overview: ApsOverviewV3 }>(`/aps/work-orders/${selectedJob.mo_id}/overlap`, payload);
      setData(res.overview); refreshAll();
      const hTxt = res.before_hours != null && res.after_hours != null ? `（工时 ${res.before_hours}h → ${res.after_hours}h${res.saved_hours ? `，压缩 ${res.saved_hours}h` : ''}${res.after_end ? ` · 完工 ${res.after_end}` : ''}）` : '';
      pushToast('ok', `已应用 ${selectedJob.mo_id} 重叠 ${editOverlapPct}% · 工位${editStationSlot}${hTxt}`, { label: '撤销', onClick: () => void handleUndoRef.current(false) });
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
      await apiPost(`/sop/alternates/${encodeURIComponent(materialId)}/toggle`, {
        enabled: true,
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
      setRecomputeReceipt(rs ?? null); setOnlyRecomputeChanged(false);
      if (rs?.moved_mo_ids?.length) { setRippleMoIds(new Set(rs.moved_mo_ids)); window.setTimeout(() => setRippleMoIds(new Set()), 6000); }
      pushToast('ok', rs?.headline || (rs ? `已按最新实况重排（${rs.mode_label}）：准时交付率 ${rs.otd_before}% → ${rs.otd_after}%` : `14 天最优排程重算完成：准时交付率 ${updated.active_plan.otd_pct}%`));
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
    if (isJobInFreezeZone(selectedJob, freezeDays, freezeMode)) {
      pushToast('warn', `🔒 ${selectedJob.mo_id} 处于前 ${freezeDays} 天冻结区，禁止改线/改交期（请先点击顶部「主管授权临时解冻」）`);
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
      const res = await apiPost<{ from_due_date?: string; to_due_date?: string; updated_job?: ApsJob | null; kpi_summary?: { on_time_rate?: number }; overview?: ApsOverviewV3 }>(`/aps/work-orders/${selectedJob.mo_id}/move`, {
        new_line_code: editLine, new_due_date: editDueDate, factory, horizon_days: horizonDaysState, actor: currentUser.display_name,
      });
      if (res.overview) setData(res.overview);
      else setData(await apiGet<ApsOverviewV3>('/aps/overview', { factory, horizon_days: horizonDaysState }));
      refreshAll();
      const uj = res.updated_job; const stTxt = uj ? `（排程 ${uj.start_date || '待排'}→${uj.end_date || '—'} · ${uj.on_time ? '准时' : '延期预警'}）` : '';
      pushToast('ok', `已重排 ${selectedJob.mo_id} → ${editLine} · 交期 ${res.from_due_date || selectedJob.due_date} → ${editDueDate}${stTxt}`, { label: '撤销', onClick: () => void handleUndoRef.current(false) });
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

  const handleUndoRef = useRef(handleUndo); handleUndoRef.current = handleUndo;
  useEffect(() => { if (ganttFocusMode && sandbox.active) setSandboxComposerOpen(false); }, [ganttFocusMode, sandbox.active, setSandboxComposerOpen]);
  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      const tag = (e.target as HTMLElement | null)?.tagName || '';
      if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return;
      const mod = e.ctrlKey || e.metaKey;
      if (mod && e.key.toLowerCase() === 'z' && !e.shiftKey && canUndo && !opBusy) { e.preventDefault(); void handleUndoRef.current(true); }
      else if (mod && ((e.key.toLowerCase() === 'z' && e.shiftKey) || e.key.toLowerCase() === 'y') && redoStack.length > 0 && !opBusy) {
        e.preventDefault();
        const item = redoStack[redoStack.length - 1];
        setRedoStack((s) => s.slice(0, -1));
        void apiPost(`/aps/work-orders/${item.mo_id}/move`, { target_line_code: item.line_code, target_start_date: item.start_date }).then(() => { pushToast('ok', `已重做工单 ${item.mo_id}`); refreshAll(); });
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [canUndo, opBusy, redoStack]);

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

  if (loading && !effectiveData) {
    return <div className="empty-state"><div>正在求解 14 天有限产能双层车间甘特图…</div></div>;
  }
  if (!loading && !effectiveData && loadError) return <div className="empty-state" role="alert"><div>排程加载失败：{loadError}</div><button type="button" className="btn btn-primary" style={{ marginTop: 10 }} onClick={() => void loadOverview()}>重新加载</button></div>;

  const freezePct = (freezeDays / horizonDays) * 100;
  const overloadedDays = plan?.overloaded_days_count ?? 0;

  const startPointerJobDrag = createStartPointerJobDrag({
    freezeDays,
    freezeMode,
    allowFreezeGapInsert,
    canEditGantt,
    horizonDays,
    visibleJobs,
    maintBlocks,
    dayLabels,
    dragSnapStep,
    changeoverMode,
    pointerDragRef,
    rafMoveRef,
    draggingMoRef,
    dragGrabOffsetPxRef,
    dragJobDurationHRef,
    liveRippleRef,
    suppressClickMoRef,
    setDraggingMoId,
    setLiveRipple,
    pushToast,
    onFreezeBlocked: (info) => setFreezeDragNotice(info),
    handleDragMove,
  });

  function renderTrackBlocks(
    blocks: PlacedBlock[],
    lineCode: string,
    trackHeight: number,
    hpd = 12,
    totalAxisH = horizonDays * 12,
    _trackJobs: ApsJob[] = [],
    lineMaints: TimelineBlock[] = [],
  ) {
    return (
      <ApsGanttTrackBlocks
        blocks={blocks}
        lineCode={lineCode}
        trackHeight={trackHeight}
        hpd={hpd}
        totalAxisH={totalAxisH}
        lineMaints={lineMaints}
        horizonDays={horizonDays}
        dayLabels={dayLabels}
        freezeDays={freezeDays}
        freezePct={freezePct}
        freezeMode={freezeMode}
        allowFreezeGapInsert={allowFreezeGapInsert}
        liveRipple={liveRipple}
        draggingMoId={draggingMoId}
        isFoodPack={isFoodPack}
        woDiffByMo={woDiffByMo}
        simChangedIds={simChangedIds}
        selectedMoId={selectedMoId}
        setSelectedMoId={setSelectedMoId}
        highlightMoId={highlightMoId}
        rippleMoIds={rippleMoIds}
        recomputeChangedMoIds={recomputeReceipt?.moved_mo_ids?.length ? new Set(recomputeReceipt.moved_mo_ids) : undefined}
        networkLinkedMoIds={selectedMoId && effectiveData?.fjsp_network?.mo_network_map?.[selectedMoId] ? new Set(effectiveData.fjsp_network.mo_network_map[selectedMoId]) : undefined}
        canEditGantt={canEditGantt}
        uom={_uom}
        suppressClickMoRef={suppressClickMoRef}
        startPointerJobDrag={startPointerJobDrag}
        handleSelectJob={handleSelectJob}
        onEditMaint={(mb) => {
          if (!mb.id) return;
          setEditingMaint(mb);
          setMaintDate(mb.start_date || effectiveData?.start_date || '');
          setMaintHours(mb.impact_h || mb.hours || 4);
          setDegradeSpeedPct(mb.degraded_speed_pct && mb.degraded_speed_pct < 100 ? mb.degraded_speed_pct : 70);
          setExtendDeltaH(2);
          setBdStageEta(Number(mb.impact_h || mb.hours || 6));
          setBdStageNote('');
        }}
      />
    );
  }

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
      <ScheduleReadinessBanner factory={factory} />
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
      <ApsHeaderToolbar
        ganttFocusMode={ganttFocusMode}
        sandboxActive={sandbox.active}
        canEditGantt={canEditGantt}
        freezeBadgeText={freezeBadgeText}
        overloadedDays={overloadedDays}
        recomputing={recomputing}
        opBusy={opBusy}
        canUndo={canUndo}
        lastUndoLabel={lastUndoLabel}
        moreToolsOpen={moreToolsOpen}
        setMoreToolsOpen={setMoreToolsOpen}
        isPeakStress={String(effectiveData?.active_plan?.enterprise_constraints?.load_profile?.mode || 'normal') === 'peak_stress'}
        peakToggleBusy={peakToggleBusy}
        changeoverMode={changeoverMode}
        optimizingSeq={optimizingSeq}
        seqBtnLabel={seqBtnLabel}
        apsEditMode={apsEditMode}
        directEditMode={directEditMode}
        enableSsBorrowPool={enableSsBorrowPool}
        syncingMes={syncingMes}
        factory={factory}
        actorName={currentUser.display_name}
        uom={_uom}
        impactNotice={impactNotice}
        mesNotice={mesNotice}
        onStartSandbox={() => void startSandbox(false)}
        onOpenRegenerateModal={() => void openRegenerateModal()}
        onEnsureEditableAndRun={(label, fn) => void ensureEditableAndRun(label, fn)}
        onOpenCreateWo={() => setCreateWoOpen(true)}
        onOpenCtp={() => setCtpOpen(true)}
        onUndo={() => { void handleUndo(); }}
        onOpenExecPlan={() => setExecPlanOpen(true)}
        onReloadOverview={() => void loadOverview()}
        onOpenExecLoop={() => setExecLoopOpen(true)}
        onOpenAltBom={() => setAltBomOpen(true)}
        onConsolidateBatchesSuccess={(overview) => {
          setData(overview);
          refreshAll();
        }}
        onSetOpBusy={setOpBusy}
        onPushToast={pushToast}
        onTogglePeakStress={(enable) => void handleTogglePeakStress(enable)}
        onOpenEnterpriseConstraints={() => setEnterpriseConstraintsOpen(true)}
        onOptimizeSequence={() => void handleOptimizeSequence()}
        onToggleDirectEditMode={() => {
          const next = !directEditMode;
          setDirectEditMode(next);
          pushToast(
            next ? 'warn' : 'ok',
            next
              ? '已临时解锁正式版直接拖拽编辑（建议大幅调产仍优先使用「进入沙箱调产」，避免误操作）'
              : '已恢复正式排产只读防误触保护',
          );
        }}
        onOpenMergeWo={() => setMergeWoOpen(true)}
        onOpenAddLine={() => setAddLineOpen(true)}
        onOpenCreateDt={() => setCreateDtOpen(true)}
        onOpenSsBalance={() => {
          setSsBalanceOpen(true);
          loadSsBalanceBoard();
        }}
        onOpenShortage={() => {
          setShortageOpen(true);
          loadShortageBoard();
        }}
        onOpenCapDrawer={() => setCapDrawerOpen(true)}
        onOpenFoodEcon={() => {
          setFoodEconOpen(true);
          void loadFoodEconomics();
        }}
        onNavigateConfigRules={() => navigate('/config?tab=rules')}
        onOpenDispatch={() => {
          setDispatchOpen(true);
          loadDispatchSheet(dispatchDate, dispatchLine);
        }}
        onSyncMes={() => void handleSyncMes()}
        onDismissImpactNotice={() => setImpactNotice(null)}
        onDismissMesNotice={() => setMesNotice(null)}
        focusSummary={{ horizonDays, otdPct: plan?.otd_pct ?? 0, bottleneckCode: bottleneckLine?.line_code || '', bottleneckLoadPct: bottleneckLine?.load_pct ?? 0, setupCipHours: totalSetupAndCip, riskTotal, sandboxOpsCount, canUndoFormal: liveUndoStack.length > 0 }}
        onExitFocus={() => setGanttFocusMode(false)}
        recomputeReceipt={recomputeReceipt ?? null}
        onlyRecomputeChanged={onlyRecomputeChanged}
        onToggleOnlyRecomputeChanged={() => setOnlyRecomputeChanged((v) => !v)}
        onDismissRecomputeReceipt={() => { setRecomputeReceipt(null); setOnlyRecomputeChanged(false); }}
      />

      {!ganttFocusMode && !summaryExpanded && (
        <ApsCompactKpiRibbon
          mode="compact"
          horizonDays={horizonDays}
          plan={plan}
          bottleneckLine={bottleneckLine}
          totalSetupAndCip={totalSetupAndCip}
          riskTotal={riskTotal}
          smartBatchingSummary={effectiveData?.smart_batching_summary}
          autonomyZones={autonomyZones}
          smartBatchBusy={smartBatchBusy}
          smartBatchOpen={smartBatchOpen}
          uom={_uom}
          onToggleSmartBatchOpen={() => setSmartBatchOpen((v) => !v)}
          onApplySmartBatching={() => { void ensureEditableAndRun('智能拆批与同工艺拼单', () => void handleApplySmartBatching()); }}
          onExpandSummary={() => setSummaryExpanded(true)}
          onNavigateDecisions={() => navigate('/decisions')}
        />
      )}
      {!ganttFocusMode && summaryExpanded && (
      <>
      <div style={{ display: 'flex', justifyContent: 'flex-end', marginBottom: 4 }}>
        <button type="button" className="btn btn-xs" onClick={() => setSummaryExpanded(false)}>收起指标带 ▲</button>
      </div>
      <ActiveFeaturesStrip domain="aps_constraint" onUpdated={() => void loadOverview()} />
      <ApsCompactKpiRibbon
        mode="smart_batch_strip"
        horizonDays={horizonDays}
        plan={plan}
        bottleneckLine={bottleneckLine}
        totalSetupAndCip={totalSetupAndCip}
        riskTotal={riskTotal}
        smartBatchingSummary={effectiveData?.smart_batching_summary}
        autonomyZones={autonomyZones}
        smartBatchBusy={smartBatchBusy}
        smartBatchOpen={smartBatchOpen}
        uom={_uom}
        onToggleSmartBatchOpen={() => setSmartBatchOpen((v) => !v)}
        onApplySmartBatching={() => { void ensureEditableAndRun('智能拆批与同工艺拼单', () => void handleApplySmartBatching()); }}
        onExpandSummary={() => setSummaryExpanded(true)}
        onNavigateDecisions={() => navigate('/decisions')}
      />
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
      <ApsGanttShell
        horizonDays={horizonDays}
        horizonDaysState={horizonDaysState}
        setHorizonDaysState={setHorizonDaysState}
        freezeDays={freezeDays}
        freezePct={freezePct}
        groupByProcess={groupByProcess}
        setGroupByProcess={setGroupByProcess}
        draggingMoId={draggingMoId}
        liveRipple={liveRipple}
        draggedJobObj={draggedJobObj}
        dragCompatRates={dragCompatRates}
        ganttFocusMode={ganttFocusMode}
        setGanttFocusMode={setGanttFocusMode}
        allJobs={allJobs}
        firmPlannedBusy={firmPlannedBusy}
        setFirmPlannedBusy={setFirmPlannedBusy}
        opBusy={opBusy}
        factory={factory}
        currentUserDisplayName={currentUser?.display_name}
        uom={_uom}
        pushToast={pushToast}
        refreshAll={refreshAll}
        blockingRiskPoolCount={blockingRiskPool.length}
        watchPoolCount={watchPool.length}
        aiRecommendationsCount={(effectiveData?.ai_recommendations ?? []).length}
        setPoolOpen={setPoolOpen}
        setAiRecsOpen={setAiRecsOpen}
        onlyAbnormal={onlyAbnormal}
        setOnlyAbnormal={setOnlyAbnormal}
        lineFocusFilter={lineFocusFilter}
        setLineFocusFilter={setLineFocusFilter}
        search={search}
        setSearch={setSearch}
        ganttZoom={ganttZoom}
        setGanttZoom={setGanttZoom}
        applyQuickHorizon={applyQuickHorizon}
        dragSnapStep={dragSnapStep}
        setDragSnapStep={setDragSnapStep}
        shiftGanttStart={shiftGanttStart}
        ganttStart={ganttStart}
        setGanttStart={setGanttStart}
        ganttEnd={ganttEnd}
        setGanttEnd={setGanttEnd}
        effectiveData={effectiveData}
        handleDateRangeChange={handleDateRangeChange}
        dayLabels={dayLabels}
        expandedLinesSize={expandedLines.size}
        lines={lines}
        toggleExpandAll={toggleExpandAll}
        changeoverLabel={_t('changeover_label', 'CIP 清洗换型')}
        factoryLabel={factoryLabel}
        selectedMoId={selectedMoId}
        onSelectMo={(moId) => setSelectedMoId(moId)}
        canUndo={canUndo} undoCount={sandbox.active ? sandboxOpsCount : liveUndoStack.length} lastUndoLabel={lastUndoLabel} onUndo={() => { void handleUndo(false); }}
        freezeDragNotice={freezeDragNotice} onDismissFreezeDragNotice={() => setFreezeDragNotice(null)} onOpenFreezeConfig={() => navigate('/config?tab=rules')}
      >
          {/* 各产线双层泳道（父行：产线汇总 + 日产能条；子行：展开后的独立 SKU 行） */}
          <ApsGanttSwimlanes
            linesOrderedForGantt={linesOrderedForGantt}
            visibleJobs={visibleJobs}
            horizonDays={horizonDays}
            freezeDays={freezeDays}
            cleaningBlocks={cleaningBlocks}
            maintBlocks={maintBlocks}
            expandedLines={expandedLines}
            skuRowsByLine={skuRowsByLine}
            dailyCalMatrix={dailyCalMatrix}
            groupByProcess={groupByProcess}
            dragCompatRates={dragCompatRates}
            draggedJobObj={draggedJobObj}
            dayLabels={dayLabels}
            uom={_uom}
            rateUom={_rateUom}
            toggleExpandLine={toggleExpandLine}
            setShiftModalTarget={setShiftModalTarget}
            setParallelAddLine={setParallelAddLine}
            setRateModalTarget={setRateModalTarget}
            ensureEditableAndRun={ensureEditableAndRun}
            fjspNetwork={effectiveData?.fjsp_network} highlightLineCode={highlightLineCode}
            renderTrackBlocks={renderTrackBlocks}
          />

      </ApsGanttShell>

      <ApsExceptionAiDrawer
        poolOpen={poolOpen}
        onClosePool={() => setPoolOpen(false)}
        blockingRiskPool={blockingRiskPool}
        watchPool={watchPool}
        abnormalPool={abnormalPool}
        freezeDays={freezeDays}
        simChangedIds={simChangedIds}
        uom={_uom}
        onSelectJob={(job) => handleSelectJob(job)}
        onGoToMaterialSop={() => navigate('/sop?tab=material')}
        aiRecsOpen={aiRecsOpen}
        onCloseAiRecs={() => setAiRecsOpen(false)}
        aiRecommendations={effectiveData?.ai_recommendations ?? []}
        applyingRecId={applyingRecId}
        runningRecId={runningRecId}
        sandboxActive={sandbox.active}
        onApplyRecommendation={(rec) => { void handleApplyRecommendation(rec); }}
        onTriggerSim={(prompt, recId) => { void handleTriggerSim(prompt, recId); }}
      />

      <ApsWorkOrderDrawer
        selectedJob={selectedJob}
        onClose={() => setSelectedMoId(null)}
        freezeDays={freezeDays}
        horizonDays={horizonDays}
        simChangedIds={simChangedIds}
        bomEntries={selectedJob ? (effectiveData?.bom_eta_map?.[selectedJob.mo_id] ?? []) : []}
        trafficMeta={selectedJob ? effectiveData?.traffic_meta?.[selectedJob.mo_id] : undefined}
        materialAlternates={effectiveData?.material_alternates ?? []}
        lines={lines}
        skuLineRates={skuLineRates}
        flexDayOptions={flexDayOptions}
        uom={_uom}
        rateUom={_rateUom}
        isFoodPack={isFoodPack}
        changeoverShort={changeoverShort}
        canSupervisorUnfreeze={currentUser.role === '管理层' || currentUser.role === '排程主管'}
        wipInputQty={wipInputQty}
        setWipInputQty={setWipInputQty}
        wipBusy={wipBusy}
        onSaveDirectWip={(moId, qty, planQty) => { void handleSaveDirectWip(moId, qty, planQty); }}
        onDirectSplitWip={(moId) => { void handleDirectSplitWip(moId); }}
        peggingTrace={peggingTrace}
        peggingLoading={peggingLoading}
        selectedRescueId={selectedRescueId}
        rescueBusyId={rescueBusyId}
        onExecuteRescue={(opt) => { void handleExecuteRescueOption(opt); }}
        unfreezeOpen={unfreezeOpen}
        setUnfreezeOpen={setUnfreezeOpen}
        unfreezeReason={unfreezeReason}
        setUnfreezeReason={setUnfreezeReason}
        unfreezeBusy={unfreezeBusy}
        onSupervisorUnfreeze={(moId) => { void handleSupervisorUnfreeze(moId); }}
        onNavigateQms={() => navigate('/inventory?tab=qms')}
        woTab={woTab}
        setWoTab={setWoTab}
        intervening={intervening}
        expEta={expEta}
        setExpEta={setExpEta}
        donorMo={donorMo}
        setDonorMo={setDonorMo}
        altMatId={altMatId}
        setAltMatId={setAltMatId}
        overrideReason={overrideReason}
        setOverrideReason={setOverrideReason}
        onIntervene={(action) => { void handleIntervene(action); }}
        onOpenRateModal={(target) => setRateModalTarget(target)}
        opBusy={opBusy}
        savingMove={savingMove}
        editQty={editQty}
        setEditQty={setEditQty}
        editLocked={editLocked}
        setEditLocked={setEditLocked}
        onSaveQtyLock={() => { void handleSaveQtyLock(); }}
        editOverlapPct={editOverlapPct}
        setEditOverlapPct={setEditOverlapPct}
        editStationSlot={editStationSlot}
        setEditStationSlot={setEditStationSlot}
        editManualNote={editManualNote}
        setEditManualNote={setEditManualNote}
        onSaveOverlapAndStation={() => { void handleSaveOverlapAndStation(); }} canUndoOverlap={canUndo} onUndoOverlap={() => { void handleUndo(false); }}
        partialFirstQty={partialFirstQty}
        setPartialFirstQty={setPartialFirstQty}
        partialBackDue={partialBackDue}
        setPartialBackDue={setPartialBackDue}
        partialReason={partialReason}
        setPartialReason={setPartialReason}
        onApplyPartialDelivery={() => { void handleApplyPartialDelivery(); }}
        editLine={editLine}
        setEditLine={setEditLine}
        editDueDate={editDueDate}
        setEditDueDate={setEditDueDate}
        onSaveMove={() => { void handleSaveMove(); }}
        splitQty={splitQty}
        setSplitQty={setSplitQty}
        splitTargetLine={splitTargetLine}
        setSplitTargetLine={setSplitTargetLine}
        splitTargetDue={splitTargetDue}
        setSplitTargetDue={setSplitTargetDue}
        onSplitWo={() => { void handleSplitWo(); }}
        onCancelWo={() => { void handleCancelWo(); }}
      />

      <ApsCapacitySettingsDrawer
        open={capDrawerOpen}
        onClose={() => setCapDrawerOpen(false)}
        lineCapacities={effectiveData?.line_capacities ?? []}
        capDraft={capDraft}
        setCapDraft={setCapDraft}
        savingCapLine={savingCapLine}
        uom={_uom}
        rateUom={_rateUom}
        onSaveLineCapacity={(lineCode) => { void handleSaveLineCapacity(lineCode); }}
      />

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
        overtimeCostPerHour={data?.policy_targets?.overtime_cost_per_hour}
        nightShiftPremiumRatio={data?.policy_targets?.night_shift_premium_ratio}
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

      {/* 急单 CTP 穿透评估弹窗 */}
      <CtpEvaluatorModal open={ctpOpen} onClose={() => setCtpOpen(false)} skus={effectiveData?.available_skus ?? []} onCommitted={() => refreshAll()} onApplyToUrgent={() => setCreateWoOpen(true)} />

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

      <ApsRegenerateModal
        open={regenModalOpen}
        onClose={() => setRegenModalOpen(false)}
        regenLoading={regenLoading}
        regenPreview={regenPreview}
        regenMode={regenMode}
        onChangeMode={setRegenMode}
        freezeDays={freezeDays}
        horizonDays={horizonDays}
        uom={_uom}
        recomputing={recomputing}
        sandboxActive={sandbox.active}
        onRecompute={(mode, runInSandbox) => { void handleRecompute(mode, runInSandbox); }}
      />
      <ApsFoodEconDrawer
        open={foodEconOpen}
        onClose={() => setFoodEconOpen(false)}
        loading={foodEconLoading}
        data={foodEconData}
        uom={_uom}
        applyingAltKey={applyingAltKey}
        onExportCsv={handleExportAltBomCsv}
        onApplyAltBomUnlock={(op) => { void handleApplyAltBomUnlock(op); }}
      />
      <ExecutablePlanModal open={execPlanOpen} onClose={() => setExecPlanOpen(false)} factory={factory} />
      <AltBomModal open={altBomOpen} onClose={() => setAltBomOpen(false)} />
      <ApsExecutionDrawer open={execLoopOpen} onClose={() => setExecLoopOpen(false)} />
      <ApsEnterpriseConstraintsPanel open={enterpriseConstraintsOpen} onClose={() => setEnterpriseConstraintsOpen(false)} factory={factory} onMutated={() => void loadOverview()} />
      <ApsBatchActionBar selectedMoIds={selectedMoIds} onClear={() => setSelectedMoIds([])} onApplied={refreshAll} pushToast={pushToast} />
    </div>
  );
}
