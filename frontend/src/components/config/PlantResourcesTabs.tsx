import React, { useState } from 'react';
import { apiPost, apiPut } from '../../api/client';
import type {
  CoproductReworkRow,
  LaborSkillRow,
  ToolingMoldRow,
  UtilityConstraintRow,
} from './supplyChainExtTypes';

interface TabCb {
  onMsg: (msg: string) => void;
  onReload: () => Promise<void>;
}

// ── M8: 模具/规格件模次计数、寿命上限、换模工时与保养窗口 ──────────────────────
export const M8ToolingMoldsTab: React.FC<
  TabCb & { molds: ToolingMoldRow[]; alertCount: number }
> = ({ molds, alertCount, onMsg, onReload }) => {
  const act = async (moldId: string, addShots: number, resetMaintenance: boolean) => {
    try {
      const res = await apiPost<{ mold_id: string; current_shots: number; status: string }>(
        '/supply-chain-ext/molds/record',
        { mold_id: moldId, add_shots: addShots, reset_maintenance: resetMaintenance }
      );
      onMsg(`M8 模具 ${res.mold_id} 更新完成：当前模次 ${res.current_shots.toLocaleString()}，状态 ${res.status}`);
      await onReload();
    } catch (e) {
      onMsg(`更新模具状态失败：${String(e)}`);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ fontSize: 12, padding: '8px 12px', background: '#fff7ed', border: '1px solid #fed7aa', borderRadius: 6 }}>
        <strong>M8 模具/规格件寿命与保养窗口：</strong>
        共 <strong>{molds.length}</strong> 套核心模具，当前保养/临期锁停预警 <strong style={{ color: '#dc2626' }}>{alertCount}</strong> 套（达到 100% 寿命上限自动锁停排产）。
      </div>
      <table className="data-table" style={{ width: '100%', fontSize: 12 }}>
        <thead>
          <tr>
            <th>模具编号 / 名称</th>
            <th>绑定产线 / 族</th>
            <th>当前模次 / 上限</th>
            <th>寿命消耗</th>
            <th>换模工时</th>
            <th>保养窗口</th>
            <th>状态</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          {molds.map((m) => (
            <tr key={m.mold_id}>
              <td><strong>{m.mold_id}</strong> · {m.mold_name}</td>
              <td>{m.line_code} / {m.compatible_family_id}</td>
              <td>{m.current_shots.toLocaleString()} / {m.max_shots.toLocaleString()}</td>
              <td style={{ color: m.used_life_pct >= 90 ? '#dc2626' : m.used_life_pct >= 80 ? '#d97706' : '#059669', fontWeight: 700 }}>
                {m.used_life_pct}%
              </td>
              <td>{m.changeover_min} min</td>
              <td style={{ fontSize: 11 }}>{m.maintenance_window_start} ~ {m.maintenance_window_end}</td>
              <td>{m.status}</td>
              <td style={{ display: 'flex', gap: 6 }}>
                <button className="btn-ghost btn-xs" onClick={() => act(m.mold_id, 5000, false)}>+5k模次</button>
                <button className="btn-primary btn-xs" onClick={() => act(m.mold_id, 0, true)}>大保复位</button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

// ── M9: 人力技能认证与排班约束 ───────────────────────────────────────────────
export const M9LaborSkillsTab: React.FC<
  TabCb & { skills: LaborSkillRow[]; gapCount: number }
> = ({ skills, gapCount, onMsg, onReload }) => {
  const [lineCode, setLineCode] = useState('L3');
  const [skillCode, setSkillCode] = useState('SKL-ASEPTIC-03');
  const [skillName, setSkillName] = useState('无菌冷灌装与CIP高级认证');
  const [reqCnt, setReqCnt] = useState(3);
  const [certCnt, setCertCnt] = useState(3);

  const saveSkill = async () => {
    try {
      const res = await apiPost<{ headcount_gap: number }>('/supply-chain-ext/labor-skills', {
        line_code: lineCode,
        skill_code: skillCode,
        skill_name: skillName,
        required_per_shift: reqCnt,
        certified_headcount: certCnt,
        shift_pattern: '两班倒',
      });
      onMsg(`M9 产线 ${lineCode} 技能认证已更新，当前缺口 ${res.headcount_gap} 人`);
      await onReload();
    } catch (e) {
      onMsg(`保存技能矩阵失败：${String(e)}`);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', fontSize: 12, padding: '8px 12px', background: '#fef2f2', border: '1px solid #fecaca', borderRadius: 6 }}>
        <strong>M9 人力技能认证与排班约束：</strong>
        <span>存在技能缺口岗位 <strong style={{ color: '#dc2626' }}>{gapCount}</strong> 个</span>
        <input value={lineCode} onChange={(e) => setLineCode(e.target.value)} style={{ width: 52, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input value={skillCode} onChange={(e) => setSkillCode(e.target.value)} style={{ width: 110, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input value={skillName} onChange={(e) => setSkillName(e.target.value)} style={{ width: 150, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input type="number" value={reqCnt} onChange={(e) => setReqCnt(Number(e.target.value))} title="每班需求" style={{ width: 54, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input type="number" value={certCnt} onChange={(e) => setCertCnt(Number(e.target.value))} title="持证人数" style={{ width: 54, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <button className="btn-primary btn-xs" onClick={saveSkill}>更新持证配置</button>
      </div>
      <table className="data-table" style={{ width: '100%', fontSize: 12 }}>
        <thead>
          <tr>
            <th>产线 / 工厂</th>
            <th>关键认证工种</th>
            <th>班制</th>
            <th>每班最低需求</th>
            <th>当前持证人数</th>
            <th>缺口</th>
            <th>排班约束结论</th>
            <th>说明</th>
          </tr>
        </thead>
        <tbody>
          {skills.map((s) => (
            <tr key={`${s.line_code}-${s.skill_code}`}>
              <td><strong>{s.line_name}</strong> ({s.factory_code})</td>
              <td>{s.skill_code} · {s.skill_name}</td>
              <td>{s.shift_pattern}</td>
              <td>{s.required_per_shift} 人</td>
              <td>{s.certified_headcount} 人</td>
              <td style={{ color: s.headcount_gap > 0 ? '#dc2626' : '#059669', fontWeight: 700 }}>{s.headcount_gap}</td>
              <td>
                <span style={{ color: s.headcount_gap > 0 ? '#dc2626' : '#059669', fontWeight: 700 }}>
                  {s.shift_constraint_status}
                </span>
              </td>
              <td style={{ color: '#475569' }}>{s.notes}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

// ── M10: 能源/公用工程峰谷电价与蒸汽/冷机并发上限 ────────────────────────────
export const M10UtilitiesTab: React.FC<
  TabCb & { utilities: UtilityConstraintRow[]; tightCount: number }
> = ({ utilities, tightCount, onMsg, onReload }) => {
  const shiftValley = async (u: UtilityConstraintRow) => {
    try {
      const nextLoad = Math.round(u.current_peak_load * 0.85 * 10) / 10;
      const res = await apiPut<{ load_pct: number }>('/supply-chain-ext/utilities', {
        utility_id: u.utility_id,
        max_concurrent_capacity: u.max_concurrent_capacity,
        current_peak_load: nextLoad,
        peak_tariff_yuan: u.peak_tariff_yuan,
        valley_tariff_yuan: u.valley_tariff_yuan,
      });
      onMsg(`M10 ${u.utility_name} 错峰削峰 15% 后并发负荷降至 ${res.load_pct}%`);
      await onReload();
    } catch (e) {
      onMsg(`更新公用工程负荷失败：${String(e)}`);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ fontSize: 12, padding: '8px 12px', background: '#f0f9ff', border: '1px solid #bae6fd', borderRadius: 6 }}>
        <strong>M10 能源与公用工程并发上限：</strong>
        当前高负荷预警（≥90%）设施 <strong style={{ color: '#dc2626' }}>{tightCount}</strong> 处，高耗能熬煮/无菌杀菌移峰填谷可降本最高 72%。
      </div>
      <table className="data-table" style={{ width: '100%', fontSize: 12 }}>
        <thead>
          <tr>
            <th>公用工程设施</th>
            <th>类型 / 绑定产线</th>
            <th>当前峰值 / 上限</th>
            <th>并发负荷率</th>
            <th>峰 / 平 / 谷单价</th>
            <th>移峰填谷降本</th>
            <th>操作</th>
          </tr>
        </thead>
        <tbody>
          {utilities.map((u) => (
            <tr key={u.utility_id}>
              <td><strong>{u.utility_name}</strong> ({u.factory_code})</td>
              <td>{u.utility_type} · {u.bound_lines}</td>
              <td>{u.current_peak_load} / {u.max_concurrent_capacity} {u.unit}</td>
              <td style={{ color: u.is_over_threshold ? '#dc2626' : '#059669', fontWeight: 700 }}>{u.load_pct}%</td>
              <td>¥{u.peak_tariff_yuan} / ¥{u.flat_tariff_yuan} / ¥{u.valley_tariff_yuan}</td>
              <td style={{ color: '#0284c7', fontWeight: 700 }}>-{u.valley_shift_saving_pct}%</td>
              <td>
                <button className="btn-ghost btn-xs" onClick={() => shiftValley(u)}>模拟移峰填谷(-15%)</button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};

// ── M15: 联产品/副产品/返工与损耗率 ──────────────────────────────────────────
export const M15CoproductReworkTab: React.FC<TabCb & { rules: CoproductReworkRow[] }> = ({
  rules,
  onMsg,
  onReload,
}) => {
  const [mainSku, setMainSku] = useState('SKU-1004');
  const [coCode, setCoCode] = useState('RWK-NEW-01');
  const [coName, setCoName] = useState('回溶糖浆副料');
  const [outRatio, setOutRatio] = useState(4.0);
  const [recRatio, setRecRatio] = useState(85.0);

  const addRule = async () => {
    try {
      const res = await apiPost<{ rule_id: string }>('/supply-chain-ext/coproduct-rework', {
        main_sku_id: mainSku,
        coproduct_code: coCode,
        coproduct_name: coName,
        rule_type: '可返工回用',
        output_ratio_pct: outRatio,
        rework_recovery_pct: recRatio,
        scrap_loss_pct: 0.8,
        unit_value_yuan: 10.5,
      });
      onMsg(`M15 已新增联副产品/返工规则 ${res.rule_id}`);
      await onReload();
    } catch (e) {
      onMsg(`新增规则失败：${String(e)}`);
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: 8, alignItems: 'center', fontSize: 12, padding: '8px 12px', background: '#f0fdf4', border: '1px solid #bbf7d0', borderRadius: 6 }}>
        <strong>M15 联副产品/返工与损耗闭环：</strong>
        <input value={mainSku} onChange={(e) => setMainSku(e.target.value)} style={{ width: 86, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input value={coCode} onChange={(e) => setCoCode(e.target.value)} style={{ width: 105, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input value={coName} onChange={(e) => setCoName(e.target.value)} style={{ width: 120, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input type="number" step="0.5" value={outRatio} onChange={(e) => setOutRatio(Number(e.target.value))} title="伴生比例%" style={{ width: 60, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <input type="number" value={recRatio} onChange={(e) => setRecRatio(Number(e.target.value))} title="返工回收率%" style={{ width: 60, padding: '3px 6px', border: '1px solid #cbd5e1', borderRadius: 4 }} />
        <button className="btn-primary btn-xs" onClick={addRule}>新增返工/副产品规则</button>
      </div>
      <table className="data-table" style={{ width: '100%', fontSize: 12 }}>
        <thead>
          <tr>
            <th>规则编号</th>
            <th>主产品 SKU</th>
            <th>联副产品 / 返工料</th>
            <th>类型</th>
            <th>伴生产出比</th>
            <th>返工回收率</th>
            <th>净损耗率</th>
            <th>残值单价</th>
            <th>说明</th>
          </tr>
        </thead>
        <tbody>
          {rules.map((r) => (
            <tr key={r.rule_id}>
              <td><strong>{r.rule_id}</strong></td>
              <td>{r.main_sku_id} · {r.main_sku_name}</td>
              <td>{r.coproduct_code} · {r.coproduct_name}</td>
              <td>{r.rule_type}</td>
              <td>{r.output_ratio_pct}%</td>
              <td style={{ color: '#059669', fontWeight: 700 }}>{r.rework_recovery_pct}%</td>
              <td style={{ color: '#dc2626' }}>{r.scrap_loss_pct}%</td>
              <td>¥{r.unit_value_yuan}/{r.unit}</td>
              <td style={{ color: '#475569' }}>{r.notes}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
};
