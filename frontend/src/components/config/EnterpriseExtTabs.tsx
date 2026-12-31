import React, { useState } from 'react';
import { apiPost, apiPut } from '../../api/client';
import type {
  CostVarianceRow,
  EquipmentPmRow,
  EsgCarbonRow,
  LogisticsLoadRow,
  NpiEolRow,
  QualityMrbRow,
} from './enterpriseExtTypes';

interface CommonProps {
  onMsg: (m: string) => void;
  onReload: () => Promise<void>;
}

const DISPOSITIONS = ['返工', '降级特采', '报废', '退供应商', '合格放行'] as const;

export const M18QualityMrbTab: React.FC<
  CommonProps & { records: QualityMrbRow[]; pendingCount: number; holdTotal: number }
> = ({ records, pendingCount, holdTotal, onMsg, onReload }) => {
  const [selectedDisp, setSelectedDisp] = useState<Record<string, string>>({});
  const [rootCauses, setRootCauses] = useState<Record<string, string>>({});

  const decide = async (r: QualityMrbRow) => {
    const disp = selectedDisp[r.mrb_id] || '返工';
    const rc = rootCauses[r.mrb_id] || r.root_cause_8d || '已完成 8D 根因分析与围堵措施';
    await apiPost(`/enterprise-ext/quality-mrb/${encodeURIComponent(r.mrb_id)}/decide`, {
      mrb_disposition: disp,
      root_cause_8d: rc,
    });
    onMsg(`MRB 评审单 ${r.mrb_id} 已按「${disp}」处置闭环并写入审计日志`);
    await onReload();
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', fontSize: 12 }}>
        <span style={{ padding: '4px 10px', borderRadius: 6, background: '#fef2f2', color: '#991b1b', fontWeight: 600 }}>
          QA 扣留待评审：{pendingCount} 单
        </span>
        <span style={{ padding: '4px 10px', borderRadius: 6, background: '#eff6ff', color: '#1e40af', fontWeight: 600 }}>
          当前扣留总量：{holdTotal.toLocaleString()} 箱
        </span>
      </div>
      <table className="data-table">
        <thead>
          <tr>
            <th>评审单号</th>
            <th>检验环节</th>
            <th>批次 / SKU</th>
            <th>不良项与扣留量</th>
            <th>当前处置与状态</th>
            <th>8D 根因与围堵</th>
            <th>MRB 落账操作</th>
          </tr>
        </thead>
        <tbody>
          {records.map((r) => (
            <tr key={r.mrb_id}>
              <td>
                <strong>{r.mrb_id}</strong>
                {r.complaint_ref && <div style={{ fontSize: 11, color: '#b45309' }}>客诉 {r.complaint_ref}</div>}
              </td>
              <td>
                <span style={{ padding: '2px 6px', borderRadius: 4, fontSize: 11, background: '#eff6ff', color: '#1d4ed8', fontWeight: 600 }}>
                  {r.inspect_stage}
                </span>
              </td>
              <td>
                <div><strong>{r.batch_no}</strong></div>
                <div style={{ fontSize: 11, color: '#64748b' }}>{r.sku_id} · {r.sku_name}</div>
              </td>
              <td>
                <div><strong>{r.defect_code}</strong> · {r.defect_desc}</div>
                <div style={{ fontSize: 11, color: '#b91c1c', fontWeight: 600 }}>扣留 {r.hold_qty} 箱</div>
              </td>
              <td>
                <span style={{
                  padding: '2px 7px',
                  borderRadius: 4,
                  fontSize: 11,
                  background: r.status === 'QA扣留中' ? '#fef3c7' : '#dcfce7',
                  color: r.status === 'QA扣留中' ? '#92400e' : '#166534',
                  fontWeight: 600,
                }}>
                  {r.status} · {r.mrb_disposition}
                </span>
              </td>
              <td style={{ maxWidth: 230 }}>
                <input
                  value={rootCauses[r.mrb_id] ?? r.root_cause_8d}
                  onChange={(e) => setRootCauses((prev) => ({ ...prev, [r.mrb_id]: e.target.value }))}
                  placeholder="填写 8D 根因"
                  style={{ width: '100%', fontSize: 11, padding: '3px 6px' }}
                />
              </td>
              <td>
                <div style={{ display: 'flex', gap: 4, alignItems: 'center' }}>
                  <select
                    value={selectedDisp[r.mrb_id] || (r.mrb_disposition !== '待评审' ? r.mrb_disposition : '返工')}
                    onChange={(e) => setSelectedDisp((prev) => ({ ...prev, [r.mrb_id]: e.target.value }))}
                    style={{ fontSize: 11, padding: '2px 4px' }}
                  >
                    {DISPOSITIONS.map((d) => (
                      <option key={d} value={d}>{d}</option>
                    ))}
                  </select>
                  <button className="btn-primary btn-xs" onClick={() => void decide(r)}>
                    评审闭环
                  </button>
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

export const M19CostVarianceTab: React.FC<
  CommonProps & { rows: CostVarianceRow[]; monthlyVar: number; lowMarginCount: number }
> = ({ rows, monthlyVar, lowMarginCount, onMsg, onReload }) => {
  const [editCost, setEditCost] = useState<Record<string, string>>({});
  const [editPrice, setEditPrice] = useState<Record<string, string>>({});

  const saveRow = async (r: CostVarianceRow) => {
    const act = Number(editCost[r.sku_id] ?? r.actual_unit_cost);
    const price = Number(editPrice[r.sku_id] ?? r.selling_price_yuan);
    if (!(act > 0 && price > 0)) return;
    await apiPut('/enterprise-ext/cost-variance', {
      sku_id: r.sku_id,
      actual_unit_cost: act,
      selling_price_yuan: price,
    });
    onMsg(`已更新 ${r.sku_id} 实际单位成本 ¥${act.toFixed(2)} 与售价 ¥${price.toFixed(2)}，毛利率已重算`);
    await onReload();
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', gap: 12, flexWrap: 'wrap', fontSize: 12 }}>
        <span style={{ padding: '4px 10px', borderRadius: 6, background: monthlyVar > 0 ? '#fef2f2' : '#ecfdf5', color: monthlyVar > 0 ? '#991b1b' : '#065f46', fontWeight: 600 }}>
          月度成本总差异：{monthlyVar > 0 ? '+' : ''}¥{monthlyVar.toLocaleString()}
        </span>
        <span style={{ padding: '4px 10px', borderRadius: 6, background: '#fef3c7', color: '#92400e', fontWeight: 600 }}>
          低毛利预警 (&lt;25%)：{lowMarginCount} 个 SKU
        </span>
      </div>
      <table className="data-table">
        <thead>
          <tr>
            <th>SKU</th>
            <th>标准成本构成 (料/包/工/换线)</th>
            <th>标准合计</th>
            <th>实际单位成本 (¥)</th>
            <th>出厂售价 (¥)</th>
            <th>单箱差异 / 月差异</th>
            <th>毛利率与月边际贡献</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.sku_id}>
              <td>
                <strong>{r.sku_id}</strong>
                <div style={{ fontSize: 11, color: '#64748b' }}>{r.sku_name}</div>
              </td>
              <td style={{ fontSize: 11 }}>
                ¥{r.std_material_cost} / ¥{r.std_pack_cost} / ¥{r.std_labor_overhead} / ¥{r.std_changeover_energy}
              </td>
              <td><strong>¥{r.std_total_cost.toFixed(2)}</strong></td>
              <td>
                <input
                  type="number"
                  step="0.1"
                  value={editCost[r.sku_id] ?? String(r.actual_unit_cost)}
                  onChange={(e) => setEditCost((p) => ({ ...p, [r.sku_id]: e.target.value }))}
                  style={{ width: 72, fontSize: 12, padding: '2px 5px' }}
                />
              </td>
              <td>
                <input
                  type="number"
                  step="0.1"
                  value={editPrice[r.sku_id] ?? String(r.selling_price_yuan)}
                  onChange={(e) => setEditPrice((p) => ({ ...p, [r.sku_id]: e.target.value }))}
                  style={{ width: 72, fontSize: 12, padding: '2px 5px' }}
                />
              </td>
              <td style={{ color: r.unit_variance_yuan > 0 ? '#b91c1c' : '#15803d', fontWeight: 600 }}>
                {r.unit_variance_yuan > 0 ? '+' : ''}¥{r.unit_variance_yuan.toFixed(2)}
                <div style={{ fontSize: 11 }}>月 {r.monthly_variance_yuan > 0 ? '+' : ''}¥{r.monthly_variance_yuan.toLocaleString()}</div>
              </td>
              <td>
                <span style={{
                  padding: '2px 6px',
                  borderRadius: 4,
                  fontSize: 11,
                  background: r.margin_alert ? '#fee2e2' : '#dcfce7',
                  color: r.margin_alert ? '#991b1b' : '#166534',
                  fontWeight: 600,
                }}>
                  {r.gross_margin_pct}%{r.margin_alert ? ' ⚠' : ''}
                </span>
                <div style={{ fontSize: 11, color: '#475569' }}>月贡献 ¥{r.monthly_contribution_yuan.toLocaleString()}</div>
              </td>
              <td>
                <button className="btn-primary btn-xs" onClick={() => void saveRow(r)}>保存重算</button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

export const M22NpiEolTab: React.FC<
  CommonProps & { items: NpiEolRow[]; npiCount: number; eolRiskYuan: number }
> = ({ items, npiCount, eolRiskYuan, onMsg, onReload }) => {
  const [lifecycleType, setLifecycleType] = useState('NPI新品');
  const [skuId, setSkuId] = useState('');
  const [skuName, setSkuName] = useState('');
  const [launchQty, setLaunchQty] = useState('3000');

  const createItem = async () => {
    if (!skuId.trim()) return;
    await apiPost('/enterprise-ext/npi-eol', {
      lifecycle_type: lifecycleType,
      sku_id: skuId.trim(),
      sku_name: skuName.trim() || skuId.trim(),
      ramp_up_pct_w1: 35,
      trial_yield_pct: 93,
      initial_launch_qty: Number(launchQty) || 2000,
      notes: '配置中心登记生命周期计划',
    });
    setSkuId('');
    setSkuName('');
    onMsg(`已登记 ${lifecycleType} 生命周期计划`);
    await onReload();
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
        <div style={{ display: 'flex', gap: 10, fontSize: 12 }}>
          <span style={{ padding: '4px 10px', borderRadius: 6, background: '#eff6ff', color: '#1e40af', fontWeight: 600 }}>
            NPI 爬坡新品：{npiCount} 项
          </span>
          <span style={{ padding: '4px 10px', borderRadius: 6, background: '#fef2f2', color: '#991b1b', fontWeight: 600 }}>
            EOL 旧料呆滞风险：¥{eolRiskYuan.toLocaleString()}
          </span>
        </div>
        <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
          <select value={lifecycleType} onChange={(e) => setLifecycleType(e.target.value)} style={{ fontSize: 12, padding: '3px 6px' }}>
            <option value="NPI新品">NPI新品</option>
            <option value="EOL退市">EOL退市</option>
          </select>
          <input value={skuId} onChange={(e) => setSkuId(e.target.value)} placeholder="SKU编码 如 SKU-NPI-09" style={{ width: 130, fontSize: 12, padding: '3px 6px' }} />
          <input value={skuName} onChange={(e) => setSkuName(e.target.value)} placeholder="品名" style={{ width: 130, fontSize: 12, padding: '3px 6px' }} />
          <input type="number" value={launchQty} onChange={(e) => setLaunchQty(e.target.value)} placeholder="首铺量" style={{ width: 80, fontSize: 12, padding: '3px 6px' }} />
          <button className="btn-primary btn-xs" onClick={() => void createItem()}>+ 登记计划</button>
        </div>
      </div>
      <table className="data-table">
        <thead>
          <tr>
            <th>编号 / 类型</th>
            <th>SKU 与品名</th>
            <th>切换/替代 SKU</th>
            <th>里程碑日期</th>
            <th>爬坡曲线 (W1→W4)</th>
            <th>试产良率 / 首铺量</th>
            <th>EOL 旧料呆滞风险</th>
            <th>状态</th>
          </tr>
        </thead>
        <tbody>
          {items.map((it) => (
            <tr key={it.lifecycle_id}>
              <td>
                <strong>{it.lifecycle_id}</strong>
                <div style={{ fontSize: 11, color: it.lifecycle_type === 'NPI新品' ? '#1d4ed8' : '#b45309' }}>{it.lifecycle_type}</div>
              </td>
              <td><strong>{it.sku_id}</strong> · {it.sku_name}</td>
              <td>{it.replacement_sku_id || '—'}</td>
              <td>{it.milestone_date}</td>
              <td>{it.ramp_up_pct_w1}% → {it.ramp_up_pct_w4}%</td>
              <td>{it.trial_yield_pct}% / {it.initial_launch_qty.toLocaleString()} 箱</td>
              <td style={{ color: it.eol_remaining_mat_yuan > 0 ? '#b91c1c' : '#64748b', fontWeight: it.eol_remaining_mat_yuan > 0 ? 600 : 400 }}>
                ¥{it.eol_remaining_mat_yuan.toLocaleString()}
              </td>
              <td><span className="badge">{it.status}</span></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

export const M23LogisticsLoadsTab: React.FC<
  CommonProps & { loads: LogisticsLoadRow[]; lowFillCount: number }
> = ({ loads, lowFillCount, onMsg, onReload }) => {
  const advance = async (l: LogisticsLoadRow) => {
    await apiPost(`/enterprise-ext/logistics-loads/${encodeURIComponent(l.load_id)}/dispatch`, {});
    onMsg(`发运车次 ${l.load_id} 状态已推进并落账`);
    await onReload();
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', gap: 12, fontSize: 12 }}>
        <span style={{ padding: '4px 10px', borderRadius: 6, background: '#eff6ff', color: '#1e40af', fontWeight: 600 }}>
          在途/待发车次：{loads.length} 车
        </span>
        <span style={{ padding: '4px 10px', borderRadius: 6, background: lowFillCount > 0 ? '#fef3c7' : '#dcfce7', color: lowFillCount > 0 ? '#92400e' : '#166534', fontWeight: 600 }}>
          待拼车低满载预警 (&lt;75%)：{lowFillCount} 车
        </span>
      </div>
      <table className="data-table">
        <thead>
          <tr>
            <th>车次号 / 发运日</th>
            <th>发运线路与承运商</th>
            <th>温区要求</th>
            <th>方数配载 (CBM)</th>
            <th>吨位配载 (T)</th>
            <th>综合满载率</th>
            <th>干线时效 / 状态</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          {loads.map((l) => (
            <tr key={l.load_id}>
              <td>
                <strong>{l.load_id}</strong>
                <div style={{ fontSize: 11, color: '#64748b' }}>{l.dispatch_date}</div>
              </td>
              <td>
                <div><strong>{l.route_desc}</strong></div>
                <div style={{ fontSize: 11, color: '#64748b' }}>{l.carrier_name}</div>
              </td>
              <td>
                <span style={{ padding: '2px 6px', borderRadius: 4, fontSize: 11, background: l.temp_zone.includes('冷藏') ? '#dbeafe' : '#f1f5f9', color: '#0f172a', fontWeight: 600 }}>
                  {l.temp_zone}
                </span>
              </td>
              <td>{l.loaded_cbm} / {l.truck_capacity_cbm} ({l.cbm_fill_pct}%)</td>
              <td>{l.loaded_tons} / {l.truck_capacity_tons} ({l.ton_fill_pct}%)</td>
              <td>
                <strong style={{ color: l.needs_consolidation ? '#b45309' : '#15803d' }}>
                  {l.effective_fill_pct}% {l.needs_consolidation ? '建议拼车' : '满载达标'}
                </strong>
              </td>
              <td>{l.sla_hours}h · <strong>{l.status}</strong></td>
              <td>
                <button className="btn-primary btn-xs" onClick={() => void advance(l)}>
                  {l.status === '已发车' ? '确认签收' : '发车出库'}
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

export const M24EquipmentPmTab: React.FC<
  CommonProps & { equipments: EquipmentPmRow[]; shortageCount: number }
> = ({ equipments, shortageCount, onMsg, onReload }) => {
  const completePm = async (eq: EquipmentPmRow) => {
    const restock = eq.spare_gap_qty > 0 ? eq.spare_gap_qty : 0;
    await apiPost(`/enterprise-ext/equipment-pm/${encodeURIComponent(eq.equip_id)}/complete`, {
      restock_spares: restock,
    });
    onMsg(`设备 ${eq.equip_name} 已完成本轮 PM 保养${restock > 0 ? `并补齐备件 +${restock}` : ''}`);
    await onReload();
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', gap: 12, fontSize: 12 }}>
        <span style={{ padding: '4px 10px', borderRadius: 6, background: '#eff6ff', color: '#1e40af', fontWeight: 600 }}>
          纳管关键设备：{equipments.length} 台
        </span>
        <span style={{ padding: '4px 10px', borderRadius: 6, background: shortageCount > 0 ? '#fef2f2' : '#dcfce7', color: shortageCount > 0 ? '#991b1b' : '#166534', fontWeight: 600 }}>
          关键备件低于安全库存：{shortageCount} 台
        </span>
      </div>
      <table className="data-table">
        <thead>
          <tr>
            <th>设备编码 / 名称</th>
            <th>所属产线</th>
            <th>PM 周期 / 下次保养</th>
            <th>MTBF / MTTR</th>
            <th>固有可用度</th>
            <th>关键备件 (现有/安全)</th>
            <th>状态与操作</th>
          </tr>
        </thead>
        <tbody>
          {equipments.map((eq) => (
            <tr key={eq.equip_id}>
              <td>
                <strong>{eq.equip_id}</strong>
                <div style={{ fontSize: 11, color: '#64748b' }}>{eq.equip_name}</div>
              </td>
              <td>{eq.line_code}</td>
              <td>每 {eq.pm_cycle_days} 天 · <strong>{eq.next_pm_date}</strong></td>
              <td>{eq.mtbf_hours}h / {eq.mttr_hours}h</td>
              <td><strong>{eq.inherent_availability_pct}%</strong></td>
              <td>
                <div>{eq.critical_spare_name}</div>
                <div style={{ fontSize: 11, color: eq.spare_gap_qty > 0 ? '#b91c1c' : '#15803d', fontWeight: 600 }}>
                  {eq.spare_on_hand} / {eq.spare_safety_min}{eq.spare_gap_qty > 0 ? ` (缺 ${eq.spare_gap_qty})` : ' (充足)'}
                </div>
              </td>
              <td>
                <div style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
                  <span style={{ fontSize: 11, color: eq.spare_gap_qty > 0 ? '#b91c1c' : '#15803d' }}>{eq.status}</span>
                  <button className="btn-primary btn-xs" onClick={() => void completePm(eq)}>
                    完成PM{eq.spare_gap_qty > 0 ? '+补件' : ''}
                  </button>
                </div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

export const M25EsgCarbonTab: React.FC<
  CommonProps & { records: EsgCarbonRow[]; totalCo2: number; overTargetCount: number; avgGreenPct: number }
> = ({ records, totalCo2, overTargetCount, avgGreenPct, onMsg, onReload }) => {
  const [factoryCode, setFactoryCode] = useState('DG');
  const [periodMonth, setPeriodMonth] = useState('2026-12');
  const [s1, setS1] = useState('52');
  const [s2, setS2] = useState('98');
  const [outK, setOutK] = useState('9.2');
  const [greenPct, setGreenPct] = useState('35');

  const submit = async () => {
    await apiPost('/enterprise-ext/esg-carbon', {
      factory_code: factoryCode,
      period_month: periodMonth,
      scope1_gas_tco2e: Number(s1) || 0,
      scope2_elec_tco2e: Number(s2) || 0,
      output_k_cases: Number(outK) || 1,
      green_power_pct: Number(greenPct) || 0,
    });
    onMsg(`已登记 ${factoryCode} ${periodMonth} ESG 碳足迹台账并重算碳强度`);
    await onReload();
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', flexWrap: 'wrap', gap: 8, alignItems: 'center' }}>
        <div style={{ display: 'flex', gap: 10, fontSize: 12, flexWrap: 'wrap' }}>
          <span style={{ padding: '4px 10px', borderRadius: 6, background: '#ecfdf5', color: '#065f46', fontWeight: 600 }}>
            统计期总碳排：{totalCo2.toFixed(1)} tCO2e
          </span>
          <span style={{ padding: '4px 10px', borderRadius: 6, background: '#eff6ff', color: '#1e40af', fontWeight: 600 }}>
            平均绿电占比：{avgGreenPct}%
          </span>
          <span style={{ padding: '4px 10px', borderRadius: 6, background: overTargetCount > 0 ? '#fef2f2' : '#dcfce7', color: overTargetCount > 0 ? '#991b1b' : '#166534', fontWeight: 600 }}>
            碳强度超标厂区：{overTargetCount} 个
          </span>
        </div>
        <div style={{ display: 'flex', gap: 5, alignItems: 'center', flexWrap: 'wrap' }}>
          <input value={factoryCode} onChange={(e) => setFactoryCode(e.target.value)} style={{ width: 52, fontSize: 12, padding: '2px 5px' }} placeholder="厂区" />
          <input value={periodMonth} onChange={(e) => setPeriodMonth(e.target.value)} style={{ width: 78, fontSize: 12, padding: '2px 5px' }} placeholder="月份" />
          <input type="number" value={s1} onChange={(e) => setS1(e.target.value)} style={{ width: 56, fontSize: 12, padding: '2px 5px' }} title="Scope1燃气" />
          <input type="number" value={s2} onChange={(e) => setS2(e.target.value)} style={{ width: 56, fontSize: 12, padding: '2px 5px' }} title="Scope2电力" />
          <input type="number" step="0.1" value={outK} onChange={(e) => setOutK(e.target.value)} style={{ width: 56, fontSize: 12, padding: '2px 5px' }} title="产量(万箱)" />
          <input type="number" value={greenPct} onChange={(e) => setGreenPct(e.target.value)} style={{ width: 52, fontSize: 12, padding: '2px 5px' }} title="绿电%" />
          <button className="btn-primary btn-xs" onClick={() => void submit()}>登记月度碳排</button>
        </div>
      </div>
      <table className="data-table">
        <thead>
          <tr>
            <th>台账编号 / 月份</th>
            <th>工厂</th>
            <th>Scope 1 燃气 (t)</th>
            <th>Scope 2 电力 (t)</th>
            <th>总碳排 (tCO2e)</th>
            <th>单位碳强度 vs 目标</th>
            <th>绿电占比</th>
            <th>合规证照与到期日</th>
          </tr>
        </thead>
        <tbody>
          {records.map((r) => (
            <tr key={r.record_id}>
              <td>
                <strong>{r.record_id}</strong>
                <div style={{ fontSize: 11, color: '#64748b' }}>{r.period_month}</div>
              </td>
              <td><strong>{r.factory_code}</strong></td>
              <td>{r.scope1_gas_tco2e}</td>
              <td>{r.scope2_elec_tco2e}</td>
              <td><strong>{r.total_tco2e}</strong></td>
              <td style={{ color: r.is_over_target ? '#b91c1c' : '#15803d', fontWeight: 600 }}>
                {r.carbon_intensity_kg} / 目标 {r.target_intensity_kg} {r.is_over_target ? '⚠超标' : '✓达标'}
              </td>
              <td>{r.green_power_pct}%</td>
              <td>
                <div>{r.compliance_cert_status}</div>
                <div style={{ fontSize: 11, color: '#64748b' }}>{r.cert_expiry_date || '—'}</div>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};
