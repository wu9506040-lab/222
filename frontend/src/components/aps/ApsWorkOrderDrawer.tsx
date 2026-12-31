import { useState } from 'react';
import { fmtNum } from '../../api/client';
import type { ApsJob, DayLabel, LineLoad, SkuLineRateEntry } from '../ApsInterventionModals';
import { SkuProfileDrawer } from '../common/SkuProfileDrawer';
import { SlideDrawer } from '../SlideDrawer';
import { TermTip } from '../TermTip';
import TraceNumber from '../TraceNumber';
import { ApsPeggingDrawer } from './ApsPeggingDrawer';
import { getJobTone, isJobInFreezeZone, toneLabel, tonePill } from './apsHelpers';
import type { BomEtaEntry, MaterialAlternateOption, PeggingTraceData, RescueOption, TrafficMeta } from './apsTypes';

export type WoDrawerTab = 'overview' | 'material' | 'process' | 'adjust';
export type WoInterveneAction = 'expedite_po' | 'borrow_shared_material' | 'use_alternate' | 'yellow_override';

export interface ApsWorkOrderDrawerProps {
  selectedJob: ApsJob | null;
  onClose: () => void;
  freezeDays: number;
  horizonDays: number;
  simChangedIds: Set<string>;
  bomEntries: BomEtaEntry[];
  trafficMeta?: TrafficMeta;
  materialAlternates: MaterialAlternateOption[];
  lines: LineLoad[];
  skuLineRates: Record<string, SkuLineRateEntry>;
  flexDayOptions: DayLabel[];
  uom: string;
  rateUom: string;
  isFoodPack: boolean;
  changeoverShort: string;
  canSupervisorUnfreeze: boolean;

  // WIP reporting
  wipInputQty: number;
  setWipInputQty: (v: number) => void;
  wipBusy: boolean;
  onSaveDirectWip: (moId: string, qty: number, planQty: number) => void;
  onDirectSplitWip: (moId: string) => void;

  // Pegging & rescue
  peggingTrace: PeggingTraceData | null;
  peggingLoading: boolean;
  selectedRescueId: string | null;
  rescueBusyId: string | null;
  onExecuteRescue: (opt: RescueOption) => void;

  // Supervisor unfreeze
  unfreezeOpen: boolean;
  setUnfreezeOpen: (v: boolean) => void;
  unfreezeReason: string;
  setUnfreezeReason: (v: string) => void;
  unfreezeBusy: boolean;
  onSupervisorUnfreeze: (moId: string) => void;
  onNavigateQms: () => void;

  // Tabs
  woTab: WoDrawerTab;
  setWoTab: (t: WoDrawerTab) => void;

  // Material intervention
  intervening: string;
  expEta: string;
  setExpEta: (v: string) => void;
  donorMo: string;
  setDonorMo: (v: string) => void;
  altMatId: string;
  setAltMatId: (v: string) => void;
  overrideReason: string;
  setOverrideReason: (v: string) => void;
  onIntervene: (action: WoInterveneAction) => void;

  // Process tab
  onOpenRateModal: (target: { skuId: string; skuName: string; lineCode: string; lineName: string; currentRate: number }) => void;

  // Adjust tab
  opBusy: boolean;
  savingMove: boolean;
  editQty: number;
  setEditQty: (v: number) => void;
  editLocked: boolean;
  setEditLocked: (v: boolean) => void;
  onSaveQtyLock: () => void;

  editOverlapPct: number;
  setEditOverlapPct: (v: number) => void;
  editStationSlot: number;
  setEditStationSlot: (v: number) => void;
  editManualNote: string;
  setEditManualNote: (v: string) => void;
  onSaveOverlapAndStation: () => void;
  canUndoOverlap?: boolean;
  onUndoOverlap?: () => void;

  partialFirstQty: number;
  setPartialFirstQty: (v: number) => void;
  partialBackDue: string;
  setPartialBackDue: (v: string) => void;
  partialReason: string;
  setPartialReason: (v: string) => void;
  onApplyPartialDelivery: () => void;

  editLine: string;
  setEditLine: (v: string) => void;
  editDueDate: string;
  setEditDueDate: (v: string) => void;
  onSaveMove: () => void;

  splitQty: number;
  setSplitQty: (v: number) => void;
  splitTargetLine: string;
  setSplitTargetLine: (v: string) => void;
  splitTargetDue: string;
  setSplitTargetDue: (v: string) => void;
  onSplitWo: () => void;
  onCancelWo: () => void;
}

export function ApsWorkOrderDrawer({
  selectedJob,
  onClose,
  freezeDays,
  horizonDays,
  simChangedIds,
  bomEntries,
  trafficMeta,
  materialAlternates,
  lines,
  skuLineRates,
  flexDayOptions,
  uom,
  rateUom,
  isFoodPack,
  changeoverShort,
  canSupervisorUnfreeze,
  wipInputQty,
  setWipInputQty,
  wipBusy,
  onSaveDirectWip,
  onDirectSplitWip,
  peggingTrace,
  peggingLoading,
  selectedRescueId,
  rescueBusyId,
  onExecuteRescue,
  unfreezeOpen,
  setUnfreezeOpen,
  unfreezeReason,
  setUnfreezeReason,
  unfreezeBusy,
  onSupervisorUnfreeze,
  onNavigateQms,
  woTab,
  setWoTab,
  intervening,
  expEta,
  setExpEta,
  donorMo,
  setDonorMo,
  altMatId,
  setAltMatId,
  overrideReason,
  setOverrideReason,
  onIntervene,
  onOpenRateModal,
  opBusy,
  savingMove,
  editQty,
  setEditQty,
  editLocked,
  setEditLocked,
  onSaveQtyLock,
  editOverlapPct,
  setEditOverlapPct,
  editStationSlot,
  setEditStationSlot,
  editManualNote,
  setEditManualNote,
  onSaveOverlapAndStation,
  canUndoOverlap = false,
  onUndoOverlap,
  partialFirstQty,
  setPartialFirstQty,
  partialBackDue,
  setPartialBackDue,
  partialReason,
  setPartialReason,
  onApplyPartialDelivery,
  editLine,
  setEditLine,
  editDueDate,
  setEditDueDate,
  onSaveMove,
  splitQty,
  setSplitQty,
  splitTargetLine,
  setSplitTargetLine,
  splitTargetDue,
  setSplitTargetDue,
  onSplitWo,
  onCancelWo,
}: ApsWorkOrderDrawerProps) {
  const [profileOpen, setProfileOpen] = useState(false);
  const renderLineOptions = (job: ApsJob) => {
    const allLineCodes = lines.map((l) => l.line_code);
    const curLineObj = lines.find((x) => x.line_code === job.line_code);
    const curCat = (curLineObj as { category?: string } | undefined)?.category || '';
    const scored = allLineCodes.map((lc) => {
      const lObj = lines.find((x) => x.line_code === lc);
      const rateEntry = skuLineRates[`${job.sku_id}@${lc}`];
      const sameCat = Boolean(curCat && (lObj as { category?: string } | undefined)?.category === curCat);
      const compat = lc === job.line_code || Boolean(rateEntry) || sameCat;
      return { lc, lName: lObj?.line_name || lc, compat, rate: rateEntry?.net_rate };
    });
    scored.sort((a, b) => Number(b.compat) - Number(a.compat) || a.lc.localeCompare(b.lc));
    return scored.map((opt) => (
      <option key={opt.lc} value={opt.lc}>
        {opt.lName} ({opt.lc}) {opt.compat ? (opt.rate ? `· ✓ 兼容 ${fmtNum(opt.rate, 1)}${rateUom}` : '· ✓ 工艺兼容') : '· ⚠ 跨品类需评估'}
      </option>
    ));
  };

  return (
    <SlideDrawer
      open={Boolean(selectedJob)}
      nonBlocking
      width={560}
      title={selectedJob ? `工单详情 · ${selectedJob.mo_id}` : '工单详情'}
      subtitle={selectedJob ? `${selectedJob.sku_name}（${selectedJob.sku_id}）· ${selectedJob.line_name}` : ''}
      onClose={onClose}
    >
      {selectedJob && (
        <div style={{ display: 'flex', gap: 6, marginBottom: 8, alignItems: 'center', flexWrap: 'wrap' }}>
          <button type="button" className="btn btn-xs btn-soft" data-wo-open-sku-profile="1" onClick={() => setProfileOpen(true)}>
            📦 商品画像与工艺路线
          </button>
          {selectedJob.item_type === 'semi_finished' && <span className="pill pill-warn">半成品 SFG</span>}
          {selectedJob.upstream_sfg_name && <span className="pill pill-info">上游半成品：{selectedJob.upstream_sfg_name}</span>}
        </div>
      )}
      {selectedJob && (() => {
        const frozen = isJobInFreezeZone(selectedJob, freezeDays);
        const tone = getJobTone(selectedJob, freezeDays, simChangedIds.has(selectedJob.mo_id));
        const tlStatus = selectedJob.check_status || trafficMeta?.check_status || (tone === 'late' || tone === 'shortage' ? 'red' : 'green');
        const tlIssues = selectedJob.check_issues || trafficMeta?.check_issues || [];
        const donors = trafficMeta?.donor_candidates ?? [];
        const curSkuRate = skuLineRates[`${selectedJob.sku_id}@${selectedJob.line_code}`]?.net_rate ?? selectedJob.net_rate ?? 60;
        const bomLossShortCount = (selectedJob.bom_losses || []).filter((b) => Number(b.gap_qty || 0) > 0).length;
        const bomOkCount = bomEntries.filter((b) => b.status === '齐套').length;
        const bomShortCount = Math.max(
          bomEntries.filter((b) => b.status !== '齐套').length,
          bomLossShortCount,
        );
        const kitBadgeText = bomShortCount > 0 && bomEntries.length > 0 && bomOkCount === bomEntries.length
          ? `缺${bomShortCount}`
          : (bomEntries.length ? `${bomOkCount}/${bomEntries.length}` : (bomShortCount > 0 ? `缺${bomShortCount}` : undefined));
        const routeOps = selectedJob.route_operations ?? [];
        const pegging = selectedJob.pegging;
        const woTabs: { key: WoDrawerTab; label: string; badge?: string; alert?: boolean }[] = [
          { key: 'overview', label: '概览' },
          { key: 'material', label: '物料与齐套', badge: kitBadgeText, alert: bomShortCount > 0 || selectedJob.kitting_status === '缺料' },
          { key: 'process', label: '工艺与资源', badge: routeOps.length ? `${routeOps.length} 道` : undefined },
          { key: 'adjust', label: '调整与干预' },
        ];
        const jExt = selectedJob as unknown as {
          rerouted_from?: string;
          reroute_reason?: string;
          delay_reason?: string;
          atp_unlocked?: boolean;
          material_eta_date?: string;
          qms_quarantined_qty?: number;
          qms_quarantined_item?: string;
          completed_qty?: number;
          wip_pct?: number;
        };
        const qQty = Number(jExt.qms_quarantined_qty || 0);
        const qItem = String(jExt.qms_quarantined_item || '');
        const completedQty = Number(jExt.completed_qty || 0);
        const wipPct = Number(jExt.wip_pct || 0);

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
                {jExt.rerouted_from && (
                  <span className="pill pill-info" title={jExt.reroute_reason || `由 ${jExt.rerouted_from} 自动跨线分流`}>
                    ↪ 自动跨线 {jExt.rerouted_from}→{selectedJob.line_code}
                  </span>
                )}
                {jExt.atp_unlocked && (
                  <span className="pill pill-ok" title={`在途采购预计 ${jExt.material_eta_date || ''} 到货齐套，已自动解锁排程`}>
                    📦 在途齐套解锁{jExt.material_eta_date ? ` (${jExt.material_eta_date})` : ''}
                  </span>
                )}
                {jExt.delay_reason && (!selectedJob.on_time || selectedJob.status === '排不下') && (
                  <span className="pill pill-risk" title={jExt.delay_reason}>
                    {jExt.delay_reason}
                  </span>
                )}
                {selectedJob.kitting_status === '缺料' && <span className="pill pill-risk">缺料拦截</span>}
                {selectedJob.kitting_status === '部分齐套' && <span className="pill pill-warn">部分齐套</span>}
                {qQty > 0 && (
                  <span className="pill pill-risk" title={qItem || '受 QMS 质量隔离影响'}>
                    🧪 QMS 隔离 {fmtNum(qQty, 0)}
                  </span>
                )}
                {selectedJob.replenish_warning && <span className="pill pill-info" title={selectedJob.replenish_warning}>安全库存补位</span>}
              </div>
              <div className="v3-wo-kpis">
                <div><span>计划量</span><strong className="tnum">{fmtNum(selectedJob.plan_qty, 0)} <small> {uom}</small></strong></div>
                <div><span>净排程工时</span><strong className="tnum">{fmtNum(selectedJob.plan_hours, 1)} <small>h</small></strong></div>
                <div><span>排程窗口 → 承诺交期</span><strong className="tnum">{selectedJob.start_date || '待排'} <i>→</i> {selectedJob.due_date.slice(5)}</strong></div>
                <div><span>本线标准节拍</span><strong className="tnum">{fmtNum(curSkuRate, 1)} <small>{rateUom}</small></strong></div>
              </div>
              <div className="v3-wo-hero-foot">
                <span>{selectedJob.line_name}</span>
                <span>{isFoodPack ? <>换线 / <TermTip term="CIP" label="CIP" /></> : changeoverShort} {fmtNum(selectedJob.setup_hours, 2)} h</span>
                <span>齐套 {kitBadgeText || '—'}</span>
                <TraceNumber traceRef={`wo_schedule:${selectedJob.mo_id}:main`}>
                  <span>🔍 公式链</span>
                </TraceNumber>
              </div>
            </div>

            {/* 冻结 / 异常提醒压缩为紧凑条 */}
            <div className="v3-wo-alerts">
              {frozen && (
                <div className="v3-wo-alert is-warn" style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between', gap: 8, width: '100%' }}>
                    <div>
                      <strong>冻结区保护</strong>{' '}
                      <span>该工单已进入前 {freezeDays} 天冻结区，禁止拖拽、拆单或取消。</span>
                    </div>
                    {canSupervisorUnfreeze && !unfreezeOpen && (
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
                  {unfreezeOpen && canSupervisorUnfreeze && (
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
                        onClick={() => onSupervisorUnfreeze(selectedJob.mo_id)}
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
              {qQty > 0 && (
                <div className="v3-wo-alert is-risk" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
                  <div>
                    <strong>🧪 质检隔离拦截</strong>{' '}
                    <span>{qItem || '关联物料'} 隔离 {fmtNum(qQty, 0)}，放行前禁止开工投料。</span>
                  </div>
                  <button type="button" className="btn btn-xs btn-soft" onClick={onNavigateQms}>
                    去质检放行 →
                  </button>
                </div>
              )}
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
                    <div className="v3-wo-card-head">
                      <h4>订单覆盖与需求来源 (<TermTip term="Pegging" label="Pegging" />)</h4>
                      {pegging && <span className="pill pill-neutral">{pegging.demand_source}</span>}
                    </div>
                    {pegging ? (
                      <>
                        <div className="v3-wo-cover">
                          <div>
                            <strong className="tnum">{fmtNum(pegging.order_qty_sum, 0)} {uom}</strong>
                            <span>实单覆盖</span>
                          </div>
                          <div>
                            <strong className="tnum">{fmtNum(pegging.forecast_fill_qty, 0)} {uom}</strong>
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
                                  <td className="num tnum">{fmtNum(o.qty, 0)} {uom}</td>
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
                        <strong className="tnum">{kitBadgeText || '—'}</strong>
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
                <ApsPeggingDrawer
                  selectedJob={selectedJob}
                  peggingTrace={peggingTrace}
                  peggingLoading={peggingLoading}
                  selectedRescueId={selectedRescueId}
                  rescueBusyId={rescueBusyId}
                  onExecuteRescue={onExecuteRescue}
                />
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
                              <div className="v3-cell-sub">{b.eta_date ? `ETA ${b.eta_date}` : (b.gap_qty > 0 ? 'ETA 待确认' : '现货充足')}</div>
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
                        <button type="button" className="btn btn-xs btn-primary" disabled={intervening !== ''} onClick={() => onIntervene('expedite_po')}>催采转绿</button>
                      </div>
                    </div>
                    <div className="v3-int-row">
                      <span>2) 挪用远期公用料</span>
                      <div className="v3-int-ctrl">
                        <select className="v3-select" value={donorMo} onChange={(e) => setDonorMo(e.target.value)}>
                          {donors.map((d) => <option key={d.mo_id} value={d.mo_id}>{d.mo_id} · {d.sku_name} ({d.due_date.slice(5)})</option>)}
                        </select>
                        <button type="button" className="btn btn-xs btn-primary" disabled={intervening !== '' || !donorMo} onClick={() => onIntervene('borrow_shared_material')}>借调转绿</button>
                      </div>
                    </div>
                    <div className="v3-int-row">
                      <span>3) 启用已审批替代料</span>
                      <div className="v3-int-ctrl">
                        {(() => {
                          const shortMatIds = new Set(
                            bomEntries
                              .filter((b) => b.status !== '齐套' || (selectedJob.shortage_detail || '').includes(b.material_id) || (selectedJob.shortage_detail || '').includes(b.material_name))
                              .map((b) => b.material_id),
                          );
                          const matchedAlts = materialAlternates.filter((a) => shortMatIds.has(a.material_id));
                          const altOpts = matchedAlts.length > 0 ? matchedAlts : materialAlternates;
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
                                  onIntervene('use_alternate');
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
                        <button type="button" className="btn btn-xs" disabled={intervening !== ''} onClick={() => onIntervene('yellow_override')}>黄灯放行</button>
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
                      onClick={() => onOpenRateModal({ skuId: selectedJob.sku_id, skuName: selectedJob.sku_name, lineCode: selectedJob.line_code, lineName: selectedJob.line_name, currentRate: curSkuRate })}
                    >
                      ⚙ 调整本 SKU × 产线节拍（当前 {fmtNum(curSkuRate, 1)} {rateUom}）
                    </button>
                  </div>
                </div>
              </div>
            )}

            {woTab === 'adjust' && (
              <div className="v3-wo-tabpane" data-wo-pane="adjust">
                <div
                  data-testid="v135-wip-panel"
                  style={{ marginBottom: 10, padding: '10px 12px', background: '#f0fdf4', border: '1px solid #86efac', borderRadius: 8, fontSize: 12 }}
                >
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 }}>
                    <strong style={{ color: '#166534' }}>⚡ 现场 <TermTip term="WIP" label="WIP" /> 完工报工与故障拆单续排</strong>
                    <span style={{ color: '#15803d', fontWeight: 700 }}>{completedQty} / {selectedJob.plan_qty}（{wipPct}%）</span>
                  </div>
                  <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                    <input type="number" data-testid="v135-wip-qty-input" min={0} max={selectedJob.plan_qty} value={wipInputQty} onChange={(e) => setWipInputQty(Number(e.target.value) || 0)} style={{ width: 84, padding: '3px 6px', border: '1px solid #86efac', borderRadius: 4, background: '#fff' }} />
                    {[0.25, 0.5, 0.75].map((r) => (
                      <button key={r} type="button" className="btn btn-sm" style={{ fontSize: 11, padding: '2px 6px' }} onClick={() => setWipInputQty(Math.round(selectedJob.plan_qty * r))}>{Math.round(r * 100)}%</button>
                    ))}
                    <button type="button" className="btn btn-sm btn-primary" data-testid="v135-wip-save-btn" disabled={wipBusy} onClick={() => onSaveDirectWip(selectedJob.mo_id, wipInputQty, selectedJob.plan_qty)}>保存报工</button>
                    <button type="button" className="btn btn-sm" data-testid="v135-wip-split-btn" disabled={wipBusy || completedQty <= 0} onClick={() => onDirectSplitWip(selectedJob.mo_id)} title="将已完工部分生成 -DONE 结案单，仅对剩余未完工量重新排产">✂️ 按 WIP 拆单续排</button>
                  </div>
                </div>
                {frozen ? (
                  <div className="v3-wo-alert is-warn">
                    <strong>冻结区已锁定</strong>
                    <span>该工单处于前 {freezeDays} 天硬冻结区，仅可查看，不可改量、拆单、换线或取消。</span>
                  </div>
                ) : (
                  <>
                    <details className="v3-wo-fold" data-wo-fold="qty">
                      <summary>
                        <span><b>计划量与锁单</b><small>当前 {fmtNum(selectedJob.plan_qty, 0)} {uom} · {editLocked ? '已锁单' : '未锁单'}</small></span>
                        <em>改量 / 锁定</em>
                      </summary>
                      <div className="v3-wo-fold-body">
                        <div className="v3-wo-form">
                          <label>
                            <span>工单计划量（{uom}）</span>
                            <input type="number" className="text-input tnum" min={50} step={50} data-wo-edit-qty="1" value={editQty} onChange={(e) => setEditQty(Number(e.target.value) || 0)} />
                          </label>
                          <label className="v3-wo-check">
                            <input type="checkbox" data-wo-edit-lock="1" checked={editLocked} onChange={(e) => setEditLocked(e.target.checked)} />
                            <span>手工锁单（重排时固定位置不移动）</span>
                          </label>
                        </div>
                        <div className="v3-wo-edit-acts">
                          <button type="button" className="btn btn-sm btn-soft" disabled={opBusy} data-wo-save-qty-lock="1" onClick={onSaveQtyLock}>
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
                        {(() => {
                          const curOv = Number(selectedJob.overlap_ratio ?? 0);
                          const rawBaseH = Number((selectedJob as unknown as { raw_plan_hours?: number }).raw_plan_hours || (curOv > 0 ? selectedJob.plan_hours / Math.max(0.6, 1 - Math.min(0.4, curOv * 0.5)) : selectedJob.plan_hours) || 1);
                          const simSavedH = editOverlapPct > 0 ? Number((rawBaseH * Math.min(0.4, (editOverlapPct / 100) * 0.5)).toFixed(2)) : 0;
                          const simNewH = Number(Math.max(1.0, rawBaseH - simSavedH).toFixed(2));
                          const deltaH = Number((simNewH - Number(selectedJob.plan_hours || rawBaseH)).toFixed(2));
                          const startClock = selectedJob.clock_start || '08:00';
                          const [sh, sm] = startClock.split(':').map((x) => Number(x) || 0);
                          const endTotalMin = Math.round((sh * 60 + sm) + simNewH * 60);
                          const dayShift = Math.floor(Math.max(0, endTotalMin - 8 * 60) / (12 * 60));
                          const remMin = 8 * 60 + ((endTotalMin - 8 * 60) % (12 * 60));
                          const simEndClock = `${String(Math.floor(remMin / 60)).padStart(2, '0')}:${String(remMin % 60).padStart(2, '0')}`;
                          return (
                            <div
                              data-wo-overlap-preview="1"
                              style={{
                                marginBottom: 8,
                                padding: '7px 10px',
                                borderRadius: 6,
                                background: deltaH < 0 ? '#ecfdf5' : '#f8fafc',
                                border: `1px solid ${deltaH < 0 ? '#a7f3d0' : '#e2e8f0'}`,
                                fontSize: 11.5,
                                color: '#0f172a',
                                display: 'flex',
                                justifyContent: 'space-between',
                                flexWrap: 'wrap',
                                gap: 6,
                              }}
                            >
                              <span>
                                预计工时：<b className="tnum">{fmtNum(selectedJob.plan_hours, 2)}h</b> → <b className="tnum" style={{ color: deltaH < 0 ? '#047857' : '#0f172a' }}>{fmtNum(simNewH, 2)}h</b>
                                {simSavedH > 0 ? <em style={{ fontStyle: 'normal', color: '#047857', marginLeft: 4 }}>（重叠压缩 -{fmtNum(simSavedH, 2)}h）</em> : <em style={{ fontStyle: 'normal', color: '#64748b', marginLeft: 4 }}>（无重叠）</em>}
                              </span>
                              <span className="tnum" style={{ color: '#334155' }}>
                                预计完工：{selectedJob.clock_end || '—'} → <b>{dayShift > 0 ? `+${dayShift}日 ` : ''}{simEndClock}</b>
                              </span>
                            </div>
                          );
                        })()}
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
                        <div className="v3-wo-edit-acts" style={{ gap: 8 }}>
                          <button type="button" className="btn btn-sm btn-primary" disabled={opBusy} data-wo-save-overlap="1" onClick={onSaveOverlapAndStation}>
                            {opBusy ? '重算中…' : '应用重叠并重算'}
                          </button>
                          {editOverlapPct !== Math.round((selectedJob.overlap_ratio ?? 0) * 100) && (
                            <button
                              type="button"
                              className="btn btn-sm btn-soft"
                              data-wo-reset-overlap="1"
                              onClick={() => setEditOverlapPct(Math.round((selectedJob.overlap_ratio ?? 0) * 100))}
                            >
                              重置滑杆
                            </button>
                          )}
                          {canUndoOverlap && onUndoOverlap && (
                            <button type="button" className="btn btn-sm btn-soft" disabled={opBusy} data-wo-undo-overlap="1" onClick={onUndoOverlap}>
                              ↩ 撤销上次应用
                            </button>
                          )}
                        </div>
                      </div>
                    </details>

                    <details className="v3-wo-fold" data-wo-fold="partial">
                      <summary>
                        <span><b>分批保发</b><small>首批 {partialFirstQty > 0 ? `${fmtNum(partialFirstQty, 0)} ${uom}` : '—'} · 尾批 {partialBackDue || '—'}</small></span>
                        <em>生成尾单</em>
                      </summary>
                      <div className="v3-wo-fold-body">
                        <div className="v3-wo-form">
                          <label>
                            <span>首批保发{uom}数（余量转尾批欠单）</span>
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
                          <button type="button" className="btn btn-sm btn-soft" disabled={opBusy || partialFirstQty <= 0 || partialFirstQty >= selectedJob.plan_qty} data-partial-submit="1" onClick={onApplyPartialDelivery}>确认分批保发（生成 -BO 尾单）</button>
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
                              {renderLineOptions(selectedJob)}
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
                          <button type="button" className="btn btn-primary btn-sm" disabled={savingMove} onClick={onSaveMove}>{savingMove ? '保存重排中…' : '保存换线 / 移日'}</button>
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
                            <span>首批量（{uom}，剩余自动拆为尾单）</span>
                            <input type="number" className="text-input tnum" min={50} max={Math.max(50, selectedJob.plan_qty - 50)} step={50} value={splitQty} data-split-qty-input="1" onChange={(e) => setSplitQty(Number(e.target.value) || 0)} />
                          </label>
                          <label>
                            <span>尾单分流产线</span>
                            <select className="v3-select" value={splitTargetLine} onChange={(e) => setSplitTargetLine(e.target.value)}>
                              {renderLineOptions(selectedJob)}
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
                          <button type="button" className="btn btn-sm btn-soft" disabled={opBusy} data-wo-split-btn="1" onClick={onSplitWo}>✂ 确认拆单</button>
                          <button type="button" className="btn btn-sm btn-danger" disabled={opBusy} data-wo-cancel-btn="1" onClick={onCancelWo}>取消此工单</button>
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
      {selectedJob && (
        <SkuProfileDrawer open={profileOpen} skuId={selectedJob.sku_id} onClose={() => setProfileOpen(false)} />
      )}
    </SlideDrawer>
  );
}
