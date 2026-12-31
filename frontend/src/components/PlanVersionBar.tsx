import { useCallback, useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { apiGet, apiPost } from '../api/client';
import { formatDateTimeCST } from '../utils/formatters';
import { useAppContext } from '../store/AppContext';

export interface PlanVersionItem {
  version_id: string;
  domain: 'demand' | 'mps' | 'aps';
  version_tag: string;
  status: string;
  is_active: boolean;
  created_by: string;
  created_at: string;
  notes: string;
  kpi_summary: Record<string, number>;
}

interface VersionDiffResult {
  domain: string;
  base: { version_id: string; version_tag: string; created_at: string; status: string };
  target: { version_id: string; version_tag: string; created_at: string; status: string };
  kpi_diffs: { key: string; label: string; unit: string; base_val: number; target_val: number; delta: number }[];
  detail_change_count: number;
  detail_changes: { item: string; change_type: string; before: string; after: string; delta: string }[];
}

const DOMAIN_LABEL: Record<'demand' | 'mps' | 'aps', string> = {
  demand: '需求预测',
  mps: '主生产计划 (MPS)',
  aps: '高级排程 (APS)',
};

export function PlanVersionBar({
  domain,
  onChanged,
}: {
  domain: 'demand' | 'mps' | 'aps';
  onChanged?: () => void;
}) {
  const [versions, setVersions] = useState<PlanVersionItem[]>([]);
  const { pushToast } = useAppContext();
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ tone: 'ok' | 'err'; text: string } | null>(null);
  const [newTag, setNewTag] = useState('');
  const [newNotes, setNewNotes] = useState('');
  const [freezeNew, setFreezeNew] = useState(true);
  const [baseId, setBaseId] = useState('');
  const [targetId, setTargetId] = useState('');
  const [diff, setDiff] = useState<VersionDiffResult | null>(null);

  const loadVersions = useCallback(async () => {
    try {
      const res = await apiGet<{ domain: string; versions: PlanVersionItem[] }>(`/versions?domain=${domain}`);
      const list = res.versions || [];
      setVersions(list);
      if (list.length >= 2) {
        setTargetId((prev) => prev || list[0].version_id);
        setBaseId((prev) => prev || list[1].version_id);
      } else if (list.length === 1) {
        setTargetId(list[0].version_id);
        setBaseId(list[0].version_id);
      }
    } catch {
      // silent
    }
  }, [domain]);

  useEffect(() => {
    void loadVersions();
  }, [loadVersions]);

  const activeVer = versions.find((v) => v.is_active) || versions[0];

  async function handlePublish() {
    setBusy(true);
    setMsg(null);
    try {
      const res = await apiPost<{ version: PlanVersionItem; versions: PlanVersionItem[] }>('/versions/publish', {
        domain,
        version_tag: newTag.trim() || undefined,
        freeze: freezeNew,
        notes: newNotes.trim(),
      });
      const list = res.versions || [];
      setVersions(list);
      setNewTag('');
      setNewNotes('');
      if (list.length >= 2) {
        setTargetId(list[0].version_id);
        setBaseId(list[1].version_id);
      }
      setMsg({ tone: 'ok', text: `已发布新版本 ${res.version.version_tag}（${res.version.status === 'frozen' ? '已冻结锁定' : '已生效'}）` });
      onChanged?.();
    } catch (e) {
      setMsg({ tone: 'err', text: `发布失败：${e instanceof Error ? e.message : String(e)}` });
    } finally {
      setBusy(false);
    }
  }

  async function handleDiff() {
    if (!baseId || !targetId) return;
    setBusy(true);
    setMsg(null);
    try {
      const res = await apiGet<VersionDiffResult>(
        `/versions/diff?base_id=${encodeURIComponent(baseId)}&target_id=${encodeURIComponent(targetId)}`,
      );
      setDiff(res);
    } catch (e) {
      setMsg({ tone: 'err', text: `对比失败：${e instanceof Error ? e.message : String(e)}` });
    } finally {
      setBusy(false);
    }
  }

  async function handleRollback(vid: string, tag: string) {
    setBusy(true);
    setMsg(null);
    try {
      const res = await apiPost<{ version_tag: string; restored_records: number; versions: PlanVersionItem[] }>(
        `/versions/${encodeURIComponent(vid)}/rollback`,
        {},
      );
      setVersions(res.versions || []);
      setDiff(null);
      setMsg({ tone: 'ok', text: `已回滚至 ${tag}（恢复 ${res.restored_records} 条计划记录，当前态已自动备份）` });
      pushToast('ok', `已回滚至版本 ${tag}，排程与 KPI 已恢复`);
      onChanged?.();
    } catch (e) {
      setMsg({ tone: 'err', text: `回滚失败：${e instanceof Error ? e.message : String(e)}` });
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <button
        type="button"
        className="btn btn-sm"
        data-testid={`v142-version-btn-${domain}`}
        onClick={() => {
          setOpen(true);
          void loadVersions();
        }}
        style={{
          background: '#f8fafc',
          borderColor: '#cbd5e1',
          color: '#1e293b',
          fontWeight: 600,
          display: 'inline-flex',
          alignItems: 'center',
          gap: 5,
        }}
        title="查看历史计划版本、发布/冻结新版本、两版差异对比与一键回滚"
      >
        <span>📦 版本管理</span>
        <span style={{ fontSize: 11, color: '#2563eb', fontWeight: 700 }}>
          {activeVer ? activeVer.version_tag.split(' ')[0] : 'v2026.12-W1'}
        </span>
      </button>

      {open && createPortal(
        <div className="modal-backdrop" style={{ zIndex: 1200 }} onClick={() => setOpen(false)}>
          <div
            className="modal-card"
            data-testid="v142-version-modal"
            style={{ width: 820, maxWidth: '94vw', maxHeight: '86vh', overflowY: 'auto', padding: 20 }}
            onClick={(e) => e.stopPropagation()}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
              <div>
                <h3 style={{ margin: 0, fontSize: 16 }}>📦 计划版本管理中心 · {DOMAIN_LABEL[domain]}</h3>
                <div style={{ fontSize: 12, color: '#64748b', marginTop: 2 }}>
                  支持正式版发布与冻结锁定、任意两版 KPI 与明细差异对比、以及一键回滚（回滚前自动备份当前态）
                </div>
              </div>
              <button type="button" className="btn btn-sm" onClick={() => setOpen(false)}>关闭</button>
            </div>

            {msg && (
              <div
                style={{
                  marginBottom: 12,
                  padding: '8px 12px',
                  borderRadius: 8,
                  fontSize: 12,
                  fontWeight: 600,
                  background: msg.tone === 'ok' ? '#ecfdf5' : '#fef2f2',
                  color: msg.tone === 'ok' ? '#047857' : '#b91c1c',
                  border: `1px solid ${msg.tone === 'ok' ? '#a7f3d0' : '#fecaca'}`,
                }}
              >
                {msg.text}
              </div>
            )}

            {/* 1. 发布 / 冻结新版本 */}
            <div style={{ padding: 12, borderRadius: 10, background: '#f8fafc', border: '1px solid #e2e8f0', marginBottom: 14 }}>
              <div style={{ fontSize: 13, fontWeight: 700, marginBottom: 8 }}>① 发布 / 冻结当前计划为新版本</div>
              <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap', alignItems: 'center' }}>
                <input
                  type="text"
                  value={newTag}
                  onChange={(e) => setNewTag(e.target.value)}
                  placeholder="版本号（留空自动生成如 v2026.12-R2）"
                  style={{ flex: '1 1 200px', padding: '6px 10px', borderRadius: 6, border: '1px solid #cbd5e1', fontSize: 12 }}
                />
                <input
                  type="text"
                  value={newNotes}
                  onChange={(e) => setNewNotes(e.target.value)}
                  placeholder="发布说明（如：完成华东缺货补产排程）"
                  style={{ flex: '1 1 220px', padding: '6px 10px', borderRadius: 6, border: '1px solid #cbd5e1', fontSize: 12 }}
                />
                <label style={{ display: 'inline-flex', alignItems: 'center', gap: 4, fontSize: 12, color: '#334155' }}>
                  <input type="checkbox" checked={freezeNew} onChange={(e) => setFreezeNew(e.target.checked)} />
                  冻结锁定
                </label>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  data-testid="v142-publish-version-btn"
                  disabled={busy}
                  onClick={() => void handlePublish()}
                >
                  {busy ? '处理中…' : '发布新版本'}
                </button>
              </div>
            </div>

            {/* 2. 历史版本列表 */}
            <div style={{ marginBottom: 14 }}>
              <div style={{ fontSize: 13, fontWeight: 700, marginBottom: 8 }}>② 历史版本台账（共 {versions.length} 版）</div>
              <table className="v3-table" style={{ width: '100%', fontSize: 12 }}>
                <thead>
                  <tr>
                    <th>版本号</th>
                    <th>状态</th>
                    <th>关键 KPI 快照</th>
                    <th>发布人 / 时间</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  {versions.map((v) => (
                    <tr key={v.version_id} style={{ background: v.is_active ? '#eff6ff' : undefined }}>
                      <td style={{ fontWeight: 700 }}>
                        {v.version_tag}
                        {v.is_active && (
                          <span style={{ marginLeft: 6, fontSize: 11, padding: '1px 6px', borderRadius: 99, background: '#2563eb', color: '#fff' }}>
                            当前生效
                          </span>
                        )}
                      </td>
                      <td>
                        <span style={{ fontSize: 11, padding: '2px 6px', borderRadius: 4, background: v.status === 'frozen' ? '#fef3c7' : '#dcfce7', color: v.status === 'frozen' ? '#92400e' : '#166534' }}>
                          {v.status === 'frozen' ? '🔒 已冻结' : '✓ 已发布'}
                        </span>
                      </td>
                      <td style={{ color: '#475569' }}>
                        {domain === 'demand'
                          ? `8周需求 ${Number(v.kpi_summary.future_8w_qty || 0).toLocaleString()} 箱 · ¥${v.kpi_summary.future_8w_revenue_wan || 0}万`
                          : `${v.kpi_summary.total_jobs || 0} 单 · OTD ${v.kpi_summary.otd_pct || 0}% · 均载 ${v.kpi_summary.load_pct || 0}%`}
                      </td>
                      <td style={{ color: '#64748b' }}>
                        {v.created_by} · {formatDateTimeCST(v.created_at)}
                      </td>
                      <td>
                        {!v.is_active && (
                          <button
                            type="button"
                            className="btn btn-sm"
                            disabled={busy}
                            onClick={() => void handleRollback(v.version_id, v.version_tag)}
                          >
                            回滚至此版
                          </button>
                        )}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {/* 3. 两版本差异对比 */}
            <div style={{ padding: 12, borderRadius: 10, background: '#f8fafc', border: '1px solid #e2e8f0' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', flexWrap: 'wrap', gap: 8, marginBottom: 8 }}>
                <div style={{ fontSize: 13, fontWeight: 700 }}>③ 任意两版本差异对比 (Diff)</div>
                <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                  <select value={baseId} onChange={(e) => setBaseId(e.target.value)} style={{ padding: '4px 8px', borderRadius: 6, border: '1px solid #cbd5e1', fontSize: 12 }}>
                    {versions.map((v) => (
                      <option key={v.version_id} value={v.version_id}>基准：{v.version_tag}</option>
                    ))}
                  </select>
                  <span style={{ fontSize: 12, color: '#64748b' }}>vs</span>
                  <select value={targetId} onChange={(e) => setTargetId(e.target.value)} style={{ padding: '4px 8px', borderRadius: 6, border: '1px solid #cbd5e1', fontSize: 12 }}>
                    {versions.map((v) => (
                      <option key={v.version_id} value={v.version_id}>对比：{v.version_tag}</option>
                    ))}
                  </select>
                  <button
                    type="button"
                    className="btn btn-primary btn-sm"
                    data-testid="v142-diff-version-btn"
                    disabled={busy || !baseId || !targetId}
                    onClick={() => void handleDiff()}
                  >
                    对比差异
                  </button>
                </div>
              </div>

              {diff && (
                <div data-testid="v142-version-diff-result" style={{ marginTop: 8 }}>
                  <table className="v3-table" style={{ width: '100%', fontSize: 12, marginBottom: 8 }}>
                    <thead>
                      <tr>
                        <th>核心指标</th>
                        <th>基准版 ({diff.base.version_tag})</th>
                        <th>对比版 ({diff.target.version_tag})</th>
                        <th>变化差值</th>
                      </tr>
                    </thead>
                    <tbody>
                      {diff.kpi_diffs.map((r) => (
                        <tr key={r.key}>
                          <td>{r.label}</td>
                          <td>{r.base_val.toLocaleString()} {r.unit}</td>
                          <td>{r.target_val.toLocaleString()} {r.unit}</td>
                          <td style={{ fontWeight: 700, color: r.delta === 0 ? '#64748b' : r.delta > 0 ? '#2563eb' : '#dc2626' }}>
                            {r.delta > 0 ? `+${r.delta}` : r.delta} {r.unit}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                  <div style={{ fontSize: 12, color: '#475569' }}>
                    明细变动项：共 <strong>{diff.detail_change_count}</strong> 条
                    {diff.detail_changes.length > 0 && (
                      <div style={{ marginTop: 6, maxHeight: 140, overflowY: 'auto', border: '1px solid #e2e8f0', borderRadius: 6, background: '#fff' }}>
                        <table className="v3-table" style={{ width: '100%', fontSize: 11 }}>
                          <thead>
                            <tr><th>对象</th><th>变动类型</th><th>变更前</th><th>变更后</th><th>差值</th></tr>
                          </thead>
                          <tbody>
                            {diff.detail_changes.slice(0, 12).map((ch, i) => (
                              <tr key={i}>
                                <td>{ch.item}</td>
                                <td>{ch.change_type}</td>
                                <td>{ch.before}</td>
                                <td>{ch.after}</td>
                                <td style={{ fontWeight: 600 }}>{ch.delta}</td>
                              </tr>
                            ))}
                          </tbody>
                        </table>
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>
          </div>
        </div>,
        document.body,
      )}
    </>
  );
}
