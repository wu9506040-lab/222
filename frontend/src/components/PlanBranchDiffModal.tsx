import { useEffect, useState } from 'react';
import { apiPost } from '../api/client';
import { ModalShell } from './Phase9Panels';
import { useAppContext } from '../store/AppContext';

export interface PlanBranchOption {
  key?: string;
  label?: string;
  cost_yuan?: number;
  gap_covered_cases?: number;
}

export interface PlanBranchImpact {
  demand?: string;
  service?: string;
  inventory?: string;
  waste?: string;
  cost?: string;
  schedule?: string;
}

export interface PlanBranchDiffRecord {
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
  payload?: Record<string, unknown>;
  options: Array<PlanBranchOption | string>;
  chosen_option: string;
  impact: PlanBranchImpact;
  diff_summary?: Record<string, unknown>;
  snapshot_id?: string;
  merged_version_id?: string;
  auto_merge_paused?: boolean;
  notify_at?: string;
  auto_merge_at?: string;
  escalate_at?: string;
  created_at?: string;
}

const IMPACT_LABELS: ReadonlyArray<{ key: keyof PlanBranchImpact; label: string }> = [
  { key: 'demand', label: '需求影响' },
  { key: 'service', label: '交付 / 齐套' },
  { key: 'inventory', label: '库存水位' },
  { key: 'waste', label: '临期 / 报废' },
  { key: 'cost', label: '成本 / 加班' },
  { key: 'schedule', label: '排产 / 负荷' },
];

export default function PlanBranchDiffModal({
  open,
  branch,
  onClose,
  onBranchChange,
  onMerged,
  onRejected,
}: {
  open: boolean;
  branch: PlanBranchDiffRecord | null;
  onClose: () => void;
  onBranchChange?: (next: PlanBranchDiffRecord) => void;
  onMerged?: (next: PlanBranchDiffRecord) => void;
  onRejected?: (next: PlanBranchDiffRecord) => void;
}) {
  const { currentUser, pushToast, refreshAll } = useAppContext();
  const [active, setActive] = useState<PlanBranchDiffRecord | null>(branch);
  const [selectedOpt, setSelectedOpt] = useState('');
  const [rejectReason, setRejectReason] = useState('');
  const [forkOpen, setForkOpen] = useState(false);
  const [forkValue, setForkValue] = useState('');
  const [busy, setBusy] = useState(false);
  const [conflictMsg, setConflictMsg] = useState('');

  useEffect(() => {
    setActive(branch);
    setConflictMsg('');
    setForkOpen(false);
    setRejectReason('');
    if (branch) {
      const first = branch.options?.[0];
      setSelectedOpt(
        typeof first === 'string'
          ? first
          : String(first?.label || first?.key || ''),
      );
      const p = branch.payload || {};
      if (branch.kind === 'safety_stock_change') {
        setForkValue(String(p.safety_stock_qty ?? p.target_days ?? ''));
      } else if (branch.kind === 'forecast_adjust') {
        setForkValue(String(p.delta_pct ?? '0'));
      } else if (branch.kind === 'event_upsert') {
        setForkValue(String(p.uplift_override_pct ?? '0'));
      } else {
        setForkValue('');
      }
    }
  }, [branch, open]);

  if (!open || !active) return null;

  const elapsedMs = Number(active.diff_summary?.elapsed_ms ?? 0);
  const precision = String(active.diff_summary?.precision || 'fast');

  const handleMerge = async () => {
    setBusy(true);
    setConflictMsg('');
    try {
      const res = await apiPost<{ merged: boolean; branch: PlanBranchDiffRecord }>(
        `/plan-branches/${encodeURIComponent(active.branch_id)}/merge`,
        {
          expected_base_version_id: active.base_version_id,
          chosen_option: selectedOpt,
          actor: currentUser.display_name,
        },
      );
      pushToast('ok', `分支 ${active.branch_id} 已原子合并进主分支并发布新版本`);
      refreshAll();
      if (res.branch) {
        setActive(res.branch);
        onMerged?.(res.branch);
      }
      onClose();
    } catch (err) {
      const msg = err instanceof Error ? err.message : '合并分支失败';
      if (msg.includes('409') || msg.includes('主分支已更新')) {
        setConflictMsg(msg);
      }
      pushToast('err', msg);
    } finally {
      setBusy(false);
    }
  };

  const handleFork = async () => {
    const num = Number(forkValue);
    if (!Number.isFinite(num)) {
      pushToast('warn', '请输入有效的微调数值');
      return;
    }
    const patch: Record<string, unknown> = {};
    if (active.kind === 'safety_stock_change') {
      if (active.payload?.safety_stock_qty !== undefined || active.payload?.target_days === undefined) {
        patch.safety_stock_qty = Math.max(0, num);
      } else {
        patch.target_days = Math.max(0, num);
      }
    } else if (active.kind === 'forecast_adjust') {
      patch.delta_pct = num;
    } else if (active.kind === 'event_upsert') {
      patch.uplift_override_pct = num;
    } else {
      patch.manual_override_value = num;
    }

    setBusy(true);
    try {
      const res = await apiPost<{ parent_branch_id: string; branch: PlanBranchDiffRecord }>(
        `/plan-branches/${encodeURIComponent(active.branch_id)}/fork`,
        {
          patch_payload: patch,
          precision: 'fast',
          actor: currentUser.display_name,
        },
      );
      setActive(res.branch);
      onBranchChange?.(res.branch);
      setForkOpen(false);
      pushToast('ok', `已切出修订分支 ${res.branch.branch_id} 并完成下游重算（耗时 ${Number(res.branch.diff_summary?.elapsed_ms ?? 0)}ms）`);
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : 'Fork 重算失败');
    } finally {
      setBusy(false);
    }
  };

  const handleReject = async () => {
    setBusy(true);
    try {
      const res = await apiPost<{ branch: PlanBranchDiffRecord }>(
        `/plan-branches/${encodeURIComponent(active.branch_id)}/reject`,
        {
          reason: rejectReason.trim() || '人工复核驳回，维持线上主分支',
          actor: currentUser.display_name,
        },
      );
      pushToast('ok', `已驳回分支 ${active.branch_id}，线上主分支零变更`);
      if (res.branch) {
        setActive(res.branch);
        onRejected?.(res.branch);
      }
      onClose();
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '驳回分支失败');
    } finally {
      setBusy(false);
    }
  };

  return (
    <ModalShell
      open={open}
      onClose={onClose}
      width={680}
      title={active.title}
      subtitle={`分支 ${active.branch_id} · 父分支 ${active.parent_branch_id} · 基线 ${active.base_version_id || 'main'}`}
    >
      <div style={{ display: 'flex', flexDirection: 'column', gap: 12, fontSize: 12.5 }} data-testid="v15-branch-diff-modal">
        {/* 1. 触发信号与风险标签 */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', padding: '8px 10px', borderRadius: 8, background: '#f8fafc', border: '1px solid #e2e8f0' }}>
          <span className={`pill ${active.risk_level === 'high' ? 'pill-err' : 'pill-ok'}`}>
            {active.risk_level === 'high' ? '高风险 · 禁自动合并' : '低风险护栏内'}
          </span>
          <span className="pill pill-info">{precision === 'full' ? '全量精算' : '增量快算'} · {elapsedMs}ms</span>
          <span className="sub-text">责任角色：{active.owner_role}</span>
          <div style={{ width: '100%', fontSize: 12, color: '#334155', marginTop: 2 }}>
            触发信号：{active.trigger_reason}
          </div>
        </div>

        {conflictMsg && (
          <div role="alert" style={{ padding: '8px 10px', borderRadius: 8, background: '#fef2f2', border: '1px solid #fecaca', color: '#991b1b', fontSize: 12 }}>
            <strong>版本冲突 (409)：</strong>{conflictMsg}
          </div>
        )}

        {/* 2. 6 项影响账单 */}
        <div>
          <strong style={{ display: 'block', marginBottom: 6, color: '#0f172a' }}>6 项影响账单（合并前正式库零改动）</strong>
          <div style={{ display: 'grid', gridTemplateColumns: 'repeat(2, minmax(0, 1fr))', gap: 8 }}>
            {IMPACT_LABELS.map(({ key, label }) => (
              <div key={key} style={{ padding: '8px 10px', borderRadius: 8, border: '1px solid #e2e8f0', background: '#ffffff' }}>
                <div className="sub-text" style={{ fontSize: 11 }}>{label}</div>
                <div style={{ fontWeight: 600, color: '#0f172a', marginTop: 2 }}>{active.impact?.[key] || '无显著变化'}</div>
              </div>
            ))}
          </div>
        </div>

        {/* 3. 备选方案对比 */}
        {active.options && active.options.length > 0 && (
          <div>
            <strong style={{ display: 'block', marginBottom: 6, color: '#0f172a' }}>备选方案对比</strong>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
              {active.options.map((opt, idx) => {
                const label = typeof opt === 'string' ? opt : String(opt.label || opt.key || `方案 ${idx + 1}`);
                const checked = selectedOpt === label;
                return (
                  <label
                    key={`${label}-${idx}`}
                    style={{
                      display: 'flex',
                      alignItems: 'center',
                      gap: 8,
                      padding: '8px 10px',
                      borderRadius: 8,
                      border: checked ? '1px solid #2563eb' : '1px solid #e2e8f0',
                      background: checked ? '#eff6ff' : '#ffffff',
                      cursor: 'pointer',
                    }}
                  >
                    <input
                      type="radio"
                      name={`branch-opt-${active.branch_id}`}
                      checked={checked}
                      onChange={() => setSelectedOpt(label)}
                    />
                    <span style={{ flex: 1 }}>{label}</span>
                  </label>
                );
              })}
            </div>
          </div>
        )}

        {/* 4. 内联微调并 Fork 重算 */}
        {forkOpen && (
          <div style={{ padding: 10, borderRadius: 8, background: '#fffbeb', border: '1px solid #fcd34d', display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
            <span style={{ fontSize: 12, color: '#92400e', fontWeight: 600 }}>
              {active.kind === 'safety_stock_change'
                ? '微调目标安全库存（箱 / 天）：'
                : active.kind === 'forecast_adjust'
                  ? '微调需求变化幅度（%）：'
                  : '微调事件影响修正（%）：'}
            </span>
            <input
              type="number"
              className="text-input tnum"
              style={{ width: 120 }}
              value={forkValue}
              onChange={(e) => setForkValue(e.target.value)}
            />
            <button type="button" className="btn btn-sm btn-primary" disabled={busy} onClick={() => void handleFork()}>
              {busy ? '重算中…' : '重算子分支'}
            </button>
          </div>
        )}

        {/* 5. 驳回原因与操作按钮组 */}
        <input
          type="text"
          className="text-input"
          placeholder="可选：填写驳回或确认备注（自动记入审计与闭环复盘）"
          value={rejectReason}
          onChange={(e) => setRejectReason(e.target.value)}
        />
        <div style={{ display: 'flex', justifyContent: 'flex-end', gap: 8, flexWrap: 'wrap' }}>
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => void handleReject()}>
            ✕ 驳回并记录原因
          </button>
          <button type="button" className="btn btn-sm" disabled={busy} onClick={() => setForkOpen(!forkOpen)}>
            ✎ 修改参数并自动重算新分支
          </button>
          <button type="button" className="btn btn-sm btn-primary" disabled={busy || active.status !== 'awaiting_confirm'} onClick={() => void handleMerge()}>
            {busy ? '合并中…' : '✓ 确认合并进主分支'}
          </button>
        </div>
      </div>
    </ModalShell>
  );
}
