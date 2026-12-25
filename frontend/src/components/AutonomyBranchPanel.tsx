import { useCallback, useEffect, useState } from 'react';
import { apiGet, apiPost, apiPut } from '../api/client';
import PlanBranchDiffModal, { type PlanBranchDiffRecord } from './PlanBranchDiffModal';
import { SlideDrawer } from './SlideDrawer';
import { useAppContext } from '../store/AppContext';

interface BranchOption {
  key?: string;
  label?: string;
}

interface BranchImpact {
  demand?: string;
  service?: string;
  cost?: string;
  schedule?: string;
  inventory?: string;
  waste?: string;
}

interface PlanBranchItem {
  branch_id: string;
  parent_branch_id: string;
  base_version_id: string;
  kind: string;
  source: string;
  status: string;
  risk_level: string;
  owner_role: string;
  title: string;
  trigger_reason: string;
  options: Array<BranchOption | string>;
  chosen_option: string;
  impact: BranchImpact;
  snapshot_id: string;
  merged_version_id: string;
  auto_merge_paused: boolean;
  notify_at: string;
  notified_at: string;
  auto_merge_at: string;
  escalate_at: string;
  escalated_at: string;
  created_at: string;
  merged_at: string;
}

interface OutcomeItem {
  outcome_id: string;
  branch_id: string;
  decision_type: string;
  action: string;
  recommended_option: string;
  chosen_option: string;
  adopted_recommended: number;
  reason: string;
  rating: string;
  actor: string;
  created_at: string;
}

interface TrustSummary {
  autonomy_mode: string;
  trust_window_days: number;
  trust_min_samples: number;
  trust_adoption_threshold: number;
  sample_count: number;
  adopted_count: number;
  adoption_rate_pct: number;
  recommend_upgrade: boolean;
  upgrade_hint: string;
  auto_merges_today: number;
  max_auto_merges_per_day: number;
  recent_outcomes: OutcomeItem[];
}

interface AutonomyPolicyState {
  autonomy_mode: string;
  mode_label?: string;
  max_demand_total_delta_pct: number;
  max_aps_ot_cost_increase: number;
  auto_merge_delay_minutes: number;
  auto_merge_clock_mode: string;
  auto_merge_work_start: string;
  auto_merge_work_end: string;
  auto_merge_risk_ceiling: string;
  revert_window_hours: number;
  max_auto_merges_per_day: number;
  trust_window_days: number;
  trust_min_samples: number;
  trust_adoption_threshold: number;
}

interface AutoPlanScheduleState {
  is_enabled: boolean;
  cadence: string;
  run_weekday: number;
  run_time: string;
  interval_hours: number;
  factory: string;
  notify_mode: string;
  notify_time: string;
  quiet_hours_start: string;
  quiet_hours_end: string;
  remind_before_auto_merge_minutes: number;
  escalate_after_minutes: number;
  escalate_target_role: string;
  next_run_at: string;
  last_run_at: string;
}

const MODE_BADGE_MAP: Record<string, { label: string; tone: string }> = {
  strict: { label: '严格逐项确认', tone: 'pill-warn' },
  branch_confirm: { label: 'L1 · 分支确认（默认）', tone: 'pill-info' },
  timeout_auto_merge: { label: 'L1.5 · 超时自动合并', tone: 'pill-warn' },
  exception_auto: { label: 'L2 · 护栏自动合并', tone: 'pill-ok' },
  high_auto: { label: '高度自治模式', tone: 'pill-ok' },
};

const IMPACT_KEY_LABEL: Record<string, string> = {
  demand: '需求影响',
  service: '交付与齐套',
  inventory: '库存水位',
  waste: '临期与报废',
  cost: '成本与加班',
  schedule: '排产与负荷',
};

const CADENCE_LABEL: Record<string, string> = {
  daily: '每天',
  weekdays: '仅工作日',
  weekly: '每周',
  interval_hours: '按小时定间隔',
};

const OUTCOME_ACTION_LABEL: Record<string, string> = {
  merged: '已确认合并',
  auto_merged: '已自动合并',
  rejected: '已驳回',
  reverted: '已撤销',
  forked: '已修订派生',
};

function formatCountdown(isoTarget: string, nowMs: number): string {
  if (!isoTarget) return '';
  const norm = isoTarget.replace(' ', 'T');
  const targetMs = Date.parse(norm);
  if (Number.isNaN(targetMs)) return isoTarget.slice(11, 16);
  const diffSec = Math.max(0, Math.floor((targetMs - nowMs) / 1000));
  const hh = Math.floor(diffSec / 3600);
  const mm = Math.floor((diffSec % 3600) / 60);
  return `${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}`;
}

export default function AutonomyBranchPanel() {
  const { currentUser, factory, pushToast, refreshAll, refreshTick } = useAppContext();
  const [branches, setBranches] = useState<PlanBranchItem[]>([]);
  const [recentBranches, setRecentBranches] = useState<PlanBranchItem[]>([]);
  const [trust, setTrust] = useState<TrustSummary | null>(null);
  const [policy, setPolicy] = useState<AutonomyPolicyState | null>(null);
  const [schedule, setSchedule] = useState<AutoPlanScheduleState | null>(null);
  const [running, setRunning] = useState(false);
  const [busyId, setBusyId] = useState('');
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [savingSettings, setSavingSettings] = useState(false);
  const [diffBranch, setDiffBranch] = useState<PlanBranchDiffRecord | null>(null);
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [greenSweepBusy, setGreenSweepBusy] = useState(false);
  const [greenDigestOpen, setGreenDigestOpen] = useState(false);
  const [zoneSummary, setZoneSummary] = useState<{
    green: {
      today_count: number;
      recent_count: number;
      headline: string;
      items: Array<{ id: number; digest_date: string; action_type: string; summary: string; created_at: string }>;
    };
    yellow: { pending_count: number; auto_merge_eligible_count: number };
    red: {
      alert_count: number;
      bd_downtime_count: number;
      qms_hold_count: number;
      red_ddmrp_sku_count: number;
      items: Array<{ kind: string; label: string; detail: string }>;
    };
  } | null>(null);

  const loadData = useCallback(async () => {
    try {
      const roleFilter = currentUser.role === '管理层' ? 'all' : currentUser.role;
      const [pendingRes, allRes, trustRes, polRes, schedRes, zoneRes] = await Promise.all([
        apiGet<{ items: PlanBranchItem[] }>('/plan-branches', { status: 'awaiting_confirm', owner_role: roleFilter, limit: 20 }),
        apiGet<{ items: PlanBranchItem[] }>('/plan-branches', { status: 'all', limit: 12 }),
        apiGet<TrustSummary>('/autonomy/trust'),
        apiGet<AutonomyPolicyState>('/autonomy/policy'),
        apiGet<AutoPlanScheduleState>('/auto-plan/schedule'),
        apiGet<{
          green: {
            today_count: number;
            recent_count: number;
            headline: string;
            items: Array<{ id: number; digest_date: string; action_type: string; summary: string; created_at: string }>;
          };
          yellow: { pending_count: number; auto_merge_eligible_count: number };
          red: {
            alert_count: number;
            bd_downtime_count: number;
            qms_hold_count: number;
            red_ddmrp_sku_count: number;
            items: Array<{ kind: string; label: string; detail: string }>;
          };
        }>('/autonomy/zone-summary', { factory: factory || 'all' }),
      ]);
      setBranches(pendingRes.items || []);
      setRecentBranches((allRes.items || []).filter((b) => b.status === 'merged' || b.status === 'auto_merged').slice(0, 5));
      setTrust(trustRes);
      setPolicy(polRes);
      setSchedule(schedRes);
      setZoneSummary(zoneRes);
    } catch {
      // 非阻断式加载，避免影响下方异常表渲染
    }
  }, [currentUser.role, factory]);

  const handleGreenSweep = async () => {
    setGreenSweepBusy(true);
    try {
      const res = await apiPost<{ message: string; executed_count: number }>('/autonomy/run-green-sweep', {
        factory: factory || 'all',
        actor: currentUser.display_name,
      });
      pushToast('ok', res.message || '绿区自愈扫描已完成');
      await loadData();
      refreshAll();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '绿区扫描失败');
    } finally {
      setGreenSweepBusy(false);
    }
  };

  useEffect(() => {
    void loadData();
  }, [loadData, refreshTick]);

  useEffect(() => {
    const timer = window.setInterval(() => setNowMs(Date.now()), 30000);
    return () => window.clearInterval(timer);
  }, []);

  const handleRunFullChain = async () => {
    setRunning(true);
    try {
      const res = await apiPost<{ run_id: string; branch_id: string; status: string }>('/auto-plan/run', {
        factory: factory || 'all',
        trigger_source: '手动一键',
        actor: currentUser.display_name,
      });
      pushToast('ok', `${res.status}（分支 ${res.branch_id}）`);
      await loadData();
      refreshAll();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '全链路计算失败');
    } finally {
      setRunning(false);
    }
  };

  const handleMerge = async (br: PlanBranchItem) => {
    setBusyId(br.branch_id);
    try {
      await apiPost(`/plan-branches/${encodeURIComponent(br.branch_id)}/merge`, {
        expected_base_version_id: br.base_version_id,
        actor: currentUser.display_name,
      });
      pushToast('ok', `分支 ${br.branch_id} 已原子合并进主分支`);
      await loadData();
      refreshAll();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '合并分支失败');
    } finally {
      setBusyId('');
    }
  };

  const handleReject = async (br: PlanBranchItem) => {
    setBusyId(br.branch_id);
    try {
      await apiPost(`/plan-branches/${encodeURIComponent(br.branch_id)}/reject`, {
        reason: '人工复核驳回，维持线上主分支',
        actor: currentUser.display_name,
      });
      pushToast('ok', `已驳回分支 ${br.branch_id}`);
      await loadData();
      refreshAll();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '驳回失败');
    } finally {
      setBusyId('');
    }
  };

  const handlePauseToggle = async (br: PlanBranchItem) => {
    setBusyId(br.branch_id);
    try {
      const nextPaused = !br.auto_merge_paused;
      await apiPost(`/plan-branches/${encodeURIComponent(br.branch_id)}/pause-auto-merge`, {
        paused: nextPaused,
        actor: currentUser.display_name,
      });
      pushToast('ok', nextPaused ? `已暂停 ${br.branch_id} 的超时自动合并` : `已恢复 ${br.branch_id} 的超时自动合并倒计时`);
      await loadData();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '切换自动合并状态失败');
    } finally {
      setBusyId('');
    }
  };

  const handleRevert = async (br: PlanBranchItem) => {
    setBusyId(br.branch_id);
    try {
      await apiPost(`/plan-branches/${encodeURIComponent(br.branch_id)}/revert`, {
        reason: '一键撤销已合并分支',
        actor: currentUser.display_name,
      });
      pushToast('ok', `已撤销分支 ${br.branch_id} 并还原上一版本`);
      await loadData();
      refreshAll();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '撤销失败');
    } finally {
      setBusyId('');
    }
  };

  const handleRate = async (outcomeId: string, rating: string) => {
    try {
      await apiPost(`/autonomy/outcomes/${encodeURIComponent(outcomeId)}/rate`, {
        rating,
        actor: currentUser.display_name,
      });
      pushToast('ok', `已标记复盘结论：「${rating}」`);
      await loadData();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '打标失败');
    }
  };

  const handleSaveSettings = async () => {
    if (!policy || !schedule) return;
    setSavingSettings(true);
    try {
      await Promise.all([
        apiPut('/auto-plan/schedule', {
          is_enabled: schedule.is_enabled,
          cadence: schedule.cadence,
          run_time: schedule.run_time,
          notify_mode: schedule.notify_mode,
          notify_time: schedule.notify_time,
          quiet_hours_start: schedule.quiet_hours_start,
          quiet_hours_end: schedule.quiet_hours_end,
          remind_before_auto_merge_minutes: Number(schedule.remind_before_auto_merge_minutes),
          escalate_after_minutes: Number(schedule.escalate_after_minutes),
          escalate_target_role: schedule.escalate_target_role,
          actor: currentUser.display_name,
        }),
        apiPut('/autonomy/policy', {
          autonomy_mode: policy.autonomy_mode,
          max_demand_total_delta_pct: Number(policy.max_demand_total_delta_pct),
          max_aps_ot_cost_increase: Number(policy.max_aps_ot_cost_increase),
          auto_merge_delay_minutes: Number(policy.auto_merge_delay_minutes),
          auto_merge_clock_mode: policy.auto_merge_clock_mode,
          auto_merge_work_start: policy.auto_merge_work_start,
          auto_merge_work_end: policy.auto_merge_work_end,
          revert_window_hours: Number(policy.revert_window_hours),
          max_auto_merges_per_day: Number(policy.max_auto_merges_per_day),
          actor: currentUser.display_name,
        }),
      ]);
      pushToast('ok', '调度、通知与超时自动合并规则已保存生效并重算待审分支定时');
      setSettingsOpen(false);
      await loadData();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '保存设置失败');
    } finally {
      setSavingSettings(false);
    }
  };

  const modeBadge = MODE_BADGE_MAP[policy?.autonomy_mode || 'branch_confirm'] || { label: 'L1 · 分支确认', tone: 'pill-info' };

  return (
    <section className="card" style={{ padding: 14, marginBottom: 12 }} data-testid="v15-autonomy-panel">
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 10, flexWrap: 'wrap', marginBottom: 10 }}>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
          <strong style={{ fontSize: 14, color: '#0f172a' }}>今日自动方案分支（待确认 {branches.length}）</strong>
          <span className={`pill ${modeBadge.tone}`}>{modeBadge.label}</span>
          {schedule && (
            <span className="sub-text">
              定时 {schedule.is_enabled ? `${schedule.run_time}（${CADENCE_LABEL[schedule.cadence] || schedule.cadence}）` : '已关闭'} · 通知 {schedule.notify_mode === 'immediate' ? '立即' : schedule.notify_time}
            </span>
          )}
        </div>
        <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
          <button type="button" className="btn btn-sm" onClick={() => setSettingsOpen(true)} data-testid="v15-open-sched-settings">
            ⚙ 调度与通知设置
          </button>
          <button type="button" className="btn btn-sm btn-primary" disabled={running} onClick={() => void handleRunFullChain()}>
            {running ? '分支计算中…' : '▶ 立即跑全链分支'}
          </button>
        </div>
      </div>

      {/* v15.2 分级自治红/黄/绿三区运行态势（Management by Exception） */}
      {zoneSummary && (
        <div
          data-testid="v152-autonomy-zones"
          style={{
            display: 'grid',
            gridTemplateColumns: 'repeat(3, minmax(0, 1fr))',
            gap: 10,
            marginBottom: 12,
          }}
        >
          <div style={{ padding: '10px 12px', borderRadius: 8, background: '#ecfdf5', border: '1px solid #a7f3d0' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
              <strong style={{ fontSize: 12.5, color: '#065f46' }}>🟢 绿区 · 全自动静默执行</strong>
              <span className="pill pill-ok tnum">{zoneSummary.green.today_count} 笔</span>
            </div>
            <div style={{ fontSize: 11.5, color: '#047857', marginTop: 4 }}>{zoneSummary.green.headline}</div>
            <div style={{ display: 'flex', gap: 6, marginTop: 8, flexWrap: 'wrap' }}>
              <button
                type="button"
                className="btn btn-xs"
                style={{ borderColor: '#6ee7b7', color: '#065f46', background: '#fff' }}
                disabled={greenSweepBusy}
                onClick={() => void handleGreenSweep()}
              >
                {greenSweepBusy ? '扫描中…' : '⚡ 绿区自愈扫描'}
              </button>
              <button
                type="button"
                className="btn btn-xs"
                style={{ borderColor: '#a7f3d0', color: '#047857', background: 'transparent' }}
                onClick={() => setGreenDigestOpen((v) => !v)}
              >
                {greenDigestOpen ? '收起日报 ▲' : `静默日报 (${zoneSummary.green.recent_count}) ▼`}
              </button>
            </div>
          </div>

          <div style={{ padding: '10px 12px', borderRadius: 8, background: '#fffbeb', border: '1px solid #fde68a' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
              <strong style={{ fontSize: 12.5, color: '#92400e' }}>🟡 黄区 · 沙箱算账待拍板</strong>
              <span className="pill pill-warn tnum">{zoneSummary.yellow.pending_count} 个分支</span>
            </div>
            <div style={{ fontSize: 11.5, color: '#b45309', marginTop: 4 }}>
              越界护栏/需加班或动冻结区，已算清成本影响待人工批复（低风险可自动合并 {zoneSummary.yellow.auto_merge_eligible_count} 个）。
            </div>
          </div>

          <div style={{ padding: '10px 12px', borderRadius: 8, background: '#fef2f2', border: '1px solid #fecaca' }}>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
              <strong style={{ fontSize: 12.5, color: '#991b1b' }}>🔴 红区 · 突发事故强预警</strong>
              <span className="pill pill-err tnum">{zoneSummary.red.alert_count} 项</span>
            </div>
            <div style={{ fontSize: 11.5, color: '#b91c1c', marginTop: 4 }}>
              突发故障 {zoneSummary.red.bd_downtime_count} · QMS 隔离 {zoneSummary.red.qms_hold_count} · DDMRP 红区缺口 {zoneSummary.red.red_ddmrp_sku_count} SKU
            </div>
          </div>
        </div>
      )}
      {greenDigestOpen && zoneSummary && (
        <div
          style={{
            marginBottom: 10,
            padding: '8px 12px',
            borderRadius: 8,
            background: '#f8fafc',
            border: '1px solid #cbd5e1',
            fontSize: 12,
            display: 'flex',
            flexDirection: 'column',
            gap: 4,
          }}
        >
          <strong>近 7 天绿区全自动静默处理记录</strong>
          {zoneSummary.green.items.length === 0 ? (
            <span className="sub-text">暂无记录，点击「绿区自愈扫描」即可巡检低风险可吸收余量。</span>
          ) : (
            zoneSummary.green.items.slice(0, 8).map((it) => (
              <div key={it.id} style={{ color: '#334155' }}>
                <span className="tnum" style={{ color: '#64748b', marginRight: 6 }}>{it.digest_date}</span>
                {it.summary}
              </div>
            ))
          )}
        </div>
      )}

      {/* Block 1: 待确认分支白盒卡 */}
      {branches.length === 0 ? (
        <div className="sub-text" style={{ padding: '8px 10px', background: '#f8fafc', borderRadius: 8, border: '1px dashed #cbd5e1', marginBottom: 10 }}>
          当前无待合并方案分支。系统将在设定时间自动在草稿分支跑完 5 步全链，不影响线上主分支运行。
        </div>
      ) : (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginBottom: 10 }}>
          {branches.map((br) => {
            const impactEntries = Object.entries(br.impact || {}).filter(([, v]) => Boolean(v));
            const hasAutoTimer = br.risk_level === 'low' && Boolean(br.auto_merge_at);
            return (
              <div
                key={br.branch_id}
                style={{
                  border: br.risk_level === 'high' ? '1px solid #fecaca' : '1px solid #bfdbfe',
                  background: br.risk_level === 'high' ? '#fef2f2' : '#f8fafc',
                  borderRadius: 8,
                  padding: '10px 12px',
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'flex-start',
                  gap: 12,
                  flexWrap: 'wrap',
                }}
              >
                <div style={{ flex: 1, minWidth: 260 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap' }}>
                    <strong style={{ fontSize: 13 }}>{br.title}</strong>
                    <span className={`pill ${br.risk_level === 'high' ? 'pill-err' : 'pill-ok'}`}>
                      {br.risk_level === 'high' ? '高风险 · 禁自动合并' : '低风险护栏内'}
                    </span>
                    <span className="sub-text">{br.branch_id} · 责任角色：{br.owner_role}</span>
                    {hasAutoTimer && (
                      <span className="pill pill-warn tnum">
                        {br.auto_merge_paused ? '自动合并已暂停' : `距自动合并 ${formatCountdown(br.auto_merge_at, nowMs)}`}
                      </span>
                    )}
                  </div>
                  <div className="sub-text" style={{ marginTop: 4 }}>{br.trigger_reason}</div>
                  {impactEntries.length > 0 && (
                    <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginTop: 6 }}>
                      {impactEntries.map(([k, v]) => (
                        <span key={k} style={{ fontSize: 11, background: '#ffffff', border: '1px solid #e2e8f0', borderRadius: 4, padding: '2px 6px', color: '#334155' }}>
                          {IMPACT_KEY_LABEL[k] || k}：{String(v)}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                  {hasAutoTimer && (
                    <button
                      type="button"
                      className="btn btn-xs"
                      disabled={busyId === br.branch_id}
                      onClick={() => void handlePauseToggle(br)}
                    >
                      {br.auto_merge_paused ? '恢复倒计时' : '暂停自动合并'}
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn btn-xs"
                    disabled={busyId === br.branch_id}
                    onClick={() => setDiffBranch(br as PlanBranchDiffRecord)}
                  >
                    白盒对比 / 微调
                  </button>
                  <button
                    type="button"
                    className="btn btn-xs"
                    disabled={busyId === br.branch_id}
                    onClick={() => void handleReject(br)}
                  >
                    ✕ 驳回
                  </button>
                  <button
                    type="button"
                    className="btn btn-xs btn-primary"
                    disabled={busyId === br.branch_id}
                    onClick={() => void handleMerge(br)}
                  >
                    {busyId === br.branch_id ? '处理中…' : '✓ 确认合并'}
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Block 2 & 3: 信任度进度条 + 最近已合并可撤销 + 历史闭环复盘 */}
      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(280px, 1fr))', gap: 10 }}>
        <div style={{ background: '#f8fafc', border: '1px solid #e2e8f0', borderRadius: 8, padding: 10 }}>
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: 12, marginBottom: 4 }}>
            <strong>自治信任度（近 {trust?.trust_window_days ?? 14} 天直接采纳率）</strong>
            <span className="tnum" style={{ fontWeight: 700, color: '#0f172a' }}>
              {trust?.adoption_rate_pct ?? 0}%（{trust?.adopted_count ?? 0}/{trust?.sample_count ?? 0}）
            </span>
          </div>
          <div style={{ fontSize: 11, color: '#64748b', marginBottom: 6 }}>
            今日自动合并熔断计数：{trust?.auto_merges_today ?? 0} / {trust?.max_auto_merges_per_day ?? 3} 次
            {trust?.recommend_upgrade && (
              <span style={{ color: '#047857', marginLeft: 6, fontWeight: 600 }}>· 建议升级 L2 护栏自动合并</span>
            )}
          </div>
          {recentBranches.length > 0 && (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
              {recentBranches.slice(0, 3).map((rb) => (
                <div key={rb.branch_id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6, fontSize: 11.5 }}>
                  <span style={{ overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                    {rb.status === 'auto_merged' ? '[自动]' : '[确认]'} {rb.branch_id} · {rb.title}
                  </span>
                  <button
                    type="button"
                    className="btn btn-xs"
                    disabled={busyId === rb.branch_id}
                    onClick={() => void handleRevert(rb)}
                  >
                    ↺ 撤销
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>

        <div style={{ background: '#f8fafc', border: '1px solid #e2e8f0', borderRadius: 8, padding: 10 }}>
          <strong style={{ fontSize: 12, display: 'block', marginBottom: 6 }}>历史闭环复盘</strong>
          {(!trust?.recent_outcomes || trust.recent_outcomes.length === 0) ? (
            <div className="sub-text">暂无已执行分支回执。</div>
          ) : (
            <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
              {trust.recent_outcomes.slice(0, 3).map((oc) => (
                <div key={oc.outcome_id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6, fontSize: 11.5, flexWrap: 'wrap' }}>
                  <span>{oc.branch_id || oc.outcome_id} · {OUTCOME_ACTION_LABEL[oc.action] || oc.action}</span>
                  <div style={{ display: 'flex', gap: 4 }}>
                    {(['符合预期', '有偏差', '需纠偏'] as const).map((r) => (
                      <button
                        key={r}
                        type="button"
                        className={`btn btn-xs ${oc.rating === r ? 'btn-primary' : ''}`}
                        onClick={() => void handleRate(oc.outcome_id, r)}
                      >
                        {r}
                      </button>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* 可配置调度、通知与超时自动合并设置抽屉 */}
      <SlideDrawer
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
        title="自动调度、通知与超时合并设置"
        subtitle="所有运行时间、免打扰时段、宽限期与风控熔断均即时生效并重算待审分支"
        width={520}
      >
        {schedule && policy && (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 14, fontSize: 12.5 }}>
            <div className="card" style={{ padding: 12 }}>
              <strong style={{ display: 'block', marginBottom: 8 }}>① 自动运行时间配置</strong>
              <label style={{ display: 'flex', alignItems: 'center', gap: 8, marginBottom: 8 }}>
                <input
                  type="checkbox"
                  checked={schedule.is_enabled}
                  onChange={(e) => setSchedule({ ...schedule, is_enabled: e.target.checked })}
                />
                启用每日/周期全自动分支计算
              </label>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
                <label className="field-label">
                  运行频次
                  <select
                    className="v3-select"
                    value={schedule.cadence}
                    onChange={(e) => setSchedule({ ...schedule, cadence: e.target.value })}
                  >
                    <option value="daily">每天</option>
                    <option value="weekdays">仅工作日</option>
                    <option value="weekly">每周</option>
                    <option value="interval_hours">按小时定间隔</option>
                  </select>
                </label>
                <label className="field-label">
                  主运行时间
                  <input
                    className="text-input"
                    type="time"
                    value={schedule.run_time}
                    onChange={(e) => setSchedule({ ...schedule, run_time: e.target.value })}
                  />
                </label>
              </div>
              <div className="sub-text" style={{ marginTop: 6 }}>下次计划执行：{schedule.next_run_at || '保存后计算'}</div>
            </div>

            <div className="card" style={{ padding: 12 }}>
              <strong style={{ display: 'block', marginBottom: 8 }}>② 自动通知与免打扰催办</strong>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
                <label className="field-label">
                  通知模式
                  <select
                    className="v3-select"
                    value={schedule.notify_mode}
                    onChange={(e) => setSchedule({ ...schedule, notify_mode: e.target.value })}
                  >
                    <option value="scheduled_window">定时早报窗口</option>
                    <option value="immediate">算完立即推送</option>
                  </select>
                </label>
                <label className="field-label">
                  定时通知时刻
                  <input
                    className="text-input"
                    type="time"
                    value={schedule.notify_time}
                    onChange={(e) => setSchedule({ ...schedule, notify_time: e.target.value })}
                  />
                </label>
                <label className="field-label">
                  免打扰开始
                  <input
                    className="text-input"
                    type="time"
                    value={schedule.quiet_hours_start}
                    onChange={(e) => setSchedule({ ...schedule, quiet_hours_start: e.target.value })}
                  />
                </label>
                <label className="field-label">
                  免打扰结束
                  <input
                    className="text-input"
                    type="time"
                    value={schedule.quiet_hours_end}
                    onChange={(e) => setSchedule({ ...schedule, quiet_hours_end: e.target.value })}
                  />
                </label>
                <label className="field-label">
                  合并前二次提醒（分钟）
                  <input
                    className="text-input"
                    type="number"
                    min={5}
                    max={240}
                    value={schedule.remind_before_auto_merge_minutes}
                    onChange={(e) => setSchedule({ ...schedule, remind_before_auto_merge_minutes: Number(e.target.value) })}
                  />
                </label>
                <label className="field-label">
                  逾期升级催办（分钟）
                  <input
                    className="text-input"
                    type="number"
                    min={15}
                    max={2880}
                    value={schedule.escalate_after_minutes}
                    onChange={(e) => setSchedule({ ...schedule, escalate_after_minutes: Number(e.target.value) })}
                  />
                </label>
              </div>
            </div>

            <div className="card" style={{ padding: 12 }}>
              <strong style={{ display: 'block', marginBottom: 8 }}>③ 超时自动合并与风控熔断</strong>
              <label className="field-label" style={{ marginBottom: 8 }}>
                自治运行模式
                <select
                  className="v3-select"
                  value={policy.autonomy_mode}
                  onChange={(e) => setPolicy({ ...policy, autonomy_mode: e.target.value })}
                >
                  <option value="branch_confirm">L1 · 分支确认（默认推荐：不自动合并）</option>
                  <option value="timeout_auto_merge">L1.5 · 超时自动合并（仅低风险分支）</option>
                  <option value="exception_auto">L2 · 护栏内秒级自动合并（可撤销）</option>
                  <option value="strict">严格模式（逐项人工确认）</option>
                </select>
              </label>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 8 }}>
                <label className="field-label">
                  超时宽限期（分钟）
                  <input
                    className="text-input"
                    type="number"
                    min={0}
                    max={10080}
                    value={policy.auto_merge_delay_minutes}
                    onChange={(e) => setPolicy({ ...policy, auto_merge_delay_minutes: Number(e.target.value) })}
                  />
                </label>
                <label className="field-label">
                  倒计时口径
                  <select
                    className="v3-select"
                    value={policy.auto_merge_clock_mode}
                    onChange={(e) => setPolicy({ ...policy, auto_merge_clock_mode: e.target.value })}
                  >
                    <option value="work_hours_only">仅按工作时段计时（推荐）</option>
                    <option value="wall_clock">自然时间连续计时</option>
                  </select>
                </label>
                <label className="field-label">
                  工作时段开始
                  <input
                    className="text-input"
                    type="time"
                    value={policy.auto_merge_work_start}
                    onChange={(e) => setPolicy({ ...policy, auto_merge_work_start: e.target.value })}
                  />
                </label>
                <label className="field-label">
                  工作时段结束
                  <input
                    className="text-input"
                    type="time"
                    value={policy.auto_merge_work_end}
                    onChange={(e) => setPolicy({ ...policy, auto_merge_work_end: e.target.value })}
                  />
                </label>
                <label className="field-label">
                  单日自动合并熔断上限
                  <input
                    className="text-input"
                    type="number"
                    min={1}
                    max={50}
                    value={policy.max_auto_merges_per_day}
                    onChange={(e) => setPolicy({ ...policy, max_auto_merges_per_day: Number(e.target.value) })}
                  />
                </label>
                <label className="field-label">
                  自动合并撤销窗口（小时）
                  <input
                    className="text-input"
                    type="number"
                    min={1}
                    max={720}
                    value={policy.revert_window_hours}
                    onChange={(e) => setPolicy({ ...policy, revert_window_hours: Number(e.target.value) })}
                  />
                </label>
              </div>
              <div className="sub-text" style={{ marginTop: 6 }}>
                硬安全锁：高风险/冲突分支风险上限固定为 low_only，永不因无人处理而自动合并，只触发升级催办。
              </div>
            </div>

            <button type="button" className="btn btn-primary" disabled={savingSettings} onClick={() => void handleSaveSettings()}>
              {savingSettings ? '保存中…' : '保存全部设置并重算待审分支定时'}
            </button>
          </div>
        )}
      </SlideDrawer>

      <PlanBranchDiffModal
        open={Boolean(diffBranch)}
        branch={diffBranch}
        onClose={() => setDiffBranch(null)}
        onBranchChange={(next) => {
          setDiffBranch(next);
          void loadData();
        }}
        onMerged={() => {
          void loadData();
        }}
        onRejected={() => {
          void loadData();
        }}
      />
    </section>
  );
}
