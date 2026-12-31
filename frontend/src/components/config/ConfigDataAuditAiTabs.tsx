import type { Dispatch, SetStateAction } from 'react';
import { apiPost, fmtNum } from '../../api/client';
import FactorStudioPanel from '../FactorStudioPanel';
import { TermTip } from '../TermTip';
import {
  MODULE_OPTIONS,
  num,
  txt,
  type Bootstrap,
  type ConnectorRow,
  type Dict,
  type LlmConfig,
  type LlmDraftState,
  type QuarantineFixState,
  type TabKey,
  type TraceSummary,
} from './configTypes';

export interface ConfigDataAuditAiTabsProps {
  tab: TabKey;
  subTab: string;
  boot: Bootstrap;
  uom: string;
  busy: string;
  currentUserDisplayName: string;
  uploadResult: Dict | null;
  onUpload: (f: File | null) => void;
  setQuarantineFix: Dispatch<SetStateAction<QuarantineFixState | null>>;
  onReload: () => void;
  pushToast: (kind: 'ok' | 'err' | 'warn', msg: string) => void;
  onCreateSnapshot: () => void;
  onRollbackSnapshot: (snapshotId: string) => void;
  onDecideCr: (crNo: string, action: 'approve' | 'reject') => void;
  llm: LlmConfig | null;
  llmDraft: LlmDraftState;
  setLlmDraft: Dispatch<SetStateAction<LlmDraftState>>;
  onSaveLlm: () => void;
  onTestLlm: () => void;
  connectors: ConnectorRow[];
  onRunCleaningDiag: () => void;
  onRunApsDiag: () => void;
  askText: string;
  setAskText: (v: string) => void;
  onAskAi: () => void;
  traceFilter: { status: string; module: string; since: string };
  setTraceFilter: Dispatch<SetStateAction<{ status: string; module: string; since: string }>>;
  traceModuleCounts: Record<string, number>;
  traceModuleLabels: Record<string, string>;
  onLoadTraces: () => void;
  traces: TraceSummary[];
  onOpenTrace: (traceId: string) => void;
}

export function ConfigDataAuditAiTabs({
  tab,
  subTab,
  boot,
  uom,
  busy,
  currentUserDisplayName,
  uploadResult,
  onUpload,
  setQuarantineFix,
  onReload,
  pushToast,
  onCreateSnapshot,
  onRollbackSnapshot,
  onDecideCr,
  llm,
  llmDraft,
  setLlmDraft,
  onSaveLlm,
  onTestLlm,
  connectors,
  onRunCleaningDiag,
  onRunApsDiag,
  askText,
  setAskText,
  onAskAi,
  traceFilter,
  setTraceFilter,
  traceModuleCounts,
  traceModuleLabels,
  onLoadTraces,
  traces,
  onOpenTrace,
}: ConfigDataAuditAiTabsProps) {
  return (
    <>
      {/* 6. 数据导入与对账 */}
      {tab === 'data' && subTab === 'import' && (
        <>
          <section className="card cc-card">
            <div className="cc-card-head">
              <div><h3>上传业务表格</h3><p>支持 CSV / XLSX，正常行直接入库，异常行自动进入下方隔离区。</p></div>
              <label className="btn btn-sm btn-primary cc-upload-btn">
                {busy === 'upload' ? '上传校验中…' : '选择文件并上传'}
                <input
                  type="file"
                  accept=".csv,.xlsx,.xlsm"
                  data-cc-upload="1"
                  style={{ display: 'none' }}
                  disabled={busy === 'upload'}
                  onChange={(e) => {
                    const f = e.target.files?.[0] || null;
                    e.target.value = '';
                    onUpload(f);
                  }}
                />
              </label>
            </div>
            {uploadResult && (
              <div
                className="cc-upload-result"
                data-testid="config-upload-result"
                style={uploadResult.error ? { border: '1px solid #fca5a5', background: '#fef2f2', color: '#991b1b' } : undefined}
              >
                <strong>{uploadResult.error ? `✗ 上传校验失败：${txt(uploadResult.message)}` : txt(uploadResult.message)}</strong>
                <span>批次 {txt(uploadResult.batch_id)} · 总行 {txt(uploadResult.total_rows)} · 新增 {txt(uploadResult.inserted_rows)} / 更新 {txt(uploadResult.updated_rows)} / 隔离 {txt(uploadResult.quarantined_rows)}</span>
              </div>
            )}
          </section>

          <section className="card cc-card" id="cc-quarantine">
            <div className="cc-card-head">
              <div><h3>异常数据隔离区</h3><p>修正后重新校验通过即写入主表。</p></div>
              <span className="pill pill-warn">{boot.quarantine.pending_count} 条待处理</span>
            </div>
            <div className="tbl-wrap">
              <table className="tbl cc-table">
                <thead><tr><th>发现时间</th><th>来源</th><th>对象</th><th>异常原因</th><th>状态</th><th>操作</th></tr></thead>
                <tbody>
                  {boot.quarantine.items.length === 0 && (
                    <tr><td colSpan={6} className="cc-empty">当前没有待处理的异常导入行</td></tr>
                  )}
                  {boot.quarantine.items.map((q) => (
                    <tr key={txt(q.item_id)}>
                      <td className="tnum">{txt(q.detected_at)}</td>
                      <td>{txt(q.source_system)}</td>
                      <td>{txt(q.entity)}</td>
                      <td className="cc-issue-cell">{txt(q.issue)}</td>
                      <td><span className={`pill ${txt(q.status) === '待处置' ? 'pill-warn' : 'pill-ok'}`}>{txt(q.status)}</span></td>
                      <td>
                        {txt(q.status) === '待处置' ? (
                          <div className="cc-row-actions">
                            <button
                              type="button"
                              className="btn btn-xs btn-primary"
                              data-cc-fix={txt(q.item_id)}
                              onClick={() => {
                                const raw = (q.raw_fields as Dict) || {};
                                const get = (keys: string[]) => {
                                  for (const k of keys) {
                                    if (raw[k] !== undefined && raw[k] !== null && String(raw[k]).trim() !== '') return String(raw[k]);
                                  }
                                  return '';
                                };
                                setQuarantineFix({
                                  item: q,
                                  fields: {
                                    sku_id: get(['SKU', 'sku_id', '商品编码', 'sku']),
                                    week_start: get(['周起始', '日期', 'date', 'week_start']),
                                    actual_qty: get(['销量', 'actual_qty', '数量', 'qty']),
                                    unit: get(['单位', 'unit']),
                                    channel: get(['渠道', 'channel']),
                                    warehouse_code: get(['仓库编码', '仓库', 'warehouse_code', 'warehouse']),
                                  },
                                });
                              }}
                            >
                              修正
                            </button>
                            <button
                              type="button"
                              className="btn btn-xs btn-ghost"
                              onClick={() =>
                                apiPost(`/config-center/quarantine/${encodeURIComponent(txt(q.item_id))}/ignore`, { actor: currentUserDisplayName })
                                  .then(() => { pushToast('ok', '已忽略'); onReload(); })
                                  .catch((e: Error) => pushToast('err', e.message))
                              }
                            >
                              忽略
                            </button>
                          </div>
                        ) : <span className="cc-muted">{txt(q.resolved_at)}</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </section>
        </>
      )}

      {tab === 'data' && subTab === 'recon' && (
        <section className="card cc-card">
          <div className="cc-card-head">
            <div><h3>ERP / WMS 每日账实对账</h3><p>差异超过 {boot.reconciliation.threshold_pct}% 触发熔断保护。</p></div>
            <button
              type="button"
              className="btn btn-sm btn-primary"
              onClick={() =>
                apiPost('/governance/reconciliation/run')
                  .then(() => { pushToast('ok', '已完成对账'); onReload(); })
                  .catch((e: Error) => pushToast('err', e.message))
              }
            >
              立即对账
            </button>
          </div>
          <div className="cc-kpi-row cc-kpi-row-compact" style={{ marginBottom: 12 }}>
            <div className="cc-kpi"><span>ERP 账面</span><strong>{fmtNum(num(boot.reconciliation.today.erp_qty), 0)}</strong><small> {uom}</small></div>
            <div className="cc-kpi"><span>WMS 实盘</span><strong>{fmtNum(num(boot.reconciliation.today.wms_qty), 0)}</strong><small> {uom}</small></div>
            <div className="cc-kpi"><span>差异率</span><strong>{txt(boot.reconciliation.today.diff_pct)}%</strong><small>{txt(boot.reconciliation.today.status)}</small></div>
          </div>
          <div className="tbl-wrap">
            <table className="tbl cc-table">
              <thead><tr><th>对账日</th><th>ERP</th><th>WMS</th><th>差异率</th><th>状态</th><th>说明</th></tr></thead>
              <tbody>
                {boot.reconciliation.history.slice().reverse().map((r) => (
                  <tr key={txt(r.recon_date)}>
                    <td className="tnum">{txt(r.recon_date)}</td>
                    <td className="tnum">{fmtNum(num(r.erp_qty), 0)}</td>
                    <td className="tnum">{fmtNum(num(r.wms_qty), 0)}</td>
                    <td className="tnum">{txt(r.diff_pct)}%</td>
                    <td><span className={`pill ${txt(r.status) === '熔断' ? 'pill-risk' : 'pill-ok'}`}>{txt(r.status)}</span></td>
                    <td className="cc-issue-cell">{txt(r.note)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {tab === 'data' && subTab === 'sources' && (
        <section className="card cc-card">
          <div className="tbl-wrap">
            <table className="tbl cc-table">
              <thead><tr><th>数据源</th><th>类型</th><th>接入方式</th><th>同步频率</th><th>状态</th></tr></thead>
              <tbody>
                {boot.data_sources.map((d) => (
                  <tr key={txt(d.source_name)}>
                    <td><strong>{txt(d.source_name)}</strong></td>
                    <td>{txt(d.source_type)}</td>
                    <td>{txt(d.mode)}</td>
                    <td>{txt(d.frequency)}</td>
                    <td><span className={`pill ${txt(d.status) === '正常' ? 'pill-ok' : 'pill-warn'}`}>{txt(d.status)}</span></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* 7. 快照与审计 */}
      {tab === 'audit' && subTab === 'snapshots' && (
        <section className="card cc-card">
          <div className="cc-card-head">
            <div><h3>安全快照</h3><p>可随时一键回滚至历史规则与计划状态。</p></div>
            <button type="button" className="btn btn-sm btn-primary" disabled={busy === 'snapshot'} onClick={onCreateSnapshot}>
              {busy === 'snapshot' ? '创建中…' : '+ 创建快照'}
            </button>
          </div>
          <div className="tbl-wrap">
            <table className="tbl cc-table">
              <thead><tr><th>快照号</th><th>域</th><th>说明</th><th>操作人</th><th>状态</th><th>时间</th><th /></tr></thead>
              <tbody>
                {boot.snapshots.items.length === 0 && <tr><td colSpan={7} className="cc-empty">当前暂无安全快照记录（尚未创建可回滚基线）</td></tr>}
                {boot.snapshots.items.map((sn) => (
                  <tr key={txt(sn.snapshot_id)}>
                    <td className="tnum"><strong>{txt(sn.snapshot_id)}</strong></td>
                    <td>{txt(sn.domain)}</td>
                    <td>{txt(sn.action_label)}</td>
                    <td>{['undefined', 'null', 'None', ''].includes(txt(sn.actor)) ? '系统' : txt(sn.actor)}</td>
                    <td><span className={`pill ${txt(sn.status) === '可回滚' ? 'pill-ok' : 'pill-neutral'}`}>{txt(sn.status)}</span></td>
                    <td className="tnum">{txt(sn.created_at).slice(0, 19)}</td>
                    <td>
                      {txt(sn.status) === '可回滚' && (
                        <button
                          type="button"
                          className="btn btn-xs btn-soft"
                          disabled={busy === `snap-${txt(sn.snapshot_id)}`}
                          onClick={() => onRollbackSnapshot(txt(sn.snapshot_id))}
                        >
                          一键回滚
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {tab === 'audit' && subTab === 'changes' && (
        <section className="card cc-card">
          <div className="cc-cr-list">
            {boot.change_requests.items.length === 0 && <div className="cc-empty">暂无变更审批单</div>}
            {boot.change_requests.items.map((cr) => {
              const diffs = Array.isArray(cr.diff) ? (cr.diff as Dict[]) : [];
              const isSelfCr = Boolean(currentUserDisplayName && txt(cr.actor).trim() === currentUserDisplayName.trim());
              return (
                <div key={txt(cr.cr_no)} className={`cc-cr-item ${txt(cr.status) === '待审批' ? 'pending' : ''}`} data-cc-cr={txt(cr.cr_no)}>
                  <div className="cc-cr-head">
                    <div>
                      <strong className="tnum">{txt(cr.cr_no)}</strong>
                      <span className={`pill ${txt(cr.status) === '待审批' ? 'pill-warn' : txt(cr.status) === '已批准' ? 'pill-ok' : 'pill-neutral'}`}>{txt(cr.status)}</span>
                      <span className="cc-cr-scenario">{txt(cr.scenario)} · {txt(cr.actor)} · {txt(cr.created_at).slice(0, 19)}</span>
                    </div>
                    {txt(cr.status) === '待审批' && (
                      <div className="cc-row-actions">
                        <button
                          type="button"
                          className="btn btn-xs btn-primary"
                          disabled={busy === `cr-${txt(cr.cr_no)}` || isSelfCr}
                          title={isSelfCr ? '发起人与审批人不能为同一人（禁止自审自批）' : '批准此变更单生效'}
                          data-cc-approve-cr={txt(cr.cr_no)}
                          onClick={() => onDecideCr(txt(cr.cr_no), 'approve')}
                        >
                          {isSelfCr ? '不可自批' : '批准生效'}
                        </button>
                        <button type="button" className="btn btn-xs btn-ghost" disabled={busy === `cr-${txt(cr.cr_no)}`} data-cc-reject-cr={txt(cr.cr_no)} onClick={() => onDecideCr(txt(cr.cr_no), 'reject')}>驳回</button>
                      </div>
                    )}
                  </div>
                  {diffs.length > 0 && (
                    <table className="tbl cc-table cc-diff-table">
                      <thead><tr><th>字段</th><th>变更前</th><th>变更后</th></tr></thead>
                      <tbody>
                        {diffs.map((d, i) => <tr key={i}><td>{txt(d.label, txt(d.key))}</td><td className="cc-before">{txt(d.before)}</td><td className="cc-after">{txt(d.after)}</td></tr>)}
                      </tbody>
                    </table>
                  )}
                </div>
              );
            })}
          </div>
        </section>
      )}

      {tab === 'audit' && subTab === 'logs' && (
        <section className="card cc-card">
          <div className="tbl-wrap">
            <table className="tbl cc-table">
              <thead><tr><th>时间</th><th>操作人</th><th>动作</th><th>对象</th><th>变更前</th><th>变更后</th><th>状态</th></tr></thead>
              <tbody>
                {(boot.audit_logs || []).map((a) => (
                  <tr key={txt(a.id)}>
                    <td className="tnum">{txt(a.logged_at)}</td>
                    <td>{txt(a.actor)}</td>
                    <td><span className="pill pill-neutral">{txt(a.action_type)}</span></td>
                    <td>{txt(a.target_obj)}</td>
                    <td className="cc-issue-cell">{txt(a.before_val)}</td>
                    <td className="cc-issue-cell">{txt(a.after_val)}</td>
                    <td>{txt(a.approval_status)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {/* 8. AI 与排障 */}
      {tab === 'ai' && subTab === 'llm' && (() => {
        const presets = llm?.presets || [];
        const activePreset = presets.find((p) => txt(p.id || p.code || p.preset) === llmDraft.provider_preset);
        const quickModels = Array.isArray(activePreset?.models) ? activePreset.models : [];
        const sourceLabel = llm?.source === 'db' ? '数据库配置' : llm?.source === 'env' ? '环境变量 (.env)' : '未配置';
        return (
          <div className="cc-grid-2">
            <section className="card cc-card">
              <div className="cc-card-head">
                <div><h3>大模型服务接入</h3><p>支持 OpenAI 兼容协议（推荐 DeepSeek），密钥脱敏加密存储。</p></div>
                <span className={`pill ${llm?.has_api_key ? 'pill-ok' : 'pill-warn'}`}>{llm?.has_api_key ? '已配置' : '待配置'}</span>
              </div>
              <div className="cc-form-grid">
                <label>服务预设
                  <select
                    className="text-input"
                    data-cc-llm-preset="1"
                    value={llmDraft.provider_preset}
                    onChange={(e) => {
                      const nextId = e.target.value;
                      const matched = presets.find((p) => txt(p.id || p.code || p.preset) === nextId);
                      setLlmDraft((d) => ({
                        ...d,
                        provider_preset: nextId,
                        base_url: matched?.base_url ? txt(matched.base_url) : d.base_url,
                        model: matched?.default_model ? txt(matched.default_model) : d.model,
                      }));
                    }}
                  >
                    {presets.map((p, i) => {
                      const code = txt(p.id || p.code || p.preset, `preset${i}`);
                      return <option key={code} value={code}>{txt(p.name, code)}</option>;
                    })}
                    {presets.length === 0 && <option value="deepseek">DeepSeek</option>}
                  </select>
                </label>
                <label>Base URL<input className="text-input" placeholder="https://api.deepseek.com/v1" value={llmDraft.base_url} onChange={(e) => setLlmDraft((d) => ({ ...d, base_url: e.target.value }))} /></label>
                <label>模型名称
                  <input className="text-input" placeholder="deepseek-chat" value={llmDraft.model} onChange={(e) => setLlmDraft((d) => ({ ...d, model: e.target.value }))} />
                  {quickModels.length > 0 && (
                    <span style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginTop: 4 }}>
                      {quickModels.map((m) => (
                        <button
                          key={m}
                          type="button"
                          className={`btn btn-xs ${llmDraft.model === m ? 'btn-primary' : 'btn-soft'}`}
                          data-cc-llm-model-pill={m}
                          onClick={() => setLlmDraft((d) => ({ ...d, model: m }))}
                        >
                          {m === 'deepseek-chat' ? 'deepseek-chat（推荐·工具调用）' : m === 'deepseek-reasoner' ? 'deepseek-reasoner（R1 深度推理）' : m}
                        </button>
                      ))}
                    </span>
                  )}
                </label>
                <label>API Key（{llm?.api_key_masked || '未配置'}）<input className="text-input" type="password" placeholder="sk-...（留空保留现有密钥）" value={llmDraft.api_key} onChange={(e) => setLlmDraft((d) => ({ ...d, api_key: e.target.value }))} /></label>
                <label>温度<input className="text-input tnum" type="number" step="0.05" value={llmDraft.temperature} onChange={(e) => setLlmDraft((d) => ({ ...d, temperature: e.target.value }))} /></label>
                <label className="cc-check-label"><input type="checkbox" checked={llmDraft.enabled} onChange={(e) => setLlmDraft((d) => ({ ...d, enabled: e.target.checked }))} /> 启用模型服务</label>
              </div>
              <div className="cc-actions">
                <button type="button" className="btn btn-sm btn-primary" disabled={busy === 'llm'} onClick={onSaveLlm}>{busy === 'llm' ? '保存中…' : '保存配置'}</button>
                <button type="button" className="btn btn-sm btn-soft" disabled={busy === 'llm-test'} onClick={onTestLlm}>{busy === 'llm-test' ? '测试中…' : '测试连通性'}</button>
              </div>
              <div style={{ marginTop: 8, fontSize: 12, color: 'var(--text-muted, #64748b)', display: 'flex', gap: 12, flexWrap: 'wrap' }}>
                <span>生效来源：{sourceLabel}</span>
                {llm?.last_test_status ? <span>最近测试：{llm.last_test_status}</span> : null}
              </div>
            </section>

            <section className="card cc-card">
              <div className="cc-card-head"><div><h3>外部系统连接器</h3><p>ERP / WMS / MES 接口运行状态。</p></div></div>
              <div className="tbl-wrap">
                <table className="tbl cc-table">
                  <thead><tr><th>名称</th><th>系统</th><th>方向</th><th>状态</th><th>上次同步</th></tr></thead>
                  <tbody>
                    {connectors.length === 0 && <tr><td colSpan={5} className="cc-empty">暂无外部连接器</td></tr>}
                    {connectors.map((c) => (
                      <tr key={c.connector_id}>
                        <td><strong>{c.name}</strong></td>
                        <td>{c.system_type}</td>
                        <td>{c.direction}</td>
                        <td>
                          {!c.is_enabled ? (
                            <span className="pill pill-neutral">已停用</span>
                          ) : !c.last_sync_at ? (
                            <span className="pill pill-neutral">未接入（待首次同步）</span>
                          ) : (
                            <span className={`pill ${c.last_status.includes('失败') ? 'pill-risk' : 'pill-ok'}`}>{c.last_status}</span>
                          )}
                        </td>
                        <td className="tnum">{c.last_sync_at || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          </div>
        );
      })()}

      {tab === 'ai' && subTab === 'trace' && (
        <section className="card cc-card">
          <div className="cc-card-head">
            <div><h3>AI 执行证据链</h3><p>查看每次 AI 问答、清洗与排产诊断的输入、工具调用、成本与反馈。</p></div>
            <div className="cc-row-actions">
              <button type="button" className="btn btn-sm btn-soft" disabled={busy === 'cleaning'} onClick={onRunCleaningDiag}>{busy === 'cleaning' ? '诊断中…' : '清洗诊断'}</button>
              <button type="button" className="btn btn-sm btn-soft" disabled={busy === 'apsdiag'} onClick={onRunApsDiag}>{busy === 'apsdiag' ? '诊断中…' : '排产诊断'}</button>
            </div>
          </div>
          <div className="cc-trace-ask">
            <input className="text-input" placeholder="输入业务问题测试 AI 证据链…" value={askText} onChange={(e) => setAskText(e.target.value)} onKeyDown={(e) => { if (e.key === 'Enter' && busy !== 'ask') onAskAi(); }} data-cc-ask-input="1" />
            <button type="button" className="btn btn-sm btn-primary" disabled={busy === 'ask'} onClick={onAskAi} data-cc-ask-btn="1">{busy === 'ask' ? '执行中…' : '执行测试'}</button>
          </div>
          <div className="cc-filter-row">
            <label>状态
              <select className="text-input" value={traceFilter.status} onChange={(e) => setTraceFilter((f) => ({ ...f, status: e.target.value }))} data-cc-trace-status>
                <option value="all">全部</option><option value="ok">成功</option><option value="error">失败</option>
              </select>
            </label>
            <label>模块
              <select className="text-input" value={traceFilter.module} onChange={(e) => setTraceFilter((f) => ({ ...f, module: e.target.value }))} data-cc-trace-module>
                {(() => {
                  const seen = new Set<string>(MODULE_OPTIONS.map((m) => m.value));
                  const extra = Object.keys(traceModuleCounts).filter((k) => !seen.has(k)).map((k) => ({ value: k, label: traceModuleLabels[k] || k }));
                  return [...MODULE_OPTIONS, ...extra].map((m) => {
                    const cnt = m.value === 'all' ? Object.values(traceModuleCounts).reduce((a, b) => a + b, 0) : traceModuleCounts[m.value];
                    return <option key={m.value} value={m.value}>{m.label}{cnt !== undefined && cnt > 0 ? ` (${cnt})` : ''}</option>;
                  });
                })()}
              </select>
            </label>
            <button type="button" className="btn btn-sm btn-soft" onClick={onLoadTraces}>刷新</button>
          </div>
          <div className="tbl-wrap">
            <table className="tbl cc-table">
              <thead><tr><th>时间</th><th>模块</th><th>任务</th><th>模型</th><th>状态</th><th>耗时</th><th>Token / 成本</th><th>反馈</th><th /></tr></thead>
              <tbody>
                {traces.length === 0 && <tr><td colSpan={9} className="cc-empty">暂无执行记录</td></tr>}
                {traces.map((t) => (
                  <tr key={t.trace_id} className="cc-trace-row" data-cc-trace-row={t.trace_id} onClick={() => onOpenTrace(t.trace_id)}>
                    <td className="tnum">{t.started_at}</td>
                    <td><span className="pill pill-neutral">{t.module_label}</span></td>
                    <td className="cc-issue-cell">{t.title}</td>
                    <td className="cc-muted">{t.model || t.mode || '—'}</td>
                    <td><span className={`pill ${t.status === 'error' ? 'pill-risk' : 'pill-ok'}`}>{t.status === 'error' ? '失败' : '成功'}</span></td>
                    <td className="tnum">{t.total_ms}ms</td>
                    <td className="tnum">{t.tokens.in}/{t.tokens.out}{(t.estimated_cost_yuan ?? 0) > 0 ? <span className="cc-muted"> · ¥{Number(t.estimated_cost_yuan).toFixed(4)}</span> : null}</td>
                    <td>{t.feedback ? <span className={`pill ${t.feedback.rating === 'up' ? 'pill-ok' : 'pill-risk'}`}>{t.feedback.rating === 'up' ? '👍 有帮助' : '👎 有偏差'}</span> : <span className="cc-muted">—</span>}</td>
                    <td><button type="button" className="btn btn-xs btn-soft" data-cc-open-trace={t.trace_id} onClick={(e) => { e.stopPropagation(); onOpenTrace(t.trace_id); }}>详情</button></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {tab === 'ai' && subTab === 'models' && (
        <section className="card cc-card">
          <div className="cc-card-head"><div><h3>预测模型候选池（{boot.models.length} 个）</h3></div></div>
          <div className="tbl-wrap">
            <table className="tbl cc-table">
              <thead><tr><th>模型</th><th>类型</th><th>回测 <TermTip term="WAPE" label="WAPE" /></th><th>状态</th><th>适用品类</th></tr></thead>
              <tbody>
                {boot.models.map((m, i) => (
                  <tr key={i}>
                    <td><strong>{txt(m.model_name || m.name || m.model_id)}</strong></td>
                    <td>{txt(m.model_type || m.family)}</td>
                    <td className="tnum">{fmtNum(num(m.backtest_wape), 2)}%</td>
                    <td>{txt(m.status || m.verdict)}</td>
                    <td>{txt(m.applicable_categories || m.category || '—')}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div style={{ marginTop: 14 }}><FactorStudioPanel /></div>
        </section>
      )}
    </>
  );
}
