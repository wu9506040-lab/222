import type { Dispatch, SetStateAction } from 'react';
import { fmtNum } from '../../api/client';
import { SlideDrawer } from '../SlideDrawer';
import { TermTip } from '../TermTip';
import TraceNumber from '../TraceNumber';
import type { Board, NetReqSummary } from './demandTypes';

export interface DemandNetReqDrawerProps {
  open: boolean;
  onClose: () => void;
  netReq: NetReqSummary | null;
  effectiveBoard: Board;
  ssDays: number | null;
  setSsDays: (v: number) => void;
  transitDays: number | null;
  setTransitDays: (v: number) => void;
  netReqOnlyPending: boolean;
  setNetReqOnlyPending: (v: boolean) => void;
  skuSsOverrides: Record<string, number>;
  setSkuSsOverrides: Dispatch<SetStateAction<Record<string, number>>>;
  capLotLifecycle: boolean;
  uom: string;
  busy: string;
  onOpenRules: () => void;
  onPublish: () => void;
}

export function DemandNetReqDrawer({
  open,
  onClose,
  netReq,
  effectiveBoard,
  ssDays,
  setSsDays,
  transitDays,
  setTransitDays,
  netReqOnlyPending,
  setNetReqOnlyPending,
  skuSsOverrides,
  setSkuSsOverrides,
  capLotLifecycle,
  uom,
  busy,
  onOpenRules,
  onPublish,
}: DemandNetReqDrawerProps) {
  return (
    <SlideDrawer
      open={open}
      onClose={onClose}
      title={`净需求与交期倒推 · 待排产工单池（${netReq?.pending_order_count ?? 0} 笔）`}
      subtitle="净缺口测算、可调安全库存/物流提前期、成品待排池与多级 BOM 半成品建议单"
      width={680}
    >
      <div className="v3-drawer-stack">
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
              <strong>{fmtNum(netReq?.total_net_qty ?? 0, 0)} {uom}</strong>
            </div>
            <div className="v3-netreq-stat tnum">
              <span>待排产工单池</span>
              <strong>{netReq?.pending_order_count ?? 0} 笔</strong>
            </div>
            <button type="button" className="btn btn-sm" onClick={onOpenRules}>
              计划规则
            </button>
            <button
              type="button"
              className="btn btn-sm btn-primary"
              disabled={busy === 'publish'}
              onClick={onPublish}
            >
              {busy === 'publish' ? '生成中…' : '一键生成/更新生产工单 → APS'}
            </button>
          </div>
        </div>

        {netReq && (
          <div className="v3-netreq-detail-wrap">
            <div className="sub-text" style={{ marginBottom: 6, display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
              <span>
                {capLotLifecycle ? (
                  <>已剔除临期库存 <strong>{fmtNum(netReq.total_excluded_near_expiry_qty ?? 0, 0)} {uom}</strong>，</>
                ) : (
                  <>已核算可用现货与在途库存，</>
                )}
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
                  const kitOk = !it.qms_blocked && it.kitting_status === '齐套';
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
                            <span className={`pill ${it.ss_source === 'manual' ? 'pill-warn' : 'pill-info'}`} style={{ fontSize: 11, padding: '0 4px' }}>
                              {it.ss_source === 'manual' ? '手工' : '模型'}
                            </span>
                          </TraceNumber>
                        </div>
                      </td>
                      <td className={`num tnum ${effNet > 0 ? 'is-gap-neg' : 'is-gap-ok'}`}>
                        <strong>{fmtNum(plannedQty, 0)} {uom}</strong>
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
                          {it.kitting_status || '待校验'}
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
                        <td className="num tnum"><strong>{fmtNum(sf.planned_qty ?? sf.qty ?? 0, 0)} {sf.unit || uom}</strong></td>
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
  );
}
