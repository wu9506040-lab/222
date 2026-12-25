import { useEffect, useState } from 'react';
import { apiGet, apiPost } from '../api/client';
import { useAppContext } from '../store/AppContext';
import { SlideDrawer } from './SlideDrawer';
import { useTrace } from './TraceContext';
import PlanBranchDiffModal, { type PlanBranchDiffRecord } from './PlanBranchDiffModal';

interface TraceInputItem {
  name: string;
  value: number | string;
  unit?: string;
  source?: string;
  trace_ref?: string;
}

interface TraceFactorItem {
  name: string;
  delta: number;
  type?: string;
  note?: string;
}

interface TraceConstraintItem {
  name: string;
  limit: number;
  used: number;
  unit?: string;
  binding: boolean;
}

interface TraceNodePayload {
  trace_ref: string;
  node_type: string;
  node_id: string;
  label: string;
  value: number;
  unit: string;
  source?: string;
  expires_at?: string;
  version_id: string;
  computed_at: string;
  formula: string;
  inputs: TraceInputItem[];
  factors: TraceFactorItem[];
  constraints: TraceConstraintItem[];
  steps: string[];
  revision?: {
    branch_id?: string;
    actor?: string;
    changed_at?: string;
    rule_id?: string;
  };
  sandbox_preset?: Record<string, unknown>;
}

const NODE_TYPE_LABELS: Record<string, string> = {
  revenue_8w: '8周预计销售金额',
  kitting_rate: '14天工单齐套率',
  otd_14d: '14天准时交付率 OTIF',
  demand_total: '集团周度共识汇总',
  demand_week: '周度共识需求',
  forecast_factor: '预测因子贡献',
  safety_stock: '模型安全库存',
  net_requirement: '净需求核算',
  kitting: '齐套真相校验',
  net_gap: '产销净缺口',
  capacity_bottleneck: '瓶颈产线负荷',
  wo_schedule: '工单排程约束',
};

export default function TraceDrawer() {
  const { activeRef, history, drillTrace, popTrace, closeTrace } = useTrace();
  const { factory, currentUser, pushToast } = useAppContext();
  const [node, setNode] = useState<TraceNodePayload | null>(null);
  const [loading, setLoading] = useState(false);
  const [errMsg, setErrMsg] = useState('');
  const [branchBusy, setBranchBusy] = useState(false);
  const [previewBranch, setPreviewBranch] = useState<PlanBranchDiffRecord | null>(null);

  useEffect(() => {
    if (!activeRef) {
      setNode(null);
      setErrMsg('');
      return;
    }
    let alive = true;
    setLoading(true);
    setErrMsg('');
    apiGet<TraceNodePayload>('/trace', { ref: activeRef, factory: factory || 'all' }, { retries: 0 })
      .then((res) => {
        if (alive) setNode(res);
      })
      .catch((err) => {
        if (alive) setErrMsg(err instanceof Error ? err.message : '加载公式链失败');
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [activeRef, factory]);

  const handleSandboxBranch = async () => {
    if (!node || branchBusy) return;
    setBranchBusy(true);
    try {
      const preset = node.sandbox_preset || {};
      const res = await apiPost<{ branch: PlanBranchDiffRecord }>('/plan-branches/compute', {
        kind: String(preset.kind || 'forecast_adjust'),
        title: `基于「${node.label}」试算新分支`,
        payload: { ...preset, source_trace_ref: node.trace_ref, base_value: node.value },
        precision: 'fast',
        owner_role: currentUser.role || '需求计划员',
        actor: currentUser.display_name,
      });
      if (res?.branch) {
        setPreviewBranch(res.branch);
      } else {
        pushToast('ok', '已创建快速试算分支，请在决策中心查看');
      }
    } catch (err) {
      pushToast('err', err instanceof Error ? err.message : '试算新分支失败');
    } finally {
      setBranchBusy(false);
    }
  };

  const maxFactorAbs = Math.max(
    1,
    ...(node?.factors || []).map((f) => Math.abs(Number(f.delta || 0))),
  );

  return (
    <>
      <SlideDrawer
        open={Boolean(activeRef)}
        onClose={closeTrace}
        title="白盒公式链（计算依据追踪）"
        subtitle={node ? `${NODE_TYPE_LABELS[node.node_type] || node.node_type} · ${node.trace_ref}` : activeRef || ''}
        width={480}
        headerExtra={
          node ? (
            <span className="pill pill-info" data-testid="trace-version-chip">
              {node.version_id || 'main'}
            </span>
          ) : undefined
        }
      >
        <div data-testid="v15-trace-drawer" style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
          {history.length > 1 && (
            <div style={{ display: 'flex', alignItems: 'center', gap: 6, flexWrap: 'wrap', fontSize: 12 }}>
              <button type="button" className="btn btn-sm" onClick={popTrace}>
                ← 返回上一级
              </button>
              <span style={{ color: 'var(--muted)' }}>
                钻取路径：{history.map((h) => h.split(':')[0]).join(' → ')}
              </span>
            </div>
          )}

          {loading && <div className="empty-state">正在计算确定性公式链…</div>}
          {!loading && errMsg && (
            <div className="card" style={{ padding: 14, color: '#b91c1c', borderColor: '#fecaca', background: '#fef2f2' }}>
              {errMsg}
            </div>
          )}

          {!loading && node && (
            <>
              <div className="card" style={{ padding: 14, background: '#f8fafc' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'baseline', gap: 8 }}>
                  <div style={{ fontSize: 13, fontWeight: 700, color: '#0f172a' }}>{node.label}</div>
                  {node.source && (
                    <span className={`pill ${node.source === 'manual' ? 'pill-warn' : 'pill-ok'}`}>
                      {node.source === 'manual' ? '手工覆盖' : '模型推导'}
                    </span>
                  )}
                </div>
                <div className="tnum" style={{ fontSize: 26, fontWeight: 800, color: '#1d4ed8', marginTop: 4 }}>
                  {Number.isFinite(node.value) ? node.value.toLocaleString() : '—'}{' '}
                  <span style={{ fontSize: 13, fontWeight: 500, color: '#475569' }}>{node.unit}</span>
                </div>
                <div
                  style={{
                    marginTop: 10,
                    padding: '8px 10px',
                    background: '#fff',
                    borderRadius: 6,
                    border: '1px solid #e2e8f0',
                    fontSize: 12,
                    color: '#334155',
                    lineHeight: 1.5,
                  }}
                >
                  <strong>计算公式：</strong>{node.formula}
                </div>
                {node.expires_at && (
                  <div style={{ fontSize: 11.5, color: '#b45309', marginTop: 6 }}>
                    手工覆盖有效期至：{node.expires_at}（到期自动回落模型值）
                  </div>
                )}
              </div>

              {node.inputs.length > 0 && (
                <div className="card" style={{ padding: 12 }}>
                  <div style={{ fontSize: 12.5, fontWeight: 700, marginBottom: 8 }}>输入来源明细</div>
                  <table className="data-table" style={{ fontSize: 12 }}>
                    <thead>
                      <tr>
                        <th>输入项</th>
                        <th style={{ textAlign: 'right' }}>数值</th>
                        <th>来源表 / 钻取</th>
                      </tr>
                    </thead>
                    <tbody>
                      {node.inputs.map((inp, idx) => (
                        <tr key={`${inp.name}-${idx}`}>
                          <td>{inp.name}</td>
                          <td className="tnum" style={{ textAlign: 'right', fontWeight: 600 }}>
                            {typeof inp.value === 'number' ? inp.value.toLocaleString() : inp.value}
                            {inp.unit ? ` ${inp.unit}` : ''}
                          </td>
                          <td>
                            {inp.trace_ref ? (
                              <button
                                type="button"
                                className="btn btn-sm"
                                style={{ padding: '2px 8px', fontSize: 11 }}
                                onClick={() => drillTrace(inp.trace_ref!)}
                              >
                                钻取上游 →
                              </button>
                            ) : (
                              <span style={{ color: 'var(--muted)', fontSize: 11 }}>{inp.source || '—'}</span>
                            )}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}

              {node.factors.length > 0 && (
                <div className="card" style={{ padding: 12 }}>
                  <div style={{ fontSize: 12.5, fontWeight: 700, marginBottom: 8 }}>因子与贡献拆解</div>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 7 }}>
                    {node.factors.map((f, idx) => {
                      const pct = Math.min(100, Math.round((Math.abs(f.delta) / maxFactorAbs) * 100));
                      const pos = f.delta >= 0;
                      return (
                        <div key={`${f.name}-${idx}`} style={{ fontSize: 12 }}>
                          <div style={{ display: 'flex', justifyContent: 'space-between', marginBottom: 2 }}>
                            <span>{f.name}</span>
                            <span className="tnum" style={{ fontWeight: 600, color: pos ? '#047857' : '#b91c1c' }}>
                              {pos ? '+' : ''}{f.delta.toLocaleString()} 箱
                            </span>
                          </div>
                          <div style={{ height: 6, background: '#f1f5f9', borderRadius: 4, overflow: 'hidden' }}>
                            <div
                              style={{
                                width: `${pct}%`,
                                height: '100%',
                                background: pos ? '#10b981' : '#ef4444',
                              }}
                            />
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              )}

              {node.constraints.length > 0 && (
                <div className="card" style={{ padding: 12 }}>
                  <div style={{ fontSize: 12.5, fontWeight: 700, marginBottom: 8 }}>命中约束校验</div>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                    {node.constraints.map((c, idx) => (
                      <div
                        key={`${c.name}-${idx}`}
                        style={{
                          display: 'flex',
                          alignItems: 'center',
                          justifyContent: 'space-between',
                          padding: '6px 10px',
                          borderRadius: 6,
                          fontSize: 12,
                          background: c.binding ? '#fef2f2' : '#f8fafc',
                          border: `1px solid ${c.binding ? '#fecaca' : '#e2e8f0'}`,
                        }}
                      >
                        <div>
                          <strong>{c.name}</strong>
                          <span style={{ color: 'var(--muted)', marginLeft: 8 }} className="tnum">
                            {c.used} / {c.limit} {c.unit || ''}
                          </span>
                        </div>
                        <span className={`pill ${c.binding ? 'pill-err' : 'pill-ok'}`}>
                          {c.binding ? '命中红线' : '安全'}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {node.steps.length > 0 && (
                <div className="card" style={{ padding: 12 }}>
                  <div style={{ fontSize: 12.5, fontWeight: 700, marginBottom: 6 }}>确定性推导步骤</div>
                  <ol style={{ margin: 0, paddingLeft: 18, fontSize: 12, color: '#334155', lineHeight: 1.7 }}>
                    {node.steps.map((s, idx) => (
                      <li key={idx}>{s}</li>
                    ))}
                  </ol>
                </div>
              )}

              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, paddingTop: 4 }}>
                <span style={{ fontSize: 11, color: 'var(--muted)' }}>
                  规则：{node.revision?.rule_id || '—'} · 责任：{node.revision?.actor || '—'}
                </span>
                <button
                  type="button"
                  className="btn btn-primary"
                  disabled={branchBusy}
                  onClick={() => void handleSandboxBranch()}
                >
                  {branchBusy ? '试算分支生成中…' : '以此输入试算新分支'}
                </button>
              </div>
            </>
          )}
        </div>
      </SlideDrawer>

      <PlanBranchDiffModal
        open={Boolean(previewBranch)}
        branch={previewBranch}
        onClose={() => setPreviewBranch(null)}
        onBranchChange={(next) => setPreviewBranch(next)}
        onMerged={() => {
          setPreviewBranch(null);
          pushToast('ok', '试算分支已合并入主计划');
        }}
      />
    </>
  );
}
