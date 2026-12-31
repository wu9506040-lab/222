import { useEffect, useMemo, useState } from 'react';
import { fmtNum } from '../../api/client';
import type { DayLabel } from '../ApsInterventionModals';
import type { FjspOperationBar, FjspRoutingNetwork } from './apsTypes';

export interface ApsOrderRoutingGanttProps {
  network: FjspRoutingNetwork;
  dayLabels: DayLabel[];
  horizonDays: number;
  freezeDays: number;
  uom: string;
  focusSkuId?: string;
  selectedMoId?: string | null;
  onSelectMo: (moId: string) => void;
  onClearFocusSku?: () => void;
  onOpenSkuProfile?: (skuId: string) => void;
  requestedFilterMode?: 'all' | 'multi_op' | 'multi_bom' | 'vtype_div';
  filterRequestSeq?: number;
}

type OrderFilter = 'all' | 'multi_op' | 'multi_bom' | 'vtype_div';

export function ApsOrderRoutingGantt({
  network,
  dayLabels,
  horizonDays,
  freezeDays,
  uom,
  focusSkuId = '',
  selectedMoId = null,
  onSelectMo,
  onClearFocusSku,
  onOpenSkuProfile,
  requestedFilterMode,
  filterRequestSeq = 0,
}: ApsOrderRoutingGanttProps) {
  const [filterMode, setFilterMode] = useState<OrderFilter>(requestedFilterMode || 'all');
  const [processFilter, setProcessFilter] = useState<string>('all');
  const [expandedSkus, setExpandedSkus] = useState<Set<string>>(() => {
    const init = new Set<string>();
    network.order_networks.slice(0, 6).forEach((n) => init.add(n.sku_id));
    if (focusSkuId) init.add(focusSkuId);
    return init;
  });
  const [expandedBomSkus, setExpandedBomSkus] = useState<Set<string>>(() => new Set());

  useEffect(() => {
    if (requestedFilterMode && filterRequestSeq > 0) {
      setFilterMode(requestedFilterMode);
    }
  }, [requestedFilterMode, filterRequestSeq]);

  useEffect(() => {
    if (focusSkuId) {
      setFilterMode('all');
      setProcessFilter('all');
      setExpandedSkus((prev) => {
        const next = new Set(prev);
        next.add(focusSkuId);
        return next;
      });
    }
  }, [focusSkuId]);

  const hpd = Math.max(8, network.summary.hours_per_day || 12);
  const totalAxisH = Math.max(hpd, horizonDays * hpd);
  const freezePct = Math.min(100, (freezeDays / Math.max(1, horizonDays)) * 100);

  const filteredNetworks = useMemo(() => {
    return network.order_networks.filter((n) => {
      if (focusSkuId && n.sku_id !== focusSkuId) return false;
      if (filterMode === 'multi_op' && !n.has_multi_op) return false;
      if (filterMode === 'multi_bom' && !n.has_multi_level_bom) return false;
      if (processFilter !== 'all' && !n.processes_used.includes(processFilter)) return false;
      return true;
    });
  }, [network.order_networks, filterMode, processFilter, focusSkuId]);

  const toggleSku = (skuId: string) => {
    setExpandedSkus((prev) => {
      const next = new Set(prev);
      if (next.has(skuId)) next.delete(skuId);
      else next.add(skuId);
      return next;
    });
  };

  const toggleBom = (skuId: string) => {
    setExpandedBomSkus((prev) => {
      const next = new Set(prev);
      if (next.has(skuId)) next.delete(skuId);
      else next.add(skuId);
      return next;
    });
  };

  const expandAll = () => setExpandedSkus(new Set(filteredNetworks.map((n) => n.sku_id)));
  const collapseAll = () => setExpandedSkus(new Set());

  const pctOf = (h: number) => Math.max(0, Math.min(100, (h / totalAxisH) * 100));

  return (
    <div className="v3-ord-gantt" data-aps-order-routing-view="1">
      <div className="v3-ord-gantt-toolbar">
        <div className="v3-ord-gantt-filters">
          <div className="seg-group">
            <button
              type="button"
              className={`seg-btn ${filterMode === 'all' && !focusSkuId ? 'active' : ''}`}
              onClick={() => { setFilterMode('all'); onClearFocusSku?.(); }}
            >
              全部 SKU ({network.order_networks.length})
            </button>
            <button
              type="button"
              className={`seg-btn ${filterMode === 'multi_op' ? 'active' : ''}`}
              onClick={() => { setFilterMode('multi_op'); onClearFocusSku?.(); }}
            >
              多工序跨线 ({network.summary.multi_op_sku_count})
            </button>
            <button
              type="button"
              className={`seg-btn ${filterMode === 'multi_bom' ? 'active' : ''}`}
              onClick={() => { setFilterMode('multi_bom'); onClearFocusSku?.(); }}
            >
              多层 BOM 半成品 ({network.summary.multi_level_bom_sku_count})
            </button>
            <button
              type="button"
              className={`seg-btn ${filterMode === 'vtype_div' ? 'active' : ''}`}
              data-aps-vtype-tab="1"
              onClick={() => { setFilterMode('vtype_div'); onClearFocusSku?.(); }}
            >
              V/A型 分流与合流 (V:{network.divergent_groups?.length ?? 0} · A:{network.convergent_groups?.length ?? 0})
            </button>
          </div>
          <select
            className="v3-select"
            style={{ width: 170, height: 26, fontSize: 11.5 }}
            aria-label="按工作中心筛选"
            value={processFilter}
            onChange={(e) => setProcessFilter(e.target.value)}
          >
            <option value="all">全部工作中心（工艺池）</option>
            {network.work_centers.map((wc) => (
              <option key={wc.process_code} value={wc.process_code}>
                {wc.process_name}（{wc.sku_count} SKU）
              </option>
            ))}
          </select>
          {focusSkuId && (
            <button type="button" className="pill pill-info" style={{ border: 'none', cursor: 'pointer' }} onClick={() => onClearFocusSku?.()}>
              聚焦 SKU: {focusSkuId} ×
            </button>
          )}
          <button type="button" className="btn btn-xs btn-ghost" onClick={expandedSkus.size >= filteredNetworks.length && filteredNetworks.length > 0 ? collapseAll : expandAll}>
            {expandedSkus.size >= filteredNetworks.length && filteredNetworks.length > 0 ? '全部收起 ▴' : '展开全部 ▾'}
          </button>
        </div>
        <div className="v3-ord-gantt-legend">
          <span><i className="v3-ord-lg is-op" />真实工序作业条</span>
          <span><i className="v3-ord-lg is-overlap" />转移批搭接区 (SS+转批)</span>
          <span><i className="v3-ord-lg is-wait" />强制静置/冷却等待</span>
          <span><i className="v3-ord-lg is-semi" />BOM 半成品上游工单</span>
        </div>
      </div>

      {filterMode === 'vtype_div' ? (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 14, padding: '8px 4px' }} data-aps-vtype-view="1">
          <div style={{ fontWeight: 700, fontSize: 13, color: '#5b21b6' }}>
            V 型 · 共前道分流（1 个半成品母料 → 分口味 / 分包装 → 多个成品 SKU）
          </div>
          {(network.divergent_groups || []).length === 0 ? (
            <div className="empty-state" style={{ padding: 18 }}>暂无 V 型共前道分流组，可在「商品画像」中为多个成品绑定同一上游半成品。</div>
          ) : (
            (network.divergent_groups || []).map((grp) => (
              <div key={grp.semi_sku_id} style={{ padding: '12px 14px', borderRadius: 10, border: '1px solid #ddd6fe', background: '#faf5ff' }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
                  <span className="pill pill-warn" style={{ fontWeight: 700 }}>半成品 SFG</span>
                  <strong style={{ fontSize: 13.5, color: '#0f172a' }}>{grp.semi_sku_id} · {grp.semi_sku_name}</strong>
                  <span className="pill pill-neutral">前道主线 {grp.upstream_line_code || '—'}</span>
                  <span className="pill pill-info">分流 {grp.branch_count} 个不同口味/包装 SKU</span>
                  {onOpenSkuProfile && (
                    <button type="button" className="btn btn-xs btn-soft" style={{ marginLeft: 'auto' }} onClick={() => onOpenSkuProfile(grp.semi_sku_id)}>
                      📦 半成品画像与工艺
                    </button>
                  )}
                </div>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: 8 }}>
                  {grp.downstream_branches.map((br) => (
                    <div key={br.sku_id} style={{ padding: '8px 10px', borderRadius: 8, background: '#ffffff', border: '1px solid #cbd5e1', display: 'flex', flexDirection: 'column', gap: 4 }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                        <strong style={{ fontSize: 12.5 }}>{br.sku_id} · {br.sku_name}</strong>
                        <span className="pill pill-ok" style={{ fontSize: 10 }}>{br.main_line || '—'}</span>
                      </div>
                      <div style={{ fontSize: 11.5, color: '#475569' }}>
                        静置≥{br.min_lag_hours}h{br.transfer_batch_ratio > 0 ? ` · 转批搭接 ${Math.round(br.transfer_batch_ratio * 100)}%` : ''} · {br.mo_count} 单
                      </div>
                      {br.stage_note && <div style={{ fontSize: 11, color: '#64748b' }}>{br.stage_note}</div>}
                      <div style={{ display: 'flex', gap: 6, marginTop: 2 }}>
                        {onOpenSkuProfile && (
                          <button type="button" className="btn btn-xs btn-ghost" onClick={() => onOpenSkuProfile(br.sku_id)}>商品画像</button>
                        )}
                        {br.mo_ids[0] && (
                          <button type="button" className="btn btn-xs btn-soft" onClick={() => onSelectMo(br.mo_ids[0])}>定位工单 {br.mo_ids[0].replace(/^.*-/, '#')}</button>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            ))
          )}

          <div style={{ fontWeight: 700, fontSize: 13, color: '#0f766e', marginTop: 4 }}>
            A 型 · 多半成品合流齐套（多个上游半成品并行 → 汇入 1 个礼盒 / 总装成品 SKU）
          </div>
          {(network.convergent_groups || []).length === 0 ? (
            <div className="empty-state" style={{ padding: 18 }}>暂无 A 型合流齐套组，可在「商品画像」中为礼盒/总装成品绑定 2 个及以上上游半成品。</div>
          ) : (
            (network.convergent_groups || []).map((cgrp) => (
              <div key={cgrp.fg_sku_id} style={{ padding: '12px 14px', borderRadius: 10, border: '1px solid #99f6e4', background: '#f0fdfa' }} data-aps-atype-card={cgrp.fg_sku_id}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap', marginBottom: 8 }}>
                  <span className="pill pill-ok" style={{ fontWeight: 700 }}>合流终点成品</span>
                  <strong style={{ fontSize: 13.5, color: '#0f172a' }}>{cgrp.fg_sku_id} · {cgrp.fg_sku_name}</strong>
                  <span className="pill pill-neutral">总装线 {cgrp.downstream_line_code || '—'}</span>
                  <span className="pill pill-info">{cgrp.upstream_count} 路半成品齐套汇流</span>
                  <div style={{ marginLeft: 'auto', display: 'flex', gap: 6 }}>
                    {onOpenSkuProfile && (
                      <button type="button" className="btn btn-xs btn-soft" onClick={() => onOpenSkuProfile(cgrp.fg_sku_id)}>📦 成品画像与工艺</button>
                    )}
                    {cgrp.downstream_mo_ids[0] && (
                      <button type="button" className="btn btn-xs btn-primary" onClick={() => onSelectMo(cgrp.downstream_mo_ids[0])}>定位总装单 {cgrp.downstream_mo_ids[0].replace(/^.*-/, '#')}</button>
                    )}
                  </div>
                </div>
                <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(240px, 1fr))', gap: 8 }}>
                  {cgrp.upstream_inputs.map((inp) => (
                    <div key={inp.semi_sku_id} style={{ padding: '8px 10px', borderRadius: 8, background: '#ffffff', border: `1px solid ${inp.is_critical_path ? '#f59e0b' : '#cbd5e1'}`, display: 'flex', flexDirection: 'column', gap: 4 }}>
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 6 }}>
                        <strong style={{ fontSize: 12.5 }}>{inp.semi_sku_id} · {inp.semi_sku_name}</strong>
                        <span className={`pill ${inp.is_critical_path ? 'pill-risk' : 'pill-warn'}`} style={{ fontSize: 10 }}>
                          {inp.is_critical_path ? '关键路径' : inp.main_line || '子件'}
                        </span>
                      </div>
                      <div style={{ fontSize: 11.5, color: '#475569' }}>
                        上游线 <b>{inp.main_line || '—'}</b> · 齐套静置≥{inp.min_lag_hours}h
                      </div>
                      {inp.stage_note && <div style={{ fontSize: 11, color: '#64748b' }}>{inp.stage_note}</div>}
                      <div style={{ display: 'flex', gap: 6, marginTop: 2 }}>
                        {onOpenSkuProfile && (
                          <button type="button" className="btn btn-xs btn-ghost" onClick={() => onOpenSkuProfile(inp.semi_sku_id)}>半成品画像</button>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            ))
          )}
        </div>
      ) : filteredNetworks.length === 0 ? (
        <div className="empty-state" style={{ padding: 24 }}>当前筛选条件下暂无订单/工艺路线数据。</div>
      ) : (
        filteredNetworks.map((net) => {
          const isExp = expandedSkus.has(net.sku_id);
          const isBomExp = expandedBomSkus.has(net.sku_id);
          const envLeft = pctOf(net.envelope_start_hour);
          const envWidth = Math.max(1.2, pctOf(net.envelope_end_hour) - envLeft);

          return (
            <div key={net.sku_id} className="v3-ord-group" data-order-network-sku={net.sku_id}>
              {/* Level 0: SKU / Order Header */}
              <div className="v3-ord-row is-sku-head">
                <div className="v3-ord-left">
                  <div className="v3-ord-sku-title">
                    <button type="button" className="v3-line-expand-btn" onClick={() => toggleSku(net.sku_id)}>
                      {isExp ? '▾' : '▸'}
                    </button>
                    <strong title={`${net.sku_id} ${net.sku_name}`}>{net.sku_name}</strong>
                    <span className="v3-ord-code">{net.sku_id}</span>
                  </div>
                  <div className="v3-ord-badges">
                    {net.has_multi_level_bom && <span className="pill pill-brand">BOM半成品</span>}
                    {net.has_multi_op && <span className="pill pill-info">多工序</span>}
                    <span className="v3-ord-line-chain tnum">
                      {net.lines_used.join(' → ')}
                    </span>
                    <span className="tnum" style={{ color: '#64748b' }}>
                      {fmtNum(net.total_qty, 0)}{uom} · {net.mo_count}单
                    </span>
                    {onOpenSkuProfile && (
                      <button type="button" className="btn btn-xs btn-ghost" style={{ padding: '0 4px', fontSize: 10.5 }} onClick={() => onOpenSkuProfile(net.sku_id)}>画像</button>
                    )}
                  </div>
                </div>
                <div className="v3-ord-track">
                  <div className="v3-track-freeze-bg" style={{ width: `${freezePct}%` }} />
                  <div className="v3-track-grid" style={{ gridTemplateColumns: `repeat(${horizonDays}, minmax(${horizonDays > 21 ? 46 : 0}px, 1fr))` }}>
                    {dayLabels.map((d) => <div key={d.date} className={`v3-track-cell ${d.is_weekend ? 'is-wknd' : ''}`} />)}
                  </div>
                  <div
                    className="v3-ord-envelope"
                    style={{ left: `${envLeft}%`, width: `${envWidth}%` }}
                    title={`${net.sku_name} 跨线总周期 · 实单 ${fmtNum(net.real_order_qty, 0)}${uom} / 预测 ${fmtNum(net.forecast_qty, 0)}${uom}`}
                  >
                    <span>{net.lines_used.length > 1 ? `跨 ${net.lines_used.length} 线 (${net.lines_used.join('→')})` : `${net.lines_used[0] || ''} 单线`} · {fmtNum(net.total_hours, 1)}h</span>
                  </div>
                </div>
              </div>

              {isExp && (
                <>
                  {/* Level 1a: BOM Semi-Finished Upstream Dependencies */}
                  {net.bom_upstream.map((up) => (
                    <div key={`${net.sku_id}-up-${up.semi_sku_id}`} className="v3-ord-row is-bom-semi">
                      <div className="v3-ord-left is-indent">
                        <div className="v3-ord-op-title">
                          <span className="v3-ord-branch">↳</span>
                          <span className="pill pill-warn" style={{ fontSize: 10.5, padding: '0 4px' }}>半成品</span>
                          <strong title={up.stage_note || up.semi_sku_name}>{up.semi_sku_name}</strong>
                        </div>
                        <small className="tnum" style={{ color: '#64748b' }}>
                          {up.semi_sku_id} · 静置≥{up.min_lag_hours}h{up.transfer_batch_ratio > 0 ? ` · 转批${Math.round(up.transfer_batch_ratio * 100)}%` : ''}
                        </small>
                      </div>
                      <div className="v3-ord-track">
                        <div className="v3-track-grid" style={{ gridTemplateColumns: `repeat(${horizonDays}, minmax(${horizonDays > 21 ? 46 : 0}px, 1fr))` }}>
                          {dayLabels.map((d) => <div key={d.date} className={`v3-track-cell ${d.is_weekend ? 'is-wknd' : ''}`} />)}
                        </div>
                        {up.upstream_mos.map((um) => {
                          const l = pctOf(um.axis_start_hour);
                          const w = Math.max(1.8, pctOf(um.axis_end_hour) - l);
                          return (
                            <button
                              key={um.mo_id}
                              type="button"
                              className={`v3-ord-bar is-semi ${selectedMoId === um.mo_id ? 'is-selected' : ''}`}
                              style={{ left: `${l}%`, width: `${w}%` }}
                              title={`上游半成品 ${um.mo_id} @ ${um.line_name} (${fmtNum(um.plan_qty, 0)}${uom}) · 点击打开工单详情`}
                              onClick={() => onSelectMo(um.mo_id)}
                            >
                              {um.line_code} · {um.mo_id.replace(/^MO-/, '')}
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  ))}

                  {/* Level 1b: Real FJSP Operations per MO */}
                  {net.mo_chains.map((mc) => (
                    <div key={mc.mo_id} className="v3-ord-mo-block">
                      {mc.operations.map((op: FjspOperationBar, opIdx: number) => {
                        const l = pctOf(op.axis_start_hour);
                        const w = Math.max(1.8, pctOf(op.axis_end_hour) - l);
                        const waitW = op.wait_after_hours > 0 ? Math.min(100 - (l + w), (op.wait_after_hours / totalAxisH) * 100) : 0;
                        const prevOp = opIdx > 0 ? mc.operations[opIdx - 1] : null;
                        const hasOverlap = Boolean(prevOp && op.transfer_overlap_hours > 0.05);
                        const ovLeft = hasOverlap ? pctOf(op.axis_start_hour) : 0;
                        const ovW = hasOverlap ? Math.max(0.8, (op.transfer_overlap_hours / totalAxisH) * 100) : 0;
                        const altText = op.alt_lines.length > 1
                          ? `可替: ${op.alt_lines.filter((a) => a.line_code !== op.line_code).map((a) => `${a.line_code}(${Math.round(a.eff_factor * 100)}%)`).join('/')}`
                          : '';

                        return (
                          <div key={`${mc.mo_id}-op-${op.op_seq}`} className="v3-ord-row is-op-row">
                            <div className="v3-ord-left is-indent">
                              <div className="v3-ord-op-title">
                                <span className="v3-ord-seq">Op{op.op_seq}</span>
                                <strong title={`${op.op_name} · ${mc.mo_id}`}>{op.op_name}</strong>
                                <span className="v3-ord-line-tag">{op.line_code}</span>
                              </div>
                              <small className="tnum" style={{ color: '#64748b' }}>
                                {op.process_name}{altText ? ` · ${altText}` : ''} · {op.precedence_type}
                              </small>
                            </div>
                            <div className="v3-ord-track">
                              <div className="v3-track-freeze-bg" style={{ width: `${freezePct}%` }} />
                              <div className="v3-track-grid" style={{ gridTemplateColumns: `repeat(${horizonDays}, minmax(${horizonDays > 21 ? 46 : 0}px, 1fr))` }}>
                                {dayLabels.map((d) => <div key={d.date} className={`v3-track-cell ${d.is_weekend ? 'is-wknd' : ''}`} />)}
                              </div>
                              {hasOverlap && (
                                <div
                                  className="v3-ord-overlap-zone"
                                  style={{ left: `${ovLeft}%`, width: `${ovW}%` }}
                                  title={`转移批流水搭接：与 Op${prevOp?.op_seq} 并行重叠 ${op.transfer_overlap_hours}h`}
                                />
                              )}
                              <button
                                type="button"
                                className={`v3-ord-bar ${mc.on_time ? 'is-op' : 'is-late'} ${selectedMoId === mc.mo_id ? 'is-selected' : ''}`}
                                style={{ left: `${l}%`, width: `${w}%` }}
                                title={`${mc.mo_id} · Op${op.op_seq} ${op.op_name} @ ${op.line_name} · ${op.start_clock} → ${op.end_clock} (${op.duration_hours}h)`}
                                onClick={() => onSelectMo(mc.mo_id)}
                              >
                                {op.line_code} · {op.start_clock.replace(/^D\d+\s/, '')}→{op.end_clock.replace(/^D\d+\s/, '')} ({op.duration_hours}h)
                              </button>
                              {waitW > 0.2 && (
                                <div
                                  className="v3-ord-wait-seg"
                                  style={{ left: `${l + w}%`, width: `${waitW}%` }}
                                  title={`强制静置/冷却等待 ${op.wait_after_hours}h`}
                                >
                                  <span>{op.wait_after_hours}h</span>
                                </div>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  ))}

                  {/* Level 1c: Collapsible BOM Materials Strip */}
                  {net.bom_materials.length > 0 && (
                    <div className="v3-ord-bom-strip">
                      <button type="button" className="v3-ord-bom-toggle" onClick={() => toggleBom(net.sku_id)}>
                        {isBomExp ? '▾' : '▸'} BOM 物料展开（{net.bom_materials.length} 项
                        {net.bom_materials.some((m) => m.gap_qty > 0) ? ` · 缺料 ${net.bom_materials.filter((m) => m.gap_qty > 0).length} 项` : ' · 齐套'}）
                      </button>
                      {isBomExp && (
                        <div className="v3-ord-bom-chips">
                          {net.bom_materials.map((m) => (
                            <span key={m.material_id} className={`v3-ord-mat-chip tnum ${m.gap_qty > 0 ? 'is-short' : ''}`} title={`单耗 ${m.usage_per_unit}${m.unit} · 在途 ${m.in_transit}${m.unit}${m.eta_date ? ` (ETA ${m.eta_date})` : ''}`}>
                              <strong>{m.material_name}</strong>
                              {m.stage_name ? ` [${m.stage_name}]` : ''}
                              {' '}需 {fmtNum(m.total_need, 1)}{m.unit} / 存 {fmtNum(m.on_hand, 1)}
                              {m.gap_qty > 0 ? ` · 缺 ${fmtNum(m.gap_qty, 1)}` : ''}
                            </span>
                          ))}
                        </div>
                      )}
                    </div>
                  )}
                </>
              )}
            </div>
          );
        })
      )}
    </div>
  );
}
